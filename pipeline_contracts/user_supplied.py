"""First-class, immutable USER_SUPPLIED CP2K package intake and execution authorization.

This module deliberately does not create CandidateSets, ModelRecipes, Owner DecisionRecords,
Model Approvals or Model Freezes. It records technical provenance and a separate, digest-scoped
user execution authorization. Scientific review is outside this contract.
"""
from __future__ import annotations

import hashlib
import importlib
import getpass
import json
import math
import os
import re
import shutil
import socket
import uuid
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator, Mapping, Sequence


SCHEMA_VERSION = "1.0.0"
SOURCE_KIND = "USER_SUPPLIED"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SUPPORTED_RUN_TYPES = {
    "GEO_OPT": "cp2k.geo_opt",
    "ENERGY": "cp2k.energy",
    "VIBRATIONAL_ANALYSIS": "cp2k.vibrational_analysis",
}
_BOHR_TO_ANGSTROM = 0.529177210903


class UserSuppliedPackageError(ValueError):
    """Invalid, unsafe, stale or technically unverified user package."""


def _valid_cp2k_executable_path(value: Any) -> bool:
    """Accept a POSIX executable path or a safe backend-owned module identifier."""
    if not isinstance(value, str) or not value:
        return False
    if value.startswith("/"):
        return True
    prefix = "module://"
    if not value.startswith(prefix):
        return False
    identifier = value[len(prefix):]
    return bool(identifier) and ".." not in identifier and not any(
        character.isspace() or unicodedata.category(character) == "Cc"
        for character in identifier
    )


def canonical_sha256(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def _user_supplied_registration_lock(project_root: str | Path, package_digest: str) -> Iterator[None]:
    """Serialize the canonical Structure/Data_analysis registration per package across processes."""
    if not _SHA256.fullmatch(str(package_digest).lower()):
        raise UserSuppliedPackageError("USER_SUPPLIED package digest is invalid for registration locking")
    supplied_root = Path(project_root).expanduser()
    if supplied_root.is_symlink():
        raise UserSuppliedPackageError("Data_analysis project root must not be a symlink")
    root = supplied_root.resolve(strict=True)
    if not root.is_dir():
        raise UserSuppliedPackageError("Data_analysis project root must be a directory")
    pipeline_root = root / ".pipeline"
    lock_root = pipeline_root / "locks"
    for directory in (pipeline_root, lock_root):
        if directory.is_symlink():
            raise UserSuppliedPackageError("USER_SUPPLIED registration lock directories must not be symlinks")
        directory.mkdir(parents=True, exist_ok=True)
    lock_path = lock_root / ("user-supplied-registration-" + package_digest.lower() + ".lock")
    if lock_path.is_symlink():
        raise UserSuppliedPackageError("USER_SUPPLIED registration lock file must not be a symlink")
    with lock_path.open("a+b") as stream:
        locked = False
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0, os.SEEK_END)
                if stream.tell() == 0:
                    stream.write(b"\0")
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            locked = True
            yield
        finally:
            if locked:
                if os.name == "nt":
                    import msvcrt
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _local_identity_snapshot() -> dict[str, Any]:
    """Capture the local process identity without claiming cryptographic authentication."""
    user = getpass.getuser()
    domain = os.environ.get("USERDOMAIN") or os.environ.get("DOMAIN")
    if os.name == "nt" and domain:
        principal = domain + "\\" + user
    else:
        principal = user
    return {
        "local_process_principal": principal,
        "host_name": socket.gethostname(),
        "identity_source": "local_process_environment",
        "identity_trust": "unverified_local_process_identity",
    }


def _safe_relative(value: str | Path) -> str:
    raw = str(value)
    if not raw or "\x00" in raw:
        raise UserSuppliedPackageError("package path must be non-empty and contain no NUL")
    normalized = raw.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or re.match(r"^[A-Za-z]:", normalized):
        raise UserSuppliedPackageError(f"absolute or drive-qualified package path is forbidden: {raw!r}")
    if any(part in {"", ".", ".."} for part in path.parts):
        raise UserSuppliedPackageError(f"unsafe package path component: {raw!r}")
    return path.as_posix()


def _relative_source_path(root: Path, candidate: Path, label: str) -> str:
    """Return a safe root-relative path across Windows short/long path aliases.

    Resolve each existing ancestor while walking upward from the caller's
    lexical path. This canonicalizes 8.3 aliases without losing visibility of
    symlink components: every component is checked for a symlink before it is
    resolved. The returned relative path is then rechecked by _contained_file.
    """
    root_lexical = Path(os.path.abspath(root))
    if root_lexical.is_symlink():
        raise UserSuppliedPackageError("source_root must not be a symlink")
    try:
        root_resolved = root_lexical.resolve(strict=True)
    except OSError as exc:
        raise UserSuppliedPackageError(f"{label} source_root cannot be resolved") from exc

    current = Path(os.path.abspath(candidate))
    suffix: list[str] = []
    while True:
        if current.is_symlink():
            raise UserSuppliedPackageError(f"{label} must not traverse symlinks")
        try:
            resolved = current.resolve(strict=True)
        except OSError as exc:
            raise UserSuppliedPackageError(f"{label} must resolve to an existing path") from exc
        if os.path.normcase(str(resolved)) == os.path.normcase(str(root_resolved)):
            if not suffix:
                raise UserSuppliedPackageError(f"{label} must identify a file below source_root")
            return _safe_relative("/".join(reversed(suffix)))
        parent = current.parent
        if parent == current:
            raise UserSuppliedPackageError(f"{label} must be inside source_root")
        suffix.append(current.name)
        current = parent


def _contained_file(root: Path, relative: str) -> Path:
    safe = _safe_relative(relative)
    candidate = root.joinpath(*PurePosixPath(safe).parts)
    current = root
    for part in PurePosixPath(safe).parts:
        current = current / part
        if current.is_symlink():
            raise UserSuppliedPackageError(f"symlink dependency is forbidden: {safe}")
    resolved = candidate.resolve(strict=True)
    try:
        resolved.relative_to(root.resolve(strict=True))
    except ValueError as exc:
        raise UserSuppliedPackageError(f"package path escapes its root: {safe}") from exc
    if not resolved.is_file():
        raise UserSuppliedPackageError(f"package member is not a regular file: {safe}")
    return resolved


def _resolve_reference(root: Path, referring_file: Path, reference: str) -> str:
    value = reference.strip().strip("\"'")
    if not value or "\x00" in value or "$" in value or "%" in value:
        raise UserSuppliedPackageError(f"unexpanded CP2K path variable is unsupported: {reference!r}")
    normalized = value.replace("\\", "/")
    path = PurePosixPath(normalized)
    if (path.is_absolute() or re.match(r"^[A-Za-z]:", normalized)
            or any(":" in part or any(ord(char) < 32 for char in part) for part in path.parts)):
        raise UserSuppliedPackageError(f"absolute or unsafe CP2K dependency path is forbidden: {reference!r}")
    package_root = root.resolve(strict=True)
    # CP2K resolves dependencies relative to the containing deck/include first.
    # A package-root fallback is permitted for simple relative names only.
    bases = (referring_file.parent,) if ".." in path.parts else (referring_file.parent, package_root)
    candidates: list[Path] = []
    for base in bases:
        lexical = Path(os.path.abspath(base.joinpath(*path.parts)))
        try:
            relative_lexical = lexical.relative_to(package_root)
        except ValueError as exc:
            raise UserSuppliedPackageError(f"CP2K dependency escapes package root: {reference!r}") from exc
        current = package_root
        for part in relative_lexical.parts:
            current = current / part
            if current.is_symlink():
                raise UserSuppliedPackageError(f"CP2K dependency traverses a symlink: {reference!r}")
        if not lexical.exists():
            continue
        resolved = lexical.resolve(strict=True)
        try:
            resolved.relative_to(package_root)
        except ValueError as exc:
            raise UserSuppliedPackageError(f"CP2K dependency resolves outside package root: {reference!r}") from exc
        if not resolved.is_file():
            raise UserSuppliedPackageError(f"CP2K dependency is not a regular file: {reference!r}")
        if resolved not in candidates:
            candidates.append(resolved)
    if not candidates:
        raise FileNotFoundError(f"referenced package dependency is missing: {reference!r}")
    if len(candidates) != 1:
        raise UserSuppliedPackageError(f"ambiguous CP2K dependency reference {reference!r}")
    return candidates[0].relative_to(package_root).as_posix()


def _safe_candidate_reference_paths(
    root: Path, referring_file: Path, reference: str,
) -> list[Path]:
    """Return every safe in-package candidate for an unresolved/ambiguous CP2K reference."""
    value = reference.strip().strip("\"'")
    if not value or "\x00" in value or "$" in value or "%" in value:
        return []
    normalized = value.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or re.match(r"^[A-Za-z]:", normalized):
        return []
    package_root = root.resolve(strict=True)
    bases = (referring_file.parent,) if ".." in path.parts else (referring_file.parent, package_root)
    found: list[Path] = []
    for base in bases:
        lexical = Path(os.path.abspath(base.joinpath(*path.parts)))
        try:
            parts = lexical.relative_to(package_root).parts
        except ValueError:
            continue
        current = package_root
        unsafe = False
        for part in parts:
            current = current / part
            if current.is_symlink():
                unsafe = True
                break
        if unsafe or not lexical.exists() or not lexical.is_file():
            continue
        resolved = lexical.resolve(strict=True)
        try:
            resolved.relative_to(package_root)
        except ValueError:
            continue
        if resolved not in found:
            found.append(resolved)
    return found


def _collect_safe_dependency_candidates(root: Path, deck_path: Path) -> set[str]:
    """Preserve candidate bytes for diagnostics even when a reference is ambiguous."""
    package_root = root.resolve(strict=True)
    pending: list[tuple[Path, bool]] = [(deck_path.resolve(strict=True), True)]
    visited: set[str] = set()
    selected: set[str] = set()
    while pending:
        current, is_root_deck = pending.pop()
        relative = current.resolve(strict=True).relative_to(package_root).as_posix()
        if relative in visited:
            continue
        visited.add(relative)
        try:
            parsed = _parse_cp2k_text(
                current.read_text(encoding="utf-8"), require_run_type=is_root_deck,
            )
        except Exception:
            continue
        references = list(parsed.get("includes") or [])
        references.extend(
            str(parsed[field]) for field in ("coordinate_file", "basis_file", "potential_file")
            if parsed.get(field)
        )
        for reference in references:
            candidates = _safe_candidate_reference_paths(package_root, current, str(reference))
            for candidate in candidates:
                candidate_relative = candidate.relative_to(package_root).as_posix()
                selected.add(candidate_relative)
                if str(reference) in (parsed.get("includes") or ()):
                    pending.append((candidate, False))
    return selected

def _strip_cp2k_comment(line: str) -> str:
    quoted = False
    quote = ""
    for index, char in enumerate(line):
        if char in {"'", "\""}:
            if not quoted:
                quoted, quote = True, char
            elif char == quote:
                quoted, quote = False, ""
        elif char in {"!", "#"} and not quoted:
            return line[:index]
    return line


@dataclass(frozen=True)
class CP2KDeckInfo:
    run_type: str
    charge: int | None
    multiplicity: int | None
    uks: bool | None
    coordinates: tuple[tuple[str, float, float, float], ...]
    coordinate_file: str | None
    cell_vectors: tuple[tuple[float, float, float], ...] | None
    periodic: str | None
    basis_file: str | None
    potential_file: str | None
    kinds: Mapping[str, Mapping[str, str]]
    includes: tuple[str, ...]
    raw_parameters: Mapping[str, Any]


def _vibrational_output_filename(info: Mapping[str, Any]) -> str:
    """Resolve the exact PROGRAM_RUN_INFO filename that CP2K will write."""
    raw_parameters = info.get("raw_parameters") or {}
    candidates: list[str] = []
    for path, values in raw_parameters.items():
        if (
            str(path).upper().endswith(
                "/VIBRATIONAL_ANALYSIS/PRINT/PROGRAM_RUN_INFO/FILENAME"
            )
            and values
        ):
            raw = str(values[-1]).strip().strip(chr(34) + "'")
            if raw.startswith("="):
                raw = raw[1:]
            candidates.append(raw.strip())
    if len(candidates) != 1:
        raise UserSuppliedPackageError(
            "VIBRATIONAL_ANALYSIS requires exactly one explicit "
            "&PRINT/&PROGRAM_RUN_INFO FILENAME for its .vibLog output"
        )
    filename = candidates[0]
    if (
        not filename
        or PurePosixPath(filename).name != filename
        or not re.fullmatch(r"[A-Za-z0-9_.=-]+", filename)
        or not filename.endswith(".vibLog")
        or filename in {".", ".."}
    ):
        raise UserSuppliedPackageError(
            "VIBRATIONAL_ANALYSIS PROGRAM_RUN_INFO FILENAME must be a safe .vibLog basename"
        )
    return filename


