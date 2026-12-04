"""Create and verify the immutable Builder -> StructureArtifact registrar handoff.

This is the Builder-side writer only. Registration and canonical ObjectRef ownership
remain exclusively in the Issue #256 Data_analysis bridge.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any, Mapping


ARTIFACT_SCHEMA = "structure_artifact/1.0.0"
VALIDATION_SCHEMA = "structure_validation_report/1.0.0"
BINDING_SCHEMA = "structure_binding/1.0.0"
_FORMATS = {"xyz": "xyz", "extxyz": "extxyz", "cif": "cif", "poscar": "vasp"}
_SUFFIXES = {"xyz": ".xyz", "extxyz": ".extxyz", "cif": ".cif", "poscar": ".poscar"}
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")


class StructureBuilderHandoffError(RuntimeError):
    """A Builder output cannot be represented as a valid immutable StructureArtifact."""


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _pretty(value: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _record_digest(value: Mapping[str, Any], field: str) -> str:
    return _digest({key: item for key, item in value.items() if key != field})


def _win_long_path(path: Path) -> str | Path:
    if os.name == "nt":
        raw = os.path.abspath(str(path))
        if len(raw) >= 240 and not raw.startswith(("\\\\?\\", "\\\\.\\")):
            if raw.startswith("\\\\"):
                return "\\\\?\\UNC\\" + raw[2:]
            return "\\\\?\\" + raw
    return path


def _normalized_absolute_path(path: str | Path) -> str:
    """Normalize Win32 extended-length paths before containment comparisons."""
    raw = os.path.abspath(str(path))
    if raw.startswith("\\\\?\\UNC\\"):
        raw = "\\\\" + raw[8:]
    elif raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return os.path.normcase(os.path.normpath(raw))


def _is_within_root(path: str | Path, root: str | Path) -> bool:
    candidate = _normalized_absolute_path(path)
    parent = _normalized_absolute_path(root)
    try:
        return os.path.commonpath((candidate, parent)) == parent
    except ValueError:
        # Different Windows volumes / UNC roots are never contained.
        return False


def _read_text(path: Path) -> str:
    with open(_win_long_path(path), "r", encoding="utf-8") as stream:
        return stream.read()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with open(_win_long_path(path), "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise StructureBuilderHandoffError(f"{label} must be a safe, non-empty identifier")
    return value


def _safe_root(value: str | Path) -> Path:
    supplied = Path(value).expanduser()
    if os.path.islink(_win_long_path(supplied)):
        raise StructureBuilderHandoffError("Structure custody root must not be a symlink")
    os.makedirs(_win_long_path(supplied), exist_ok=True)
    resolved = Path(_win_long_path(supplied)).resolve(strict=True)
    if not os.path.isdir(resolved):
        raise StructureBuilderHandoffError("Structure custody root must be a directory")
    return resolved


def _safe_child(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise StructureBuilderHandoffError("custody path must be a POSIX-relative path")
    pure = PurePosixPath(relative)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise StructureBuilderHandoffError("custody path contains an unsafe component")
    current = root
    for part in pure.parts:
        current = current / part
        if os.path.islink(_win_long_path(current)):
            raise StructureBuilderHandoffError("custody path cannot traverse symlinks")
    resolved_current = Path(_win_long_path(current)).resolve(strict=False)
    if not _is_within_root(resolved_current, root):
        raise StructureBuilderHandoffError("custody path escapes the custody root")
    return current


def _write_once(path: Path, payload: bytes) -> None:
    os.makedirs(_win_long_path(path.parent), exist_ok=True)
    current = path.parent
    while current != current.parent:
        if os.path.islink(_win_long_path(current)):
            raise StructureBuilderHandoffError("custody directory cannot contain symlinks")
        current = current.parent
    if os.path.islink(_win_long_path(path)):
        raise StructureBuilderHandoffError("refusing to write through a custody symlink")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    open_target = _win_long_path(path)
    try:
        descriptor = os.open(open_target, flags, 0o600)
    except FileExistsError:
        with open(open_target, "rb") as existing:
            if existing.read() != payload:
                raise StructureBuilderHandoffError(
                    f"immutable Structure custody record already exists with different bytes: {path.name}"
                )
        return
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        try:
            os.unlink(open_target)
        except FileNotFoundError:
            pass
        raise


def _composition(value: Any) -> dict[str, int]:
    if not isinstance(value, Mapping) or not value:
        raise StructureBuilderHandoffError("expected_composition must be an exact non-empty mapping")
    result: dict[str, int] = {}
    for element, count in value.items():
        if not isinstance(element, str) or not element.strip():
            raise StructureBuilderHandoffError("composition element symbols must be non-empty strings")
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise StructureBuilderHandoffError("composition counts must be positive integers")
        result[element] = count
    return dict(sorted(result.items()))


def _read_one_structure(path: Path, format_id: str, expected: Mapping[str, int]):
    try:
        from ase.io import read
    except ImportError as exc:
        raise StructureBuilderHandoffError("ASE is required for independent Builder read-back") from exc
    if format_id not in _FORMATS:
        raise StructureBuilderHandoffError(f"unsupported Builder output format {format_id!r}")
    try:
        parsed = read(str(_win_long_path(path)), index=":", format=_FORMATS[format_id])
    except Exception as exc:
        raise StructureBuilderHandoffError(
            f"ASE could not independently read Builder output: {type(exc).__name__}: {exc}"
        ) from exc
    frames = parsed if isinstance(parsed, (list, tuple)) else [parsed]
    if len(frames) != 1:
        raise StructureBuilderHandoffError(
            f"Builder output must contain exactly one structure frame; received {len(frames)}"
        )
    atoms = frames[0]
    if len(atoms) < 1:
        raise StructureBuilderHandoffError("Builder output contains no atoms")
    import numpy as np
    positions = np.asarray(atoms.get_positions(), dtype=float)
    cell = np.asarray(atoms.cell.array, dtype=float)
    pbc = np.asarray(atoms.pbc, dtype=bool)
    if positions.shape != (len(atoms), 3) or not np.isfinite(positions).all():
        raise StructureBuilderHandoffError("Builder output coordinates must be finite Nx3 values")
    if cell.shape != (3, 3) or not np.isfinite(cell).all() or pbc.shape != (3,):
        raise StructureBuilderHandoffError("Builder output cell and PBC must be finite and well formed")
    periodic = cell[pbc]
    if len(periodic) and np.linalg.matrix_rank(periodic) != len(periodic):
        raise StructureBuilderHandoffError("Builder output periodic cell vectors are singular")
    observed: dict[str, int] = {}
    for symbol in atoms.get_chemical_symbols():
        observed[symbol] = observed.get(symbol, 0) + 1
    observed = dict(sorted(observed.items()))
    if observed != dict(expected):
        raise StructureBuilderHandoffError(
            f"Builder output composition mismatch: expected {dict(expected)}, received {observed}"
        )
    return atoms, {
        "atom_count": len(atoms),
        "species": list(atoms.get_chemical_symbols()),
        "composition": observed,
        "positions_angstrom": positions.tolist(),
        "cell_angstrom": cell.tolist(),
        "periodic_boundary_conditions": pbc.tolist(),
    }


def write_pipeline_generated_structure_handoff(
    structure_path: str | Path,
    *,
    custody_root: str | Path,
    project_id: str,
    project_run_id: str,
    target_id: str,
    format_id: str,
    expected_composition: Mapping[str, int],
    builder_provenance: Mapping[str, Any],
    recipe_id: str,
    step_id: str,
) -> dict[str, Any]:
    """Custody exact Builder bytes and produce the complete #256 public handoff."""
    scope = {
        "project_id": _safe_identifier(project_id, "project_id"),
        "project_run_id": _safe_identifier(project_run_id, "project_run_id"),
        "target_id": _safe_identifier(target_id, "target_id"),
    }
    if format_id not in _FORMATS:
        raise StructureBuilderHandoffError(f"unsupported Builder output format {format_id!r}")
    if not isinstance(builder_provenance, Mapping):
        raise StructureBuilderHandoffError("builder_provenance must be a Mapping")
    required_provenance = (
        "plugin_id", "capability_id", "capability_version",
        "implementation_sha256", "parameter_schema_sha256",
    )
    provenance = dict(builder_provenance)
    provenance["recipe_id"] = _safe_identifier(recipe_id, "recipe_id")
    provenance["step_id"] = _safe_identifier(step_id, "step_id")
    for key in required_provenance:
        if not isinstance(provenance.get(key), str) or not provenance[key]:
            raise StructureBuilderHandoffError(f"builder_provenance.{key} is required")
    for key in ("implementation_sha256", "parameter_schema_sha256"):
        if not _SHA.fullmatch(provenance[key]):
            raise StructureBuilderHandoffError(f"builder_provenance.{key} must be a lowercase SHA-256")

    supplied_source = Path(structure_path).expanduser()
    if os.path.islink(_win_long_path(supplied_source)):
        raise StructureBuilderHandoffError("Builder structure output must not be a symlink")
    source = Path(_win_long_path(supplied_source)).resolve(strict=True)
    if not os.path.isfile(source):
        raise StructureBuilderHandoffError("Builder structure output must be an existing regular file")
    original_filename = source.name
    raw_bytes = source.read_bytes()
    source_sha = hashlib.sha256(raw_bytes).hexdigest()
    expected = _composition(expected_composition)
    artifact_id = "STR-" + _digest({
        **scope, "filename": original_filename, "format": format_id, "sha256": source_sha,
    })[:24]
    relative_dir = PurePosixPath(
        scope["project_id"], scope["project_run_id"], "structure_generated", artifact_id
    )
    raw_relative = (relative_dir / ("original" + _SUFFIXES[format_id])).as_posix()
    record_relative = (relative_dir / "structure_artifact.json").as_posix()
    root = _safe_root(custody_root)
    raw_path = _safe_child(root, raw_relative)
    record_path = _safe_child(root, record_relative)
    _write_once(raw_path, raw_bytes)
    if os.stat(_win_long_path(raw_path)).st_size != len(raw_bytes) or _file_digest(raw_path) != source_sha:
        raise StructureBuilderHandoffError("exact Builder source bytes changed while entering custody")

    artifact: dict[str, Any] = {
        "schema_version": ARTIFACT_SCHEMA,
        "artifact_id": artifact_id,
        "source_type": "PIPELINE_GENERATED",
        **scope,
        "original_filename": original_filename,
        "format": format_id,
        "custody_path": raw_relative,
        "artifact_record_path": record_relative,
        "size_bytes": len(raw_bytes),
        "sha256": source_sha,
        "imported_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "importer_identity": {"value": None, "trust_status": "NOT_PROVIDED"},
        "intake_status": "IMPORTED_BYTES_CUSTODIED",
        "format_integrity_status": "PENDING_VALIDATION",
        "scientific_validity_status": "NOT_ASSESSED",
        "owner_approval_status": "NOT_REQUESTED",
    }
    artifact["record_sha256"] = _record_digest(artifact, "record_sha256")
    if record_path.exists():
        existing = json.loads(record_path.read_text(encoding="utf-8"))
        if (
            not isinstance(existing, Mapping)
            or existing.get("record_sha256") != _record_digest(existing, "record_sha256")
            or any(
                existing.get(key) != value
                for key, value in artifact.items()
                if key not in {"imported_at_utc", "record_sha256"}
            )
        ):
            raise StructureBuilderHandoffError("existing immutable StructureArtifact conflicts with Builder source bytes or scope")
        artifact = dict(existing)
    else:
        _write_once(record_path, _pretty(artifact))

    atoms, facts = _read_one_structure(raw_path, format_id, expected)
    from pipeline_contracts.model_plugins.structure.core import ase_structure_mapping
    mapping = ase_structure_mapping(
        atoms,
        structure_type="pipeline_generated",
        source={
            "source_type": "PIPELINE_GENERATED",
            "artifact_id": artifact_id,
            "sha256": source_sha,
            "custody_path": raw_relative,
            "format": format_id,
        },
        metadata={
            **scope,
            "scientific_validity_status": "NOT_ASSESSED",
            "owner_approval_status": "NOT_REQUESTED",
            "builder_plugin_id": provenance["plugin_id"],
        },
    )
    fingerprint_data = {
        key: mapping.get(key) for key in (
            "species", "positions_angstrom", "cell_angstrom",
            "periodic_boundary_conditions", "arrays", "constraints",
        )
    }
    fingerprint_data["coordinate_unit"] = "angstrom"
    fingerprint = _digest(fingerprint_data)
    mapping["structure_fingerprint_sha256"] = fingerprint
    mapping_relative = (relative_dir / "derived" / "structure_mapping.json").as_posix()
    mapping_path = _safe_child(root, mapping_relative)
    mapping_bytes = _pretty(mapping)
    _write_once(mapping_path, mapping_bytes)
    mapping_sha = hashlib.sha256(mapping_bytes).hexdigest()
    if _file_digest(mapping_path) != mapping_sha:
        raise StructureBuilderHandoffError("normalized structure mapping changed after custody write")

    report_id = "SVR-" + _digest({
        "artifact_id": artifact_id, "sha": source_sha, "fingerprint": fingerprint,
    })[:24]
    report_relative = (relative_dir / "derived" / (report_id + ".json")).as_posix()
    report: dict[str, Any] = {
        "schema_version": VALIDATION_SCHEMA,
        "report_id": report_id,
        "status": "PASS",
        "validator_id": "structure_builder_runtime.ase_readback",
        "validator_version": "1.0.0",
        "validation_scope": "FORMAT_AND_STRUCTURE_INTEGRITY_ONLY",
        **scope,
        "artifact_id": artifact_id,
        "artifact_sha256": source_sha,
        "format": format_id,
        "format_integrity_status": "PASS",
        "technical_structure_status": "PARSED_AND_VALIDATED",
        "checks": [
            {"check_id": name, "status": "PASS"} for name in (
                "exact_original_bytes_sha256", "exact_original_bytes_size",
                "single_structure_parsed", "exact_element_count_composition",
                "finite_cartesian_coordinates", "cell_and_pbc_consistent",
            )
        ],
        **facts,
        "structure_fingerprint_sha256": fingerprint,
        "derived_structure_path": mapping_relative,
        "derived_structure_sha256": mapping_sha,
        "structure_mapping": mapping,
        "scientific_validity_status": "NOT_ASSESSED",
        "owner_approval_status": "NOT_REQUESTED",
        "builder_invocations": 1,
        "builder_provenance": provenance,
        "validation_report_path": report_relative,
    }
    report["report_sha256"] = _record_digest(report, "report_sha256")
    report_path = _safe_child(root, report_relative)
    _write_once(report_path, _pretty(report))

    binding_id = "STB-" + _digest({
        **scope, "artifact_id": artifact_id, "sha": source_sha,
        "report_sha": report["report_sha256"],
    })[:24]
    binding_relative = PurePosixPath(
        scope["project_id"], scope["project_run_id"],
        "structure_bindings", scope["target_id"], binding_id + ".json",
    ).as_posix()
    binding: dict[str, Any] = {
        "schema_version": BINDING_SCHEMA,
        "binding_id": binding_id,
        "source_type": "PIPELINE_GENERATED",
        **scope,
        "artifact_id": artifact_id,
        "artifact_sha256": source_sha,
        "validation_report_id": report_id,
        "validation_report_sha256": report["report_sha256"],
        "structure_fingerprint_sha256": fingerprint,
        "derived_structure_path": mapping_relative,
        "derived_structure_sha256": mapping_sha,
        "binding_status": "BOUND_TO_EXACT_RUN_TARGET",
        "scientific_validity_status": "NOT_ASSESSED",
        "owner_approval_status": "NOT_REQUESTED",
        "binding_path": binding_relative,
    }
    binding["binding_sha256"] = _record_digest(binding, "binding_sha256")
    binding_path = _safe_child(root, binding_relative)
    _write_once(binding_path, _pretty(binding))

    verified = verify_structure_builder_handoff(
        artifact, report, binding, custody_root=root, expected_scope=scope,
    )
    return {
        "artifact": verified["artifact"],
        "validation_report": verified["validation_report"],
        "binding": verified["binding"],
        "custody_root": str(root),
        "source_path": str(raw_path),
        "source_sha256": source_sha,
        "derived_structure_sha256": mapping_sha,
        "structure_fingerprint_sha256": fingerprint,
    }


