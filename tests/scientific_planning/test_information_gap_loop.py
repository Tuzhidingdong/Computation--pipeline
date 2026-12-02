from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline_contracts.scientific_planning.information_gap_loop import (
    ScientificInformationGapLoop,
)


MANIFEST_SHA = "a" * 64
ARTIFACT_SHA = "b" * 64


def _planning_input(*, manifest_sha: str = MANIFEST_SHA) -> dict:
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "synthetic-project",
            "project_run_id": "run-001",
            "target_id": "target-001",
            "manifest_sha256": manifest_sha,
        },
        "provenance": {"manifest_sha256": manifest_sha},
        "evidence_refs": [],
    }


def _recipe(*, supplied: bool = False, artifact: bool = False) -> dict:
    return {
        "schema_version": "1.0.0",
        "recipe_id": "model-recipe-original",
        "model_type": "SYNTHETIC_MODEL",
        "plugin_id": "synthetic-builder",
        "plugin_version": "1.0.0",
        "input_artifact_refs": (
            [{
                "object_type": "DataAnalysisArtifact",
                "object_id": "ART-STRUCTURE-001",
                "schema_version": "1.0.0",
                "sha256": ARTIFACT_SHA,
            }] if artifact else []
        ),
        "source_artifact_refs": [],
        "target_definition": {
            "scientific_role": "synthetic regression target",
            "model_origin": "SUPPLIED" if supplied else "GENERATED",
        },
        "composition": {"X": 1},
        "topology": None,
        "electronic_state": {
            "charge": None,
            "multiplicity": None,
            "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": [{
            "step_id": "construct-model-001",
            "operation_id": "build_synthetic",
            "inputs": ["confirmed_high_level_requirements"],
            "parameters": {"A": 1, "B": 2},
            "expected_artifacts": ["candidate_structure"],
        }],
        "constraints": [],
        "validation_contract": {},
        "source_evidence_refs": [],
        "decision_records": [],
        "evidence_gaps": [],
        "status": "DRAFT",
        "provenance": {
            "source_evidence_refs": [],
            "generated_by": {"component_id": "synthetic-test", "version": "1.0.0"},
            "transform_sha256": MANIFEST_SHA,
        },
        "planning_metadata": {
            "object_type": "ModelRecipe",
            "object_sha256": "c" * 64,
            "source_evidence_refs": [],
            "upstream_sha256s": {},
            "selection_records": [],
            "missing_items": [],
            "planning_status": "DRAFT",
        },
    }


def _gap(field: str, code: str = "MODEL_CONSTRUCTION_INPUT_MISSING") -> dict:
    return {
        "code": code,
        "field_path": field,
        "why_decisive": "The selected capability requires this value before a review-ready recipe can be built.",
        "minimum_question": "Provide the missing value.",
        "accepted_value_shape": "number",
        "accepted_units": "angstrom",
    }


def _planner_result(*fields: str) -> dict:
    gaps = [_gap(field) for field in fields]
    recipe = _recipe()
    recipe["evidence_gaps"] = deepcopy(gaps)
    return {
        "status": "BLOCKED" if gaps else "READY",
        "model_recipe": recipe,
        "evidence_gaps": deepcopy(gaps),
        "implementation_gaps": [],
        "decision_proposals": [],
        "owner_decision_requirements": [],
    }


def _loop(tmp_path) -> ScientificInformationGapLoop:
    return ScientificInformationGapLoop(
        tmp_path,
        project_id="synthetic-project",
        project_run_id="run-001",
    )


def test_manifest_values_a_and_b_are_not_asked_again_only_c_is_pending(tmp_path):
    manifest = {
        "claims": [
            {"field": "builder.A", "value": 1, "source_id": "word-paragraph-4"},
            {"field": "builder.B", "value": 2, "source_id": "word-table-2"},
        ]
    }
    planning_input = _planning_input()
    result = _planner_result(
        "model_recipe.construction_steps.parameters.A",
        "model_recipe.construction_steps.parameters.B",
        "model_recipe.construction_steps.parameters.C",
    )

    state = _loop(tmp_path).evaluate(
        manifest=manifest,
        planning_input=planning_input,
        planner_result=result,
        profile={},
    )

    assert [item["field_path"] for item in state["pending_questions"]] == [
        "model_recipe.construction_steps.parameters.C"
    ]
    assert {item["field_path"] for item in state["suppressed_questions"]} == {
        "model_recipe.construction_steps.parameters.A",
        "model_recipe.construction_steps.parameters.B",
    }
    assert all(item["why_required"] for item in state["pending_questions"])
    assert state["pending_questions"][0]["accepted_units"] == "angstrom"


def test_profile_and_bound_artifact_values_are_inspected_before_questioning(tmp_path):
    manifest = {"claims": []}
    planning_input = _planning_input()
    profile = {"builder": {"lattice_constant_angstrom": 3.6}}
    artifact = {
        "artifact_id": "ART-METADATA-001",
        "metadata": {"cutoff": 450},
    }
    result = _planner_result(
        "model_recipe.construction_steps.parameters.lattice_constant_angstrom",
        "model_recipe.construction_steps.parameters.cutoff",
        "model_recipe.construction_steps.parameters.random_seed",
    )

    state = _loop(tmp_path).evaluate(
        manifest=manifest,
        planning_input=planning_input,
        planner_result=result,
        profile=profile,
        bound_artifacts=[artifact],
    )

    assert [item["field_path"] for item in state["pending_questions"]] == [
        "model_recipe.construction_steps.parameters.random_seed"
    ]


def test_existing_supplied_structure_skips_irrelevant_builder_geometry_questions(tmp_path):
    result = _planner_result(
        "model_recipe.construction_steps.parameters.vacuum_angstrom",
        "model_recipe.construction_steps.parameters.number_of_shells",
    )
    result["model_recipe"] = _recipe(supplied=True, artifact=True)
    result["model_recipe"]["evidence_gaps"] = deepcopy(result["evidence_gaps"])

    state = _loop(tmp_path).evaluate(
        manifest={"claims": []},
        planning_input=_planning_input(),
        planner_result=result,
        profile={},
    )

    assert state["pending_questions"] == []
    assert len(state["suppressed_questions"]) == 2
    assert all(
        row["reason"].startswith("A hash-bound supplied structure")
        for row in state["suppressed_questions"]
    )


def test_conflicting_sources_show_both_values_and_provenance(tmp_path):
    manifest = {
        "claims": [{
            "field": "electronic.charge",
            "value": 0,
            "source_id": "manifest-claim-charge",
            "source_uri": "manifest://paragraph/9",
        }]
    }
    profile = {"electronic": {"charge": -1}}
    result = _planner_result(
        "model_recipe.construction_steps.parameters.charge",
        "MODEL_PARAMETER_CONFLICT",
    )

    state = _loop(tmp_path).evaluate(
        manifest=manifest,
        planning_input=_planning_input(),
        planner_result=result,
        profile=profile,
    )

    assert len(state["pending_questions"]) == 1
    question = state["pending_questions"][0]
    assert question["classification"] == "CONFLICTING_SOURCE_VALUES"
    assert len(question["source_information"]) == 2
    provenance_ids = {
        source["source_id"]
        for group in question["source_information"]
        for source in group["provenance"]
    }
    assert "manifest-claim-charge" in provenance_ids
    assert "profile:electronic.charge" in provenance_ids
    assert "Which source/value should govern" in question["question"]


@pytest.mark.parametrize(
    "code",
    ["MODEL_BUILDER_UNAVAILABLE", "PARSER_UNAVAILABLE", "STRUCTURE_PLUGIN_REGISTRY_UNAVAILABLE"],
)
def test_missing_builder_or_parser_is_a_software_blocker_not_a_question(tmp_path, code):
    result = _planner_result()
    result["implementation_gaps"] = [{
        "code": code,
        "field_path": "model_recipe.plugin_id",
        "why_decisive": "The required executable capability is not installed.",
    }]

    state = _loop(tmp_path).evaluate(
        manifest={"claims": []},
        planning_input=_planning_input(),
        planner_result=result,
    )

    assert state["pending_questions"] == []
    assert len(state["blocking_software_gaps"]) == 1
    assert state["blocking_software_gaps"][0]["code"] == code


def test_file_integrity_failure_is_technical_not_a_scientific_question(tmp_path):
    result = _planner_result()
    result["evidence_gaps"] = [{
        "code": "STRUCTURE_ARTIFACT_SHA_MISMATCH",
        "field_path": "model.structure_artifact.sha256",
        "why_decisive": "Resolved bytes differ from the registered Artifact digest.",
        "minimum_question": "Restore the exact registered bytes.",
    }]

    state = _loop(tmp_path).evaluate(
        manifest={"claims": []},
        planning_input=_planning_input(),
        planner_result=result,
    )

    assert state["pending_questions"] == []
    assert state["technical_blockers"][0]["code"] == "STRUCTURE_ARTIFACT_SHA_MISMATCH"


def test_ordinary_answer_is_immutable_user_input_and_reused_on_same_run_context(tmp_path):
    manifest = {
        "claims": [
            {"field": "builder.A", "value": 1, "source_id": "manifest-A"},
            {"field": "builder.B", "value": 2, "source_id": "manifest-B"},
        ]
    }
    planning_input = _planning_input()
    field = "model_recipe.construction_steps.parameters.C"
    base_result = _planner_result(field)
    loop = _loop(tmp_path)
    first_state = loop.evaluate(
        manifest=manifest,
        planning_input=planning_input,
        planner_result=base_result,
    )
    question = first_state["pending_questions"][0]

    record = loop.record_answer(
        first_state,
        question_id=question["question_id"],
        answer=3,
        responder_identity="operator-session-7",
    )

    assert record["record_type"] == "ScientificClarificationRecord"
    assert record["answer_source_kind"] == "USER_SUPPLIED"
    assert record["original_answer"] == 3
    assert record["normalized_value"] == 3
    assert record["responder"]["identity"] == "operator-session-7"
    assert record["responder"]["trust_level"] == "CALLER_ASSERTED_UNVERIFIED"
    assert record["responder"]["owner_authority"] is False
    assert "source_type" not in record
    assert "source_evidence_refs" not in record
    assert record["parent_manifest_sha256"] == MANIFEST_SHA
    assert record["parent_planning_input_sha256"] == first_state["parent_planning_input_sha256"]
    assert record["record_sha256"]
    assert record["record_path"]

    next_state = loop.evaluate(
        manifest=manifest,
        planning_input=planning_input,
        planner_result=base_result,
    )
    assert next_state["pending_questions"] == []
    assert next_state["answered_questions"][0]["field_path"] == field

    replanned = loop.replan(
        lambda: deepcopy(base_result),
        manifest=manifest,
        planning_input=planning_input,
    )
    effective = replanned["planner_result"]["model_recipe"]
    params = effective["construction_steps"][0]["parameters"]
    assert params == {"A": 1, "B": 2, "C": 3}
    assert replanned["planner_result"]["status"] == "READY"
    assert effective["status"] == "READY_FOR_REVIEW"
    assert effective["source_evidence_refs"] == []
    assert effective["planning_metadata"]["upstream_sha256s"][
        "clarification_" + record["clarification_id"]
    ] == record["record_sha256"]
    assert replanned["applied_clarifications"][0]["answer_source_kind"] == "USER_SUPPLIED"
    assert replanned["state"]["replan_status"] == "REPLANNED_WITH_USER_INPUT"


def test_manifest_change_invalidates_answer_and_requires_a_new_evaluation(tmp_path):
    manifest = {"claims": []}
    planning_input = _planning_input()
    field = "model_recipe.construction_steps.parameters.C"
    result = _planner_result(field)
    loop = _loop(tmp_path)

    state = loop.evaluate(
        manifest=manifest,
        planning_input=planning_input,
        planner_result=result,
    )
    loop.record_answer(
        state,
        question_id=state["pending_questions"][0]["question_id"],
        answer=3,
    )

    changed_input = _planning_input(manifest_sha="d" * 64)
    changed_state = loop.evaluate(
        manifest=manifest,
        planning_input=changed_input,
        planner_result=result,
    )

    assert len(changed_state["pending_questions"]) == 1
    assert len(changed_state["invalidated_clarifications"]) == 1
    assert "parent_manifest_sha256" in changed_state["invalidated_clarifications"][0]["invalidated_fields"]
    assert changed_state["replan_status"] == "AWAITING_SCIENTIFIC_INFORMATION"


def test_protected_owner_decision_never_accepts_an_ordinary_chat_answer(tmp_path):
    field = "model_recipe.electronic_state.multiplicity"
    result = _planner_result(field)
    result["owner_decision_requirements"] = [{
        "field_path": field,
        "reason": "Multiplicity requires the designated scientific Owner decision.",
    }]
    result["decision_proposals"] = [{
        "classification": "GENUINE_SCIENTIFIC_DECISION",
        "subject": field,
        "requires_user_approval": True,
        "question": "Select the approved multiplicity.",
    }]

    loop = _loop(tmp_path)
    state = loop.evaluate(
        manifest={"claims": []},
        planning_input=_planning_input(),
        planner_result=result,
    )

    assert state["pending_questions"] == []
    assert state["authorization_requirements"]
    assert state["replan_status"] == "AWAITING_OWNER_AUTHORIZATION"
    with pytest.raises(ValueError, match="not currently pending"):
        loop.record_answer(
            state,
            question_id="invented-owner-question",
            answer=2,
            responder_identity="Project Owner",
        )


def test_conflict_resolution_selects_exact_source_value_without_overwriting_sources(tmp_path):
    manifest = {
        "claims": [{
            "field": "electronic.charge",
            "value": 0,
            "source_id": "manifest-charge",
        }]
    }
    profile = {"electronic": {"charge": -1}}
    field = "model_recipe.construction_steps.parameters.charge"
    result = _planner_result(field)
    loop = _loop(tmp_path)
    state = loop.evaluate(
        manifest=manifest,
        planning_input=_planning_input(),
        planner_result=result,
        profile=profile,
    )
    question = state["pending_questions"][0]
    profile_source_id = "profile:electronic.charge"

    record = loop.record_answer(
        state,
        question_id=question["question_id"],
        answer={"select_source_id": profile_source_id},
    )

    assert record["original_answer"] == {"select_source_id": profile_source_id}
    assert record["normalized_value"] == -1
    assert record["selected_source"]["source_id"] == profile_source_id
    assert record["answer_source_kind"] == "USER_SUPPLIED"
    assert record["relevant_source_refs"] == []
    # The original Manifest and Profile are caller-owned source records and are
    # never rewritten by the clarification service.
    assert manifest["claims"][0]["value"] == 0
    assert profile["electronic"]["charge"] == -1
