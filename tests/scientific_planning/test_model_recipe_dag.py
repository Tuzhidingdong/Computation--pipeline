from __future__ import annotations

from copy import deepcopy

import pytest

pytest.importorskip("jsonschema")

from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.model_recipe_dag import (
    MODEL_RECIPE_DAG_VERSION,
    build_fragment_first_steps,
    stable_topological_order,
    validate_fragment_atom_lineage,
    validate_model_recipe_dag,
)
from pipeline_contracts.model_plugins.structure import structure_operation_descriptors

SOURCE_SHA = "a" * 64


def _evidence() -> dict:
    return {
        "evidence_id": "SYNTHETIC_TEST-evidence",
        "source_type": "document",
        "source_uri": "synthetic://not-a-scientific-source",
        "source_sha256": SOURCE_SHA,
        "locator": {"kind": "fixture", "value": "SYNTHETIC_TEST"},
        "scope": "SYNTHETIC_TEST ONLY",
    }


def _step(
    step_id: str,
    operation_id: str,
    *,
    depends_on: list[str] | None = None,
    input_bindings: list[dict] | None = None,
    output_name: str = "output",
    data_type: str = "synthetic_payload",
    format_id: str = "application/vnd.synthetic+json",
) -> dict:
    validator_id = f"validate_{operation_id}"
    return {
        "step_id": step_id,
        "operation_id": operation_id,
        "depends_on": list(depends_on or []),
        "capability_ref": {
            "capability_id": f"synthetic.{operation_id}",
            "capability_version": "1.0.0",
            "operation_id": operation_id,
            "operation_version": "1.0.0",
            "provider_id": "SYNTHETIC_TEST_ONLY",
        },
        "inputs": [item["input_name"] for item in (input_bindings or [])],
        "input_bindings": deepcopy(input_bindings or []),
        "parameters": {},
        "parameter_sources": [],
        "expected_artifacts": [output_name],
        "output_bindings": [{
            "output_name": output_name,
            "artifact_role": "synthetic_intermediate",
            "data_type": data_type,
            "format_id": format_id,
            "schema_version": "1.0.0",
            "validator_operation_id": validator_id,
            "candidate_state": "INTERMEDIATE",
            "provenance_requirements": ["SYNTHETIC_TEST_LINEAGE_SHA256"],
        }],
        "validators": [{
            "validator_id": validator_id,
            "version": "1.0.0",
            "operation_id": validator_id,
            "status": "PLANNABLE_ONLY",
        }],
        "limits": {"classification": "SYNTHETIC_TEST_ONLY"},
        "provenance_contract": ["SYNTHETIC_TEST_LINEAGE_SHA256"],
        "execution_policy": {
            "mode": "PLAN_ONLY",
            "retry_policy": "NO_AUTOMATIC_RETRY",
            "max_attempts": 1,
            "random_seed_policy": "NOT_APPLICABLE",
            "requires_human_approval_after_candidate_validation": True,
        },
        "execution_status": "PLANNABLE_ONLY",
        "blocked_reasons": ["SYNTHETIC_TEST_ONLY; no provider is invoked"],
    }