def _parse_cp2k_text(text: str, *, require_run_type: bool = True) -> dict[str, Any]:
    if "\x00" in text:
        raise UserSuppliedPackageError("CP2K input contains a NUL character")
    stack: list[str] = []
    kinds: dict[str, dict[str, str]] = {}
    coords: list[tuple[str, float, float, float]] = []
    includes: list[str] = []
    values: dict[str, list[str]] = {}
    cell_values: dict[str, tuple[float, float, float]] = {}
    for raw in text.splitlines():
        line = _strip_cp2k_comment(raw).strip()
        if not line:
            continue
        include = re.match(r"^@INCLUDE\s+(.+?)\s*$", line, re.IGNORECASE)
        if include:
            includes.append(include.group(1).strip().strip("\"'"))
            continue
        opening = re.match(r"^&([A-Za-z][A-Za-z0-9_]*)\b", line)
        if opening and opening.group(1).upper() not in {"END"}:
            section = opening.group(1).upper()
            if section == "KIND":
                # KIND label follows the section token on this line.
                label_match = re.match(r"^&KIND\s+([^\s]+)", line, re.IGNORECASE)
                if not label_match:
                    raise UserSuppliedPackageError("&KIND section is missing its label")
                kinds[label_match.group(1)] = {}
            stack.append(section)
            remainder = line[opening.end():].strip()
            if remainder:
                line = remainder
            else:
                continue
        ending = re.match(r"^&END(?:\s+([A-Za-z][A-Za-z0-9_]*))?\s*$", line, re.IGNORECASE)
        if ending:
            if not stack:
                raise UserSuppliedPackageError("CP2K input contains an unmatched &END")
            expected = ending.group(1)
            if expected and expected.upper() != stack[-1]:
                raise UserSuppliedPackageError(
                    f"CP2K section end mismatch: expected {stack[-1]}, observed {expected.upper()}"
                )
            stack.pop()
            continue
        if line.startswith("&"):
            continue
        fields = line.split()
        if not fields:
            continue
        key = fields[0].upper()
        value = " ".join(fields[1:]).strip().strip("\"'")
        section_path = "/".join(stack)
        values.setdefault(section_path + "/" + key, []).append(value)
        if stack and stack[-1] == "KIND" and stack[-1] == "KIND":
            label = next(reversed(kinds), None)
            if label:
                kinds[label][key] = value
        if stack and stack[-1] == "COORD" and len(fields) >= 4:
            try:
                coords.append((fields[0], float(fields[1]), float(fields[2]), float(fields[3])))
            except ValueError:
                # COORD metadata such as UNIT and SCALED is not an atom row.
                pass
        if stack and stack[-1] == "CELL":
            if key in {"A", "B", "C"} and len(fields) == 4:
                cell_values[key] = tuple(float(x) for x in fields[1:4])
            elif key == "ABC" and len(fields) == 4:
                cell_values["ABC"] = tuple(float(x) for x in fields[1:4])
    if stack:
        raise UserSuppliedPackageError("CP2K input has unclosed sections: " + " / ".join(stack))

    def first(suffix: str) -> str | None:
        for path, entries in values.items():
            if path.endswith("/" + suffix) and entries:
                return entries[-1].strip().strip("\"'")
        return None

    run_type = (first("RUN_TYPE") or "").upper()
    if require_run_type and not run_type:
        raise UserSuppliedPackageError("CP2K &GLOBAL RUN_TYPE is required")
    charge_text, mult_text, uks_text = first("CHARGE"), first("MULTIPLICITY"), first("UKS")
    try:
        charge = int(charge_text) if charge_text is not None else None
        multiplicity = int(mult_text) if mult_text is not None else None
    except ValueError as exc:
        raise UserSuppliedPackageError("CP2K CHARGE and MULTIPLICITY must be integers") from exc
    uks = None if uks_text is None else uks_text.upper() in {"TRUE", "T", "ON", ".TRUE."}
    coordinate_file = first("COORD_FILE_NAME")
    basis_file = first("BASIS_SET_FILE_NAME")
    potential_file = first("POTENTIAL_FILE_NAME")
    periodic = first("PERIODIC")
    vectors = None
    if {"A", "B", "C"}.issubset(cell_values):
        vectors = (cell_values["A"], cell_values["B"], cell_values["C"])
    elif "ABC" in cell_values:
        a, b, c = cell_values["ABC"]
        vectors = ((a, 0.0, 0.0), (0.0, b, 0.0), (0.0, 0.0, c))
    return {
        "run_type": run_type, "charge": charge, "multiplicity": multiplicity, "uks": uks,
        "coordinates": tuple(coords), "coordinate_file": coordinate_file, "cell_vectors": vectors,
        "periodic": periodic, "basis_file": basis_file, "potential_file": potential_file,
        "kinds": kinds, "includes": tuple(includes), "raw_parameters": values,
    }


def _read_atoms(path: Path) -> dict[str, Any]:
    try:
        from ase.io import read
        atoms = read(str(path), index=0)
        symbols = list(atoms.get_chemical_symbols())
        positions = [[float(v) for v in row] for row in atoms.get_positions()]
        cell = [[float(v) for v in row] for row in atoms.cell.array.tolist()]
        pbc = [bool(v) for v in atoms.get_pbc().tolist()]
    except ImportError as exc:
        raise UserSuppliedPackageError("ASE is required to parse the selected structure format") from exc
    except Exception as exc:
        raise UserSuppliedPackageError(f"structure parser rejected {path.name}: {type(exc).__name__}: {exc}") from exc
    if not symbols or len(symbols) != len(positions):
        raise UserSuppliedPackageError("structure contains no atoms or inconsistent coordinate rows")
    if any(len(row) != 3 or not all(math.isfinite(v) for v in row) for row in positions + cell):
        raise UserSuppliedPackageError("structure coordinates/cell contain non-finite values")
    return {"symbols": symbols, "positions": positions, "cell": cell, "pbc": pbc}


def _structure_fingerprint(snapshot: Mapping[str, Any]) -> str:
    normalized = {
        "symbols": list(snapshot["symbols"]),
        "positions_angstrom": [[round(float(v), 10) for v in row] for row in snapshot["positions"]],
        "cell_angstrom": [[round(float(v), 10) for v in row] for row in snapshot["cell"]],
        "pbc": list(snapshot["pbc"]),
    }
    return canonical_sha256(normalized)


def _resolve_deck(root: Path, deck_path: Path) -> tuple[dict[str, Any], set[str], list[str]]:
    resolved_deck = deck_path.resolve(strict=True)
    try:
        rel_deck = resolved_deck.relative_to(root.resolve(strict=True)).as_posix()
    except ValueError as exc:
        raise UserSuppliedPackageError("each .inp file must be inside the supplied package source root") from exc
    if deck_path.is_symlink() or not resolved_deck.is_file():
        raise UserSuppliedPackageError(f"deck must be a regular non-symlink file: {deck_path}")
    visited: set[str] = set()
    missing: list[str] = []

    def visit(path: Path, *, root_deck: bool = False) -> dict[str, Any]:
        relative = path.resolve(strict=True).relative_to(root.resolve(strict=True)).as_posix()
        if relative in visited:
            return {}
        visited.add(relative)
        try:
            source_text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise UserSuppliedPackageError(f"CP2K input/include is not UTF-8 text: {relative}") from exc
        parsed = _parse_cp2k_text(source_text, require_run_type=root_deck)
        merged_kinds = dict(parsed.get("kinds") or {})
        merged_values = {key: list(value) for key, value in (parsed.get("raw_parameters") or {}).items()}
        merged_coordinates = list(parsed.get("coordinates") or [])
        resolved_refs: dict[str, str] = {}
        include_children: list[dict[str, Any]] = []
        for include_ref in parsed.get("includes") or ():
            try:
                include_relative = _resolve_reference(root, path, str(include_ref))
                include_path = _contained_file(root, include_relative)
                child = visit(include_path)
                include_children.append(child)
                merged_kinds.update(child.get("kinds") or {})
                for key, values in (child.get("raw_parameters") or {}).items():
                    merged_values.setdefault(key, []).extend(values)
                if not merged_coordinates and child.get("coordinates"):
                    merged_coordinates = list(child["coordinates"])
            except (FileNotFoundError, UserSuppliedPackageError) as exc:
                missing.append(str(exc))
        for field in ("coordinate_file", "basis_file", "potential_file"):
            reference = parsed.get(field)
            if not reference:
                continue
            try:
                relative_ref = _resolve_reference(root, path, str(reference))
                _contained_file(root, relative_ref)
                resolved_refs[field] = relative_ref
                visited.add(relative_ref)
            except (FileNotFoundError, UserSuppliedPackageError) as exc:
                missing.append(str(exc))
        parsed["kinds"] = merged_kinds
        parsed["raw_parameters"] = merged_values
        parsed["coordinates"] = tuple(merged_coordinates)
        for child in include_children:
            for field in ("coordinate_file", "basis_file", "potential_file"):
                if parsed.get(field) is None and child.get(field) is not None:
                    parsed[field] = child[field]
                if parsed.get("resolved_" + field) is None and child.get("resolved_" + field) is not None:
                    parsed["resolved_" + field] = child["resolved_" + field]
        parsed.update({f"resolved_{key}": value for key, value in resolved_refs.items()})
        parsed["dependency_paths"] = sorted(visited)
        parsed["deck_path"] = rel_deck
        return parsed

    info = visit(resolved_deck, root_deck=True)
    return info, visited, missing

def _kind_element(label: str, kinds: Mapping[str, Mapping[str, str]]) -> str:
    entry = kinds.get(label, {})
    element = str(entry.get("ELEMENT") or label)
    # Labels such as Cu1 are legal CP2K KIND names when ELEMENT is explicitly declared.
    if not re.fullmatch(r"[A-Z][a-z]?", element):
        return ""
    return element


def _deck_coordinates(info: Mapping[str, Any], package_root: Path) -> tuple[list[str], list[list[float]]] | None:
    raw = list(info.get("coordinates") or [])
    if raw:
        labels = [row[0] for row in raw]
        symbols = [_kind_element(label, info.get("kinds") or {}) for label in labels]
        if any(not x for x in symbols):
            return None
        scale = 1.0
        # Only recognized Angstrom/Bohr units are accepted for coordinate equality.
        unit_values = [
            value for key, values in (info.get("raw_parameters") or {}).items()
            if key.endswith("/UNIT") and "/SUBSYS/COORD/" in key for value in values
        ]
        if unit_values:
            unit = str(unit_values[-1]).upper()
            if unit in {"BOHR", "A.U."}:
                scale = _BOHR_TO_ANGSTROM
            elif unit not in {"ANGSTROM", "ANGSTROEM", "A"}:
                return None
        scaled_values = [value for key, values in (info.get("raw_parameters") or {}).items()
                         if key.endswith("/SCALED") and "/SUBSYS/COORD/" in key for value in values]
        if scaled_values and str(scaled_values[-1]).upper() in {"TRUE", "T", "ON", ".TRUE."}:
            return None
        positions = [[float(v) * scale for v in row[1:4]] for row in raw]
        return symbols, positions
    coord_file = info.get("resolved_coordinate_file")
    if coord_file:
        path = _contained_file(package_root, str(coord_file))
        atoms = _read_atoms(path)
        return list(atoms["symbols"]), list(atoms["positions"])
    return None


