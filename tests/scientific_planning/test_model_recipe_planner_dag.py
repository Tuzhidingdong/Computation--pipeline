from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("jsonschema")

from pipeline_contracts.model_plugins.structure import structure_operation_descriptors
from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.scientific_planning.model_recipe_planner import plan_model_recipe_from_context
from pipeline_contracts.scientific_planning.structure_generation_adapter import (
    IMPLEMENTATION_GAP,
    execute_model_recipe,
)


SYNTHETIC_SHA = "c" * 64
MANIFEST_SHA = "d" * 64
DOCX_SHA = "e" * 64


def _evidence() -> dict:
    return {
        "evidence_id": "SYNTHETIC_TEST-coordination-source",
        "source_type": "document",
        "source_uri": "synthetic://coordination-recipe-fixture",
        "source_sha256": SYNTHETIC_SHA,
        "locator": {"kind": "fixture", "value": "SYNTHETIC_TEST"},
        "scope": "SYNTHETIC_TEST ONLY; not a real structure",
    }


def _claim(field_path: str, value) -> dict:
    return {
        "field_path": field_path,
        "value": deepcopy(value),
        "claim_id": "SYNTHETIC_TEST-" + field_path.replace(".", "-"),
        "claim_status": "CONFIRMED",
        "evidence_ids": ["SYNTHETIC_TEST-coordination-source"],
    }


def _planning_input(*, source_artifact: bool = True, topology: bool = True,
                    competing_coordination_modes: bool = False) -> dict:
    evidence = _evidence()
    model_requirements = [
        _claim("composition", {"Xx": 1, "Yy": 1}),
    ]
    if topology:
        model_requirements.append(_claim("topology", {
            "vertices": [
                {"vertex_id": "SYNTHETIC_TEST-metal"},
                {"vertex_id": "SYNTHETIC_TEST-donor"},
            ],
            "edges": [{
                "edge_id": "SYNTHETIC_TEST-coordination-edge",
                "source": "SYNTHETIC_TEST-metal",
                "target": "SYNTHETIC_TEST-donor",
                "relation": "SYNTHETIC_TEST_coordination",
            }],
        }))
    if competing_coordination_modes:
        model_requirements.extend([
            _claim("coordination_mode", "SYNTHETIC_TEST_bridging"),
            _claim("coordination_mode", "SYNTHETIC_TEST_terminal"),
        ])
    source_refs = [{
        "object_type": "DataAnalysisArtifact",
        "object_id": "SYNTHETIC_TEST-source-structure",
        "schema_version": "1.0.0",
        "sha256": SYNTHETIC_SHA,
    }] if source_artifact else []
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "SYNTHETIC_TEST-project",
            "project_run_id": "SYNTHETIC_TEST-run",
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": DOCX_SHA,
        },
        "scientific_goals": [
            _claim("scientific_role", "SYNTHETIC_TEST coordination graph planning fixture"),
        ],
        "systems": [
            _claim("model_type", "COORDINATION_COMPLEX"),
        ],
        "task_intents": [
            _claim("task_family", "STRUCTURE"),
        ],
        "model_requirements": model_requirements,
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": [evidence],
        "input_artifact_refs": [],
        "source_artifact_refs": source_refs,
        "unresolved_or_unmapped": [],
        "data_classification": "SYNTHETIC_TEST_ONLY",
    }


