"""Immutable USER_SUPPLIED structure intake, format validation and Run/target binding.

This module preserves exact source bytes. ASE mappings and reports are derived
records; import never changes coordinates or asserts scientific validity.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any, Literal, Mapping, TypedDict

from .core import ase_structure_mapping
from .structure_plugin_registry import STRUCTURE_PLUGIN_REGISTRY

INPUT_SCHEMA_VERSION = "structure_input/1.0.0"
ARTIFACT_SCHEMA_VERSION = "structure_artifact/1.0.0"
VALIDATION_SCHEMA_VERSION = "structure_validation_report/1.0.0"
BINDING_SCHEMA_VERSION = "structure_binding/1.0.0"
_FORMATS = {"xyz": "xyz", "extxyz": "extxyz", "cif": "cif", "poscar": "vasp"}
_SUFFIXES = {"xyz": ".xyz", "extxyz": ".extxyz", "cif": ".cif", "poscar": ".poscar"}
_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA = re.compile(r"^[0-9a-fA-F]{64}$")


class StructureInputError(ValueError):
    """A structure input cannot be safely custodied, validated or bound."""


class StructureArtifact(TypedDict):
    schema_version: Literal["structure_artifact/1.0.0"]
    artifact_id: str
    source_type: Literal["USER_SUPPLIED"]
    project_id: str
    project_run_id: str
    target_id: str
    original_filename: str
    format: Literal["xyz", "extxyz", "cif", "poscar"]
    custody_path: str
    artifact_record_path: str
    size_bytes: int
    sha256: str
    imported_at_utc: str
    importer_identity: dict[str, Any]
    record_sha256: str
    intake_status: Literal["IMPORTED_BYTES_CUSTODIED"]
    format_integrity_status: Literal["PENDING_VALIDATION"]
    scientific_validity_status: Literal["NOT_ASSESSED"]
    owner_approval_status: Literal["NOT_REQUESTED"]


@dataclass(frozen=True)
class StructureInput:
    source_path: str
    project_id: str
    project_run_id: str
    target_id: str
    expected_sha256: str | None = None
    format: str | None = None
    original_filename: str | None = None
    imported_by: str | None = None
    source_type: str = "USER_SUPPLIED"
    schema_version: str = INPUT_SCHEMA_VERSION
    # Keep the original positional constructor stable: new optional metadata
    # follows the legacy source_type/schema_version parameters.
    model_family: str | None = None
    periodicity: str | None = None
    requested_calculation_operations: tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "StructureInput":
        if not isinstance(value, Mapping):
            raise StructureInputError("StructureInput must be a mapping")
        source = value.get("source_path", value.get("path"))
        if not isinstance(source, str) or not source.strip():
            raise StructureInputError("source_path is required")
        if value.get("source_type", "USER_SUPPLIED") != "USER_SUPPLIED":
            raise StructureInputError("only source_type=USER_SUPPLIED is accepted")
        if value.get("schema_version", INPUT_SCHEMA_VERSION) != INPUT_SCHEMA_VERSION:
            raise StructureInputError("unsupported StructureInput schema version")
        for key in ("project_id", "project_run_id", "target_id"):
            _identifier(value.get(key), key)
        expected = value.get("expected_sha256")
        if expected is not None and not _SHA.fullmatch(str(expected)):
            raise StructureInputError("expected_sha256 must be a 64-character hexadecimal SHA-256")
        fmt = _format(value["format"]) if value.get("format") else None
        name = value.get("original_filename")
        if name is not None and (not isinstance(name, str) or not name.strip()
                                 or "/" in name or "\\" in name):
            raise StructureInputError("original_filename must be a basename")
        actor = value.get("imported_by")
        if actor is not None and not isinstance(actor, str):
            raise StructureInputError("imported_by must be a string when supplied")
        family = value.get("model_family")
        if family is not None:
            family = str(family).strip().upper().replace("-", "_")
            if family not in {"MOLECULE", "FINITE_CLUSTER", "COORDINATION_COMPLEX",
                              "USER_SUPPLIED_STRUCTURE", "PERIODIC_SLAB", "PERIODIC_BULK"}:
                raise StructureInputError("model_family is not a registered structure family")
        periodicity = value.get("periodicity")
        if periodicity is not None:
            periodicity = str(periodicity).strip().upper()
            if periodicity not in {"NONE", "PERIODIC", "PARTIAL"}:
                raise StructureInputError("periodicity must be NONE, PERIODIC or PARTIAL")
        raw_operations = value.get("requested_calculation_operations") or ()
        allowed_operations = {"orca.sp", "orca.opt", "orca.freq",
                              "lammps.minimize", "lammps.nvt", "lammps.npt"}
        if not isinstance(raw_operations, (list, tuple)):
            raise StructureInputError("requested_calculation_operations must be a list")
        operations = tuple(sorted(set(str(item).strip() for item in raw_operations)))
        if any(item not in allowed_operations for item in operations):
            raise StructureInputError("requested_calculation_operations contains an unknown ORCA/LAMMPS operation")
        return cls(
            source_path=source,
            project_id=str(value["project_id"]),
            project_run_id=str(value["project_run_id"]),
            target_id=str(value["target_id"]),
            expected_sha256=str(expected).lower() if expected else None,
            format=fmt,
            original_filename=name or None,
            imported_by=actor,
            source_type="USER_SUPPLIED",
            schema_version=INPUT_SCHEMA_VERSION,
            model_family=family,
            periodicity=periodicity,
            requested_calculation_operations=operations,
        )


def _identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _TOKEN.fullmatch(value):
        raise StructureInputError(f"{name} must be a safe non-empty identifier")
    return value


def _format(value: Any) -> str:
    token = str(value or "").strip().casefold()
    if token == "vasp":
        token = "poscar"
    if token not in _FORMATS:
        raise StructureInputError(f"unsupported structure format {value!r}; supported: {sorted(_FORMATS)}")
    return token


def _detect_format(path: Path, filename: str, requested: str | None) -> str:
    if requested:
        return _format(requested)
    name = filename.casefold()
    suffix = Path(name).suffix
    if suffix == ".extxyz":
        return "extxyz"
    if suffix == ".cif":
        return "cif"
    if suffix in {".vasp", ".poscar"} or name in {"poscar", "contcar"}:
        return "poscar"
    if suffix == ".xyz":
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError) as exc:
            raise StructureInputError(f"XYZ must be readable UTF-8 text: {exc}") from exc
        header = lines[1].casefold() if len(lines) > 1 else ""
        return "extxyz" if any(x in header for x in ("lattice=", "properties=", "pbc=")) else "xyz"
    raise StructureInputError(f"cannot determine structure format from filename {filename!r}; specify format explicitly")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _pretty(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _record_digest(record: Mapping[str, Any], field: str) -> str:
    return _digest({key: value for key, value in record.items() if key != field})


def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _mkdir(root: Path, parts: tuple[str, ...]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    base = root.resolve(strict=True)
    current = base
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise StructureInputError("custody path cannot traverse symlinks")
        if current.exists() and not current.is_dir():
            raise StructureInputError("custody path component is not a directory")
        current.mkdir(exist_ok=True)
    return current


def _custody_path(root: str | Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise StructureInputError("custody path must be a POSIX-relative path")
    pure = PurePosixPath(relative)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise StructureInputError("custody path contains an unsafe component")
    base = Path(root).expanduser().resolve(strict=True)
    current = base
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            raise StructureInputError("custody path cannot traverse symlinks")
    if not current.resolve(strict=False).is_relative_to(base):
        raise StructureInputError("custody path resolves outside custody root")
    return current


def _write_once(path: Path, payload: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise StructureInputError("refusing to write through symlink")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        existing = path.read_bytes()
        if existing != payload:
            raise StructureInputError(f"immutable record already exists with different content: {path.name}")
        return hashlib.sha256(existing).hexdigest()
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return hashlib.sha256(payload).hexdigest()


def _load_record(artifact: Mapping[str, Any], custody_root: str | Path) -> dict[str, Any]:
    path = _custody_path(custody_root, str(artifact.get("artifact_record_path") or ""))
    if not path.is_file():
        raise StructureInputError("custodied StructureArtifact record is missing")
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise StructureInputError("custodied StructureArtifact record is unreadable") from exc
    if stored != dict(artifact):
        raise StructureInputError("StructureArtifact differs from immutable custodied record")
    if stored.get("record_sha256") != _record_digest(stored, "record_sha256"):
        raise StructureInputError("StructureArtifact record SHA-256 mismatch")
    return stored


def import_user_supplied_structure(
    structure_input: Mapping[str, Any] | StructureInput, *, custody_root: str | Path,
) -> StructureArtifact:
    """Copy exact original bytes to immutable Run-scoped custody; do not parse or alter them."""
    request = (StructureInput.from_mapping(asdict(structure_input))
               if isinstance(structure_input, StructureInput)
               else StructureInput.from_mapping(structure_input))
    source = Path(request.source_path).expanduser().resolve(strict=True)
    if not source.is_file():
        raise StructureInputError("source_path must resolve to a regular file")
    filename = request.original_filename or source.name
    if "/" in filename or "\\" in filename or not filename:
        raise StructureInputError("original_filename must be a basename")
    fmt = _detect_format(source, filename, request.format)
    STRUCTURE_PLUGIN_REGISTRY.importer_for(fmt)
    raw = source.read_bytes()
    raw_sha = hashlib.sha256(raw).hexdigest()
    if request.expected_sha256 and raw_sha != request.expected_sha256:
        raise StructureInputError("expected_sha256 does not match exact source bytes")
    identity = {
        "project_id": request.project_id, "project_run_id": request.project_run_id,
        "target_id": request.target_id, "filename": filename, "format": fmt, "sha256": raw_sha,
        "model_family": request.model_family, "periodicity": request.periodicity,
        "requested_calculation_operations": list(request.requested_calculation_operations),
    }
    artifact_id = "STR-" + _digest(identity)[:24]
    relative_dir = PurePosixPath(request.project_id, request.project_run_id, "structure_inputs", artifact_id)
    directory = _mkdir(Path(custody_root).expanduser(), tuple(relative_dir.parts))
    raw_name = "original" + _SUFFIXES[fmt]
    raw_rel = (relative_dir / raw_name).as_posix()
    record_rel = (relative_dir / "structure_artifact.json").as_posix()
    raw_path, record_path = directory / raw_name, directory / "structure_artifact.json"
    if record_path.exists():
        existing = json.loads(record_path.read_text(encoding="utf-8"))
        _load_record(existing, custody_root)
        stored_raw = _custody_path(custody_root, raw_rel)
        if (existing.get("artifact_id") != artifact_id or existing.get("sha256") != raw_sha
                or not stored_raw.is_file() or _file_digest(stored_raw) != raw_sha):
            raise StructureInputError("existing immutable StructureArtifact conflicts with source bytes")
        return existing  # type: ignore[return-value]
    _write_once(raw_path, raw)
    artifact: dict[str, Any] = {
        "schema_version": ARTIFACT_SCHEMA_VERSION, "artifact_id": artifact_id,
        "source_type": "USER_SUPPLIED", "project_id": request.project_id,
        "project_run_id": request.project_run_id, "target_id": request.target_id,
        "original_filename": filename, "format": fmt, "custody_path": raw_rel,
        "artifact_record_path": record_rel, "size_bytes": len(raw), "sha256": raw_sha,
        "imported_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "importer_identity": {
            "value": request.imported_by,
            "trust_status": "UNVERIFIED_CALLER_ASSERTION" if request.imported_by else "NOT_PROVIDED"
        },
        "intake_status": "IMPORTED_BYTES_CUSTODIED",
        "format_integrity_status": "PENDING_VALIDATION",
        "scientific_validity_status": "NOT_ASSESSED",
        "owner_approval_status": "NOT_REQUESTED"
    }
    if request.model_family is not None:
        artifact["model_family"] = request.model_family
    if request.periodicity is not None:
        artifact["periodicity"] = request.periodicity
    if request.requested_calculation_operations:
        artifact["compatible_calculation_operations"] = list(request.requested_calculation_operations)
    artifact["record_sha256"] = _record_digest(artifact, "record_sha256")
    _write_once(record_path, _pretty(artifact))
    return artifact  # type: ignore[return-value]


def _parse_structure(path: Path, fmt: str):
    STRUCTURE_PLUGIN_REGISTRY.importer_for(fmt)
    try:
        from ase.io import read
    except ImportError as exc:
        raise StructureInputError("ASE is required to parse user-supplied structures") from exc
    try:
        parsed = read(str(path), index=":", format=_FORMATS[fmt])
    except Exception as exc:
        raise StructureInputError(f"ASE could not parse {fmt}: {type(exc).__name__}: {exc}") from exc
    frames = parsed if isinstance(parsed, (list, tuple)) else [parsed]
    if len(frames) != 1:
        raise StructureInputError(f"one StructureInput must contain exactly one structure; parser returned {len(frames)} frames")
    return frames[0]


def _structure_facts(atoms: Any) -> dict[str, Any]:
    try:
        import numpy as np
    except ImportError as exc:
        raise StructureInputError("NumPy is required for structural integrity checks") from exc
    symbols = list(atoms.get_chemical_symbols())
    if not symbols or len(symbols) != len(atoms) or any(not isinstance(x, str) or not x for x in symbols):
        raise StructureInputError("structure must contain at least one valid element")
    positions = np.asarray(atoms.get_positions(), dtype=float)
    cell = np.asarray(atoms.cell.array, dtype=float)
    pbc = np.asarray(atoms.pbc, dtype=bool)
    if positions.shape != (len(atoms), 3) or not np.isfinite(positions).all():
        raise StructureInputError("coordinates must be finite Nx3 values")
    if cell.shape != (3, 3) or not np.isfinite(cell).all():
        raise StructureInputError("cell must be a finite 3x3 matrix")
    if pbc.shape != (3,):
        raise StructureInputError("PBC must contain exactly three axes")
    periodic = cell[pbc]
    if len(periodic) and np.linalg.matrix_rank(periodic) != len(periodic):
        raise StructureInputError("periodic cell vectors are zero, singular or linearly dependent")
    composition: dict[str, int] = {}
    for symbol in symbols:
        composition[symbol] = composition.get(symbol, 0) + 1
    return {"atom_count": len(atoms), "species": symbols,
            "composition": dict(sorted(composition.items())),
            "positions_angstrom": positions.tolist(), "cell_angstrom": cell.tolist(),
            "periodic_boundary_conditions": pbc.tolist()}


def validate_structure_artifact(
    artifact: Mapping[str, Any], *, custody_root: str | Path,
    expected_project_id: str, expected_project_run_id: str, expected_target_id: str,
) -> dict[str, Any]:
    """Reopen exact custodied bytes and create technical-only derived mapping/report."""
    stored = _load_record(artifact, custody_root)
    expected = {"project_id": _identifier(expected_project_id, "expected_project_id"),
                "project_run_id": _identifier(expected_project_run_id, "expected_project_run_id"),
                "target_id": _identifier(expected_target_id, "expected_target_id")}
    if any(stored.get(key) != value for key, value in expected.items()):
        raise StructureInputError("StructureArtifact belongs to a different Project, Run or target")
    raw = _custody_path(custody_root, stored["custody_path"])
    if raw.is_symlink() or not raw.is_file():
        raise StructureInputError("custodied structure bytes are missing or changed")
    if _file_digest(raw) != stored["sha256"]:
        raise StructureInputError("custodied structure bytes failed SHA-256 verification")
    if raw.stat().st_size != stored["size_bytes"]:
        raise StructureInputError("custodied structure byte size differs from the immutable record")
    atoms = _parse_structure(raw, stored["format"])
    facts = _structure_facts(atoms)
    source = {"source_type": "USER_SUPPLIED", "artifact_id": stored["artifact_id"],
              "sha256": stored["sha256"], "custody_path": stored["custody_path"],
              "format": stored["format"]}
    actual_periodicity = (
        "PERIODIC" if all(bool(flag) for flag in atoms.pbc)
        else "PARTIAL" if any(bool(flag) for flag in atoms.pbc) else "NONE"
    )
    declared_periodicity = stored.get("periodicity")
    if declared_periodicity is not None and declared_periodicity != actual_periodicity:
        raise StructureInputError(
            f"declared periodicity {declared_periodicity!r} conflicts with imported coordinates {actual_periodicity!r}"
        )
    model_family = str(stored.get("model_family") or "USER_SUPPLIED_STRUCTURE")
    if model_family in {"MOLECULE", "FINITE_CLUSTER", "COORDINATION_COMPLEX"} and actual_periodicity != "NONE":
        raise StructureInputError(f"model_family {model_family!r} requires a non-periodic structure")
    if model_family in {"PERIODIC_SLAB", "PERIODIC_BULK"} and actual_periodicity == "NONE":
        raise StructureInputError(f"model_family {model_family!r} requires periodic coordinates")
    from .operation_policy import (
        compatible_calculation_operations, validate_calculation_operation_compatibility,
    )
    compatible = compatible_calculation_operations(model_family, periodicity=actual_periodicity)
    requested = stored.get("compatible_calculation_operations") or []
    if requested:
        validate_calculation_operation_compatibility(
            model_family, requested, periodicity=actual_periodicity,
        )
        compatible = [item for item in compatible if item in set(requested)]
    mapping = ase_structure_mapping(
        atoms, structure_type="user_supplied", source=source,
        metadata={**expected, "scientific_validity_status": "NOT_ASSESSED",
                  "model_family": model_family, "periodicity": actual_periodicity},
    )
    mapping["model_family"] = model_family
    mapping["periodicity"] = actual_periodicity
    mapping["compatible_calculation_operations"] = compatible
    fingerprint_data = {key: mapping.get(key) for key in (
        "species", "positions_angstrom", "cell_angstrom", "periodic_boundary_conditions", "arrays", "constraints"
    )}
    fingerprint_data["coordinate_unit"] = "angstrom"
    fingerprint = _digest(fingerprint_data)
    mapping["structure_fingerprint_sha256"] = fingerprint
    relative_dir = PurePosixPath(stored["custody_path"]).parent / "derived"
    directory = _mkdir(Path(custody_root).expanduser(), tuple(relative_dir.parts))
    mapping_rel = (relative_dir / "structure_mapping.json").as_posix()
    mapping_sha = _write_once(directory / "structure_mapping.json", _pretty(mapping))
    report: dict[str, Any] = {
        "schema_version": VALIDATION_SCHEMA_VERSION,
        "report_id": "SVR-" + _digest({"artifact_id": stored["artifact_id"], "sha": stored["sha256"], "fingerprint": fingerprint})[:24],
        "status": "PASS", "validation_scope": "FORMAT_AND_STRUCTURE_INTEGRITY_ONLY",
        **expected, "artifact_id": stored["artifact_id"], "artifact_sha256": stored["sha256"],
        "format": stored["format"], "format_integrity_status": "PASS",
        "technical_structure_status": "PARSED_AND_VALIDATED",
        "checks": [{"check_id": name, "status": "PASS"} for name in (
            "exact_raw_sha256", "single_structure_parsed", "nonzero_atom_count",
            "valid_element_symbols", "finite_cartesian_coordinates", "cell_and_pbc_consistent"
        )],
        **facts, "structure_fingerprint_sha256": fingerprint,
        "derived_structure_path": mapping_rel, "derived_structure_sha256": mapping_sha,
        "structure_mapping": mapping, "scientific_validity_status": "NOT_ASSESSED",
        "owner_approval_status": "NOT_REQUESTED", "builder_invocations": 0
    }
    report_rel = (relative_dir / (report["report_id"] + ".json")).as_posix()
    report["validation_report_path"] = report_rel
    report["report_sha256"] = _record_digest(report, "report_sha256")
    _write_once(directory / (report["report_id"] + ".json"), _pretty(report))
    return report


def bind_user_supplied_structure(
    artifact: Mapping[str, Any], validation_report: Mapping[str, Any], *,
    custody_root: str | Path, project_id: str, project_run_id: str, target_id: str,
) -> dict[str, Any]:
    """Create immutable binding to the exact Project / Run / target after validation."""
    stored = _load_record(artifact, custody_root)
    expected = {"project_id": _identifier(project_id, "project_id"),
                "project_run_id": _identifier(project_run_id, "project_run_id"),
                "target_id": _identifier(target_id, "target_id")}
    if any(stored.get(key) != value for key, value in expected.items()):
        raise StructureInputError("cannot bind across Project, Run or target")
    raw = _custody_path(custody_root, stored["custody_path"])
    if raw.is_symlink() or not raw.is_file() or _file_digest(raw) != stored["sha256"]:
        raise StructureInputError("source structure changed after validation")
    report = dict(validation_report)
    if report.get("status") != "PASS" or report.get("schema_version") != VALIDATION_SCHEMA_VERSION:
        raise StructureInputError("a passing versioned structure validation report is required")
    if report.get("report_sha256") != _record_digest(report, "report_sha256"):
        raise StructureInputError("validation report digest mismatch")
    if any(report.get(key) != value for key, value in expected.items()):
        raise StructureInputError("validation report belongs to a different Project, Run or target")
    if report.get("artifact_id") != stored["artifact_id"] or report.get("artifact_sha256") != stored["sha256"]:
        raise StructureInputError("validation report does not identify this exact StructureArtifact")
    mapping_path = _custody_path(custody_root, report["derived_structure_path"])
    if not mapping_path.is_file() or _file_digest(mapping_path) != report["derived_structure_sha256"]:
        raise StructureInputError("derived structure mapping missing or tampered")
    if json.loads(mapping_path.read_text(encoding="utf-8")) != report["structure_mapping"]:
        raise StructureInputError("derived structure mapping differs from validation report")
    report_path = _custody_path(custody_root, report["validation_report_path"])
    if not report_path.is_file() or json.loads(report_path.read_text(encoding="utf-8")) != report:
        raise StructureInputError("custodied validation report missing or tampered")
    body: dict[str, Any] = {
        "schema_version": BINDING_SCHEMA_VERSION,
        "binding_id": "STB-" + _digest({**expected, "artifact_id": stored["artifact_id"],
                                         "sha": stored["sha256"], "report_sha": report["report_sha256"]})[:24],
        "source_type": "USER_SUPPLIED", **expected,
        "artifact_id": stored["artifact_id"], "artifact_sha256": stored["sha256"],
        "validation_report_id": report["report_id"], "validation_report_sha256": report["report_sha256"],
        "structure_fingerprint_sha256": report["structure_fingerprint_sha256"],
        "derived_structure_path": report["derived_structure_path"],
        "derived_structure_sha256": report["derived_structure_sha256"],
        "binding_status": "BOUND_TO_EXACT_RUN_TARGET",
        "scientific_validity_status": "NOT_ASSESSED", "owner_approval_status": "NOT_REQUESTED"
    }
    relative = PurePosixPath(expected["project_id"], expected["project_run_id"],
                             "structure_bindings", expected["target_id"], body["binding_id"] + ".json")
    directory = _mkdir(Path(custody_root).expanduser(), tuple(relative.parts[:-1]))
    body["binding_path"] = relative.as_posix()
    body["binding_sha256"] = _record_digest(body, "binding_sha256")
    _write_once(directory / relative.name, _pretty(body))
    return body


def intake_validate_and_bind_structure(
    structure_input: Mapping[str, Any] | StructureInput, *, custody_root: str | Path,
) -> dict[str, Any]:
    """Existing user structure takes import → validate → bind and never invokes a Builder."""
    request = (StructureInput.from_mapping(asdict(structure_input))
               if isinstance(structure_input, StructureInput)
               else StructureInput.from_mapping(structure_input))
    artifact = import_user_supplied_structure(request, custody_root=custody_root)
    report = validate_structure_artifact(
        artifact, custody_root=custody_root, expected_project_id=request.project_id,
        expected_project_run_id=request.project_run_id, expected_target_id=request.target_id
    )
    binding = bind_user_supplied_structure(
        artifact, report, custody_root=custody_root, project_id=request.project_id,
        project_run_id=request.project_run_id, target_id=request.target_id
    )
    return {"route": "USER_SUPPLIED_STRUCTURE_IMPORT", "artifact": artifact,
            "validation_report": report, "binding": binding, "builder_invocations": 0}


__all__ = ["StructureInput", "StructureArtifact", "StructureInputError",
           "import_user_supplied_structure", "validate_structure_artifact",
           "bind_user_supplied_structure", "intake_validate_and_bind_structure"]
