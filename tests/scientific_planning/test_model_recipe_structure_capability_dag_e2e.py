from __future__ import annotations

import sys

import pytest
import numpy as np
from ase import Atoms

from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
from pipeline_contracts.model_plugins.structure.core import ase_structure_mapping
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.scientific_planning.model_recipe_dag import validate_model_recipe_dag
from pipeline_contracts.scientific_planning.model_recipe_dag_dispatch import (
    execute_model_recipe_v11_dag,
)
from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY


def _source_evidence() -> dict:
    return {
        "evidence_id": "SYNTHETIC_TEST-structure-source",
        "source_type": "other",
        "source_sha256": "a" * 64,
        "locator": {"kind": "fixture", "value": "SYNTHETIC_TEST_ONLY"},
        "scope": "Synthetic capability dispatch test; not scientific evidence",
    }


def _recipe_structure() -> dict:
    atoms = Atoms(
        symbols=["C", "H", "O"],
        positions=[[0.0, 0.0, 0.0], [0.0, 0.0, 1.1], [1.2, 0.0, 0.0]],
        cell=[12.0, 12.0, 12.0],
        pbc=False,
    )
    atoms.new_array("atom_id", np.asarray(["s:0", "a:0", "a:1"], dtype="U8"))
    atoms.new_array("fragment_id", np.asarray(["support", "adsorbate", "adsorbate"], dtype="U16"))
    atoms.new_array("role", np.asarray(["support", "adsorbate", "adsorbate"], dtype="U16"))
    return ase_structure_mapping(atoms)


def _model_recipe() -> dict:
    evidence = _source_evidence()
    provenance_contract = [
        "output_adapter_id",
        "operation_id",
        "operation_result_sha256",
        "source_input_sha256s",
        "verification_parameters_sha256",
        "scientific_approval",
        "artifact_registration",
    ]
    structure = _recipe_structure()
    output = {
        "output_name": "mask",
        "artifact_role": "sub_hessian_mask",
        "data_type": "sub_hessian_mask",
        "format_id": "application/vnd.pipeline.sub-hessian-mask+json",
        "schema_version": "1.0.0",
        "validator_operation_id": "validate_structure_operation_output",
        "candidate_state": "INTERMEDIATE",
        "provenance_requirements": provenance_contract,
        "output_adapter_id": "json_operation_result.v1",
    }
    step = {
        "step_id": "export-mask",
        "operation_id": "export_sub_hessian_mask",
        "depends_on": [],
        "capability_ref": {
            "capability_id": "structure.fragments.sub_hessian_mask",
            "capability_version": "1.0.0",
            "operation_id": "export_sub_hessian_mask",
            "operation_version": "1.0.0",
            "provider_id": "ase_sub_hessian_mask_exporter",
        },
        "inputs": [],
        "input_bindings": [],
        "parameters": {
            "structure": structure,
            "adsorbate_role": "adsorbate",
        },
        "parameter_sources": [
            {
                "parameter_path": "structure",
                "source_kind": "MANIFEST_EVIDENCE",
                "evidence_ids": [evidence["evidence_id"]],
                "value_sha256": canonical_sha256(structure),
            },
            {
                "parameter_path": "adsorbate_role",
                "source_kind": "MANIFEST_EVIDENCE",
                "evidence_ids": [evidence["evidence_id"]],
                "value_sha256": canonical_sha256("adsorbate"),
            },
        ],
        "expected_artifacts": ["mask"],
        "output_bindings": [output],
        "validators": [{
            "validator_id": "validate_structure_operation_output",
            "version": "1.0.0",
            "operation_id": "validate_structure_operation_output",
            "status": "VERIFIED",
        }],
        "limits": {},
        "execution_policy": {
            "mode": "DELEGATE_TO_EXISTING_DAG_EXECUTOR",
            "retry_policy": "NO_AUTOMATIC_RETRY",
            "max_attempts": 1,
            "random_seed_policy": "NOT_APPLICABLE",
            "requires_human_approval_after_candidate_validation": True,
        },
        "execution_status": "EXECUTABLE",
        "blocked_reasons": [],
        "provenance_contract": provenance_contract,
    }
    return {
        "schema_version": "1.1.0",
        "project_run_id": "SYNTHETIC_TEST-project-run",
        "recipe_id": "SYNTHETIC_TEST-structure-capability-dag",
        "model_type": "FINITE_CLUSTER",
        "plugin_id": "ase_sub_hessian_mask_exporter",
        "plugin_version": "1.0.0",
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "target_definition": {
            "scientific_role": "Synthetic role-tagged structure for registry dispatch",
            "model_origin": "GENERATED",
        },
        "composition": {"C": 1, "H": 1, "O": 1},
        "topology": {},
        "electronic_state": {
            "charge": 0,
            "multiplicity": 1,
            "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": [step],
        "constraints": [],
        "validation_contract": {
            "requested_geometry_type": "role_tagged_atomistic_fragments",
            "execution_platform": sys.platform,
            "planner_execution_policy": "DELEGATE_TO_EXISTING_DAG_EXECUTOR",
            "data_classification": "SYNTHETIC_TEST_ONLY",
        },
        "source_evidence_refs": [evidence],
        "decision_records": [],
        "evidence_gaps": [],
        "status": "READY_FOR_REVIEW",
        "provenance": {
            "source_evidence_refs": [evidence],
            "generated_by": {
                "component_id": "tests.model_recipe_structure_capability_dag_e2e",
                "version": "1.0.0",
            },
            "transform_sha256": "b" * 64,
        },
    }


def test_public_modelrecipe_dag_executes_registered_structure_capability(tmp_path):
    recipe = _model_recipe()
    descriptors = MODEL_PLUGIN_REGISTRY.operation_descriptors(recipe["model_type"])

    validate_object(recipe, "ModelRecipe")
    validate_model_recipe_dag(recipe, capability_descriptors=descriptors)

    result = execute_model_recipe_v11_dag(
        recipe,
        output_dir=tmp_path / "dag-output",
        structure_plugin_registry=STRUCTURE_PLUGIN_REGISTRY,
    )

    assert result["status"] == "CANDIDATES_READY_FOR_REVIEW", result.get("diagnostics")
    assert result["provenance"]["scientific_approval"] is False
    assert result["provenance"]["artifact_registration"].startswith("NOT_PERFORMED")
    assert len(result["step_receipts"]) == 1

    output_record = result["step_receipts"][0]["outputs"][0]
    assert output_record["validation"]["status"] == "PASS"
    assert output_record["validation"]["report"]["operation_id"] == "validate_structure_operation_output"
    assert output_record["provenance"]["operation_id"] == "export_sub_hessian_mask"

    assert STRUCTURE_PLUGIN_REGISTRY.supports_operation("export_sub_hessian_mask")
    with pytest.raises(LookupError):
        STRUCTURE_PLUGIN_REGISTRY.invoke_operation(
            "export_sub_hessian_mask",
            {"structure": _recipe_structure(), "adsorbate_role": "adsorbate"},
            platform="win32",
            capability_ref={
                "capability_id": "structure.fragments.not_the_mask",
                "capability_version": "1.0.0",
            },
        )
