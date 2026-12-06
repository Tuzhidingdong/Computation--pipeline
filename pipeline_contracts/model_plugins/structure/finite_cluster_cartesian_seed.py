"""Source-backed Cartesian finite-cluster structure replay.

This adapter accepts only explicit element symbols and Cartesian coordinates
whose EvidenceRefs are pinned to the current Project/Run/target. It does not
generate missing coordinates, infer atom identities or approve a structure.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping

from ase import Atoms
from ase.data import atomic_numbers
from ase.io import read, write


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _file_sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _valid_sha(value: Any) -> bool:
    return (
        isinstance(value, str) and len(value) == 64
        and all(char in "0123456789abcdef" for char in value.lower())
    )


def _validate_binding(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("project_run_binding is required")
    required = (
        "project_id", "project_run_id", "target_id", "manifest_sha256",
        "structure_inventory_sha256", "structure_selection_sha256",
    )
    missing = [key for key in required if not str(value.get(key) or "").strip()]
    if missing:
        raise ValueError(f"project_run_binding is missing required fields: {missing}")
    for key in required[3:]:
        if not _valid_sha(value.get(key)):
            raise ValueError(f"project_run_binding.{key} must be a 64-character SHA-256")
    return {key: value[key] for key in required}


def _validate_evidence_refs(value: Any, binding: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise ValueError("source_evidence_refs must contain at least one same-Run EvidenceRef")
    refs = []
    seen = set()
    for index, raw in enumerate(value):
        if not isinstance(raw, Mapping):
            raise ValueError(f"source_evidence_refs[{index}] must be a mapping")
        row = dict(raw)
        evidence_id = row.get("evidence_id")
        source_sha = row.get("source_sha256")
        locator = row.get("locator")
        if not isinstance(evidence_id, str) or not evidence_id.strip() or evidence_id in seen:
            raise ValueError(f"source_evidence_refs[{index}].evidence_id must be unique and non-empty")
        if not _valid_sha(source_sha):
            raise ValueError(f"source_evidence_refs[{index}].source_sha256 must be a 64-character SHA-256")
        if not isinstance(locator, Mapping) or not str(locator.get("kind") or "").strip() or locator.get("value") in (None, ""):
            raise ValueError(f"source_evidence_refs[{index}].locator must be explicit")
        if row.get("project_id") not in (None, binding["project_id"]):
            raise ValueError(f"source_evidence_refs[{index}] belongs to a different Project")
        if row.get("project_run_id") not in (None, binding["project_run_id"]):
            raise ValueError(f"source_evidence_refs[{index}] belongs to a different Project Run")
        if row.get("target_id") not in (None, binding["target_id"]):
            raise ValueError(f"source_evidence_refs[{index}] belongs to a different target")
        seen.add(evidence_id)
        refs.append(row)
    return refs


def _validate_geometry(request: Mapping[str, Any]) -> tuple[list[str], list[list[float]], dict[str, int]]:
    raw_symbols = request.get("elements")
    raw_positions = request.get("positions")
    composition = request.get("composition")
    if not isinstance(raw_symbols, list) or not raw_symbols:
        raise ValueError("elements must be a non-empty list of ASE chemical symbols")
    if not isinstance(raw_positions, list) or len(raw_positions) != len(raw_symbols):
        raise ValueError("positions must contain one Cartesian coordinate triplet per element")
    symbols = []
    positions = []
    for index, symbol in enumerate(raw_symbols):
        if not isinstance(symbol, str) or symbol not in atomic_numbers or atomic_numbers[symbol] <= 0:
            raise ValueError(f"elements[{index}] is not a valid ASE chemical symbol")
        symbols.append(symbol)
        point = raw_positions[index]
        if not isinstance(point, (list, tuple)) or len(point) != 3:
            raise ValueError(f"positions[{index}] must be an XYZ triplet")
        xyz = []
        for coordinate in point:
            if isinstance(coordinate, bool) or not isinstance(coordinate, (int, float)) or not math.isfinite(float(coordinate)):
                raise ValueError(f"positions[{index}] must contain finite numeric coordinates")
            xyz.append(float(coordinate))
        positions.append(xyz)
    observed: dict[str, int] = {}
    for symbol in symbols:
        observed[symbol] = observed.get(symbol, 0) + 1
    if not isinstance(composition, Mapping) or not composition:
        raise ValueError("composition must be an explicit element-count mapping")
    expected = {}
    for symbol, count in composition.items():
        if symbol not in atomic_numbers or isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError("composition must contain valid ASE symbols and positive integer counts")
        expected[str(symbol)] = count
    if observed != expected:
        raise ValueError(f"coordinate element composition {observed} does not match explicit composition {expected}")
    if len(set(symbols)) != len(expected):
        raise ValueError("composition read-back contains an inconsistent element set")
    return symbols, positions, dict(sorted(expected.items()))


def build_source_backed_cartesian_cluster(
    request: Mapping[str, Any],
    *,
    output_path: str | Path,
) -> dict[str, Any]:
    """Write exact source-backed finite-cluster coordinates with independent read-back."""
    if not isinstance(request, Mapping):
        raise TypeError("request must be a mapping")
    binding = _validate_binding(request.get("project_run_binding"))
    evidence_refs = _validate_evidence_refs(request.get("source_evidence_refs"), binding)
    coordinate_ref_ids = request.get("coordinate_evidence_ids")
    if (
        not isinstance(coordinate_ref_ids, list) or not coordinate_ref_ids
        or any(not isinstance(item, str) for item in coordinate_ref_ids)
        or not set(coordinate_ref_ids).issubset({row["evidence_id"] for row in evidence_refs})
    ):
        raise ValueError("coordinate_evidence_ids must point to exact EvidenceRefs in the same Project Run")
    symbols, positions, composition = _validate_geometry(request)
    coordinate_sha = _sha({"elements": symbols, "positions": positions})
    declared_coordinate_sha = request.get("coordinates_sha256")
    if not _valid_sha(declared_coordinate_sha) or declared_coordinate_sha.lower() != coordinate_sha:
        raise ValueError("coordinates_sha256 does not match the exact supplied elements/positions payload")
    vacuum = request.get("vacuum_padding_per_side_angstrom")
    if isinstance(vacuum, bool) or not isinstance(vacuum, (int, float)) or not math.isfinite(float(vacuum)) or float(vacuum) < 0:
        raise ValueError("vacuum_padding_per_side_angstrom must be explicit, finite and non-negative")

    target = Path(output_path).expanduser().resolve()
    temporary = target.with_name(f".{target.name}.source-backed-writing")
    if target.exists() or temporary.exists():
        raise FileExistsError("refusing to overwrite an existing source-backed structure output")
    target.parent.mkdir(parents=True, exist_ok=True)

    atoms = Atoms(symbols=symbols, positions=positions)
    atoms.set_pbc(False)
    atoms.center(vacuum=float(vacuum))
    atoms.info["pipeline_source_backed_finite_cluster"] = json.dumps({
        "schema_version": "source-backed-finite-cluster/1.0.0",
        "project_run_binding": binding,
        "source_evidence_refs": evidence_refs,
        "coordinate_evidence_ids": coordinate_ref_ids,
        "coordinates_sha256": coordinate_sha,
        "composition": composition,
        "atom_count": len(symbols),
        "scientific_approval": False,
        "coordinates_generated": False,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    try:
        # Unicode provenance (e.g. Chinese locator text) must survive native
        # Windows locales where the default codec is cp1252; use explicit UTF-8.
        with temporary.open("w", encoding="utf-8", newline="") as stream:
            write(stream, atoms, format="extxyz")
        with temporary.open("r", encoding="utf-8") as stream:
            readback = read(stream, format="extxyz")
        if (
            readback.get_chemical_symbols() != symbols
            or readback.pbc.tolist() != [False, False, False]
            or len(readback) != len(symbols)
            or not all(math.isfinite(float(value)) for row in readback.get_positions() for value in row)
        ):
            raise ValueError("extxyz read-back failed exact atom/composition/PBC/coordinate validation")
        if not __import__("numpy").allclose(readback.get_positions(), atoms.get_positions(), atol=1e-8, rtol=0.0):
            raise ValueError("extxyz read-back changed source-backed Cartesian coordinates")
        temporary.replace(target)
        digest = _file_sha(target)
        return {
            "status": "STRUCTURE_BUILT_FOR_REVIEW",
            "artifact": {
                "path": str(target), "format": "extxyz", "sha256": digest,
                "size_bytes": target.stat().st_size,
            },
            "validation": {
                "status": "PASS", "readback": "PASS",
                "composition": composition, "atom_count": len(symbols),
                "pbc": [False, False, False], "coordinates_sha256": coordinate_sha,
            },
            "provenance": {
                "project_run_binding": binding,
                "source_evidence_refs": evidence_refs,
                "coordinate_evidence_ids": list(coordinate_ref_ids),
                "coordinates_generated": False,
                "scientific_approval": False,
                "output_sha256": digest,
            },
        }
    except Exception:
        temporary.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise


__all__ = ["build_source_backed_cartesian_cluster"]