def test_registry_exposes_fragment_workflow_operations_as_plan_only():
    descriptors = structure_operation_descriptors("COORDINATION_COMPLEX")
    operations = {item["operation_id"]: item for item in descriptors}

    expected = {
        "resolve_source_artifacts",
        "extract_source_fragments",
        "assemble_fragment_topology",
        "generate_multi_start_configurations",
        "audit_declared_invariants",
        "run_constrained_global_exploration",
        "optimize_local_geometry",
        "validate_candidate_geometry",
        "validate_candidate_topology",
        "cluster_topology_consistent_candidates",
        "package_review_candidates",
    }
    assert expected.issubset(operations)
    assert all(item["model_families"] == ["COORDINATION_COMPLEX"] for item in operations.values())
    energy = operations["evaluate_physical_energy"]
    assert all(
        item["execution_status"] == "PLANNABLE_ONLY"
        for operation_id, item in operations.items()
        if operation_id not in {"evaluate_physical_energy", "build_explicit_coordination_complex"}
    )
    assert all(
        item["license_status"] != "VERIFIED"
        for operation_id, item in operations.items()
        if operation_id != "build_explicit_coordination_complex"
    )
    assert energy["execution_status"] == "UNAVAILABLE"


def test_structure_generation_adapter_delegates_v11_to_public_dag_dispatcher(tmp_path):
    recipe = {
        "schema_version": "1.1.0",
        "construction_steps": [{"step_id": "SYNTHETIC_TEST"}],
    }
    external_inputs = {"SYNTHETIC_TEST_EVIDENCE": {"verified": True}}
    calculator_bindings = {"SYNTHETIC_TEST_STEP": {"calculator_id": "SYNTHETIC_TEST"}}
    expected = {"status": "SYNTHETIC_TEST_DISPATCHED"}

    with patch(
        "pipeline_contracts.scientific_planning.model_recipe_dag_dispatch.execute_model_recipe_v11_dag",
        return_value=expected,
    ) as dispatcher:
        result = execute_model_recipe(
            recipe,
            output_dir=tmp_path / "SYNTHETIC_TEST_output",
            external_inputs=external_inputs,
            calculator_bindings=calculator_bindings,
            retry_failed_steps=["SYNTHETIC_TEST_STEP"],
        )

    assert result is expected
    dispatcher.assert_called_once()
    call = dispatcher.call_args.kwargs
    assert call["external_inputs"] == external_inputs
    assert call["calculator_bindings"] == calculator_bindings
    assert call["retry_failed_steps"] == ["SYNTHETIC_TEST_STEP"]


def test_planner_builds_source_backed_fan_out_fan_in_recipe_without_claiming_execution():
    result = plan_model_recipe_from_context(_planning_input())

    assert result["status"] == "IMPLEMENTATION_GAP"
    recipe = result["model_recipe"]
    assert recipe is not None
    validate_object(recipe, "ModelRecipe")
    assert recipe["schema_version"] == "1.1.0"
    assert recipe["project_run_id"] == "SYNTHETIC_TEST-run"
    assert recipe["model_type"] == "COORDINATION_COMPLEX"
    assert recipe["status"] == "BLOCKED"
    assert recipe["plugin_id"] == "model_recipe_fragment_workflow"

    steps = {item["step_id"]: item for item in recipe["construction_steps"]}
    assert "discover-sources" not in steps
    assert steps["resolve-sources"]["input_bindings"][0]["source_kind"] == "DATA_ANALYSIS_ARTIFACT"
    assert steps["resolve-sources"]["input_bindings"][0]["expected_sha256"] == SYNTHETIC_SHA
    assert steps["extract-fragments"]["depends_on"] == ["resolve-sources"]
    assert steps["assemble-fragments"]["depends_on"] == ["extract-fragments"]
    assert set(steps["global-search"]["depends_on"]) == {"multi-start", "invariant-audit"}
    assert set(steps["cluster-candidates"]["depends_on"]) == {"local-optimization", "validate-geometry", "validate-topology"}
    assert steps["package-candidates"]["output_bindings"][0]["candidate_state"] == "CANDIDATE"
    assert all(item["execution_status"] == "PLANNABLE_ONLY" for item in steps.values())
    assert all(item["execution_policy"]["mode"] == "PLAN_ONLY" for item in steps.values())
    assert recipe["validation_contract"]["dag_execution_adapter_status"] == "INTEGRATED_PLAN_ONLY"
    assert not any(
        item["code"] == "MODEL_RECIPE_DAG_EXECUTOR_NOT_INTEGRATED"
        for item in result["implementation_gaps"]
    )
    assert result["model_recipe"]["validation_contract"]["energy_evaluation_status"] == "NOT_SCHEDULED_NO_VERIFIED_CALCULATOR"
    assert "evaluate_physical_energy" not in {item["operation_id"] for item in recipe["construction_steps"]}
    assert any(
        item.get("operation_id") == "evaluate_physical_energy"
        for item in result["rejected_capabilities"]
    )