def _compare_structure(
    info: Mapping[str, Any], structure: Mapping[str, Any], package_root: Path,
) -> tuple[str, list[str], dict[str, Any]]:
    """Compare a CP2K deck with its source structure without hiding geometry edits.

    Periodic systems require exact coordinates and cell identity. Non-periodic
    systems may express the same ordered geometry after a *pure rigid translation*
    and may use a different finite execution box, provided the complete geometry
    is contained in that box. Rotation, scaling, reordering and internal changes
    remain blockers.
    """
    blockers: list[str] = []
    comparison: dict[str, Any] = {
        "coordinate_relation": "UNVERIFIED",
        "translation_angstrom": None,
        "maximum_translation_residual_angstrom": None,
        "cell_relation": "UNVERIFIED",
        "periodicity": None,
    }
    coordinates = _deck_coordinates(info, package_root)
    if coordinates is None:
        return "UNVERIFIED", ["deck coordinate source is missing or uses unsupported units/labels"], comparison
    symbols, positions = coordinates
    source_symbols = list(structure["symbols"])
    source_positions = list(structure["positions"])
    if symbols != source_symbols:
        blockers.append("coordinate element/order differs from imported structure")
    if len(positions) != len(source_positions):
        blockers.append("coordinate atom count differs from imported structure")
    elif not blockers and positions:
        try:
            import numpy as np
            deltas = np.asarray(positions, dtype=float) - np.asarray(source_positions, dtype=float)
            translation = deltas[0]
            residual = deltas - translation
            maximum_residual = float(np.max(np.abs(residual)))
            translation_value = [float(value) for value in translation.tolist()]
            comparison["translation_angstrom"] = translation_value
            comparison["maximum_translation_residual_angstrom"] = maximum_residual
            if maximum_residual > 1e-5:
                comparison["coordinate_relation"] = "INTERNAL_GEOMETRY_CHANGED"
                blockers.append("CP2K coordinates are not the original geometry under one rigid translation")
            elif float(np.max(np.abs(translation))) <= 1e-5:
                comparison["coordinate_relation"] = "EXACT"
            else:
                comparison["coordinate_relation"] = "RIGID_TRANSLATION"
        except Exception as exc:
            return "UNVERIFIED", [f"cannot compare source and CP2K coordinates: {exc}"], comparison

    if info.get("cell_vectors") is None:
        return ("FAIL" if blockers else "UNVERIFIED"), blockers + [
            "CP2K &CELL vectors are not explicit; cell containment/match cannot be established"
        ], comparison
    vectors = info["cell_vectors"]
    cell_units = [
        value for key, values in (info.get("raw_parameters") or {}).items()
        if key.endswith("/UNIT") and "/SUBSYS/CELL/" in key for value in values
    ]
    cell_scale = 1.0
    if cell_units:
        unit = str(cell_units[-1]).upper()
        if unit in {"BOHR", "A.U."}:
            cell_scale = _BOHR_TO_ANGSTROM
        elif unit not in {"ANGSTROM", "ANGSTROEM", "A"}:
            return ("FAIL" if blockers else "UNVERIFIED"), blockers + [
                f"unsupported CP2K cell unit {unit!r}"
            ], comparison
    try:
        import numpy as np
        vectors_array = np.asarray(
            [[float(value) * cell_scale for value in row] for row in vectors],
            dtype=float,
        )
        if vectors_array.shape != (3, 3) or not np.isfinite(vectors_array).all():
            return ("FAIL" if blockers else "UNVERIFIED"), blockers + [
                "CP2K &CELL must contain finite 3x3 vectors"
            ], comparison
        if np.linalg.matrix_rank(vectors_array) != 3:
            return ("FAIL" if blockers else "UNVERIFIED"), blockers + [
                "CP2K &CELL vectors are singular"
            ], comparison
    except Exception as exc:
        return ("FAIL" if blockers else "UNVERIFIED"), blockers + [
            f"cannot validate CP2K &CELL vectors: {exc}"
        ], comparison

    periodic = str(info.get("periodic") or "").upper()
    if periodic not in {"NONE", "X", "Y", "Z", "XY", "XZ", "YZ", "XYZ"}:
        return ("FAIL" if blockers else "UNVERIFIED"), blockers + [
            "CP2K periodicity is not explicit"
        ], comparison
    expected_pbc = [axis in periodic for axis in "XYZ"]
    source_pbc = [bool(value) for value in structure["pbc"]]
    comparison["periodicity"] = periodic
    if source_pbc != expected_pbc:
        blockers.append("CP2K periodicity differs from imported structure PBC")
        return "FAIL", blockers, comparison

    observed_cell = np.asarray(structure["cell"], dtype=float)
    same_cell = (
        observed_cell.shape == (3, 3)
        and bool(np.all(np.abs(vectors_array - observed_cell) <= 1e-5))
    )
    if periodic != "NONE":
        if comparison["coordinate_relation"] != "EXACT":
            blockers.append("periodic CP2K coordinates must exactly match the imported structure")
        if not same_cell:
            blockers.append("periodic CP2K &CELL differs from imported structure cell")
        comparison["cell_relation"] = "EXACT" if same_cell else "PERIODIC_CELL_CHANGED"
    else:
        # With PBC disabled, CP2K's CELL is a finite computational box rather
        # than the source crystal lattice. Keep it independent, but prove every
        # deck coordinate lies inside the selected box.
        try:
            fractional = np.asarray(positions, dtype=float) @ np.linalg.inv(vectors_array)
            if (
                fractional.shape != (len(positions), 3)
                or not np.isfinite(fractional).all()
                or bool(np.any(fractional < -1e-5))
                or bool(np.any(fractional > 1.0 + 1e-5))
            ):
                blockers.append("non-periodic CP2K &CELL does not contain every deck coordinate")
            comparison["cell_relation"] = (
                "SAME_AS_SOURCE_NONPERIODIC_BOX"
                if same_cell else "DIFFERENT_NONPERIODIC_EXECUTION_BOX"
            )
        except Exception as exc:
            blockers.append(f"cannot verify coordinate containment in non-periodic CP2K &CELL: {exc}")
            comparison["cell_relation"] = "UNVERIFIED"
    return ("FAIL", blockers, comparison) if blockers else ("PASS", [], comparison)


def _basis_potential_check(info: Mapping[str, Any], root: Path) -> list[str]:
    blockers: list[str] = []
    kinds = info.get("kinds") or {}
    if not kinds:
        blockers.append("CP2K deck has no explicit &KIND definitions; required basis/potential element mapping cannot be verified")
    for role in ("basis_file", "potential_file"):
        value = info.get("resolved_" + role)
        if not value:
            blockers.append(f"CP2K {role.replace('_', ' ')} name is not explicit")
            continue
        try:
            path = _contained_file(root, str(value))
            text = path.read_text(encoding="utf-8", errors="strict")
        except Exception as exc:
            blockers.append(f"{role} dependency unavailable: {exc}")
            continue
        for label, definition in kinds.items():
            element = _kind_element(label, info.get("kinds") or {})
            token_key = "BASIS_SET" if role == "basis_file" else "POTENTIAL"
            expected = str(definition.get(token_key) or "")
            if not element or not expected:
                blockers.append(f"KIND {label} is missing ELEMENT/{token_key}")
            elif not re.search(rf"(?m)^\s*{re.escape(element)}\b", text) or expected not in text:
                blockers.append(f"{role} does not visibly define {element}/{expected} for KIND {label}")
    return blockers



def _ensure_directory_tree(root: Path, relative_parts: Sequence[str]) -> Path:
    base = root.resolve(strict=True)
    current = base
    for part in relative_parts:
        safe = _safe_relative(part)
        if "/" in safe:
            raise UserSuppliedPackageError("directory component must be a single safe path segment")
        current = current / safe
        if current.is_symlink():
            raise UserSuppliedPackageError(f"refusing symlink directory component: {current}")
        if current.exists() and not current.is_dir():
            raise UserSuppliedPackageError(f"expected a directory but found a file: {current}")
        current.mkdir(exist_ok=True)
        try:
            current.resolve(strict=True).relative_to(base)
        except ValueError as exc:
            raise UserSuppliedPackageError(f"directory path escapes its root: {current}") from exc
    return current

def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        raise FileExistsError(f"refusing to overwrite immutable user-supplied file: {path}")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