def _recipe(steps: list[dict]) -> dict:
    evidence = _evidence()
    return {
        "schema_version": MODEL_RECIPE_DAG_VERSION,
        "project_run_id": "SYNTHETIC_TEST-project-run",
        "recipe_id": "SYNTHETIC_TEST-model-recipe-dag",
        "model_type": "COORDINATION_COMPLEX",
        "plugin_id": "SYNTHETIC_TEST_ONLY",
        "plugin_version": "1.1.0",
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "target_definition": {
            "scientific_role": "SYNTHETIC_TEST_ONLY; DAG contract fixture",
            "model_origin": "GENERATED",
        },
        "composition": {"Xx": 1},
        "topology": {
            "vertices": [{"vertex_id": "SYNTHETIC_TEST-v1"}],
            "edges": [],
        },
        "electronic_state": {
            "charge": None,
            "multiplicity": None,
            "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": steps,
        "constraints": [],
        "validation_contract": {
            "planner_execution_policy": "PLAN_ONLY",
            "data_classification": "SYNTHETIC_TEST_ONLY",
        },
        "source_evidence_refs": [evidence],
        "decision_records": [],
        "evidence_gaps": [],
        "status": "BLOCKED",
        "provenance": {
            "source_evidence_refs": [evidence],
            "generated_by": {
                "component_id": "tests.model_recipe_dag",
                "version": "1.0.0",
            },
            "transform_sha256": "b" * 64,
        },
    }


def _fan_out_fan_in_recipe() -> dict:
    evidence = _evidence()
    root = _step(
        "source-fragments",
        "extract_fragments",
        input_bindings=[{
            "binding_id": "source-manifest-evidence",
            "input_name": "source_evidence",
            "source_kind": "MANIFEST_EVIDENCE",
            "source_ref": evidence["evidence_id"],
            "data_type": "source_evidence_ref",
            "expected_format_id": "application/json",
        }],
        output_name="fragments",
        data_type="fragment_collection",
        format_id="application/vnd.synthetic.fragments+json",
    )
    left = _step(
        "placement-left",
        "place_fragment",
        depends_on=["source-fragments"],
        input_bindings=[{
            "binding_id": "left-fragments",
            "input_name": "fragments",
            "source_kind": "STEP_OUTPUT",
            "source_ref": "source-fragments.fragments",
            "data_type": "fragment_collection",
            "expected_format_id": "application/vnd.synthetic.fragments+json",
            "expected_schema_version": "1.0.0",
        }],
        output_name="left_seed",
        data_type="structure",
        format_id="application/vnd.synthetic.structure+json",
    )
    right = _step(
        "placement-right",
        "place_fragment",
        depends_on=["source-fragments"],
        input_bindings=[{
            "binding_id": "right-fragments",
            "input_name": "fragments",
            "source_kind": "STEP_OUTPUT",
            "source_ref": "source-fragments.fragments",
            "data_type": "fragment_collection",
            "expected_format_id": "application/vnd.synthetic.fragments+json",
            "expected_schema_version": "1.0.0",
        }],
        output_name="right_seed",
        data_type="structure",
        format_id="application/vnd.synthetic.structure+json",
    )
    merge = _step(
        "merge-seeds",
        "merge_candidates",
        depends_on=["placement-left", "placement-right"],
        input_bindings=[
            {
                "binding_id": "merge-left",
                "input_name": "left_seed",
                "source_kind": "STEP_OUTPUT",
                "source_ref": "placement-left.left_seed",
                "data_type": "structure",
                "expected_format_id": "application/vnd.synthetic.structure+json",
                "expected_schema_version": "1.0.0",
            },
            {
                "binding_id": "merge-right",
                "input_name": "right_seed",
                "source_kind": "STEP_OUTPUT",
                "source_ref": "placement-right.right_seed",
                "data_type": "structure",
                "expected_format_id": "application/vnd.synthetic.structure+json",
                "expected_schema_version": "1.0.0",
            },
        ],
        output_name="candidate_set",
        data_type="candidate_collection",
        format_id="application/vnd.synthetic.candidates+json",
    )
    return _recipe([root, left, right, merge])


def test_deterministic_topological_order_supports_fan_out_and_fan_in():
    recipe = _fan_out_fan_in_recipe()
    assert stable_topological_order(recipe["construction_steps"]) == [
        "source-fragments", "placement-left", "placement-right", "merge-seeds"
    ]
    validate_object(recipe, "ModelRecipe")


def test_model_recipe_v1_0_remains_readable_without_dag_fields():
    recipe = _recipe([{
        "step_id": "legacy-step",
        "operation_id": "legacy_builder",
        "inputs": ["confirmed_high_level_requirements"],
        "parameters": {},
        "expected_artifacts": ["candidate_structure"],
    }])
    recipe["schema_version"] = "1.0.0"
    recipe["plugin_version"] = "1.0.0"
    validate_object(recipe, "ModelRecipe")


def test_cycle_is_rejected():
    recipe = _fan_out_fan_in_recipe()
    recipe["construction_steps"][0]["depends_on"] = ["merge-seeds"]
    recipe["construction_steps"][0]["input_bindings"] = []
    recipe["construction_steps"][0]["inputs"] = []
    with pytest.raises(ValueError, match="cycle"):
        validate_model_recipe_dag(recipe)


def test_dangling_dependency_is_rejected():
    recipe = _fan_out_fan_in_recipe()
    recipe["construction_steps"][1]["depends_on"] = ["missing-step"]
    with pytest.raises(ValueError, match="dangling dependency"):
        validate_model_recipe_dag(recipe)


def test_missing_or_ambiguous_output_binding_is_rejected():
    recipe = _fan_out_fan_in_recipe()
    recipe["construction_steps"][0]["output_bindings"][0]["output_name"] = "other"
    with pytest.raises(ValueError, match="expected_artifacts must match output_names"):
        validate_model_recipe_dag(recipe)


def test_step_input_type_mismatch_is_rejected():
    recipe = _fan_out_fan_in_recipe()
    recipe["construction_steps"][1]["input_bindings"][0]["data_type"] = "wrong_type"
    with pytest.raises(ValueError, match="data_type mismatch"):
        validate_model_recipe_dag(recipe)


def test_step_input_format_mismatch_is_rejected():
    recipe = _fan_out_fan_in_recipe()
    recipe["construction_steps"][1]["input_bindings"][0]["expected_format_id"] = "application/wrong"
    with pytest.raises(ValueError, match="format mismatch"):
        validate_model_recipe_dag(recipe)


def test_step_order_must_be_deterministic_topological_order():
    recipe = _fan_out_fan_in_recipe()
    recipe["construction_steps"][1], recipe["construction_steps"][2] = (
        recipe["construction_steps"][2], recipe["construction_steps"][1]
    )
    # Either ordering is topological, but the canonical lexicographic tie-break is fixed.
    with pytest.raises(ValueError, match="deterministic topological order"):
        validate_model_recipe_dag(recipe)


def test_unregistered_manifest_evidence_binding_is_rejected():
    recipe = _fan_out_fan_in_recipe()
    recipe["construction_steps"][0]["input_bindings"][0]["source_ref"] = "not-in-manifest"
    with pytest.raises(ValueError, match="unknown Manifest EvidenceRef"):
        validate_model_recipe_dag(recipe)


def test_planner_cannot_mark_non_executable_dag_ready_for_review():
    recipe = _fan_out_fan_in_recipe()
    recipe["status"] = "READY_FOR_REVIEW"
    with pytest.raises(ValueError, match="non-executable"):
        validate_model_recipe_dag(recipe)


def test_planner_cannot_approve_a_model_recipe():
    recipe = _fan_out_fan_in_recipe()
    recipe["status"] = "APPROVED"
    with pytest.raises(ValueError, match="cannot approve"):
        validate_model_recipe_dag(recipe)


def test_data_analysis_artifact_binding_is_sha_pinned():
    recipe = _fan_out_fan_in_recipe()
    artifact = {
        "object_type": "DataAnalysisArtifact",
        "object_id": "SYNTHETIC_TEST-source-artifact",
        "schema_version": "1.0.0",
        "sha256": "f" * 64,
    }
    recipe["source_artifact_refs"] = [artifact]
    source_step = recipe["construction_steps"][0]
    source_step["input_bindings"].append({
        "binding_id": "source-step-artifact",
        "input_name": "registered_source_artifact",
        "source_kind": "DATA_ANALYSIS_ARTIFACT",
        "source_ref": artifact["object_id"],
        "data_type": "registered_artifact_reference",
        "expected_format_id": "application/vnd.pipeline.data-analysis-artifact-ref+json",
        "expected_sha256": artifact["sha256"],
    })
    source_step["inputs"].append("registered_source_artifact")
    validate_object(recipe, "ModelRecipe")

    source_step["input_bindings"][-1]["expected_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="Artifact SHA-256"):
        validate_model_recipe_dag(recipe)


def test_parameter_source_sha_must_match_the_actual_parameter_value():
    recipe = _fan_out_fan_in_recipe()
    step = recipe["construction_steps"][0]
    step["parameters"] = {"max_candidates": 7}
    step["parameter_sources"] = [{
        "parameter_path": "max_candidates",
        "source_kind": "MANIFEST_EVIDENCE",
        "evidence_ids": [_evidence()["evidence_id"]],
        "value_sha256": canonical_sha256(7),
    }]
    validate_object(recipe, "ModelRecipe")

    step["parameters"]["max_candidates"] = 8
    with pytest.raises(ValueError, match="parameter value SHA-256"):
        validate_model_recipe_dag(recipe)


def test_unapproved_decision_cannot_source_an_executable_parameter():
    recipe = _fan_out_fan_in_recipe()
    step = recipe["construction_steps"][0]
    step["parameters"] = {"coordination_mode": "SYNTHETIC_TEST_MODE"}
    step["parameter_sources"] = [{
        "parameter_path": "coordination_mode",
        "source_kind": "APPROVED_DECISION",
        "decision_id": "SYNTHETIC_TEST-pending-decision",
        "evidence_ids": [_evidence()["evidence_id"]],
        "value_sha256": canonical_sha256("SYNTHETIC_TEST_MODE"),
    }]
    recipe["decision_records"] = [{
        "decision_id": "SYNTHETIC_TEST-pending-decision",
        "status": "AWAITING_USER_APPROVAL",
    }]
    with pytest.raises(ValueError, match="approved DecisionRecord"):
        validate_model_recipe_dag(recipe)


def test_unknown_approved_policy_reference_is_rejected():
    recipe = _fan_out_fan_in_recipe()
    step = recipe["construction_steps"][0]
    step["parameters"] = {"preserve_atom_ids": True}
    step["parameter_sources"] = [{
        "parameter_path": "preserve_atom_ids",
        "source_kind": "APPROVED_POLICY",
        "policy_ref": "unreviewed.policy/9.9.9",
        "evidence_ids": [],
        "value_sha256": canonical_sha256(True),
    }]
    with pytest.raises(ValueError, match="repository-pinned approved workflow policy"):
        validate_model_recipe_dag(recipe)


def test_executable_step_cannot_depend_on_a_plannable_only_step():
    recipe = _fan_out_fan_in_recipe()
    child = recipe["construction_steps"][1]
    child["execution_status"] = "EXECUTABLE"
    child["execution_policy"]["mode"] = "DELEGATE_TO_EXISTING_DAG_EXECUTOR"
    with pytest.raises(ValueError, match="dependencies are not"):
        validate_model_recipe_dag(recipe)


def test_output_lineage_contract_must_match_step_contract():
    recipe = _fan_out_fan_in_recipe()
    recipe["construction_steps"][0]["output_bindings"][0]["provenance_requirements"] = [
        "UNRELATED_REQUIREMENT"
    ]
    with pytest.raises(ValueError, match="provenance_requirements"):
        validate_model_recipe_dag(recipe)


def test_planner_execution_policy_preserves_manual_review_gate():
    recipe = _fan_out_fan_in_recipe()
    recipe["construction_steps"][0]["execution_status"] = "EXECUTABLE"
    recipe["construction_steps"][0]["execution_policy"]["mode"] = "DELEGATE_TO_EXISTING_DAG_EXECUTOR"
    recipe["construction_steps"][0]["execution_policy"]["requires_human_approval_after_candidate_validation"] = False
    with pytest.raises(ValueError, match="Review/Approval boundary"):
        validate_model_recipe_dag(recipe)


def test_missing_registered_provider_prunes_downstream_steps_without_dangling_dependencies():
    descriptors = [
        item for item in structure_operation_descriptors("COORDINATION_COMPLEX")
        if item["operation_id"] != "assemble_fragment_topology"
    ]
    result = build_fragment_first_steps(
        operation_descriptors=descriptors,
        source_artifact_refs=[{
            "object_type": "DataAnalysisArtifact",
            "object_id": "SYNTHETIC_TEST-source-artifact",
            "schema_version": "1.0.0",
            "sha256": "f" * 64,
        }],
        source_evidence_refs=[_evidence()],
        evidence_blocked=False,
    )
    planned = {item["step_id"]: item for item in result["construction_steps"]}

    assert set(planned) == {"resolve-sources", "extract-fragments"}
    for step in planned.values():
        assert set(step["depends_on"]).issubset(planned)
    assert any(
        item["code"] == "MODEL_RECIPE_DAG_UPSTREAM_OPERATION_NOT_PLANNED"
        for item in result["implementation_gaps"]
    )
    assert "assemble-fragments" not in planned
    assert "multi-start" not in planned
    assert "global-search" not in planned


def _synthetic_fragment_lineage():
    return (
        ["source-a1", "source-a2", "source-a3", "source-a4"],
        [
            {
                "fragment_id": "fragment-A",
                "source_atom_ids": ["source-a1", "source-a2", "source-a3"],
                "fragment_atom_ids": ["fragment-A1", "fragment-A2", "fragment-A3"],
                "source_to_fragment_atom_id_map": {
                    "source-a1": "fragment-A1",
                    "source-a2": "fragment-A2",
                    "source-a3": "fragment-A3",
                },
            },
            {
                "fragment_id": "fragment-B",
                "source_atom_ids": ["source-a3", "source-a4"],
                "fragment_atom_ids": ["fragment-B1", "fragment-B2"],
                "source_to_fragment_atom_id_map": {
                    "source-a3": "fragment-B1",
                    "source-a4": "fragment-B2",
                },
            },
        ],
        {
            "fragment-A:fragment-A1": "assembled-a1",
            "fragment-A:fragment-A2": "assembled-a2",
            "fragment-A:fragment-A3": "assembled-a3",
            "fragment-B:fragment-B1": "assembled-a3",
            "fragment-B:fragment-B2": "assembled-a4",
        },
    )


def test_source_fragment_assembly_lineage_preserves_every_atom_and_declared_shared_anchor():
    source_ids, fragments, assembled_map = _synthetic_fragment_lineage()
    result = validate_fragment_atom_lineage(
        source_ids,
        fragments,
        assembled_map,
        shared_anchor_source_atom_ids=["source-a3"],
    )
    assert result == {
        "source-a1": "assembled-a1",
        "source-a2": "assembled-a2",
        "source-a3": "assembled-a3",
        "source-a4": "assembled-a4",
    }


def test_fragment_lineage_rejects_atom_loss():
    source_ids, fragments, assembled_map = _synthetic_fragment_lineage()
    fragments[1]["source_atom_ids"] = ["source-a3"]
    fragments[1]["fragment_atom_ids"] = ["fragment-B1"]
    fragments[1]["source_to_fragment_atom_id_map"] = {"source-a3": "fragment-B1"}
    del assembled_map["fragment-B:fragment-B2"]
    with pytest.raises(ValueError, match="lost source atoms"):
        validate_fragment_atom_lineage(source_ids, fragments, assembled_map)


def test_fragment_lineage_rejects_undeclared_duplicate_anchor():
    source_ids, fragments, assembled_map = _synthetic_fragment_lineage()
    with pytest.raises(ValueError, match="duplicated across fragments"):
        validate_fragment_atom_lineage(source_ids, fragments, assembled_map)


def test_fragment_lineage_rejects_duplicate_assembled_atom_identity():
    source_ids, fragments, assembled_map = _synthetic_fragment_lineage()
    assembled_map["fragment-A:fragment-A2"] = "assembled-a1"
    with pytest.raises(ValueError, match="distinct source atoms were collapsed"):
        validate_fragment_atom_lineage(
            source_ids,
            fragments,
            assembled_map,
            shared_anchor_source_atom_ids=["source-a3"],
        )
