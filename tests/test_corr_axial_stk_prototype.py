from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from projects.corr_dft_v4_1.model_plugin.axial_stk_prototype import (
    AxialPrototypeInputError,
    run_synthetic_axial_prototype,
    validate_site_inputs,
)


def _synthetic_geometry():
    return {
        "metal_positions_angstrom": [[-1.05, 0.0, 0.0], [1.05, 0.0, 0.0]],
        "equatorial_ligand_positions_angstrom": [
            [0.0, 2.10, 0.0], [0.0, 0.0, 2.10],
            [0.0, -2.10, 0.0], [0.0, 0.0, -2.10],
        ],
        "axial_metal_vertex": 1,
        "axial_direction_unit_vector": [1.0, 0.0, 0.0],
        "axial_site_position_angstrom": [3.15, 0.0, 0.0],
    }


def test_axial_site_is_required_and_never_inferred():
    geometry = _synthetic_geometry()
    del geometry["axial_site_position_angstrom"]
    with pytest.raises(AxialPrototypeInputError, match="axial_site_position_angstrom"):
        validate_site_inputs(geometry)


def test_axial_site_and_direction_must_agree():
    geometry = _synthetic_geometry()
    geometry["axial_direction_unit_vector"] = [0.0, 1.0, 0.0]
    with pytest.raises(AxialPrototypeInputError, match="do not identify the same site"):
        validate_site_inputs(geometry)


def test_axial_target_metal_must_be_explicit():
    geometry = _synthetic_geometry()
    geometry["axial_metal_vertex"] = 2
    with pytest.raises(AxialPrototypeInputError, match="select metal vertex 0 or 1"):
        validate_site_inputs(geometry)


def test_real_stk_axial_water_topology_and_ase_roundtrip(tmp_path):
    pytest.importorskip("stk")
    pytest.importorskip("ase")
    pytest.importorskip("numpy")

    artifact_dir = os.environ.get("CORR_AXIAL_STK_ACCEPTANCE_ARTIFACT_DIR")
    output_dir = tmp_path if not artifact_dir else Path(artifact_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    result = run_synthetic_axial_prototype(output_dir)

    assert result["status"] == "PASS"
    print(json.dumps(result, sort_keys=True))
    assert result["classification"] == "SYNTHETIC_TEST_ONLY_NOT_CORR"
    assert result["metal_building_blocks"] == ["Cu", "Sn"]
    assert result["equatorial_bidentate_ligand_placements"] == 4
    assert result["distinct_ligand_protonation_variants"] == 2
    assert result["axial_h2o_placement_count"] == 1
    assert result["axial_target_metal"] == "Sn"
    assert result["coordination_edge_count"] == 9
    assert result["atom_count"] == result["atom_mapping_count"]
    assert result["extxyz_readback"]["readback_atom_count"] == result["atom_count"]
    assert result["extxyz_readback"]["pbc"] == [False, False, False]
    assert result["extxyz_readback"]["finite_coordinates"] is True
    assert result["repeatability_max_position_delta_angstrom"] <= 1e-7
    assert result["production_ready"] is False

    sidecar = json.loads((output_dir / "synthetic_axial_h2o_topology.json").read_text(encoding="utf-8"))
    assert sidecar["topology"]["axial_target_metal_vertex"] == 1
    assert sidecar["topology"]["axial_ligand_vertex_index"] == 4
    assert sidecar["topology"]["axial_ligand_vertex_id"] == 6
    assert len(sidecar["coordination_edges"]) == 9
    assert len(sidecar["source_atom_mapping"]) == result["atom_count"]

    mapped_atoms = list(sidecar["source_atom_mapping"].values())
    equatorial = [item for item in mapped_atoms if item["role"] == "equatorial_ligand"]
    assert {(item["vertex_index"], item["vertex_id"]) for item in equatorial} == {
        (0, 2), (1, 3), (2, 4), (3, 5)
    }
    axial = [item for item in mapped_atoms if item["role"] == "axial_ligand"]
    assert {(item["vertex_index"], item["vertex_id"]) for item in axial} == {(4, 6)}
    metals = [item for item in mapped_atoms if item["role"] == "metal"]
    assert {(item["building_block_id"], item["vertex_index"], item["vertex_id"]) for item in metals} == {
        ("metal-Cu", 0, 0), ("metal-Sn", 1, 1)
    }
    assert sidecar["scientific_validity"] == "NOT_ASSESSED_SYNTHETIC_API_TEST_ONLY"
