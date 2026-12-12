from pathlib import Path
import tempfile

import numpy as np
from ase.cluster import Decahedron
from ase.io import read

from pipeline_contracts.model_plugins.structure.adapters import build_finite_metal_cluster
from pipeline_contracts.model_plugins.structure.operation_policy import (
    list_operation_descriptors,
    load_operation_descriptor,
    materialize_operation_parameters,
    operation_descriptor_ref,
)


def _recipe(parameters, *, parameter_sources=None, operation_descriptor_ref=None):
    from copy import deepcopy
    from pipeline_contracts.scientific_planning.bundle import canonical_sha256

    params = deepcopy(dict(parameters))
    project_id = "SYNTHETIC_TEST_project"
    project_run_id = "SYNTHETIC_TEST_run"
    target_id = "SYNTHETIC_TEST_target"

    def record(subject, value, suffix):
        decision_id = f"SYNTHETIC_TEST_{suffix}"
        digest = __import__("hashlib").sha256(f"{subject}|{suffix}".encode("utf-8")).hexdigest()
        return {
            "decision_id": decision_id,
            "subject": subject,
            "status": "APPROVED_BY_USER",
            "selected_value": deepcopy(value),
            "project_id": project_id,
            "project_run_id": project_run_id,
            "target_id": target_id,
            "owner_identity": "SYNTHETIC_TEST_owner",
            "owner_authority": "PROJECT_OWNER",
            "requires_user_approval": False,
            "applicable_scope": target_id,
            "approval_ref": {
                "object_type": "LifecycleOwnerDecisionRecord",
                "object_id": decision_id,
                "schema_version": "1.0.0",
                "sha256": digest,
            },
        }

    mode = record(
        "model_recipe.construction_mode",
        "OWNER_APPROVED_BUILDER_GENERATION",
        "owner_construction_mode",
    )
    decisions = [mode]
    provided_sources = {
        str(name): [deepcopy(dict(row)) for row in rows]
        for name, rows in (parameter_sources or {}).items()
    }
    source_rows = []
    for name, value in params.items():
        rows = provided_sources.get(name)
        if rows:
            source_rows.extend(rows)
            continue
        subject = f"model_recipe.construction_steps.parameters.{name}"
        parameter_decision = record(subject, value, f"parameter_{name}")
        decisions.append(parameter_decision)
        source_rows.append({
            "parameter_path": name,
            "source_kind": "APPROVED_DECISION",
            "decision_id": parameter_decision["decision_id"],
            "decision_subject": subject,
            "value_sha256": canonical_sha256(value),
        })

    recipe = {
        "schema_version": "1.0.0",
        "recipe_id": "SYNTHETIC_GENERIC_BUILDER_RECIPE",
        "model_type": "FINITE_CLUSTER",
        "project_id": project_id,
        "project_run_id": project_run_id,
        "target_id": target_id,
        "composition": deepcopy(params.get("composition")),
        "decision_records": decisions,
        "source_evidence_refs": [],
        "construction_steps": [{
            "step_id": "synthetic-finite-cluster",
            "operation_id": "build_finite_metal_cluster",
            "parameters": deepcopy(params),
            "parameter_sources": deepcopy(source_rows),
            **(
                {"operation_descriptor_ref": deepcopy(dict(operation_descriptor_ref))}
                if isinstance(operation_descriptor_ref, dict) else {}
            ),
        }],
    }
    owner_ref = mode["approval_ref"]
    owner_receipt = {
        "decision_id": mode["decision_id"],
        "subject": mode["subject"],
        "selected_value": mode["selected_value"],
        "project_id": project_id,
        "project_run_id": project_run_id,
        "target_id": target_id,
        "owner_identity": mode["owner_identity"],
        "owner_authority": mode["owner_authority"],
        "requires_user_approval": False,
        "decision_sha256": owner_ref["sha256"],
        "approval_ref": deepcopy(owner_ref),
    }
    result = {
        **recipe,
        "model_recipe": recipe,
        "construction_parameters": params,
        "construction_parameter_sources": source_rows,
        "model_recipe_sha256": canonical_sha256(recipe),
        "construction_parameters_sha256": canonical_sha256(params),
        "construction_parameter_sources_sha256": canonical_sha256(source_rows),
        "construction_step_id": "synthetic-finite-cluster",
        "owner_construction_decision": owner_receipt,
    }
    if isinstance(operation_descriptor_ref, dict):
        result["operation_descriptor_ref"] = deepcopy(operation_descriptor_ref)
    return result

def test_compat_descriptor_versions_keep_distinct_pins_and_one_capability_identity():
    from pipeline_contracts.scientific_planning.bundle import canonical_sha256

    descriptor_dir = Path(__file__).resolve().parents[3] / "pipeline_contracts" / "model_plugins" / "structure" / "operation_descriptors"
    rows = list_operation_descriptors("build_finite_metal_cluster")
    assert [row["descriptor_version"] for row in rows] == ["1.0.0", "1.0.1", "1.0.2"]
    assert {(row["capability_id"], row["capability_version"], row["operation_id"]) for row in rows} == {
        ("structure.finite_cluster.ase_builder", "2.0.0", "build_finite_metal_cluster")
    }
    for row in rows:
        version = row["descriptor_version"]
        assert (descriptor_dir / f"finite_cluster_construct_cluster.v{version}.json").is_file()
        assert row["schema_version"] in {"1.0.0", "1.1.0"}
        pinned = load_operation_descriptor("build_finite_metal_cluster", version)
        assert pinned["descriptor_version"] == version
        assert operation_descriptor_ref(pinned) == operation_descriptor_ref(row)
        default = pinned["default_parameters"]["vacuum_padding_per_side_angstrom"]
        assert default["default_id"] == "finite_cluster.vacuum_padding_per_side_angstrom"
        assert default["provenance_class"] == "OPERATION_DEFAULT"

    materialized = materialize_operation_parameters("build_finite_metal_cluster", {}, {})
    source = materialized["parameter_sources"]["vacuum_padding_per_side_angstrom"][0]
    assert source["source_kind"] == "OPERATION_DEFAULT"
    assert source["operation_descriptor_version"] == "1.0.2"
    assert source["operation_descriptor_sha256"] == materialized["operation_descriptor_ref"]["descriptor_sha256"]
    assert source["default_id"] == "finite_cluster.vacuum_padding_per_side_angstrom"
    assert source["value_sha256"] == canonical_sha256(
        materialized["parameters"]["vacuum_padding_per_side_angstrom"]
    )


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
        assert result["structure"]["model_family"] == "FINITE_CLUSTER"
        assert {"orca.sp", "orca.opt", "orca.freq", "lammps.minimize"} <= set(
            result["structure"]["compatible_calculation_operations"]
        )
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
        recipe = _recipe(
            materialized["parameters"],
            parameter_sources=materialized["parameter_sources"],
            operation_descriptor_ref=materialized["operation_descriptor_ref"],
        )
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
