"""Bounded output collection planning and evidence-preserving CP2K summary parsing.

This module is deliberately standalone: callers decide when to invoke it and how
collected files are registered with their artifact store.  It only plans explicit
roles, validates any locally staged files supplied to it, and normalizes parser
results without inventing missing scientific values.
"""
from __future__ import annotations

import fnmatch
import hashlib
import inspect
import math
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

COLLECTION_SCHEMA_VERSION = "1.0.0"
SUMMARY_SCHEMA_VERSION = "1.0.0"
HARTREE_TO_EV = 27.211386245988
DEFAULT_MAX_FILE_BYTES = 1024 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024

# These patterns keep common heavyweight scratch products out of an ordinary
# return transfer. An explicitly required role is still eligible for collection.
DEFAULT_EXCLUDED_PATTERNS = (
    "*.wfn",
    "*.bak",
    "*.tmp",
    "*.scratch",
    "*.psmp",
    "*.o",
)

_ROLE_ALIASES = {
    "output": "cp2k_output",
    "main_output": "cp2k_output",
    "primary_output": "cp2k_output",
    "cp2k_log": "cp2k_output",
    "optimized_geometry": "optimized_structure",
    "optimized_geometry_xyz": "optimized_structure",
    "geometry": "optimized_structure",
    "trajectory_file": "trajectory",
    "pdos_spectrum": "pdos",
    "dos": "pdos",
    "dos_spectrum": "pdos",
    "cube_grid": "cube",
    "grid": "cube",
    "stdout": "slurm_stdout",
    "stderr": "slurm_stderr",
    "scheduler_stdout": "slurm_stdout",
    "scheduler_stderr": "slurm_stderr",
}

_ROLE_FORMATS = {
    "cp2k_output": "cp2k_output",
    "optimized_structure": "extxyz",
    "trajectory": "extxyz",
    "slurm_stdout": "text",
    "slurm_stderr": "text",
    "pdos": "cp2k_pdos",
    "cube": "cube",
    "restart": "cp2k_restart",
    "wfn": "cp2k_wavefunction",
}

_ROLE_FILENAME_PATTERNS = {
    "cp2k_output": ("*.out", "*.log", "cp2k_output*"),
    "optimized_structure": ("optimized_structure.xyz", "*.optimized.xyz", "*-geo-opt.xyz"),
    "trajectory": ("*.trj", "*.traj", "trajectory*.xyz", "*.trajectory.xyz"),
    "slurm_stdout": ("slurm-*.out", "*.stdout", "stdout*"),
    "slurm_stderr": ("slurm-*.err", "*.stderr", "stderr*"),
    "pdos": ("*.pdos", "*.pdos-*.dat", "*-pdos.dat", "*.dos"),
    "cube": ("*.cube", "*.cub"),
    "restart": ("*.restart", "*.restart*"),
    "wfn": ("*.wfn",),
}

class OutputCollectionError(ValueError):
    """Raised when an output locator violates path, symlink, or digest custody."""

class CP2KSummaryError(ValueError):
    """Raised when a CP2K output path cannot be safely resolved."""


def _canonical_role(value: Any) -> str:
    role = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    role = _ROLE_ALIASES.get(role, role)
    if not role or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", role) is None:
        raise ValueError(f"invalid output role: {value!r}")
    return role


def _iter_role_declarations(value: Any) -> list[tuple[str, bool]]:
    """Return (role, required) pairs from list- or mapping-shaped declarations."""
    if value is None:
        return []
    pairs: list[tuple[str, bool]] = []
    if isinstance(value, Mapping):
        # Also accept common wrappers used by planning documents.
        wrapper_keys = ("roles", "outputs", "requested_outputs", "required_roles", "optional_roles")
        wrapped = [key for key in wrapper_keys if key in value]
        if wrapped:
            for key in wrapped:
                pairs.extend(_iter_role_declarations(value.get(key)))
            return pairs
        for raw_role, descriptor in value.items():
            role = _canonical_role(raw_role)
            if isinstance(descriptor, Mapping):
                if descriptor.get("enabled", True) is False or descriptor.get("requested", True) is False:
                    continue
                required = bool(descriptor.get("required", not descriptor.get("optional", False)))
            elif descriptor is False or descriptor is None:
                continue
            else:
                required = True
            pairs.append((role, required))
        return pairs
    if isinstance(value, (str, bytes)):
        values: Sequence[Any] = [value]
    elif isinstance(value, Iterable):
        values = list(value)
    else:
        raise TypeError("output role declarations must be a mapping or iterable of roles")
    for item in values:
        if isinstance(item, Mapping):
            role_value = item.get("role") or item.get("name") or item.get("kind")
            if role_value is None:
                continue
            if item.get("enabled", True) is False or item.get("requested", True) is False:
                continue
            required = bool(item.get("required", not item.get("optional", False)))
            pairs.append((_canonical_role(role_value), required))
        else:
            pairs.append((_canonical_role(item), True))
    return pairs