def verify_structure_builder_handoff(
    artifact: Mapping[str, Any],
    validation_report: Mapping[str, Any],
    binding: Mapping[str, Any],
    *,
    custody_root: str | Path,
    expected_scope: Mapping[str, Any],
) -> dict[str, Any]:
    """Re-open all three immutable records and verify every byte/digest/identity link."""
    if not all(isinstance(value, Mapping) for value in (artifact, validation_report, binding, expected_scope)):
        raise StructureBuilderHandoffError("artifact, report, binding and expected_scope must be mappings")
    root = Path(_win_long_path(Path(custody_root).expanduser())).resolve(strict=True)
    if not root.is_dir() or Path(custody_root).expanduser().is_symlink():
        raise StructureBuilderHandoffError("Structure custody root is unavailable or unsafe")
    source = dict(artifact)
    report = dict(validation_report)
    bound = dict(binding)
    scope = {key: _safe_identifier(expected_scope.get(key), key)
             for key in ("project_id", "project_run_id", "target_id")}
    if source.get("schema_version") != ARTIFACT_SCHEMA or source.get("source_type") not in {"USER_SUPPLIED", "PIPELINE_GENERATED"}:
        raise StructureBuilderHandoffError("unsupported StructureArtifact schema or source type")
    if source.get("scientific_validity_status") != "NOT_ASSESSED" or source.get("owner_approval_status") != "NOT_REQUESTED":
        raise StructureBuilderHandoffError("technical custody cannot imply scientific validity or approval")
    if any(source.get(key) != value for key, value in scope.items()):
        raise StructureBuilderHandoffError("StructureArtifact Project/Run/target binding mismatch")
    if source.get("record_sha256") != _record_digest(source, "record_sha256"):
        raise StructureBuilderHandoffError("StructureArtifact record digest mismatch")
    raw_path = _safe_child(root, source.get("custody_path"))
    stored_record_path = _safe_child(root, source.get("artifact_record_path"))
    if json.loads(_read_text(stored_record_path)) != source:
        raise StructureBuilderHandoffError("supplied StructureArtifact differs from immutable custody record")
    if os.stat(_win_long_path(raw_path)).st_size != source.get("size_bytes") or _file_digest(raw_path) != source.get("sha256"):
        raise StructureBuilderHandoffError("original structure bytes or size changed after custody")

    if report.get("schema_version") != VALIDATION_SCHEMA or report.get("status") != "PASS":
        raise StructureBuilderHandoffError("a passing structure_validation_report/1.0.0 is required")
    if report.get("scientific_validity_status") != "NOT_ASSESSED" or report.get("owner_approval_status") != "NOT_REQUESTED":
        raise StructureBuilderHandoffError("validation report must remain technical-only and unapproved")
    if report.get("format_integrity_status") != "PASS" or report.get("validation_scope") != "FORMAT_AND_STRUCTURE_INTEGRITY_ONLY":
        raise StructureBuilderHandoffError("validation report must assert only successful format/structure integrity checks")
    if source.get("format") != report.get("format"):
        raise StructureBuilderHandoffError("StructureArtifact and validation report format identifiers differ")
    if source.get("source_type") == "PIPELINE_GENERATED":
        provenance = report.get("builder_provenance")
        required_provenance = (
            "plugin_id", "capability_id", "capability_version",
            "implementation_sha256", "parameter_schema_sha256", "recipe_id", "step_id",
        )
        if report.get("builder_invocations") != 1 or not isinstance(provenance, Mapping) or any(
            not isinstance(provenance.get(key), str) or not provenance[key]
            for key in required_provenance
        ):
            raise StructureBuilderHandoffError("PIPELINE_GENERATED report is missing its pinned Builder provenance")
    elif report.get("builder_invocations") != 0:
        raise StructureBuilderHandoffError("USER_SUPPLIED intake must remain a zero-Builder route")
    if report.get("report_sha256") != _record_digest(report, "report_sha256"):
        raise StructureBuilderHandoffError("validation report digest mismatch")
    if any(report.get(key) != value for key, value in scope.items()):
        raise StructureBuilderHandoffError("validation report Project/Run/target binding mismatch")
    if report.get("artifact_id") != source.get("artifact_id") or report.get("artifact_sha256") != source.get("sha256"):
        raise StructureBuilderHandoffError("validation report identifies different original bytes")
    report_path = _safe_child(root, report.get("validation_report_path"))
    if json.loads(_read_text(report_path)) != report:
        raise StructureBuilderHandoffError("validation report differs from its immutable custody record")
    mapping_path = _safe_child(root, report.get("derived_structure_path"))
    if _file_digest(mapping_path) != report.get("derived_structure_sha256"):
        raise StructureBuilderHandoffError("normalized mapping file SHA-256 mismatch")
    if json.loads(_read_text(mapping_path)) != report.get("structure_mapping"):
        raise StructureBuilderHandoffError("normalized mapping bytes differ from validation report")
    mapping = report.get("structure_mapping")
    if not isinstance(mapping, Mapping):
        raise StructureBuilderHandoffError("validation report has no normalized structure Mapping")
    fingerprint = report.get("structure_fingerprint_sha256")
    if not isinstance(fingerprint, str) or not _SHA.fullmatch(fingerprint):
        raise StructureBuilderHandoffError("structure fingerprint SHA-256 is missing or invalid")
    if mapping.get("structure_fingerprint_sha256") != fingerprint:
        raise StructureBuilderHandoffError("normalized mapping fingerprint does not match validation report")
    fingerprint_data = {
        key: mapping.get(key) for key in (
            "species", "positions_angstrom", "cell_angstrom",
            "periodic_boundary_conditions", "arrays", "constraints",
        )
    }
    fingerprint_data["coordinate_unit"] = "angstrom"
    if _digest(fingerprint_data) != fingerprint:
        raise StructureBuilderHandoffError("normalized structure fingerprint does not match Mapping contents")
    mapping_source = mapping.get("source")
    if not isinstance(mapping_source, Mapping) or any((
        mapping_source.get("artifact_id") != source.get("artifact_id"),
        mapping_source.get("sha256") != source.get("sha256"),
        mapping_source.get("source_type") != source.get("source_type"),
    )):
        raise StructureBuilderHandoffError("normalized mapping source identity differs from original bytes")

    if bound.get("schema_version") != BINDING_SCHEMA or bound.get("binding_status") != "BOUND_TO_EXACT_RUN_TARGET":
        raise StructureBuilderHandoffError("a versioned exact Run/target binding is required")
    if bound.get("scientific_validity_status") != "NOT_ASSESSED" or bound.get("owner_approval_status") != "NOT_REQUESTED":
        raise StructureBuilderHandoffError("Run/target binding must remain technical-only and unapproved")
    if bound.get("binding_sha256") != _record_digest(bound, "binding_sha256"):
        raise StructureBuilderHandoffError("Run/target binding digest mismatch")
    if any(bound.get(key) != value for key, value in scope.items()):
        raise StructureBuilderHandoffError("Run/target binding Project/Run/target mismatch")
    expected_binding = {
        "source_type": source.get("source_type"),
        "artifact_id": source.get("artifact_id"),
        "artifact_sha256": source.get("sha256"),
        "validation_report_id": report.get("report_id"),
        "validation_report_sha256": report.get("report_sha256"),
        "structure_fingerprint_sha256": fingerprint,
        "derived_structure_sha256": report.get("derived_structure_sha256"),
    }
    if any(bound.get(key) != value for key, value in expected_binding.items()):
        raise StructureBuilderHandoffError("Run/target binding does not identify this exact source/report/mapping")
    binding_path = _safe_child(root, bound.get("binding_path"))
    if json.loads(_read_text(binding_path)) != bound:
        raise StructureBuilderHandoffError("Run/target binding differs from immutable custody record")
    return {
        "artifact": source,
        "validation_report": report,
        "binding": bound,
        "source_path": raw_path,
        "mapping_path": mapping_path,
        "binding_path": binding_path,
        "scope": scope,
    }


__all__ = [
    "StructureBuilderHandoffError",
    "write_pipeline_generated_structure_handoff",
    "verify_structure_builder_handoff",
]
