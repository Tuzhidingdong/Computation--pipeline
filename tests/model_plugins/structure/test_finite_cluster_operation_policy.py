from pathlib import Path
import tempfile

import numpy as np
from ase.cluster import Decahedron
from ase.io import read

from pipeline_contracts.model_plugins.structure.adapters import build_finite_metal_cluster


def _owner_receipt():
    approval = {
        "object_type": "LifecycleOwnerDecisionRecord",
        "object_id": "SYNTHETIC_TEST_owner_finite_cluster",
        "schema_version": "1.0.0",
        "sha256": "a" * 64,
    }
    return {
        "decision_id": "SYNTHETIC_TEST_owner_finite_cluster",
        "subject": "model_recipe.construction_mode",
        "selected_value": "OWNER_APPROVED_BUILDER_GENERATION",
        "project_id": "SYNTHETIC_TEST_project",
        "project_run_id": "SYNTHETIC_TEST_run",
        "target_id": "SYNTHETIC_TEST_target",
        "owner_identity": "SYNTHETIC_TEST_owner",
        "owner_authority": "PROJECT_OWNER",
        "requires_user_approval": False,
        "decision_sha256": approval["sha256"],
        "approval_ref": approval,
    }


def _recipe(parameters):
    return {
        **parameters,
        "project_id": "SYNTHETIC_TEST_project",
        "project_run_id": "SYNTHETIC_TEST_run",
        "target_id": "SYNTHETIC_TEST_target",
        "owner_construction_decision": _owner_receipt(),
    }


def test_ase_builder_applies_padding_on_both_faces_of_every_axis():
    with tempfile.TemporaryDirectory() as temp:
        output = Path(temp) / "cluster.extxyz"
        recipe = _recipe({
            "shape": "icosahedron",
            "composition": {"Pt": 13},
            "element": "Pt",
            "number_of_shells": 2,
            "lattice_constant_angstrom": 3.92,
            "vacuum_padding_per_side_angstrom": 15.0,
        })
        result = build_finite_metal_cluster(recipe, output_path=output)
        assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
        atoms = read(str(output), format="extxyz")
        pos = atoms.get_positions()
        cell = np.asarray(atoms.cell.array)
        for axis in range(3):
            extent = float(pos[:, axis].max() - pos[:, axis].min())
            assert abs(float(pos[:, axis].min()) - 15.0) < 1e-7
            assert abs(float(cell[axis, axis]) - extent - 30.0) < 1e-7
        assert atoms.pbc.tolist() == [False, False, False]
        assert result["structure"]["metadata"]["vacuum_padding_per_side_angstrom"] == 15.0
        assert result["provenance"]["composition"] == {"Pt": 13}


def test_versioned_default_materializes_for_generic_non_copper_decahedron():
    from pipeline_contracts.model_plugins.structure.operation_policy import materialize_operation_parameters
    seed = Decahedron("Ni", p=3, q=3, r=0, latticeconstant=3.52)
    materialized = materialize_operation_parameters(
        "build_finite_metal_cluster",
        {
            "shape": "decahedron",
            "composition": {"Ni": len(seed)},
            "element": "Ni",
            "p": 3,
            "q": 3,
            "r": 0,
            "lattice_constant_angstrom": 3.52,
        },
        {},
    )
    assert materialized["status"] == "READY"
    assert materialized["parameters"]["vacuum_padding_per_side_angstrom"] == 15.0
    assert materialized["parameter_sources"]["vacuum_padding_per_side_angstrom"][0]["source_kind"] == "OPERATION_DEFAULT"
    with tempfile.TemporaryDirectory() as temp:
        output = Path(temp) / "ni_decahedron.extxyz"
        recipe = _recipe(materialized["parameters"])
        result = build_finite_metal_cluster(recipe, output_path=output)
        assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
        atoms = read(str(output), format="extxyz")
        assert len(atoms) == len(seed)
        assert set(atoms.get_chemical_symbols()) == {"Ni"}
        pos = atoms.get_positions()
        cell = np.asarray(atoms.cell.array)
        for axis in range(3):
            extent = float(pos[:, axis].max() - pos[:, axis].min())
            assert abs(float(pos[:, axis].min()) - 15.0) < 1e-7
            assert abs(float(cell[axis, axis]) - extent - 30.0) < 1e-7
        assert atoms.pbc.tolist() == [False, False, False]


def test_builder_does_not_allow_missing_owner_generation_receipt():
    with tempfile.TemporaryDirectory() as temp:
        recipe = _recipe({
            "shape": "icosahedron",
            "composition": {"Pt": 13},
            "element": "Pt",
            "number_of_shells": 2,
            "lattice_constant_angstrom": 3.92,
            "vacuum_padding_per_side_angstrom": 8.0,
        })
        recipe.pop("owner_construction_decision")
        output = Path(temp) / "must-not-exist.extxyz"
        result = build_finite_metal_cluster(recipe, output_path=output)
        assert result["status"] != "STRUCTURE_BUILT_FOR_REVIEW"
        assert not output.exists()