def _assert_no_symlink_components(path: Path, error_type: type[Exception]) -> None:
    """Reject a symlink at any component, including parents and the leaf."""
    absolute = Path(path).expanduser().absolute()
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        try:
            if current.is_symlink():
                raise error_type(f"path traverses a symbolic link: {current}")
        except OSError as exc:
            raise error_type(f"cannot inspect path component {current}: {exc}") from exc


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_output_root(value: str | Path) -> Path:
    supplied = Path(value).expanduser()
    _assert_no_symlink_components(supplied, OutputCollectionError)
    try:
        root = supplied.resolve(strict=True)
    except OSError as exc:
        raise OutputCollectionError(f"output root is unavailable: {supplied}") from exc
    if not root.is_dir():
        raise OutputCollectionError(f"output root is not a directory: {root}")
    return root


def _resolve_output_file(root: Path, raw_path: Any) -> tuple[Path, str]:
    if not isinstance(raw_path, (str, Path)) or not str(raw_path).strip():
        raise OutputCollectionError("output candidate requires a non-empty path")
    text = str(raw_path)
    if "\x00" in text:
        raise OutputCollectionError("output candidate path contains a NUL byte")
    supplied = Path(text).expanduser()
    if not supplied.is_absolute():
        if any(part in {"..", "."} for part in supplied.parts):
            raise OutputCollectionError(f"output candidate path contains traversal components: {text!r}")
        lexical = root / supplied
    else:
        lexical = supplied
    try:
        relative = lexical.relative_to(root)
    except ValueError as exc:
        raise OutputCollectionError(f"output candidate escapes the configured output root: {text!r}") from exc
    if not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise OutputCollectionError(f"output candidate path is not a safe relative file: {text!r}")
    _assert_no_symlink_components(lexical, OutputCollectionError)
    try:
        resolved = lexical.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise OutputCollectionError(f"output candidate is missing or escapes its root: {text!r}") from exc
    if not resolved.is_file():
        raise OutputCollectionError(f"output candidate is not a regular file: {text!r}")
    return resolved, relative.as_posix()


def _role_from_filename(path: str) -> str | None:
    name = Path(path).name.lower()
    for role, patterns in _ROLE_FILENAME_PATTERNS.items():
        if any(fnmatch.fnmatch(name, pattern.lower()) for pattern in patterns):
            return role
    return None


def _candidate_records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        records = []
        for role, descriptor in value.items():
            if isinstance(descriptor, Mapping):
                records.append({**dict(descriptor), "role": descriptor.get("role", role)})
            else:
                records.append({"role": role, "path": descriptor})
        return records
    records = []
    if isinstance(value, (str, Path)):
        value = [value]
    for item in value:
        if isinstance(item, Mapping):
            records.append(dict(item))
        elif isinstance(item, (str, Path)):
            records.append({"path": str(item)})
        else:
            raise TypeError("available_files entries must be paths or mappings")
    return records