def test_planner_adds_source_discovery_when_no_registered_source_artifact_is_supplied():
    result = plan_model_recipe_from_context(_planning_input(source_artifact=False))
    recipe = result["model_recipe"]
    validate_object(recipe, "ModelRecipe")
    steps = {item["step_id"]: item for item in recipe["construction_steps"]}

    assert "discover-sources" in steps
    assert steps["discover-sources"]["parameters"]["required_elements"] == ["Xx", "Yy"]
    assert steps["discover-sources"]["parameter_sources"][0]["source_kind"] == "MANIFEST_EVIDENCE"
    assert steps["resolve-sources"]["depends_on"] == ["discover-sources"]
    assert steps["resolve-sources"]["input_bindings"][0]["source_ref"] == "discover-sources.source_artifact_refs"


def test_conflicting_coordination_modes_emit_decision_record_and_block_all_operations():
    result = plan_model_recipe_from_context(
        _planning_input(competing_coordination_modes=True)
    )
    recipe = result["model_recipe"]

    assert result["status"] == "IMPLEMENTATION_GAP"
    assert recipe["status"] == "DRAFT"
    assert any(
        item["subject"] == "model_recipe.coordination_mode"
        for item in result["decision_records"]
    )
    assert all(
        item["execution_status"] == "BLOCKED_SCIENTIFIC_DECISION"
        for item in recipe["construction_steps"]
    )


def test_missing_coordination_graph_is_an_evidence_gap_not_a_coordinate_request():
    result = plan_model_recipe_from_context(_planning_input(topology=False))
    recipe = result["model_recipe"]

    assert any(
        item["code"] == "COORDINATION_TOPOLOGY_NOT_SOURCE_BACKED"
        for item in result["evidence_gaps"]
    )
    assert all(
        item["execution_status"] == "BLOCKED_INPUT"
        for item in recipe["construction_steps"]
    )
    gap = next(
        item for item in result["evidence_gaps"]
        if item["code"] == "COORDINATION_TOPOLOGY_NOT_SOURCE_BACKED"
    )
    assert "coordinates" in gap["minimum_question"]
    assert "not a substitute" in gap["minimum_question"]


def test_v11_executor_refuses_before_provider_call_or_output_directory_creation(tmp_path: Path):
    result = plan_model_recipe_from_context(_planning_input())
    recipe = deepcopy(result["model_recipe"])
    # Adversarially mark planned steps executable. The registry descriptor remains
    # PLANNABLE_ONLY, so the typed executor must still refuse before provider invocation.
    recipe["status"] = "READY_FOR_REVIEW"
    for step in recipe["construction_steps"]:
        step["execution_status"] = "EXECUTABLE"
        step["blocked_reasons"] = []
        step["execution_policy"]["mode"] = "DELEGATE_TO_EXISTING_DAG_EXECUTOR"
    validate_object(recipe, "ModelRecipe")

    output_dir = tmp_path / "must-not-be-created"
    with patch("pipeline_contracts.scientific_planning.structure_generation_adapter.MODEL_PLUGIN_REGISTRY.invoke") as invoke:
        execution = execute_model_recipe(recipe, output_dir=output_dir)

    assert execution["status"] == "TOOL_UNAVAILABLE"
    assert execution["diagnostics"]
    assert not output_dir.exists()
    invoke.assert_not_called()