@dataclass(frozen=True)
class UserSuppliedWorkflowPlan:
    plan_id: str
    project_root: str
    structure: Mapping[str, Any]
    method: Mapping[str, Any]
    calculations: tuple[Mapping[str, Any], ...]
    execution: Mapping[str, Any]
    analysis: Mapping[str, Any]
    scientific_question: str
    metadata: Mapping[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION, "plan_id": self.plan_id, "source_kind": SOURCE_KIND,
            "project_root": self.project_root, "structure": dict(self.structure),
            "method": dict(self.method), "calculations": [dict(x) for x in self.calculations],
            "execution": dict(self.execution), "analysis": dict(self.analysis),
            "scientific_question": self.scientific_question, "metadata": dict(self.metadata),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "UserSuppliedWorkflowPlan":
        if value.get("schema_version") != SCHEMA_VERSION or value.get("source_kind") != SOURCE_KIND:
            raise UserSuppliedPackageError("persisted workflow plan is not a supported USER_SUPPLIED snapshot")
        return cls(
            plan_id=str(value["plan_id"]), project_root=str(value["project_root"]),
            structure=dict(value.get("structure") or {}), method=dict(value.get("method") or {}),
            calculations=tuple(dict(x) for x in value.get("calculations", [])),
            execution=dict(value.get("execution") or {}), analysis=dict(value.get("analysis") or {}),
            scientific_question=str(value.get("scientific_question") or ""),
            metadata=dict(value.get("metadata") or {}),
        )

    @property
    def sha256(self) -> str:
        return canonical_sha256(self.as_dict())


@dataclass(frozen=True)
class UserSuppliedArtifactRegistration:
    """Canonical registered structure ObjectRef plus separately registered input files."""

    file_artifact_ids: Mapping[str, str]
    structure_object_ref: Mapping[str, str]
    structure_locator: Mapping[str, Any]
    structure_provenance: Mapping[str, Any]
    structure_custody_root: str
    structure_artifact_record_path: str
    structure_artifact_record_sha256: str
    structure_validation_report_path: str
    structure_validation_report_sha256: str
    structure_binding_path: str
    structure_binding_sha256: str


class UserSuppliedPackage:
    """Import, verify, confirm and compile an immutable set of user-authored CP2K inputs."""

    def __init__(self, package_path: str | Path):
        supplied_path = Path(package_path).expanduser()
        if supplied_path.is_symlink():
            raise UserSuppliedPackageError("USER_SUPPLIED package root must not be a symlink")
        self.package_path = supplied_path.resolve(strict=True)
        if not self.package_path.is_dir():
            raise UserSuppliedPackageError("USER_SUPPLIED package root must be a directory")
        self.manifest_path = self.package_path / "package.json"
        if self.manifest_path.is_symlink() or not self.manifest_path.is_file():
            raise UserSuppliedPackageError("USER_SUPPLIED package.json must be a regular non-symlink file")
        self.manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        self._validate_manifest()

    @classmethod
    def import_package(
        cls,
        source_root: str | Path,
        *,
        structure_file: str | Path,
        input_files: Sequence[str | Path],
        store_root: str | Path,
        project_id: str,
        run_id: str,
        imported_by: str,
    ) -> "UserSuppliedPackage":
        source_root_lexical = Path(source_root).expanduser().absolute()
        if source_root_lexical.is_symlink():
            raise UserSuppliedPackageError("source_root must not be a symlink")
        root = source_root_lexical.resolve(strict=True)
        if not root.is_dir() or not project_id.strip() or not run_id.strip() or not imported_by.strip():
            raise UserSuppliedPackageError("source_root, project_id, run_id and imported_by are required")
        structure_source = Path(structure_file).expanduser()
        structure_lexical = structure_source if structure_source.is_absolute() else source_root_lexical / structure_source
        structure_rel = _relative_source_path(source_root_lexical, structure_lexical, "structure file")
        structure_resolved = _contained_file(root, structure_rel)
        if not input_files:
            raise UserSuppliedPackageError("at least one CP2K .inp file is required")
        deck_relatives = []
        selected_files = {structure_rel}
        deck_dependencies: dict[str, Any] = {}
        for item in input_files:
            path = Path(item).expanduser()
            lexical = path if path.is_absolute() else source_root_lexical / path
            relative = _relative_source_path(source_root_lexical, lexical, f"input deck {item!r}")
            resolved = _contained_file(root, relative)
            if resolved.suffix.lower() != ".inp":
                raise UserSuppliedPackageError(f"input deck must be a .inp file: {item}")
            if relative in deck_relatives:
                raise UserSuppliedPackageError(f"duplicate CP2K deck: {relative}")
            deck_relatives.append(relative)
            selected_files.add(relative)
            try:
                parsed_deck, closure, unresolved = _resolve_deck(root, resolved)
                selected_files.update(closure)
                candidate_paths = (
                    _collect_safe_dependency_candidates(root, resolved) if unresolved else set()
                )
                selected_files.update(candidate_paths)
                deck_dependencies[relative] = {
                    "resolved_dependency_paths": sorted(set(closure) - {relative}),
                    "candidate_dependency_paths": sorted(candidate_paths - set(closure)),
                    "unresolved_references": list(unresolved),
                    "references": {
                        "includes": list(parsed_deck.get("includes") or []),
                        "coordinate_file": parsed_deck.get("coordinate_file"),
                        "basis_file": parsed_deck.get("basis_file"),
                        "potential_file": parsed_deck.get("potential_file"),
                    },
                }
            except Exception as exc:
                # Preserve the exact deck and all safe candidate dependency bytes even
                # when a reference is missing or ambiguous. Candidate discovery never
                # chooses one candidate; validation must still report the blocker.
                try:
                    selected_files.update(_collect_safe_dependency_candidates(root, resolved))
                    raw_deck = _parse_cp2k_text(resolved.read_text(encoding="utf-8"))
                    reference_snapshot = {
                        "includes": list(raw_deck.get("includes") or []),
                        "coordinate_file": raw_deck.get("coordinate_file"),
                        "basis_file": raw_deck.get("basis_file"),
                        "potential_file": raw_deck.get("potential_file"),
                    }
                except Exception:
                    reference_snapshot = {}
                candidate_paths = _collect_safe_dependency_candidates(root, resolved)
                selected_files.update(candidate_paths)
                deck_dependencies[relative] = {
                    "resolved_dependency_paths": [],
                    "candidate_dependency_paths": sorted(candidate_paths),
                    "unresolved_references": [f"{type(exc).__name__}: {exc}"],
                    "references": reference_snapshot,
                }
        entries = []
        for relative in sorted(selected_files):
            source = _contained_file(root, relative)
            entries.append({
                "path": relative, "original_filename": source.name,
                "size_bytes": source.stat().st_size, "sha256": sha256_file(source),
            })
        payload = {
            "schema_version": SCHEMA_VERSION, "source_kind": SOURCE_KIND,
            "project_id": project_id, "run_id": run_id, "imported_by": imported_by,
            "imported_by_trust": "declared_local_interactive_identity_not_cryptographically_verified",
            **_local_identity_snapshot(),
            "imported_at": datetime.now(timezone.utc).isoformat(),
            "structure_path": structure_rel, "input_decks": sorted(deck_relatives),
            "deck_dependencies": deck_dependencies,
            "files": entries,
        }
        package_digest = canonical_sha256(payload)
        payload["package_digest"] = package_digest
        package_id = "usp-" + package_digest[:20]
        store = Path(store_root).expanduser().resolve()
        store.mkdir(parents=True, exist_ok=True)
        destination = store / package_id
        destination.mkdir(parents=False, exist_ok=False)
        try:
            for entry in entries:
                source = _contained_file(root, entry["path"])
                target = destination.joinpath(*PurePosixPath(entry["path"]).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write(target, source.read_bytes())
                if sha256_file(target) != entry["sha256"]:
                    raise UserSuppliedPackageError(f"byte-preservation SHA mismatch while importing {entry['path']}")
            _atomic_write(destination / "package.json", (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8"))
            (destination / "authorizations").mkdir(exist_ok=False)
        except Exception:
            shutil.rmtree(destination, ignore_errors=True)
            raise
        return cls(destination)

    def _validate_manifest(self) -> None:
        item = dict(self.manifest)
        digest = item.pop("package_digest", None)
        if item.get("schema_version") != SCHEMA_VERSION or item.get("source_kind") != SOURCE_KIND:
            raise UserSuppliedPackageError("unsupported user-supplied package schema/source_kind")
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest) or canonical_sha256(item) != digest:
            raise UserSuppliedPackageError("immutable package manifest digest is invalid")
        if self.package_path.name != "usp-" + digest[:20]:
            raise UserSuppliedPackageError("package directory identity does not match its immutable digest")
        paths = set()
        for entry in self.manifest.get("files", []):
            relative = _safe_relative(entry.get("path", ""))
            if relative in paths:
                raise UserSuppliedPackageError(f"duplicate package file path: {relative}")
            paths.add(relative)
            path = _contained_file(self.package_path, relative)
            if path.stat().st_size != int(entry["size_bytes"]) or sha256_file(path) != entry["sha256"]:
                raise UserSuppliedPackageError(f"package byte/SHA integrity mismatch: {relative}")
        input_decks = set(self.manifest.get("input_decks") or [])
        deck_dependencies = self.manifest.get("deck_dependencies")
        if not isinstance(deck_dependencies, Mapping) or set(deck_dependencies) != input_decks:
            raise UserSuppliedPackageError("per-deck dependency relationship manifest is incomplete or inconsistent")
        for deck_relative, relationship in deck_dependencies.items():
            if not isinstance(relationship, Mapping):
                raise UserSuppliedPackageError(f"invalid dependency relationship for {deck_relative}")
            candidates = relationship.get("candidate_dependency_paths") or []
            if not isinstance(candidates, list) or any(_safe_relative(x) not in paths for x in candidates):
                raise UserSuppliedPackageError(f"dependency candidate bytes are absent from the immutable package: {deck_relative}")
        expected = input_decks | {self.manifest["structure_path"]}
        if not expected.issubset(paths):
            raise UserSuppliedPackageError("package manifest omits structure or one of its declared input decks")

    @property
    def package_digest(self) -> str:
        return str(self.manifest["package_digest"])

    def validate(
        self,
        *,
        cp2k_version: str,
        linter: Callable[[Path, Sequence[Path], str], Mapping[str, Any]] | None = None,
        execution_target: Mapping[str, Any] | None = None,
        structure_target_id: str | None = None,
    ) -> dict[str, Any]:
        self._validate_manifest()
        if not cp2k_version.strip():
            raise UserSuppliedPackageError("target CP2K version must be explicit")
        if structure_target_id is not None and (
            not isinstance(structure_target_id, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", structure_target_id)
        ):
            raise UserSuppliedPackageError("structure_target_id must be a safe non-empty Run target identifier")
        root = self.package_path
        structure_path = _contained_file(root, self.manifest["structure_path"])
        structure = _read_atoms(structure_path)
        structure_sha = sha256_file(structure_path)
        structure_fingerprint = _structure_fingerprint(structure)
        file_entries = {x["path"]: x for x in self.manifest["files"]}
        case_reports = []
        for index, deck_relative in enumerate(self.manifest["input_decks"], start=1):
            deck_path = _contained_file(root, deck_relative)
            blockers: list[str] = []
            stages: dict[str, str] = {"PARSED": "BLOCKED", "DEPENDENCIES_RESOLVED": "BLOCKED",
                                      "STRUCTURE_MATCHED": "UNVERIFIED", "VERSION_COMPATIBLE": "UNVERIFIED"}
            try:
                info, closure, missing = _resolve_deck(root, deck_path)
                stages["PARSED"] = "PASS"
                blockers.extend(missing)
                deck_text = deck_path.read_text(encoding="utf-8", errors="strict")
                if re.search(r"(?im)^\s*[!#]\s*PREVIEW_NOT_FOR_EXECUTION\b", deck_text):
                    blockers.append(
                        "input deck explicitly declares PREVIEW_NOT_FOR_EXECUTION; "
                        "import a separately reviewed non-preview deck before execution authorization"
                    )
                dependency_entry = dict((self.manifest.get("deck_dependencies") or {}).get(deck_relative) or {})
                # Keep unresolved import-time references visible in the report. In
                # particular, a symlink/traversal candidate must not disappear
                # merely because the current resolver returns an empty closure.
                for unresolved_reference in dependency_entry.get("unresolved_references", []):
                    message = str(unresolved_reference)
                    if message and message not in blockers:
                        blockers.append(message)
                observed_closure = sorted(set(closure) - {deck_relative})
                if dependency_entry and dependency_entry.get("resolved_dependency_paths") != observed_closure:
                    blockers.append("resolved dependency closure differs from the immutable import manifest")
                missing_manifest = sorted(set(closure) - set(file_entries))
                if missing_manifest:
                    blockers.append("dependency closure absent from immutable manifest: " + ", ".join(missing_manifest))
                dependencies = sorted(set(closure) - {deck_relative})
                if not missing and not missing_manifest and all(x in file_entries for x in dependencies):
                    stages["DEPENDENCIES_RESOLVED"] = "PASS"
                else:
                    stages["DEPENDENCIES_RESOLVED"] = "BLOCKED"
                structure_match, match_blockers, structure_comparison = _compare_structure(info, structure, root)
                stages["STRUCTURE_MATCHED"] = structure_match
                blockers.extend(match_blockers)
                blockers.extend(_basis_potential_check(info, root))
                deck_kinds = dict(info.get("kinds") or {})
                structure_elements = set(structure["symbols"])
                configured_elements = {
                    _kind_element(label, deck_kinds) for label in deck_kinds
                } - {""}
                missing_kinds = sorted(structure_elements - configured_elements)
                if missing_kinds:
                    blockers.append("CP2K deck has no explicit &KIND definition for structure elements: " + ", ".join(missing_kinds))
                for label, definition in deck_kinds.items():
                    if not definition.get("ELEMENT") or not definition.get("BASIS_SET") or not definition.get("POTENTIAL"):
                        blockers.append(f"&KIND {label} must explicitly declare ELEMENT, BASIS_SET and POTENTIAL")
                linter_result: Mapping[str, Any] = {}
                if linter is not None:
                    dependency_paths = [_contained_file(root, x) for x in dependencies if x in file_entries]
                    linter_result = dict(linter(deck_path, dependency_paths, cp2k_version))
                    observed_version = str(linter_result.get("cp2k_version") or "")
                    local_parser_sha = str(linter_result.get("executable_sha256") or "").lower()
                    target_cp2k_sha = linter_result.get("cp2k_executable_sha256")
                    cp2k_output = str(linter_result.get("cp2k_check_output") or "")
                    linter_verified = (
                        str(linter_result.get("status", "")).lower() == "passed"
                        and linter_result.get("exit_code") == 0
                        and observed_version == cp2k_version
                        and bool(str(linter_result.get("tool_name") or "").strip())
                        and str(linter_result.get("tool_version") or "").strip().lower() not in {"", "unknown"}
                        and bool(_SHA256.fullmatch(local_parser_sha))
                        and _valid_cp2k_executable_path(linter_result.get("cp2k_executable_path"))
                        and isinstance(target_cp2k_sha, str)
                        and bool(_SHA256.fullmatch(target_cp2k_sha))
                        and linter_result.get("cp2k_check_status") == "passed"
                        and "SUCCESS, the input could be parsed correctly." in cp2k_output
                    )
                    if linter_verified:
                        stages["VERSION_COMPATIBLE"] = "PASS"
                    else:
                        stages["VERSION_COMPATIBLE"] = "BLOCKED"
                        blockers.append("target CP2K executable --check/parser/version evidence is incomplete or failed")
                else:
                    blockers.append("no target-version CP2K parser/linter was supplied; compatibility is UNVERIFIED")
                run_type = str(info["run_type"])
                operation = _SUPPORTED_RUN_TYPES.get(run_type)
                vibrational_output = (
                    _vibrational_output_filename(info)
                    if run_type == "VIBRATIONAL_ANALYSIS" else None
                )
                if operation is None:
                    blockers.append(f"RUN_TYPE {run_type!r} is parsed but no existing execution adapter is registered for it")
                required_pass = all(stages[x] == "PASS" for x in ("PARSED", "DEPENDENCIES_RESOLVED", "STRUCTURE_MATCHED", "VERSION_COMPATIBLE"))
                status = "READY_FOR_USER_CONFIRMATION" if required_pass and not blockers and operation else "BLOCKED"
                case_reports.append({
                    "case_id": f"case-{index:03d}-{canonical_sha256({'deck': deck_relative, 'sha': file_entries[deck_relative]['sha256']})[:12]}",
                    "deck_path": deck_relative, "deck_sha256": file_entries[deck_relative]["sha256"],
                    "run_type": run_type, "workflow_operation": operation,
                    "vibrational_analysis_output": vibrational_output,
                    "basis_file": info.get("basis_file"), "potential_file": info.get("potential_file"),
                    "basis_file_path": info.get("resolved_basis_file"),
                    "potential_file_path": info.get("resolved_potential_file"),
                    "charge": info.get("charge"), "multiplicity": info.get("multiplicity"), "uks": info.get("uks"),
                    "coordinates_source": "INLINE" if info.get("coordinates") else info.get("coordinate_file"),
                    "structure_comparison": structure_comparison,
                    "key_parameters": {
                        "charge": info.get("charge"), "multiplicity": info.get("multiplicity"),
                        "uks": info.get("uks"), "run_type": info.get("run_type"),
                        "periodic": info.get("periodic"), "kinds": dict(info.get("kinds") or {}),
                        "scf": {
                            key.rsplit("/", 1)[-1].lower(): list(values)
                            for key, values in (info.get("raw_parameters") or {}).items()
                            if "/DFT/SCF/" in key and key.rsplit("/", 1)[-1] in {
                                "METHOD", "EPS_SCF", "MAX_SCF", "ADDED_MOS", "OT", "OUTER_SCF",
                                "SCF_GUESS", "LEVEL_SHIFT", "MIXING", "SMEAR",
                            }
                        },
                        "dft": {
                            key.rsplit("/", 1)[-1].lower(): list(values)
                            for key, values in (info.get("raw_parameters") or {}).items()
                            if "/DFT/" in key and "/DFT/SCF/" not in key and key.rsplit("/", 1)[-1] in {
                                "CHARGE", "MULTIPLICITY", "UKS", "CUTOFF", "REL_CUTOFF",
                                "BASIS_SET_FILE_NAME", "POTENTIAL_FILE_NAME",
                            }
                        },
                        "dft_method": next((values[-1] for key, values in info.get("raw_parameters", {}).items()
                                            if key.endswith("/METHOD") and "/DFT/" in key and values), None),
                        "scf_method": next((values[-1] for key, values in info.get("raw_parameters", {}).items()
                                            if key.endswith("/METHOD") and "/SCF/" in key and values), None),
                        "eps_scf": next((values[-1] for key, values in info.get("raw_parameters", {}).items()
                                         if key.endswith("/EPS_SCF") and values), None),
                        "max_scf": next((values[-1] for key, values in info.get("raw_parameters", {}).items()
                                         if key.endswith("/MAX_SCF") and values), None),
                        "cutoff": next((values[-1] for key, values in info.get("raw_parameters", {}).items()
                                        if key.endswith("/CUTOFF") and values), None),
                        "rel_cutoff": next((values[-1] for key, values in info.get("raw_parameters", {}).items()
                                            if key.endswith("/REL_CUTOFF") and values), None),
                        "poisson_solver": next((values[-1] for key, values in info.get("raw_parameters", {}).items()
                                                if key.endswith("/POISSON_SOLVER") and values), None),
                        "cell_vectors_angstrom": info.get("cell_vectors"),
                        "coordinate_atom_count": len(info.get("coordinates") or []),
                    },
                    "dependencies": [
                        {"path": x, "size_bytes": file_entries[x]["size_bytes"], "sha256": file_entries[x]["sha256"]}
                        for x in dependencies if x in file_entries
                    ],
                    "stages": stages, "linter": dict(linter_result), "status": status,
                    "blockers": blockers,
                })
            except Exception as exc:
                case_reports.append({
                    "case_id": f"case-{index:03d}", "deck_path": deck_relative,
                    "deck_sha256": file_entries[deck_relative]["sha256"], "stages": stages,
                    "status": "BLOCKED", "blockers": [f"{type(exc).__name__}: {exc}"],
                })
        resolved_target = dict(execution_target or {})
        ready = (
            bool(case_reports)
            and all(item["status"] == "READY_FOR_USER_CONFIRMATION" for item in case_reports)
            and resolved_target.get("backend") in {"ucas", "beilong"}
            and bool((resolved_target.get("resources") or {}).get("profile"))
            and bool(structure_target_id)
        )
        report = {
            "schema_version": SCHEMA_VERSION, "source_kind": SOURCE_KIND, "package_id": self.package_path.name,
            "package_digest": self.package_digest, "project_id": self.manifest["project_id"], "run_id": self.manifest["run_id"],
            "structure": {"path": self.manifest["structure_path"], "sha256": structure_sha,
                          "fingerprint": structure_fingerprint, "atom_count": len(structure["symbols"]),
                          "elements": sorted(set(structure["symbols"])), "pbc": structure["pbc"]},
            "target_cp2k_version": cp2k_version,
            "structure_target_id": structure_target_id,
            "execution_target": resolved_target,
            "cases": case_reports,
            "status": "READY_FOR_USER_CONFIRMATION" if ready else "BLOCKED",
            "scientific_review": "NOT_ASSESSED", "scientific_approval": "NOT_CLAIMED",
        }
        report["report_digest"] = canonical_sha256(report)
        report_directory = _ensure_directory_tree(root, ("validation_reports",))
        report_path = report_directory / (report["report_digest"] + ".json")
        report_bytes = (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
        if report_path.is_symlink():
            raise UserSuppliedPackageError("validation report path must not be a symlink")
        if report_path.exists():
            if report_path.read_bytes() != report_bytes:
                raise UserSuppliedPackageError("existing immutable validation report differs from this report digest")
        else:
            _atomic_write(report_path, report_bytes)
        if report["status"] == "READY_FOR_USER_CONFIRMATION":
            self._verify_technical_report(report)
        else:
            self._validate_manifest()
        return report

    def _verify_technical_report(self, report: Mapping[str, Any]) -> None:
        """Reconcile a persisted technical report with the current immutable package bytes."""
        report_value = dict(report)
        digest = report_value.pop("report_digest", None)
        if digest != canonical_sha256(report_value):
            raise UserSuppliedPackageError("technical validation report digest is invalid")
        if report.get("schema_version") != SCHEMA_VERSION or report.get("source_kind") != SOURCE_KIND:
            raise UserSuppliedPackageError("technical validation report schema/source marker is invalid")
        if report.get("status") != "READY_FOR_USER_CONFIRMATION" or report.get("package_digest") != self.package_digest:
            raise UserSuppliedPackageError("technical validation report is not ready for this exact package")
        if report.get("scientific_review") != "NOT_ASSESSED" or report.get("scientific_approval") != "NOT_CLAIMED":
            raise UserSuppliedPackageError("technical validation report must not claim scientific review or approval")
        self._validate_manifest()
        entries = {str(item["path"]): item for item in self.manifest["files"]}
        structure_path = _contained_file(self.package_path, self.manifest["structure_path"])
        structure = _read_atoms(structure_path)
        structure_sha = sha256_file(structure_path)
        if structure_sha != report.get("structure", {}).get("sha256"):
            raise UserSuppliedPackageError("validation report structure SHA differs from the immutable package")
        if _structure_fingerprint(structure) != report.get("structure", {}).get("fingerprint"):
            raise UserSuppliedPackageError("validation report structure fingerprint differs from the current structure bytes")
        if len(structure["symbols"]) != report.get("structure", {}).get("atom_count"):
            raise UserSuppliedPackageError("validation report structure atom count is inconsistent")
        if list(structure["pbc"]) != report.get("structure", {}).get("pbc"):
            raise UserSuppliedPackageError("validation report structure PBC is inconsistent")
        if not str(report.get("target_cp2k_version") or "").strip():
            raise UserSuppliedPackageError("validation report target CP2K version is missing")
        target_id = report.get("structure_target_id")
        if not isinstance(target_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", target_id):
            raise UserSuppliedPackageError("validation report must bind a safe StructureArtifact target_id")
        target = dict(report.get("execution_target") or {})
        if target.get("backend") not in {"ucas", "beilong"} or not (target.get("resources") or {}).get("profile"):
            raise UserSuppliedPackageError("validation report backend/resource target is incomplete")
        cases = list(report.get("cases") or [])
        if len(cases) != len(self.manifest["input_decks"]):
            raise UserSuppliedPackageError("validation report does not contain one case for every imported deck")
        case_by_path = {str(item.get("deck_path")): item for item in cases}
        if set(case_by_path) != set(self.manifest["input_decks"]):
            raise UserSuppliedPackageError("validation report deck paths differ from the immutable package")
        required_stages = ("PARSED", "DEPENDENCIES_RESOLVED", "STRUCTURE_MATCHED", "VERSION_COMPATIBLE")
        for deck_relative in self.manifest["input_decks"]:
            case = case_by_path[deck_relative]
            deck_path = _contained_file(self.package_path, deck_relative)
            deck_sha = sha256_file(deck_path)
            if deck_sha != entries[deck_relative]["sha256"] or deck_sha != case.get("deck_sha256"):
                raise UserSuppliedPackageError(f"validation report deck SHA differs from immutable input: {deck_relative}")
            info, closure, missing = _resolve_deck(self.package_path, deck_path)
            if missing:
                raise UserSuppliedPackageError(f"validation report deck dependencies are unresolved: {deck_relative}: {missing}")
            expected_dependencies = sorted(set(closure) - {deck_relative})
            observed_dependencies = list(case.get("dependencies") or [])
            observed_map = {str(item.get("path")): item for item in observed_dependencies}
            if set(observed_map) != set(expected_dependencies):
                raise UserSuppliedPackageError(f"validation report dependency closure differs from package: {deck_relative}")
            for relative in expected_dependencies:
                entry = entries.get(relative)
                observed = observed_map[relative]
                if (
                    entry is None
                    or str(observed.get("sha256") or "").lower() != str(entry["sha256"]).lower()
                    or int(observed.get("size_bytes", -1)) != int(entry["size_bytes"])
                ):
                    raise UserSuppliedPackageError(f"validation report dependency SHA/size differs from package: {relative}")
            run_type = str(info.get("run_type") or "").upper()
            operation = _SUPPORTED_RUN_TYPES.get(run_type)
            vibrational_output = (
                _vibrational_output_filename(info)
                if run_type == "VIBRATIONAL_ANALYSIS" else None
            )
            if (
                case.get("run_type") != info.get("run_type")
                or case.get("workflow_operation") != operation
                or case.get("vibrational_analysis_output") != vibrational_output
                or case.get("charge") != info.get("charge")
                or case.get("multiplicity") != info.get("multiplicity")
                or case.get("uks") != info.get("uks")
            ):
                raise UserSuppliedPackageError(f"validation report parsed parameters differ from original CP2K deck: {deck_relative}")
            structure_match, structure_blockers, structure_comparison = _compare_structure(
                info, structure, self.package_path,
            )
            if (
                structure_match != "PASS"
                or structure_blockers
                or dict(case.get("structure_comparison") or {}) != structure_comparison
            ):
                raise UserSuppliedPackageError(
                    f"validation report structure relation differs from independently recomputed input geometry: {deck_relative}"
                )
            if re.search(
                r"(?im)^\s*[!#]\s*PREVIEW_NOT_FOR_EXECUTION\b",
                deck_path.read_text(encoding="utf-8", errors="strict"),
            ):
                raise UserSuppliedPackageError(
                    f"PREVIEW_NOT_FOR_EXECUTION input cannot be confirmed: {deck_relative}"
                )
            if case.get("status") != "READY_FOR_USER_CONFIRMATION":
                raise UserSuppliedPackageError(f"deck is not technically ready for confirmation: {deck_relative}")
            if any((case.get("stages") or {}).get(stage) != "PASS" for stage in required_stages):
                raise UserSuppliedPackageError(f"technical validation stages are incomplete: {deck_relative}")
            linter = dict(case.get("linter") or {})
            target_executable_sha = linter.get("cp2k_executable_sha256")
            target_executable_path = str(linter.get("cp2k_executable_path") or "")
            parser_sha = str(linter.get("executable_sha256") or "").lower()
            parser_output = str(linter.get("cp2k_check_output") or "")
            if (
                str(linter.get("status") or "").lower() != "passed"
                or linter.get("exit_code") != 0
                or str(linter.get("cp2k_version") or "") != str(report["target_cp2k_version"])
                or linter.get("cp2k_check_status") != "passed"
                or "SUCCESS, the input could be parsed correctly." not in parser_output
                or not str(linter.get("tool_name") or "").strip()
                or str(linter.get("tool_version") or "").strip().lower() in {"", "unknown"}
                or not _valid_cp2k_executable_path(target_executable_path)
                or not isinstance(target_executable_sha, str)
                or not _SHA256.fullmatch(target_executable_sha)
                or not _SHA256.fullmatch(parser_sha)
            ):
                raise UserSuppliedPackageError(f"target CP2K parser/version/executable evidence is incomplete: {deck_relative}")
        identities = {
            (str(case.get("linter", {}).get("cp2k_executable_path") or ""),
             str(case.get("linter", {}).get("cp2k_executable_sha256") or ""))
            for case in cases
        }
        if len(identities) != 1:
            raise UserSuppliedPackageError("all cases must bind one identical target CP2K executable path/SHA")

    def confirm_execution(
        self,
        report: Mapping[str, Any],
        *,
        runtime_config: Mapping[str, Any],
        actor: str,
        confirm_exact_package: bool,
    ) -> dict[str, Any]:
        if confirm_exact_package is not True:
            raise UserSuppliedPackageError("explicit confirmation of the exact USER_SUPPLIED package is required")
        if str(report.get("status")) != "READY_FOR_USER_CONFIRMATION" or report.get("package_digest") != self.package_digest:
            raise UserSuppliedPackageError("only the current, fully validated package may be confirmed")
        if dict(report.get("execution_target") or {}) != dict(runtime_config.get("execution") or {}):
            raise UserSuppliedPackageError("validation report execution target differs from the selected runtime/backend/resource profile")
        if not actor.strip():
            raise UserSuppliedPackageError("execution confirmer must be identified")
        self._validate_manifest()
        report_payload = dict(report)
        supplied_report_digest = report_payload.pop("report_digest", None)
        if supplied_report_digest != canonical_sha256(report_payload):
            raise UserSuppliedPackageError("technical validation report digest is invalid")
        executable_identities = {
            (str(case.get("linter", {}).get("cp2k_executable_path") or ""),
             str(case.get("linter", {}).get("cp2k_executable_sha256") or ""))
            for case in report.get("cases", [])
        }
        if len(executable_identities) != 1:
            raise UserSuppliedPackageError("all cases must bind one verified target CP2K executable identity")
        executable_path, executable_sha = next(iter(executable_identities))
        if not _valid_cp2k_executable_path(executable_path) or not _SHA256.fullmatch(executable_sha):
            raise UserSuppliedPackageError("target CP2K executable path/SHA-256 identity is incomplete")
        runtime_digest = canonical_sha256(runtime_config)
        execution_binding = {
            "project_id": self.manifest["project_id"], "run_id": self.manifest["run_id"],
            "package_digest": self.package_digest, "validation_report_digest": report["report_digest"],
            "structure_sha256": report["structure"]["sha256"],
            "structure_target_id": report["structure_target_id"],
            "cases": [{"case_id": x["case_id"], "deck_sha256": x["deck_sha256"],
                       "dependency_sha256": sorted(y["sha256"] for y in x.get("dependencies", []))}
                      for x in report["cases"]],
            "cp2k_version": report["target_cp2k_version"],
            "cp2k_executable": {"path": executable_path, "sha256": executable_sha},
            "backend": (report.get("execution_target") or {}).get("backend"),
            "resources": (report.get("execution_target") or {}).get("resources"),
            "runtime_config_sha256": runtime_digest,
        }
        report_directory = self.package_path / "validation_reports"
        authorization_directory = self.package_path / "authorizations"
        for directory in (report_directory, authorization_directory):
            if directory.is_symlink() or not directory.is_dir():
                raise UserSuppliedPackageError("validation_reports and authorizations must already be immutable package directories")
        report_path = report_directory / (str(report["report_digest"]) + ".json")
        report_bytes = (json.dumps(dict(report), ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
        if report_path.is_symlink() or not report_path.is_file():
            raise UserSuppliedPackageError("confirmation requires the original persisted validation report from validate")
        if report_path.read_bytes() != report_bytes:
            raise UserSuppliedPackageError("confirmation report bytes differ from the persisted immutable validation report")
        self._verify_technical_report(report)
        authorization = {
            "schema_version": SCHEMA_VERSION, "authorization_id": "usa-" + uuid.uuid4().hex,
            "source_kind": SOURCE_KIND, "actor": actor,
            "actor_trust": "declared_local_interactive_identity_not_cryptographically_verified",
            "confirmed_action": "AUTHORIZE_EXECUTION_OF_EXACT_USER_SUPPLIED_PACKAGE",
            "confirmed_at": datetime.now(timezone.utc).isoformat(),
            **_local_identity_snapshot(),
            "execution_binding": execution_binding,
            "binding_digest": canonical_sha256(execution_binding),
            "scientific_review": "NOT_ASSESSED", "model_approval": "NOT_CREATED",
        }
        authorization["authorization_digest"] = canonical_sha256(authorization)
        path = self.package_path / "authorizations" / (authorization["authorization_id"] + ".json")
        _atomic_write(path, (json.dumps(authorization, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8"))
        authorization["authorization_path"] = str(path)
        authorization["validation_report_path"] = str(report_path)
        return authorization

    def verify_execution_authorization(
        self,
        authorization: Mapping[str, Any],
        *,
        runtime_config: Mapping[str, Any],
        report: Mapping[str, Any],
    ) -> None:
        item = dict(authorization)
        supplied_digest = item.pop("authorization_digest", None)
        item.pop("authorization_path", None)
        item.pop("validation_report_path", None)
        if supplied_digest != canonical_sha256(item):
            raise UserSuppliedPackageError("execution authorization record digest is invalid")
        report_payload = dict(report)
        report_digest = report_payload.pop("report_digest", None)
        if report_digest != canonical_sha256(report_payload):
            raise UserSuppliedPackageError("technical validation report digest is invalid")
        self._verify_technical_report(report)
        report_directory = self.package_path / "validation_reports"
        report_path = report_directory / (str(report_digest) + ".json")
        if (
            report_directory.is_symlink() or not report_directory.is_dir()
            or report_path.is_symlink() or not report_path.is_file()
        ):
            raise UserSuppliedPackageError("execution authorization requires the immutable persisted validation report")
        expected_report_bytes = (
            json.dumps(dict(report), ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8")
        if report_path.read_bytes() != expected_report_bytes:
            raise UserSuppliedPackageError("provided validation report differs from the persisted immutable report")
        binding = dict(authorization.get("execution_binding") or {})
        if authorization.get("binding_digest") != canonical_sha256(binding):
            raise UserSuppliedPackageError("execution authorization binding digest is invalid")
        if binding.get("package_digest") != self.package_digest or report.get("package_digest") != self.package_digest:
            raise UserSuppliedPackageError("execution authorization is stale for this package")
        if binding.get("validation_report_digest") != report.get("report_digest"):
            raise UserSuppliedPackageError("execution authorization is stale for this validation report")
        if binding.get("runtime_config_sha256") != canonical_sha256(runtime_config):
            raise UserSuppliedPackageError("execution authorization is stale for this runtime/backend/resource configuration")
        runtime_execution = dict(runtime_config.get("execution") or {})
        if (dict(report.get("execution_target") or {}) != runtime_execution
                or binding.get("backend") != runtime_execution.get("backend")
                or binding.get("resources") != runtime_execution.get("resources")
                or binding.get("cp2k_version") != report.get("target_cp2k_version")):
            raise UserSuppliedPackageError("execution authorization backend/resource/CP2K-version binding is inconsistent")
        executable_identities = {
            (str(case.get("linter", {}).get("cp2k_executable_path") or ""),
             str(case.get("linter", {}).get("cp2k_executable_sha256") or ""))
            for case in report.get("cases", [])
        }
        expected_executable = next(iter(executable_identities)) if len(executable_identities) == 1 else None
        if (
            expected_executable is None
            or not _valid_cp2k_executable_path(expected_executable[0])
            or not _SHA256.fullmatch(expected_executable[1])
        ):
            raise UserSuppliedPackageError("execution authorization CP2K executable path/SHA-256 identity is incomplete")
        if binding.get("cp2k_executable") != (
            {"path": expected_executable[0], "sha256": expected_executable[1]} if expected_executable else None
        ):
            raise UserSuppliedPackageError("execution authorization CP2K executable identity is inconsistent")
        current_cases = [{"case_id": x["case_id"], "deck_sha256": x["deck_sha256"],
                          "dependency_sha256": sorted(y["sha256"] for y in x.get("dependencies", []))}
                         for x in report.get("cases", [])]
        if (
            binding.get("cases") != current_cases
            or binding.get("structure_sha256") != report["structure"]["sha256"]
            or binding.get("structure_target_id") != report.get("structure_target_id")
        ):
            raise UserSuppliedPackageError("execution authorization no longer matches the exact structure/deck/dependency bytes and Run target")
        self._validate_manifest()

    def register_package_artifacts(
        self,
        *,
        data_analysis_api: Any,
        data_analysis_project_root: str | Path,
        structure_registrar: Any,
        structure_handoff: Mapping[str, Any],
        structure_target_id: str,
        structure_custody_root: str | Path,
    ) -> UserSuppliedArtifactRegistration:
        """Serialize StructureArtifact + package file registration for this exact package."""
        with _user_supplied_registration_lock(data_analysis_project_root, self.package_digest):
            return self._register_package_artifacts_unlocked(
                data_analysis_api=data_analysis_api,
                data_analysis_project_root=data_analysis_project_root,
                structure_registrar=structure_registrar,
                structure_handoff=structure_handoff,
                structure_target_id=structure_target_id,
                structure_custody_root=structure_custody_root,
            )

    def _register_package_artifacts_unlocked(
        self,
        *,
        data_analysis_api: Any,
        data_analysis_project_root: str | Path,
        structure_registrar: Any,
        structure_handoff: Mapping[str, Any],
        structure_target_id: str,
        structure_custody_root: str | Path,
    ) -> UserSuppliedArtifactRegistration:
        """Register the supplied StructureArtifact through #256 and other files through Data_analysis.

        The structure is never registered by a second, package-local bridge. The
        canonical StructureArtifact registrar owns StructureArtifact custody,
        scope checks, original-byte registration, ObjectRef creation and read-back.
        CP2K decks and dependency files remain ordinary original Data_analysis
        inputs and keep their package-relative identities here.
        """
        root = Path(data_analysis_project_root).expanduser().resolve(strict=True)
        register_inputs = getattr(data_analysis_api, "register_inputs", None)
        resolver = getattr(data_analysis_api, "resolve_artifact_path", None)
        record_reader = getattr(data_analysis_api, "read_artifact_record", None)
        if not callable(register_inputs) or not callable(resolver) or not callable(record_reader):
            raise UserSuppliedPackageError(
                "Data_analysis public register_inputs, Artifact resolver and record reader are required"
            )
        if not callable(getattr(structure_registrar, "register_with_provenance", None)):
            raise UserSuppliedPackageError(
                "the canonical #256 StructureDataAnalysisArtifactRegistrar is required; "
                "a direct/parallel structure Artifact registration is not accepted"
            )
        if not isinstance(structure_handoff, Mapping):
            raise UserSuppliedPackageError("validated StructureArtifact, report and Run/target binding are required")
        if (
            structure_handoff.get("route") != "USER_SUPPLIED_STRUCTURE_IMPORT"
            or structure_handoff.get("builder_invocations") != 0
        ):
            raise UserSuppliedPackageError(
                "the canonical #250 user-supplied intake must validate and bind the structure without invoking a Builder"
            )
        structure_artifact = structure_handoff.get("artifact")
        structure_report = structure_handoff.get("validation_report")
        structure_binding = structure_handoff.get("binding")
        if not all(isinstance(x, Mapping) for x in (structure_artifact, structure_report, structure_binding)):
            raise UserSuppliedPackageError("StructureArtifact handoff is missing its artifact/report/binding record")
        custody_root_input = Path(structure_custody_root).expanduser()
        if custody_root_input.is_symlink():
            raise UserSuppliedPackageError("StructureArtifact custody root must not be a symlink")
        custody_root = custody_root_input.resolve(strict=True)
        if not custody_root.is_dir():
            raise UserSuppliedPackageError("StructureArtifact custody root must be an existing directory")
        artifact_record_path = str(structure_artifact.get("artifact_record_path") or "")
        validation_report_path = str(structure_report.get("validation_report_path") or "")
        binding_path = str(structure_binding.get("binding_path") or "")
        # Verify all three envelope references are safe files before persisting
        # the compact references into Workflow tasks for resume-time revalidation.
        _contained_file(custody_root, artifact_record_path)
        _contained_file(custody_root, validation_report_path)
        _contained_file(custody_root, binding_path)
        artifact_record_sha256 = str(structure_artifact.get("record_sha256") or "")
        validation_report_sha256 = str(structure_report.get("report_sha256") or "")
        binding_sha256 = str(structure_binding.get("binding_sha256") or "")
        if not all(_SHA256.fullmatch(value) for value in (
            artifact_record_sha256, validation_report_sha256, binding_sha256,
        )):
            raise UserSuppliedPackageError("StructureArtifact/report/binding immutable SHA-256 references are incomplete")
        expected_structure_path = str(self.manifest["structure_path"])
        expected_structure = _contained_file(self.package_path, expected_structure_path)
        expected_sha = str(next(
            item["sha256"] for item in self.manifest["files"]
            if item["path"] == expected_structure_path
        )).lower()
        if (
            structure_artifact.get("source_type") != "USER_SUPPLIED"
            or structure_artifact.get("project_id") != self.manifest["project_id"]
            or structure_artifact.get("project_run_id") != self.manifest["run_id"]
            or structure_artifact.get("target_id") != structure_target_id
            or structure_artifact.get("sha256") != expected_sha
            or structure_report.get("artifact_sha256") != expected_sha
            or sha256_file(expected_structure).lower() != expected_sha
        ):
            raise UserSuppliedPackageError(
                "canonical StructureArtifact does not identify the exact package structure and Project/Run/target"
            )

        bridge = structure_registrar.register_with_provenance(
            structure_artifact, structure_report, structure_binding,
        )
        if not isinstance(bridge, Mapping):
            raise UserSuppliedPackageError("canonical StructureArtifact bridge returned no registration result")
        object_ref = dict(bridge.get("object_ref") or {})
        if (
            set(object_ref) != {"object_type", "object_id", "schema_version", "sha256"}
            or object_ref.get("object_type") != "DataAnalysisArtifact"
            or not str(object_ref.get("object_id") or "").strip()
            or not str(object_ref.get("schema_version") or "").strip()
            or str(object_ref.get("sha256") or "").lower() != expected_sha
        ):
            raise UserSuppliedPackageError(
                "StructureArtifact bridge did not return the canonical four-field DataAnalysisArtifact ObjectRef"
            )
        provenance = dict(bridge.get("provenance") or {})
        locator = dict(bridge.get("locator") or {})
        expected_scope = {
            "project_id": self.manifest["project_id"],
            "project_run_id": self.manifest["run_id"],
            "target_id": structure_target_id,
        }
        if (
            any(provenance.get(key) != value for key, value in expected_scope.items())
            or provenance.get("source_type") != "USER_SUPPLIED"
            or provenance.get("source_sha256") != expected_sha
            or provenance.get("structure_artifact_id") != structure_artifact.get("artifact_id")
            or provenance.get("derived_structure_sha256") != structure_report.get("derived_structure_sha256")
            or provenance.get("structure_fingerprint_sha256") != structure_report.get("structure_fingerprint_sha256")
            or not _SHA256.fullmatch(str(provenance.get("validation_report_sha256") or "").lower())
            or not _SHA256.fullmatch(str(provenance.get("binding_sha256") or "").lower())
            or not _SHA256.fullmatch(str(provenance.get("derived_structure_sha256") or "").lower())
            or not _SHA256.fullmatch(str(provenance.get("structure_fingerprint_sha256") or "").lower())
            or locator.get("source_system") != "Data_analysis"
            or str(Path(str(locator.get("data_analysis_project_root") or "")).resolve()) != str(root)
        ):
            raise UserSuppliedPackageError(
                "canonical StructureArtifact ObjectRef locator/provenance differs from the confirmed package scope"
            )

        # Independently check the canonical ObjectRef against Data_analysis records;
        # the #256 registrar also performs this check before returning the reference.
        structure_id = str(object_ref["object_id"])
        structure_record = record_reader(str(root), structure_id)
        structure_registered = Path(resolver(str(root), structure_id)).resolve(strict=True)
        marker = str(structure_record.get("received_from") or "")
        marker_prefix = "pipeline-structure-artifact-bridge/1:"
        if not marker.startswith(marker_prefix):
            raise UserSuppliedPackageError("registered structure Artifact is missing canonical #256 bridge provenance")
        try:
            marker_payload = json.loads(marker[len(marker_prefix):])
        except json.JSONDecodeError as exc:
            raise UserSuppliedPackageError("registered structure Artifact has malformed #256 bridge provenance") from exc
        if (
            structure_record.get("artifact_id") != structure_id
            or structure_record.get("schema_version") != object_ref["schema_version"]
            or structure_record.get("custody_class") != "original_as_received"
            or structure_record.get("source_class") != "other"
            or structure_record.get("sha256") != expected_sha
            or marker_payload != {
                "project_id": expected_scope["project_id"],
                "project_run_id": expected_scope["project_run_id"],
                "target_id": expected_scope["target_id"],
                "source_type": "USER_SUPPLIED",
                "source_sha256": expected_sha,
                "derived_structure_sha256": provenance.get("derived_structure_sha256"),
                "structure_fingerprint_sha256": provenance.get("structure_fingerprint_sha256"),
            }
            or not structure_registered.is_file()
            or structure_registered.stat().st_size != int(structure_artifact.get("size_bytes", -1))
            or sha256_file(structure_registered).lower() != expected_sha
        ):
            raise UserSuppliedPackageError("Data_analysis canonical structure ObjectRef failed independent read-back")
        if Path(str(locator.get("resolved_path") or "")).resolve(strict=True) != structure_registered:
            raise UserSuppliedPackageError("StructureArtifact bridge locator differs from Data_analysis resolver read-back")

        registry_root = root / "registry"
        artifact_directory = registry_root / "artifacts"
        if registry_root.is_symlink() or artifact_directory.is_symlink():
            raise UserSuppliedPackageError("Data_analysis Artifact registry roots must not be symlinks")
        if artifact_directory.exists() and not artifact_directory.is_dir():
            raise UserSuppliedPackageError("Data_analysis Artifact registry path is not a directory")

        def resolve_existing_input(received_from: str, expected_sha: str, expected_size: int, relative: str):
            if not artifact_directory.exists():
                return None
            matches = []
            for record_path in sorted(artifact_directory.glob("*.json")):
                if record_path.is_symlink() or not record_path.is_file():
                    raise UserSuppliedPackageError("Data_analysis Artifact registry contains a symlink or non-regular record")
                try:
                    preliminary = json.loads(record_path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                    raise UserSuppliedPackageError(f"cannot read Data_analysis Artifact registry record {record_path.name}") from exc
                if not isinstance(preliminary, Mapping) or preliminary.get("received_from") != received_from:
                    continue
                artifact_id = record_path.stem
                record = record_reader(str(root), artifact_id)
                registered = Path(resolver(str(root), artifact_id)).resolve(strict=True)
                if (
                    record.get("artifact_id") != artifact_id
                    or record.get("custody_class") != "original_as_received"
                    or record.get("source_class") != "other"
                    or record.get("received_from") != received_from
                    or record.get("sha256") != expected_sha
                    or int(record.get("size_bytes", -1)) != expected_size
                    or not registered.is_file()
                    or registered.stat().st_size != expected_size
                    or sha256_file(registered).lower() != expected_sha
                ):
                    raise UserSuppliedPackageError(
                        f"existing Data_analysis Artifact conflicts with the immutable USER_SUPPLIED package file: {relative}"
                    )
                matches.append(artifact_id)
            if len(matches) > 1:
                raise UserSuppliedPackageError(
                    f"multiple Data_analysis Artifacts claim the same immutable USER_SUPPLIED source: {relative}"
                )
            return matches[0] if matches else None

        file_artifact_ids: dict[str, str] = {}
        for entry in self.manifest["files"]:
            relative = str(entry["path"])
            if relative == expected_structure_path:
                continue
            path = _contained_file(self.package_path, relative)
            file_sha = str(entry["sha256"]).lower()
            received_from = f"USER_SUPPLIED package {self.package_path.name}: {relative}"
            artifact_id = resolve_existing_input(
                received_from, file_sha, int(entry["size_bytes"]), relative,
            )
            if artifact_id is None:
                receipt = register_inputs(
                    str(root), str(path),
                    source_class="other",
                    received_from=received_from,
                )
                if (
                    not isinstance(receipt, Mapping)
                    or receipt.get("failures")
                    or len(receipt.get("artifact_ids") or []) != 1
                    or int(receipt.get("registered_count", 0)) != 1
                ):
                    raise UserSuppliedPackageError(
                        f"Data_analysis did not register exactly one original Artifact for {relative}"
                    )
                artifact_id = str(receipt["artifact_ids"][0])
            record = record_reader(str(root), artifact_id)
            registered = Path(resolver(str(root), artifact_id)).resolve(strict=True)
            if (
                record.get("artifact_id") != artifact_id
                or record.get("custody_class") != "original_as_received"
                or record.get("source_class") != "other"
                or record.get("sha256") != file_sha
                or record.get("received_from") != received_from
                or sha256_file(registered).lower() != file_sha
                or registered.stat().st_size != int(entry["size_bytes"])
            ):
                raise UserSuppliedPackageError(
                    f"Data_analysis original Artifact custody/SHA/size mismatch: {relative}"
                )
            file_artifact_ids[relative] = artifact_id

        expected_paths = {str(item["path"]) for item in self.manifest["files"]} - {expected_structure_path}
        if set(file_artifact_ids) != expected_paths:
            raise UserSuppliedPackageError("Data_analysis Artifact registration is incomplete for the CP2K decks/dependencies")
        return UserSuppliedArtifactRegistration(
            file_artifact_ids=file_artifact_ids,
            structure_object_ref=object_ref,
            structure_locator=locator,
            structure_provenance=provenance,
            structure_custody_root=str(custody_root),
            structure_artifact_record_path=artifact_record_path,
            structure_artifact_record_sha256=artifact_record_sha256,
            structure_validation_report_path=validation_report_path,
            structure_validation_report_sha256=validation_report_sha256,
            structure_binding_path=binding_path,
            structure_binding_sha256=binding_sha256,
        )

    def build_workflow(
        self,
        report: Mapping[str, Any],
        authorization: Mapping[str, Any],
        *,
        runtime_config: Mapping[str, Any],
        project_root: str | Path,
        artifact_registration: UserSuppliedArtifactRegistration,
    ) -> tuple[UserSuppliedWorkflowPlan, list[dict[str, Any]]]:
        self.verify_execution_authorization(authorization, runtime_config=runtime_config, report=report)
        if report.get("status") != "READY_FOR_USER_CONFIRMATION":
            raise UserSuppliedPackageError("package is not technically ready for execution")
        if not isinstance(artifact_registration, UserSuppliedArtifactRegistration):
            raise UserSuppliedPackageError("canonical USER_SUPPLIED Artifact registration result is required")
        file_artifact_ids = dict(artifact_registration.file_artifact_ids)
        structure_object_ref = dict(artifact_registration.structure_object_ref)
        structure_provenance = dict(artifact_registration.structure_provenance)
        structure_locator = dict(artifact_registration.structure_locator)
        structure_artifact_id = str(structure_object_ref.get("object_id") or "")
        expected_file_paths = {str(item["path"]) for item in self.manifest["files"]} - {self.manifest["structure_path"]}
        if set(file_artifact_ids) != expected_file_paths:
            raise UserSuppliedPackageError("canonical Artifact registration does not cover every deck/dependency file")
        if (
            set(structure_object_ref) != {"object_type", "object_id", "schema_version", "sha256"}
            or structure_object_ref.get("object_type") != "DataAnalysisArtifact"
            or not str(structure_object_ref.get("schema_version") or "").strip()
            or not structure_artifact_id
            or str(structure_object_ref.get("sha256") or "").lower() != str(report["structure"]["sha256"]).lower()
            or structure_provenance.get("project_id") != self.manifest["project_id"]
            or structure_provenance.get("project_run_id") != self.manifest["run_id"]
            or structure_provenance.get("target_id") != report.get("structure_target_id")
        ):
            raise UserSuppliedPackageError("canonical StructureArtifact ObjectRef does not match the validated user package/target")
        execution = dict(runtime_config.get("execution") or {})
        resources = dict(execution.get("resources") or {})
        backend = str(execution.get("backend") or "")
        if backend not in {"ucas", "beilong"} or not resources.get("profile"):
            raise UserSuppliedPackageError("runtime execution.backend and resources.profile are required")
        decks = list(report["cases"])
        case_dependency_roles: dict[str, dict[str, Any]] = {}
        for case in decks:
            dependencies = {str(item["path"]): dict(item) for item in case.get("dependencies", [])}
            basis_path = str(case.get("basis_file_path") or "")
            potential_path = str(case.get("potential_file_path") or "")
            basis = dependencies.get(basis_path)
            potential = dependencies.get(potential_path)
            if not basis or not potential:
                raise UserSuppliedPackageError(
                    f"case {case.get('case_id')} requires its own explicit BASIS and POTENTIAL dependencies"
                )
            case_dependency_roles[str(case["case_id"])] = {
                "basis": basis, "potential": potential,
            }
        first_roles = case_dependency_roles[str(decks[0]["case_id"])]
        # The legacy adapter constructor reads a pair of global file paths only to
        # configure CP2K_DATA_DIR presence. Actual USER_SUPPLIED deck execution uses
        # each task's own immutable dependency closure and preserves relative paths.
        method = {
            "basis_file_name": Path(first_roles["basis"]["path"]).name,
            "potential_file_name": Path(first_roles["potential"]["path"]).name,
            "dependency_scope": "PER_USER_SUPPLIED_CASE",
        }
        calculation_stages = []
        tasks = []
        selected_input_backend = str(
            execution.get("input_backend_id")
            or runtime_config.get("calculation_input_backend_id")
            or "cp2k"
        )
        selected_input_format = "cp2k_input"
        for case in decks:
            case_id = str(case["case_id"])
            op = str(case["workflow_operation"])
            deck_artifact_id = str(file_artifact_ids.get(case["deck_path"]) or "")
            if not deck_artifact_id:
                raise UserSuppliedPackageError(f"registered CP2K input Artifact ID is missing: {case['deck_path']}")
            outputs = {"cp2k_output": "cp2k.out", "slurm_stdout": "slurm-JOB_ID.out", "slurm_stderr": "slurm-JOB_ID.err"}
            if op == "cp2k.geo_opt":
                outputs["optimized_structure"] = "optimized_structure.xyz"
            elif op == "cp2k.vibrational_analysis":
                outputs["vibrational_analysis"] = str(case["vibrational_analysis_output"])
            calculation_stages.append({
                "id": case_id, "operation": op, "tool_version": report["target_cp2k_version"],
                "output_files": outputs,
            })
            dependency_artifacts = []
            for dependency in case.get("dependencies", []):
                dependency_artifact_id = str(file_artifact_ids.get(dependency["path"]) or "")
                if not dependency_artifact_id:
                    raise UserSuppliedPackageError(f"registered dependency Artifact ID is missing: {dependency['path']}")
                dependency_artifacts.append({**dict(dependency), "artifact_id": dependency_artifact_id})
            handoff = {
                "schema_version": SCHEMA_VERSION, "source_kind": SOURCE_KIND,
                "authorization_source": SOURCE_KIND,
                "package_id": self.package_path.name, "package_path": str(self.package_path),
                "package_digest": self.package_digest, "project_id": self.manifest["project_id"],
                "project_run_id": self.manifest["run_id"], "case_id": case_id,
                "structure_path": self.manifest["structure_path"], "structure_sha256": report["structure"]["sha256"],
                "structure_target_id": report["structure_target_id"],
                "structure_comparison": dict(case.get("structure_comparison") or {}),
                "structure_artifact_id": structure_artifact_id,
                "structure_source_artifact_id": structure_provenance["structure_artifact_id"],
                "structure_validation_report_sha256": structure_provenance["validation_report_sha256"],
                "structure_binding_sha256": structure_provenance["binding_sha256"],
                "structure_custody_root": artifact_registration.structure_custody_root,
                "structure_artifact_record_path": artifact_registration.structure_artifact_record_path,
                "structure_artifact_record_sha256": artifact_registration.structure_artifact_record_sha256,
                "structure_validation_report_path": artifact_registration.structure_validation_report_path,
                "structure_validation_report_sha256": artifact_registration.structure_validation_report_sha256,
                "structure_binding_path": artifact_registration.structure_binding_path,
                "structure_binding_sha256": artifact_registration.structure_binding_sha256,
                "structure_object_ref": structure_object_ref,
                "structure_locator": structure_locator,
                "structure_provenance": structure_provenance,
                "deck_path": case["deck_path"], "deck_sha256": case["deck_sha256"],
                "deck_artifact_id": deck_artifact_id,
                "dependencies": dependency_artifacts,
                "authorization_id": authorization["authorization_id"],
                "authorization_digest": authorization["authorization_digest"],
                "authorization_path": authorization.get("authorization_path"),
                "validation_report_digest": report["report_digest"],
                "validation_report_path": authorization.get("validation_report_path"),
                "runtime_config_sha256": canonical_sha256(runtime_config),
                "cp2k_version": report["target_cp2k_version"],
                "backend_id": backend, "resource_profile": resources["profile"],
                "calculation_input_backend_id": selected_input_backend,
                "calculation_input_format_id": selected_input_format,
            }
            handoff["handoff_digest"] = canonical_sha256(handoff)
            # The neutral CalculationInput is a projection of this exact deck
            # Artifact. It does not create custody, authorization or a second
            # parser; the existing USER_SUPPLIED validation report remains the
            # technical evidence source.
            from .calculation_input import calculation_input_from_user_supplied_handoff
            calculation_input = calculation_input_from_user_supplied_handoff(
                handoff,
                input_backend_id=selected_input_backend,
                format_id=selected_input_format,
                validation_status="PASS",
            )
            task_id = case_id + "-" + canonical_sha256({"package": self.package_digest, "case": case_id})[:12]
            tasks.append({
                "task_id": task_id, "stage_id": case_id, "operation": op, "dependencies": [],
                "input": {"artifact_id": structure_artifact_id, "sha256": report["structure"]["sha256"],
                          "object_ref": structure_object_ref},
                "calculation_input": calculation_input.as_dict(),
                "parameters": {"source_kind": SOURCE_KIND, "package_digest": self.package_digest,
                               "deck_sha256": case["deck_sha256"], "run_type": case["run_type"],
                               "multiplicity": case.get("multiplicity"), "charge": case.get("charge"),
                               "key_parameters": dict(case.get("key_parameters") or {})},
                "parameter_hash": canonical_sha256({"deck": case["deck_sha256"], "resources": resources,
                                                    "key_parameters": dict(case.get("key_parameters") or {})}),
                "input_hash": report["structure"]["sha256"], "tool_version": report["target_cp2k_version"],
                "backend": backend, "resources": resources, "expected_outputs": list(outputs.values()),
                "execution_input_mode": SOURCE_KIND, "user_supplied_input_handoff": handoff,
                "status": "PENDING",
            })
        plan = UserSuppliedWorkflowPlan(
            plan_id=self.package_path.name, project_root=str(Path(project_root).expanduser().resolve()),
            structure={"artifact_id": structure_artifact_id, "path": self.manifest["structure_path"],
                       "sha256": report["structure"]["sha256"], "object_ref": structure_object_ref},
            method=method, calculations=tuple(calculation_stages),
            execution={"backend": backend, "resources": resources},
            analysis={"reader_id": "cp2k-output-tools"},
            scientific_question="User-supplied CP2K calculations; scientific interpretation is not assessed by import or execution authorization.",
            metadata={"source_kind": SOURCE_KIND, "package_digest": self.package_digest,
                      "structure_target_id": report["structure_target_id"],
                      "structure_object_ref": structure_object_ref,
                      "structure_provenance": structure_provenance,
                      "package_path": str(self.package_path),
                      "authorization_digest": authorization["authorization_digest"],
                      "dependencies": [
                          {
                              "role": role,
                              "case_id": str(decks[0]["case_id"]),
                              "path": str(self.package_path / item["path"]),
                              "relative_path": item["path"],
                              "sha256": item["sha256"],
                              "artifact_id": file_artifact_ids.get(item["path"]),
                          }
                          for role, item in first_roles.items()
                      ],
                      "case_dependencies": [
                          {
                              "case_id": case_id,
                              "role": role,
                              "path": str(self.package_path / item["path"]),
                              "relative_path": item["path"],
                              "sha256": item["sha256"],
                              "artifact_id": file_artifact_ids.get(item["path"]),
                          }
                          for case_id, roles in case_dependency_roles.items()
                          for role, item in roles.items()
                      ]},
        )
        return plan, tasks


def build_real_cp2k_input_linter(
    runtime_config: Mapping[str, Any],
    project_root: str | Path,
    *,
    package_root: str | Path | None = None,
    command_runner: Any | None = None,
) -> Callable[[Path, Sequence[Path], str], Mapping[str, Any]]:
    """Build the existing local CST linter plus the backend's read-only validate_input call.

    The backend owns CP2K --version and --check execution, temporary staging and cleanup.
    Pipeline sends only an immutable package manifest and local file descriptors; it
    never creates a remote workspace, renders a script, or calls SSH/SCP itself.
    """
    from .hpc_callable import (
        BackendCallableClient, extract_supported_operations, local_file_descriptor,
        package_identity, stable_idempotency_key,
    )
    from .models import ArtifactRef, CSTTaskRequest, TaskStatus
    from .real_adapters import RealCSTAdapter
    from .runtime_config import validate_runtime_for_backend

    config = dict(runtime_config)
    from .real_workflow import _add_source_root
    _add_source_root((config.get("chem_scitoolkit") or {}).get("source_root"))
    execution = dict(config.get("execution") or {})
    backend_id = str(execution.get("backend") or "")
    resources_ref = dict(execution.get("resources") or {})
    profile_name = str(resources_ref.get("profile") or "")
    if backend_id not in {"ucas", "beilong"} or not profile_name:
        raise UserSuppliedPackageError(
            "resolved runtime configuration must contain execution.backend and execution.resources.profile"
        )
    Path(project_root).expanduser().resolve(strict=True)
    workflows = importlib.import_module("my_sci_toolkit.simulation.cp2k.dft_workflows")
    # Inert sentinels select the existing operation-based CST validation API.
    cst = RealCSTAdapter(builder_cls=object, workflows=workflows, style=object())
    cp2klint_path = shutil.which("cp2klint")
    if not cp2klint_path or not Path(cp2klint_path).is_file():
        raise UserSuppliedPackageError(
            "the existing chem-scitoolkit CP2K input validator requires cp2klint on local PATH"
        )
    linter_executable_sha = sha256_file(Path(cp2klint_path).resolve(strict=True))
    backend_config, _resource_profile = validate_runtime_for_backend(
        config, backend_id, profile_name,
    )
    if command_runner is None or callable(command_runner):
        native_runner = command_runner
    elif callable(getattr(command_runner, "run", None)):
        from types import SimpleNamespace

        def native_runner(argv, **kwargs):
            result = command_runner.run(argv, timeout=int(kwargs.get("timeout", 120)))
            return SimpleNamespace(
                returncode=int(getattr(result, "returncode", getattr(result, "exit_code", 0))),
                stdout=str(getattr(result, "stdout", "") or ""),
                stderr=str(getattr(result, "stderr", "") or ""),
            )
    else:
        raise UserSuppliedPackageError("native backend command_runner must be callable or expose run(argv, timeout=...)")
    preflight_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
    supplied_root = Path(package_root).expanduser().resolve(strict=True) if package_root is not None else None

    def lint(deck_path: Path, dependency_paths: Sequence[Path], cp2k_version: str) -> Mapping[str, Any]:
        deck = Path(deck_path).expanduser().resolve(strict=True)
        try:
            raw = deck.read_text(encoding="utf-8")
            info = _parse_cp2k_text(raw)
            if not info.get("basis_file") or not info.get("potential_file"):
                raise UserSuppliedPackageError("CP2K BASIS_SET_FILE_NAME and POTENTIAL_FILE_NAME must be explicit")
            request = CSTTaskRequest(
                task_id="user-supplied-lint-" + sha256_file(deck)[:16],
                operation="cp2k.validate_input",
                input_artifacts=(ArtifactRef(
                    artifact_id="USER-SUPPLIED-" + sha256_file(deck)[:16],
                    sha256=sha256_file(deck), format_id="cp2k_input",
                    uri=deck.as_uri(), source_system="USER_SUPPLIED",
                ),),
                parameters={"base_dir": str(deck.parent)},
            )
            outcome = cst.execute(request)
            if outcome.status != TaskStatus.SUCCEEDED:
                raise UserSuppliedPackageError(
                    "chem-scitoolkit CP2K parser/linter did not pass: " +
                    "; ".join(item.message for item in outcome.diagnostics)
                )
            # A validation result is reusable only for the exact deck and
            # dependency bytes, not merely matching basenames/version labels.
            dependency_digest_key = tuple(sorted(
                (
                    Path(dependency).name,
                    sha256_file(Path(dependency).expanduser().resolve(strict=True)),
                )
                for dependency in dependency_paths
            ))
            key = (
                str(cp2k_version), backend_id, profile_name,
                sha256_file(deck), dependency_digest_key,
            )
            if key not in preflight_cache:
                root_for_files = supplied_root
                if root_for_files is None:
                    common = Path(os.path.commonpath([str(deck), *(str(x) for x in dependency_paths)]))
                    root_for_files = (common if common.is_dir() else common.parent).resolve(strict=True)
                try:
                    deck_relative = deck.relative_to(root_for_files).as_posix()
                    deck_descriptor = local_file_descriptor(
                        deck, role="primary_input",
                        artifact_id="USER-SUPPLIED-LINT-" + sha256_file(deck)[:20],
                        format_id="cp2k_input", name=deck_relative,
                    )
                    inputs = [{
                        "artifact_id": deck_descriptor["artifact_id"],
                        "sha256": deck_descriptor["sha256"],
                        "format_id": "cp2k_input",
                        "role": "primary_input",
                        "local_path": deck_descriptor["local_path"],
                    }]
                    dependencies = []
                    seen_dependencies = set()
                    for dependency in dependency_paths:
                        source = Path(dependency).expanduser().resolve(strict=True)
                        relative = source.relative_to(root_for_files).as_posix()
                        if relative == deck_relative or relative in seen_dependencies:
                            continue
                        seen_dependencies.add(relative)
                        descriptor = local_file_descriptor(
                            source, role="dependency:" + relative, name=relative,
                        )
                        dependencies.append({
                            "reference": "sha256:" + descriptor["sha256"],
                            "sha256": descriptor["sha256"],
                            "format_id": None,
                            "role": descriptor["role"],
                            "name": descriptor["name"],
                            "local_path": descriptor["local_path"],
                        })
                except ValueError as exc:
                    raise UserSuppliedPackageError(
                        "CP2K deck/dependency is outside the immutable package root"
                    ) from exc
                package = {
                    "calculation_operation": "cp2k.validate_input",
                    "resource_profile": profile_name,
                    "inputs": inputs,
                    "dependencies": dependencies,
                    "requested_outputs": [],
                }
                package_id, package_sha = package_identity(package)
                package["package_id"] = package_id
                package["package_sha256"] = package_sha
                validation_task_id = "user-supplied-lint-" + sha256_file(deck)[:20]
                pipeline_reference = {
                    "task_id": validation_task_id,
                    "stage_id": "USER_SUPPLIED_VALIDATE_INPUT",
                }
                idempotency_key = stable_idempotency_key(backend_id, pipeline_reference, package_sha)
                invocation_id = "inv-" + uuid.uuid5(uuid.NAMESPACE_URL, idempotency_key).hex
                client = BackendCallableClient(
                    backend_id, backend_config,
                    timeout_seconds=int(backend_config.get("timeout_seconds", 120)),
                    runner=native_runner,
                )
                caps = client.invoke(
                    "capabilities", invocation_id=invocation_id + "-capabilities",
                    idempotency_key=idempotency_key, pipeline_reference=pipeline_reference,
                )
                capabilities = extract_supported_operations(caps)
                if "validate_input" not in capabilities:
                    raise UserSuppliedPackageError(
                        "selected backend callable does not advertise the required read-only validate_input capability"
                    )
                if not {"preflight", "prepare", "submit", "status", "reconcile", "collect"}.issubset(capabilities):
                    raise UserSuppliedPackageError("selected backend does not advertise the complete HPC lifecycle contract")
                preflight = client.invoke(
                    "preflight", invocation_id=invocation_id + "-preflight",
                    idempotency_key=idempotency_key, pipeline_reference=pipeline_reference,
                )
                if preflight.state != "READY":
                    raise UserSuppliedPackageError(
                        "target backend read-only preflight did not return READY: " + repr(preflight.diagnostics)
                    )
                validation = client.invoke(
                    "validate_input", invocation_id=invocation_id,
                    idempotency_key=idempotency_key, pipeline_reference=pipeline_reference,
                    package=package, package_sha256=package_sha,
                )
                if validation.state != "VALIDATED":
                    raise UserSuppliedPackageError(
                        "backend native validate_input did not return VALIDATED: " + repr(validation.diagnostics)
                    )
                validation_details = dict((validation.raw or {}).get("validation") or {})
                observed_version = str(validation_details.get("cp2k_version") or "")
                executable_path = validation_details.get("cp2k_executable_path")
                executable_sha = validation_details.get("cp2k_executable_sha256")
                check_status = validation_details.get("cp2k_check_status")
                version_evidence = str(validation_details.get("cp2k_version_evidence") or "")
                if str(cp2k_version) not in observed_version or str(cp2k_version) not in version_evidence:
                    raise UserSuppliedPackageError(
                        "backend native input validation did not prove the exact requested CP2K version"
                    )
                if not _valid_cp2k_executable_path(executable_path) or not isinstance(executable_sha, str) or not _SHA256.fullmatch(executable_sha):
                    raise UserSuppliedPackageError(
                        "backend native input validation did not bind the CP2K executable path and SHA-256"
                    )
                if check_status != "passed":
                    raise UserSuppliedPackageError(
                        "backend native CP2K --check did not return passed: " +
                        str(validation_details.get("cp2k_check_output") or "")
                    )
                preflight_cache[key] = {
                    "ready": True,
                    "remote_version_evidence": version_evidence[-2000:],
                    "cp2k_executable_path": executable_path,
                    "cp2k_executable_sha256": executable_sha,
                    "cp2k_check_status": check_status,
                    "cp2k_check_output": str(validation_details.get("cp2k_check_output") or ""),
                    "backend_interface_version": validation.backend_interface_version,
                    "backend_workflow_revision": validation.backend_workflow_revision,
                }
            remote_identity = preflight_cache[key]
            if not remote_identity.get("ready"):
                raise UserSuppliedPackageError("target CP2K version/input validation did not pass")
            return {
                "status": "passed", "exit_code": 0, "cp2k_version": str(cp2k_version),
                "tool_name": "chem-scitoolkit.cp2k.validate_cp2k_input+native-backend-validate_input",
                "tool_version": str(cst.chem_scitoolkit_version or "unknown"),
                "tool_version_source": str(cst.chem_scitoolkit_version_source or "unavailable"),
                "executable_sha256": linter_executable_sha,
                "remote_cp2k_version_evidence": remote_identity["remote_version_evidence"],
                "cp2k_executable_path": remote_identity["cp2k_executable_path"],
                "cp2k_executable_sha256": remote_identity["cp2k_executable_sha256"],
                "cp2k_check_status": remote_identity["cp2k_check_status"],
                "cp2k_check_output": remote_identity["cp2k_check_output"],
                "dependencies_checked": len(tuple(dependency_paths)),
                "backend_interface_version": remote_identity["backend_interface_version"],
                "backend_workflow_revision": remote_identity["backend_workflow_revision"],
            }
        except Exception as exc:
            return {
                "status": "failed", "exit_code": 1, "cp2k_version": "",
                "tool_name": "chem-scitoolkit.cp2k.validate_cp2k_input+native-backend-validate_input",
                "tool_version": str(cst.chem_scitoolkit_version or "unknown"),
                "tool_version_source": str(cst.chem_scitoolkit_version_source or "unavailable"),
                "executable_sha256": linter_executable_sha,
                "diagnostics": [f"{type(exc).__name__}: {exc}"],
            }

    return lint

__all__ = [
    "CP2KDeckInfo", "UserSuppliedPackage", "UserSuppliedPackageError",
    "UserSuppliedWorkflowPlan", "canonical_sha256", "sha256_file", "build_real_cp2k_input_linter",
]