def plan_output_collection(
    calculation_type: str,
    declared_outputs: Mapping[str, Any] | Iterable[Any] | None = None,
    *,
    postprocessing: Mapping[str, Any] | Iterable[Any] | None = None,
    available_files: Mapping[str, Any] | Iterable[Any] | None = None,
    output_root: str | Path | None = None,
    excluded_patterns: Iterable[str] | None = None,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> dict[str, Any]:
    """Plan a bounded, role-scoped return set and verify supplied staged files.

    "available_files" is optional. When supplied it accepts role-to-path maps,
    path lists, or records containing "role", "path"/"relative_path" and an
    optional expected "sha256". Digests are always recalculated from file bytes.
    Missing required roles are returned as blockers; unsafe paths and digest
    mismatches raise :class:'OutputCollectionError' and are never downgraded.
    """
    if isinstance(max_file_bytes, bool) or not isinstance(max_file_bytes, int) or max_file_bytes < 1:
        raise ValueError("max_file_bytes must be a positive integer")
    if isinstance(max_total_bytes, bool) or not isinstance(max_total_bytes, int) or max_total_bytes < 1:
        raise ValueError("max_total_bytes must be a positive integer")
    calc = re.sub(r"[^A-Z0-9]+", "_", str(calculation_type or "").strip().upper()).strip("_")
    calc_aliases = {"GEO_OPTIMIZATION": "GEO_OPT", "GEOMETRY_OPTIMIZATION": "GEO_OPT", "CP2K_GEO_OPT": "GEO_OPT",
                    "CP2K_ENERGY": "ENERGY", "MOLECULAR_DYNAMICS": "AIMD", "CP2K_AIMD": "AIMD",
                    "CP2K_PDOS": "PDOS", "CP2K_CUBE": "CUBE"}
    calc = calc_aliases.get(calc, calc)
    if calc not in {"GEO_OPT", "ENERGY", "AIMD", "PDOS", "CUBE"}:
        raise ValueError(f"unsupported calculation_type: {calculation_type!r}")

    required = ["cp2k_output"]
    optional = ["slurm_stdout", "slurm_stderr"]
    if calc == "GEO_OPT":
        required.append("optimized_structure")
    elif calc == "AIMD":
        required.append("trajectory")
    elif calc == "PDOS":
        required.append("pdos")
    elif calc == "CUBE":
        required.append("cube")

    declaration_pairs = _iter_role_declarations(declared_outputs) + _iter_role_declarations(postprocessing)
    for role, is_required in declaration_pairs:
        destination = required if is_required else optional
        if role not in required and role not in optional:
            destination.append(role)

    # Preserve deterministic role order and ensure a role cannot be both required
    # and optional. Explicit required declarations always win.
    required = list(dict.fromkeys(required))
    required_set = set(required)
    optional = [role for role in dict.fromkeys(optional) if role not in required_set]

    patterns = list(DEFAULT_EXCLUDED_PATTERNS)
    explicit_patterns: list[str] = []
    if excluded_patterns is not None:
        pattern_values = [excluded_patterns] if isinstance(excluded_patterns, str) else excluded_patterns
        for pattern in pattern_values:
            candidate = str(pattern)
            if not candidate or "\x00" in candidate:
                raise ValueError("excluded_patterns must contain non-empty text patterns")
            explicit_patterns.append(candidate)
            if candidate not in patterns:
                patterns.append(candidate)

    plan: dict[str, Any] = {
        "schema_version": COLLECTION_SCHEMA_VERSION,
        "calculation_type": calc,
        "required_roles": required,
        "optional_roles": optional,
        "excluded_patterns": patterns,
        "requested_roles": required + optional,
        "files_to_collect": [],
        "files_to_register": [],
        "missing_required_roles": [],
        "excluded_files": [],
        "warnings": [],
        "blockers": [],
        "total_bytes": 0,
        "max_file_bytes": max_file_bytes,
        "max_total_bytes": max_total_bytes,
    }

    candidates = _candidate_records(available_files)
    if not candidates:
        return plan
    if output_root is None:
        raise ValueError("output_root is required when available_files are supplied")
    root = _safe_output_root(output_root)
    selected = set(required) | set(optional)
    prepared: list[dict[str, Any]] = []
    seen_roles: set[str] = set()
    for candidate in candidates:
        raw_path = candidate.get("path", candidate.get("relative_path", candidate.get("name")))
        resolved, relative = _resolve_output_file(root, raw_path)
        role_value = candidate.get("role")
        role = _canonical_role(role_value) if role_value is not None else _role_from_filename(relative)
        if role is None or role not in selected:
            if any(fnmatch.fnmatch(Path(relative).name, pattern) for pattern in patterns):
                plan["excluded_files"].append({"path": relative, "reason": "excluded_pattern"})
            else:
                plan["warnings"].append({"code": "UNREQUESTED_OUTPUT_IGNORED", "path": relative})
            continue
        matching_explicit_exclusion = any(
            fnmatch.fnmatch(Path(relative).name, pattern) for pattern in explicit_patterns
        )
        if matching_explicit_exclusion:
            # User-specified exclusions are authoritative, including for a
            # required role; report a blocker rather than silently dropping it.
            detail = {"role": role, "path": relative, "reason": "matches_excluded_pattern"}
            if role in required_set:
                plan["blockers"].append({"code": "REQUIRED_OUTPUT_EXCLUDED", **detail})
            else:
                plan["excluded_files"].append(detail)
            continue
        if role in seen_roles and role not in {"pdos", "cube"}:
            raise OutputCollectionError(f"multiple staged files claim the single-file output role {role!r}")
        seen_roles.add(role)
        before = resolved.stat()
        digest = _sha256_file(resolved)
        after = resolved.stat()
        _assert_no_symlink_components(resolved, OutputCollectionError)
        if (before.st_size, before.st_mtime_ns, getattr(before, "st_ino", None)) != (
            after.st_size, after.st_mtime_ns, getattr(after, "st_ino", None)
        ):
            raise OutputCollectionError(f"staged output changed while its SHA-256 was being calculated: {relative}")
        size = after.st_size
        expected = candidate.get("sha256")
        if expected is not None and (not isinstance(expected, str) or re.fullmatch(r"[0-9a-fA-F]{64}", expected) is None):
            raise OutputCollectionError(f"declared SHA-256 is invalid for {relative}")
        if expected is not None and digest.lower() != expected.lower():
            raise OutputCollectionError(f"staged file SHA-256 does not match its declared digest: {relative}")
        if size > max_file_bytes:
            detail = {"role": role, "path": relative, "size_bytes": size, "limit_bytes": max_file_bytes}
            if role in required_set:
                plan["blockers"].append({"code": "REQUIRED_OUTPUT_EXCEEDS_FILE_LIMIT", **detail})
            else:
                plan["warnings"].append({"code": "OPTIONAL_OUTPUT_EXCEEDS_FILE_LIMIT", **detail})
            continue
        prepared.append({
            "role": role,
            "path": relative,
            "size_bytes": size,
            "sha256": digest,
            "format_id": candidate.get("format_id") or _ROLE_FORMATS.get(role),
            "required": role in required_set,
        })

    # Reserve space for required files first; optional files consume only the
    # remaining budget and are skipped deterministically when the cap is reached.
    prepared.sort(key=lambda item: (not item["required"], (required + optional).index(item["role"])))
    accepted: list[dict[str, Any]] = []
    total = 0
    for item in prepared:
        if total + item["size_bytes"] > max_total_bytes:
            detail = {"role": item["role"], "path": item["path"], "size_bytes": item["size_bytes"],
                      "remaining_bytes": max(0, max_total_bytes - total)}
            if item["required"]:
                plan["blockers"].append({"code": "REQUIRED_OUTPUT_EXCEEDS_TOTAL_LIMIT", **detail})
            else:
                plan["warnings"].append({"code": "OPTIONAL_OUTPUT_EXCEEDS_TOTAL_LIMIT", **detail})
            continue
        accepted.append(item)
        total += item["size_bytes"]

    present_roles = {item["role"] for item in accepted}
    missing = [role for role in required if role not in present_roles]
    plan["missing_required_roles"] = missing
    for role in missing:
        plan["blockers"].append({"code": "REQUIRED_OUTPUT_MISSING", "role": role})
    plan["files_to_collect"] = accepted
    plan["files_to_register"] = [
        {**item, "registration_role": item["role"]}
        for item in accepted
    ]
    plan["total_bytes"] = total
    return plan


# --- CP2K standardized summary adapter -----------------------------------

_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "cp2k_version": ("cp2k_version", "version", "program_version", "software_version"),
    "program_normal_termination": ("program_normal_termination", "normal_termination", "terminated_normally"),
    "scf_converged": ("scf_converged", "scf_convergence_reached", "scf_convergence"),
    "geometry_optimization_completed": ("geometry_optimization_completed", "geo_opt_completed", "optimization_completed", "geometry_optimization_converged"),
    "total_energy_ha": ("total_energy_ha", "total_energy_hartree", "energy_hartree", "total_energy_au", "total_energy_ha_value", "final_energy_hartree", "final_energy_ha"),
    "total_energy_ev": ("total_energy_ev", "energy_ev", "total_energy_electronvolt"),
    "scf_steps": ("scf_steps", "scf_step_count", "number_of_scf_steps", "scf_iterations"),
    "optimization_steps": ("optimization_steps", "geometry_optimization_steps", "geo_opt_steps", "geometry_steps", "optimization_step_count"),
    "max_force": ("max_force", "maximum_force", "max_force_au", "max_force_ha_per_bohr", "maximum_force_ha_per_bohr"),
    "max_displacement": ("max_displacement", "maximum_displacement", "max_displacement_bohr", "maximum_displacement_bohr"),
    "method_parameters": ("method_parameters", "effective_method_parameters", "input_parameters"),
}


