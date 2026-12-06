from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
from ase.io import read

from pipeline_contracts.model_plugins.structure.finite_cluster_cartesian_seed import (
    build_source_backed_cartesian_cluster,
)


def _evidence(evidence_id: str, token: str, binding: dict) -> dict:
    return {
        "evidence_id": evidence_id,
        "source_type": "SYNTHETIC_TEST",
        "source_uri": f"synthetic://generic-finite-cluster/{evidence_id}",
        "source_sha256": token * 64,
        "locator": {"kind": "fixture", "value": evidence_id},
        "project_id": binding["project_id"],
        "project_run_id": binding["project_run_id"],
        "target_id": binding["target_id"],
    }


def _request() -> dict:
    binding = {
        "project_id": "SYNTHETIC_GENERIC_PROJECT",
        "project_run_id": "SYNTHETIC_GENERIC_RUN",
        "target_id": "SYNTHETIC_GENERIC_ALLOY_TARGET",
        "manifest_sha256": "1" * 64,
        "structure_inventory_sha256": "2" * 64,
        "structure_selection_sha256": "3" * 64,
    }
    symbols = ["Au", "Au", "Pt", "Pt"]
    positions = [
        [0.0, 0.0, 0.0],
        [2.8, 0.0, 0.0],
        [0.0, 2.8, 0.0],
        [0.0, 0.0, 2.8],
    ]
    refs = [
        _evidence("SYNTHETIC_COORDINATES", "a", binding),
        _evidence("SYNTHETIC_COMPOSITION", "b", binding),
    ]
    from pipeline_contracts.model_plugins.structure.finite_cluster_cartesian_seed import _sha

    return {
        "project_run_binding": binding,
        "elements": symbols,
        "positions": positions,
        "composition": {"Au": 2, "Pt": 2},
        "coordinates_sha256": _sha({"elements": symbols, "positions": positions}),
        "coordinate_evidence_ids": ["SYNTHETIC_COORDINATES"],
        "source_evidence_refs": refs,
        "vacuum_padding_per_side_angstrom": 8.0,
    }


def test_generic_source_backed_cartesian_builder_replays_multielement_coordinates(tmp_path: Path):
    request = _request()
    result = build_source_backed_cartesian_cluster(
        request, output_path=tmp_path / "generic-source-backed.extxyz",
    )
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW"
    path = Path(result["artifact"]["path"])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == result["artifact"]["sha256"]
    atoms = read(path, format="extxyz")
    assert atoms.get_chemical_symbols() == request["elements"]
    assert atoms.pbc.tolist() == [False, False, False]
    assert np.isfinite(atoms.get_positions()).all()
    assert result["validation"]["composition"] == {"Au": 2, "Pt": 2}
    assert result["provenance"]["coordinates_generated"] is False
    assert result["provenance"]["project_run_binding"] == request["project_run_binding"]


def test_generic_source_backed_builder_blocks_coordinate_hash_tampering(tmp_path: Path):
    request = _request()
    request["positions"][0][0] += 0.1
    try:
        build_source_backed_cartesian_cluster(
            request, output_path=tmp_path / "must-not-exist.extxyz",
        )
    except ValueError as exc:
        assert "coordinates_sha256" in str(exc)
    else:
        raise AssertionError("tampered coordinate bytes must fail closed")
    assert not (tmp_path / "must-not-exist.extxyz").exists()


def test_generic_source_backed_builder_requires_coordinate_evidence_and_exact_run_binding(tmp_path: Path):
    request = _request()
    request["coordinate_evidence_ids"] = ["SYNTHETIC_UNRECORDED"]
    try:
        build_source_backed_cartesian_cluster(
            request, output_path=tmp_path / "missing-evidence.extxyz",
        )
    except ValueError as exc:
        assert "coordinate_evidence_ids" in str(exc)
    else:
        raise AssertionError("missing source coordinate evidence must fail closed")
    assert not (tmp_path / "missing-evidence.extxyz").exists()

    request = _request()
    request["project_run_binding"]["target_id"] = "OTHER_TARGET"
    request["source_evidence_refs"][0]["target_id"] = "ORIGINAL_TARGET"
    try:
        build_source_backed_cartesian_cluster(
            request, output_path=tmp_path / "foreign-target.extxyz",
        )
    except ValueError as exc:
        assert "different target" in str(exc)
    else:
        raise AssertionError("cross-target EvidenceRefs must fail closed")
    assert not (tmp_path / "foreign-target.extxyz").exists()


def test_unicode_provenance_survives_extxyz_round_trip(tmp_path: Path):
    """Unicode locator and output path must survive exact-byte read-back."""
    request = _request()
    unicode_locator = "铜团簇最近邻距离证据：原始资料第13段"
    request["source_evidence_refs"][0]["locator"]["value"] = unicode_locator
    output = tmp_path / "团簇-坐标重放.extxyz"
    result = build_source_backed_cartesian_cluster(request, output_path=output)
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW"
    path = Path(result["artifact"]["path"])
    assert path == output.resolve()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == result["artifact"]["sha256"]
    atoms = read(path, format="extxyz")
    assert atoms.get_chemical_symbols() == request["elements"]
    assert atoms.pbc.tolist() == [False, False, False]
    assert np.isfinite(atoms.get_positions()).all()
    refs = result["provenance"]["source_evidence_refs"]
    assert refs[0]["locator"]["value"] == unicode_locator
    assert refs == request["source_evidence_refs"]