def _plain_mapping(value: Any) -> Mapping[str, Any] | None:
    if isinstance(value, Mapping):
        return value
    if hasattr(value, "to_dict") and callable(value.to_dict):
        try:
            result = value.to_dict()
            if isinstance(result, Mapping):
                return result
        except Exception:
            return None
    if hasattr(value, "__dataclass_fields__"):
        try:
            from dataclasses import asdict
            result = asdict(value)
            return result if isinstance(result, Mapping) else None
        except Exception:
            return None
    try:
        result = vars(value)
    except (TypeError, AttributeError):
        return None
    return result if isinstance(result, Mapping) else None


def _nested_lookup(payload: Mapping[str, Any] | None, aliases: Sequence[str]) -> tuple[Any, str | None]:
    if not isinstance(payload, Mapping):
        return None, None
    wanted = {name.lower() for name in aliases}
    # Inspect direct keys before common result containers so top-level explicit
    # normalized values take precedence over nested parser-specific metadata.
    for key, value in payload.items():
        if str(key).lower() in wanted:
            return value, str(key)
    for key in ("summary", "metrics", "result", "data", "validation", "parsed", "cp2k", "parameters"):
        nested = _plain_mapping(payload.get(key))
        if nested is not None:
            value, found = _nested_lookup(nested, aliases)
            if found is not None:
                return value, f"{key}.{found}"
    return None, None


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        token = value.strip().lower()
        if token in {"true", "yes", "y", "1", "passed", "pass", "converged", "completed", "normal", "success", "succeeded"}:
            return True
        if token in {"false", "no", "n", "0", "failed", "fail", "not_converged", "not converged", "incomplete", "abnormal"}:
            return False
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(str(value).strip().replace("D", "E").replace("d", "e"))
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        numeric = float(str(value).strip())
    except (TypeError, ValueError, OverflowError):
        return None
    if math.isfinite(numeric) and numeric >= 0 and numeric.is_integer():
        return int(numeric)
    return None


def _parser_path_keyword(signature: inspect.Signature) -> str | None:
    aliases = (
        "log_path", "output_path", "cp2k_output_path", "output_file_path",
        "file_path", "path", "filename", "output_file", "log_file", "outfile",
    )
    for name in aliases:
        parameter = signature.parameters.get(name)
        if parameter is not None and parameter.kind != inspect.Parameter.POSITIONAL_ONLY:
            return name
    return None


def _resolve_parser_callable(parser: Any) -> Callable[..., Any]:
    if callable(parser):
        return parser
    for name in ("parse_cp2k_output", "validate_cp2k_output", "parse_output", "parse"):
        candidate = getattr(parser, name, None)
        if callable(candidate):
            return candidate
    raise TypeError("parser must be callable or expose parse_cp2k_output/validate_cp2k_output/parse_output/parse")


def _invoke_parser_compatibly(
    parser: Callable[..., Any],
    output_path: Path,
    *,
    run_type: str | None,
    parser_kwargs: Mapping[str, Any] | None,
    engine_name: str = "CP2K",
) -> Any:
    """Call historical parser signatures once, after resolving the output path."""
    signature = inspect.signature(parser)
    parameters = signature.parameters
    path_aliases = {
        "log_path", "output_path", "cp2k_output_path", "output_file_path",
        "file_path", "path", "filename", "output_file", "log_file", "outfile",
    }
    supplied = {key: value for key, value in dict(parser_kwargs or {}).items() if key not in path_aliases}
    accepts_kwargs = any(item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters.values())
    kwargs: dict[str, Any] = {}
    for key, value in supplied.items():
        if accepts_kwargs or key in parameters:
            kwargs[key] = value
    if run_type is not None and (accepts_kwargs or "run_type" in parameters):
        kwargs["run_type"] = run_type
    if accepts_kwargs or "engine_name" in parameters:
        kwargs["engine_name"] = engine_name

    path_keyword = _parser_path_keyword(signature)
    args: list[Any] = []
    if path_keyword:
        kwargs[path_keyword] = output_path
    else:
        positional = [
            item for item in parameters.values()
            if item.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        if positional:
            first = positional[0]
            if first.name not in kwargs:
                args.append(output_path)
        elif accepts_kwargs:
            kwargs["log_path"] = output_path
    return parser(*args, **kwargs)


def _append_warning(warnings: list[Any], code: str, message: str, **details: Any) -> None:
    warnings.append({"code": code, "message": message, **details})


def _parser_warnings(payload: Mapping[str, Any] | None) -> list[Any]:
    if not isinstance(payload, Mapping):
        return []
    warnings: list[Any] = []
    for key in ("warnings", "diagnostics", "warning_details"):
        value = payload.get(key)
        if value is None:
            continue
        values = [value] if isinstance(value, (str, Mapping)) else value
        if isinstance(values, Iterable) and not isinstance(values, (bytes, str, Mapping)):
            for item in values:
                mapped = _plain_mapping(item)
                warnings.append(dict(mapped) if mapped is not None else {"code": "PARSER_WARNING", "message": str(item)})
        elif isinstance(value, Mapping):
            warnings.append(dict(value))
        else:
            warnings.append({"code": "PARSER_WARNING", "message": str(value)})
    return warnings


def _text_fields(text: str) -> tuple[dict[str, Any], dict[str, str], list[Any]]:
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    warnings: list[Any] = []
    version_patterns = (
        r"(?im)^\s*CP2K\s+version\s+([^\s,;]+)",
        r"(?im)^\s*CP2K\|\s*version\s*string\s*:\s*(?:CP2K\s+version\s+)?([0-9][^\s,;]*)",
    )
    for pattern in version_patterns:
        match = re.search(pattern, text)
        if match:
            values["cp2k_version"] = match.group(1).strip()
            sources["cp2k_version"] = "output_text:cp2k_version_banner"
            break

    if re.search(r"PROGRAM ENDED AT", text, re.IGNORECASE):
        values["program_normal_termination"] = True
        sources["program_normal_termination"] = "output_text:program_ended_at"
    elif re.search(r"\b(?:SIGSEGV|SEGMENTATION FAULT|ABORTING|ABORTED|PROGRAM STOPPED AT)\b", text, re.IGNORECASE):
        values["program_normal_termination"] = False
        sources["program_normal_termination"] = "output_text:explicit_abnormal_termination_marker"

    scf_matches = list(re.finditer(r"SCF\s+run\s+(NOT\s+)?converged(?:\s+in\s+(\d+)\s+steps?)?", text, re.IGNORECASE))
    if scf_matches:
        match = scf_matches[-1]
        values["scf_converged"] = not bool(match.group(1))
        sources["scf_converged"] = "output_text:scf_convergence_line"
        if match.group(2) is not None:
            values["scf_steps"] = int(match.group(2))
            sources["scf_steps"] = "output_text:scf_convergence_line"
    elif re.search(r"\bSCF\s+NOT\s+CONVERGED\b", text, re.IGNORECASE):
        values["scf_converged"] = False
        sources["scf_converged"] = "output_text:scf_not_converged_marker"
    elif re.search(r"\bSCF\s+CONVERGED\b", text, re.IGNORECASE):
        values["scf_converged"] = True
        sources["scf_converged"] = "output_text:scf_converged_marker"

    if re.search(r"GEOMETRY\s+OPTIMIZATION\s+COMPLETED", text, re.IGNORECASE):
        values["geometry_optimization_completed"] = True
        sources["geometry_optimization_completed"] = "output_text:geometry_optimization_completed_marker"
    elif re.search(r"GEOMETRY\s+OPTIMIZATION\s+(?:NOT\s+CONVERGED|FAILED|DID\s+NOT\s+CONVERGE)", text, re.IGNORECASE):
        values["geometry_optimization_completed"] = False
        sources["geometry_optimization_completed"] = "output_text:geometry_optimization_failure_marker"

    energy_matches = list(re.finditer(
        r"(?:ENERGY\|\s*)?Total\s+FORCE_EVAL\s*\([^\n]*?\)\s*energy\s*"
        r"(?:\[\s*(?:a\.u\.|au|hartree)\s*\]|\(\s*(?:a\.u\.|au|hartree)\s*\))"
        r"(?:\s*:\s*|\s+)([-+]?\d+(?:\.\d*)?(?:[EeDd][-+]?\d+)?)",
        text, re.IGNORECASE,
    ))
    if energy_matches:
        energy = _as_float(energy_matches[-1].group(1))
        if energy is not None:
            values["total_energy_ha"] = energy
            sources["total_energy_ha"] = "output_text:force_eval_energy_au"

    opt_steps = [int(value) for value in re.findall(r"OPTIMIZATION\s+STEP\s*:\s*(\d+)", text, re.IGNORECASE)]
    if opt_steps:
        values["optimization_steps"] = max(opt_steps)
        sources["optimization_steps"] = "output_text:optimization_step_markers"

    for warning_line in re.findall(r"(?im)^\s*(?:CP2K\|\s*)?WARNING[^\r\n]*", text):
        warnings.append({"code": "CP2K_OUTPUT_WARNING", "message": warning_line.strip(), "source": "output_text"})
    return values, sources, warnings


def _input_method_parameters(input_text: str) -> dict[str, str]:
    keys = (
        "RUN_TYPE", "BASIS_SET_FILE_NAME", "POTENTIAL_FILE_NAME", "CUTOFF", "REL_CUTOFF",
        "EPS_SCF", "MAX_SCF", "CHARGE", "MULTIPLICITY", "PERIODIC", "UKS",
    )
    found: dict[str, str] = {}
    for key in keys:
        match = re.search(rf"(?im)^\s*{key}\s+(\S+)\s*(?:!.*)?$", input_text)
        if match:
            found[key.lower()] = match.group(1)
    return found


def extract_standardized_cp2k_summary(
    output_path: str | Path | None = None,
    *,
    parser: Callable[..., Any] | None = None,
    structured_result: Mapping[str, Any] | Any | None = None,
    output_text: str | None = None,
    input_text: str | None = None,
    input_parameters: Mapping[str, Any] | None = None,
    run_type: str | None = None,
    parser_kwargs: Mapping[str, Any] | None = None,
    allowed_root: str | Path | None = None,
    engine_name: str = "CP2K",
) -> dict[str, Any]:
    """Normalize parser, structured and textual CP2K evidence into one summary.

    Parser output has first priority, explicit structured results second, and
    conservative text extraction is the final fallback. A supplied output path
    is resolved and checked before the parser is invoked. Missing/unsupported
    values remain "None" and are listed in "unreported_fields".
    """
    selected_engine = str(engine_name or "").strip().upper()
    if selected_engine != "CP2K":
        raise CP2KSummaryError(
            "extract_standardized_cp2k_summary only accepts engine_name='CP2K'; "
            "route other engines through reporting_registry"
        )
    resolved_output: Path | None = None
    text_value = output_text
    warnings: list[Any] = []
    parser_payload: Mapping[str, Any] | None = None
    parser_name: str | None = None

    if output_path is not None:
        supplied = Path(output_path).expanduser()
        _assert_no_symlink_components(supplied, CP2KSummaryError)
        try:
            resolved_output = supplied.resolve(strict=True)
        except OSError as exc:
            raise CP2KSummaryError(f"CP2K output file is unavailable: {supplied}") from exc
        if not resolved_output.is_file():
            raise CP2KSummaryError(f"CP2K output path is not a regular file: {resolved_output}")
        _assert_no_symlink_components(resolved_output, CP2KSummaryError)
        if allowed_root is not None:
            root = Path(allowed_root).expanduser()
            _assert_no_symlink_components(root, CP2KSummaryError)
            try:
                resolved_root = root.resolve(strict=True)
                resolved_output.relative_to(resolved_root)
            except (OSError, ValueError) as exc:
                raise CP2KSummaryError("CP2K output path escapes the allowed root") from exc
        if text_value is None:
            try:
                text_value = resolved_output.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                _append_warning(warnings, "OUTPUT_TEXT_READ_FAILED", f"could not read CP2K output text: {exc}")
        if parser is not None:
            try:
                parser_callable = _resolve_parser_callable(parser)
                parser_name = f"{getattr(parser_callable, '__module__', type(parser_callable).__module__)}.{getattr(parser_callable, '__qualname__', type(parser_callable).__qualname__)}"
                raw_parser_result = _invoke_parser_compatibly(
                    parser_callable, resolved_output, run_type=run_type,
                    parser_kwargs=parser_kwargs, engine_name=selected_engine,
                )
                parser_payload = _plain_mapping(raw_parser_result)
                if parser_payload is None and isinstance(raw_parser_result, str):
                    text_value = text_value or raw_parser_result
                elif parser_payload is None:
                    _append_warning(warnings, "PARSER_RESULT_UNSTRUCTURED", "parser returned a non-mapping result; structured fields were not inferred")
            except Exception as exc:
                _append_warning(warnings, "CP2K_PARSER_FAILED", f"{type(exc).__name__}: {exc}", parser=parser_name)

    elif parser is not None:
        _append_warning(warnings, "PARSER_SKIPPED_NO_OUTPUT_PATH", "parser was not invoked because no output_path was supplied")

    explicit_payload = _plain_mapping(structured_result)
    if parser_payload is not None:
        warnings.extend(_parser_warnings(parser_payload))
    if explicit_payload is not None:
        warnings.extend(_parser_warnings(explicit_payload))

    text_values: dict[str, Any] = {}
    text_sources: dict[str, str] = {}
    text_warnings: list[Any] = []
    if isinstance(text_value, str):
        text_values, text_sources, text_warnings = _text_fields(text_value)
        warnings.extend(text_warnings)

    result: dict[str, Any] = {
        "schema_version": SUMMARY_SCHEMA_VERSION,
        "engine_name": selected_engine,
        "cp2k_version": None,
        "program_normal_termination": None,
        "scf_converged": None,
        "geometry_optimization_completed": None,
        "total_energy_ha": None,
        "total_energy_ev": None,
        "scf_steps": None,
        "optimization_steps": None,
        "max_force": None,
        "max_displacement": None,
        "method_parameters": None,
        "sources": {},
        "warnings": warnings,
        "unreported_fields": [],
        "parser": parser_name,
        "output_path": str(resolved_output) if resolved_output is not None else None,
    }
    source_map: dict[str, str | None] = {}
    payloads = ((parser_payload, "parser"), (explicit_payload, "structured_result"))
    bool_fields = {"program_normal_termination", "scf_converged", "geometry_optimization_completed"}
    int_fields = {"scf_steps", "optimization_steps"}
    float_fields = {"total_energy_ha", "total_energy_ev", "max_force", "max_displacement"}

    for field, aliases in _FIELD_ALIASES.items():
        selected: Any = None
        selected_source: str | None = None
        for payload, source_name in payloads:
            value, matched = _nested_lookup(payload, aliases)
            if matched is None:
                continue
            selected = value
            selected_source = f"{source_name}:{matched}"
            break
        if field == "method_parameters" and selected is None:
            if input_parameters is not None:
                selected = dict(input_parameters)
                selected_source = "input_parameters"
            elif input_text is not None:
                extracted = _input_method_parameters(input_text)
                if extracted:
                    selected = extracted
                    selected_source = "input_text:declared_keywords"
        elif field == "total_energy_ha" and selected is None:
            # A unit-free generic energy field is deliberately ignored. It is only
            # accepted when the parser also gives an explicit Hartree unit marker.
            for payload, source_name in payloads:
                generic, key = _nested_lookup(payload, ("total_energy", "energy"))
                unit, _ = _nested_lookup(payload, ("energy_unit", "total_energy_unit", "unit"))
                if key is not None and isinstance(unit, str) and unit.strip().lower() in {"ha", "hartree", "a.u.", "au"}:
                    selected, selected_source = generic, f"{source_name}:{key}[{unit}]"
                    break
        if selected is None and field in text_values:
            selected = text_values[field]
            selected_source = text_sources[field]
        if field in bool_fields:
            normalized = _as_bool(selected)
        elif field in int_fields:
            normalized = _as_int(selected)
        elif field in float_fields:
            # Structured energy values may carry {value, unit}; only an explicit
            # unit is converted. Canonical *_ha / *_ev keys already declare units.
            if isinstance(selected, Mapping):
                unit = str(selected.get("unit") or "").strip().lower()
                numeric = _as_float(selected.get("value"))
                if numeric is not None and field == "total_energy_ha" and unit in {"ha", "hartree", "au", "a.u."}:
                    normalized = numeric
                elif numeric is not None and field == "total_energy_ev" and unit in {"ev", "electronvolt", "electronvolts"}:
                    normalized = numeric
                else:
                    normalized = None
            else:
                normalized = _as_float(selected)
        elif field == "cp2k_version":
            normalized = str(selected).strip() if isinstance(selected, str) and selected.strip() else None
        elif field == "method_parameters":
            normalized = dict(selected) if isinstance(selected, Mapping) else None
        else:
            normalized = None
        result[field] = normalized
        source_map[field] = selected_source if normalized is not None else None
        if selected is not None and normalized is None:
            _append_warning(warnings, "FIELD_VALUE_NOT_NORMALIZED", f"{field} was present but could not be normalized", field=field, source=selected_source)

    if result["total_energy_ha"] is not None and result["total_energy_ev"] is None:
        result["total_energy_ev"] = result["total_energy_ha"] * HARTREE_TO_EV
        source_map["total_energy_ev"] = "derived_from:total_energy_ha"
    elif result["total_energy_ev"] is not None and result["total_energy_ha"] is None:
        result["total_energy_ha"] = result["total_energy_ev"] / HARTREE_TO_EV
        source_map["total_energy_ha"] = "derived_from:total_energy_ev"

    # Retain parser warning details without flattening their structure.
    result["sources"] = source_map
    result["unreported_fields"] = [
        field for field in _FIELD_ALIASES if result[field] is None
    ]
    result["warnings"] = warnings
    return result


__all__ = [
    "CP2KSummaryError",
    "OutputCollectionError",
    "extract_standardized_cp2k_artifact_summary",
    "extract_standardized_cp2k_summary",
    "plan_output_collection",
]

def extract_standardized_cp2k_artifact_summary(
    artifact_id: str,
    *,
    data_analysis_api: Any,
    project_root: str | Path,
    run_type: str | None = None,
    input_parameters: Mapping[str, Any] | None = None,
    structured_result: Mapping[str, Any] | Any | None = None,
    engine_name: str = "CP2K",
) -> dict[str, Any]:
    """Read a registered CP2K Artifact, call the Provider parser compatibly, and normalize once.

    Provider-specific run_dft_operation signature differences live here rather
    than in recovery/report callers. Canonical Artifact read-back and local
    path/hash checks are required before and after parsing.
    """
    from .data_analysis_artifact_readback import read_data_analysis_artifact

    checked = read_data_analysis_artifact(
        artifact_id, project_root=project_root, api=data_analysis_api,
    )
    output_path = Path(checked.resolved_path)
    try:
        allowed_root = Path(project_root).expanduser().resolve(strict=True)
        output_sha_before = _sha256_file(output_path)
    except OSError as exc:
        raise CP2KSummaryError("verified CP2K Artifact path is unavailable") from exc
    if output_sha_before.lower() != checked.sha256.lower():
        raise CP2KSummaryError("CP2K Artifact bytes changed after canonical read-back")

    parser = None
    if getattr(data_analysis_api, "supports_dft_analysis", False) is True:
        operation = getattr(data_analysis_api, "run_dft_operation", None)
        if callable(operation):
            def parser(path: Path, **kwargs: Any) -> Any:
                # Support the pinned operation_id/**parameters contract and the
                # previous (project_root, operation_id, request) host adapter.
                try:
                    signature = inspect.signature(operation)
                    parameters = signature.parameters
                except (TypeError, ValueError):
                    parameters = {}
                names = set(parameters)
                accepts_kwargs = any(
                    item.kind is inspect.Parameter.VAR_KEYWORD
                    for item in parameters.values()
                ) if parameters else False
                if "request" in names or (
                    "project_root" in names and "operation_id" in names and len(parameters) >= 3
                ):
                    return operation(
                        str(allowed_root), "dft.artifact.read", {"artifact_id": artifact_id}
                    )
                if "operation_id" in names or accepts_kwargs:
                    return operation(
                        "dft.artifact.read",
                        project_root=str(allowed_root),
                        artifact_id=artifact_id,
                    )
                return operation(
                    "dft.artifact.read",
                    project_root=str(allowed_root),
                    artifact_id=artifact_id,
                )

    summary = extract_standardized_cp2k_summary(
        output_path=output_path,
        parser=parser,
        structured_result=structured_result,
        input_parameters=input_parameters,
        run_type=run_type,
        allowed_root=allowed_root,
        engine_name=engine_name,
    )
    try:
        output_sha_after = _sha256_file(output_path)
    except OSError as exc:
        raise CP2KSummaryError("CP2K Artifact bytes became unavailable during parsing") from exc
    if output_sha_after.lower() != checked.sha256.lower():
        raise CP2KSummaryError("CP2K Artifact bytes changed while its standardized summary was extracted")
    summary["output_path"] = output_path.relative_to(allowed_root).as_posix()
    if parser is None:
        summary["warnings"] = list(summary.get("warnings") or []) + [{
            "code": "DATA_ANALYSIS_DFT_PARSER_UNAVAILABLE",
            "message": "Data_analysis DFT reader was not declared; only explicit output text and structured fields were used",
        }]
    return summary

