from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from pipeline_contracts.workflow import WorkflowStore
from pipeline_contracts.scientific_context.store import ScientificContextStore
from pipeline_contracts.scientific_planning.information_gap_loop import (
    ContextStoreUnavailable,
    InformationGapError,
    InformationGapLoop,
)


MANIFEST_SHA = "1" * 64
PROFILE_SHA = "2" * 64
SOURCE_A_SHA = "3" * 64
SOURCE_B_SHA = "4" * 64


class FakeScientificContextStore:
    """Synthetic implementation of the shared #261 API; never a second database."""

    def __init__(self):
        self.records = []
        self.calls = []

    def get_records(
        self, *, project_id, project_run_id, target_id,
        source_kind, field_paths=None,
    ):
        self.calls.append(("get_records", project_id, project_run_id, target_id, source_kind))
        selected = [
            dict(item) for item in self.records
            if item["project_id"] == project_id
            and item["project_run_id"] == project_run_id
            and item.get("target_id") == target_id
            and item["source_kind"] == source_kind
        ]
        if field_paths is not None:
            wanted = set(field_paths)
            selected = [item for item in selected if item["field_path"] in wanted]
        return selected

    def record_user_answer(
        self, *, project_id, project_run_id, target_id, field_path,
        original_answer, normalized_value, unit, parent_manifest_sha256,
        parent_planning_input_sha256, source_refs, dependencies, question_id,
    ):
        # The identity below belongs to this test provider. The loop does not
        # accept or forward a caller-provided username/authority claim.
        payload = {
            "record_id": f"ctx-{len(self.records) + 1}",
            "project_id": project_id,
            "project_run_id": project_run_id,
            "target_id": target_id,
            "field_path": field_path,
            "source_kind": "USER_ANSWER",
            "original_answer": original_answer,
            "normalized_value": normalized_value,
            "value": normalized_value if normalized_value is not None else original_answer,
            "unit": unit,
            "source_refs": list(source_refs),
            "dependencies": dict(dependencies),
            "parent_manifest_sha256": parent_manifest_sha256,
            "parent_planning_input_sha256": parent_planning_input_sha256,
            "question_id": question_id,
            "trust_level": "USER_SUPPLIED",
            "responder": "synthetic-test-provider-principal",
            "created_at": "2026-12-02T00:00:00Z",
            "status": "VALID",
        }
        payload["record_sha256"] = hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
        self.records.append(payload)
        return dict(payload)


@pytest.fixture
def workflow_store(tmp_path):
    store = WorkflowStore(tmp_path / "state.sqlite")
    yield store
    store.close()


def _ref(evidence_id, sha):
    return {
        "evidence_id": evidence_id,
        "source_type": "document",
        "source_uri": f"synthetic://{evidence_id}",
        "source_sha256": sha,
        "locator": {"kind": "fixture", "value": evidence_id},
        "scope": "SYNTHETIC TEST ONLY",
        "notes": "Synthetic provenance fixture.",
    }


def _claim(field_path, value, evidence_id="source-a", *, target_id=None):
    result = {
        "field_path": field_path,
        "value": value,
        "claim_status": "CONFIRMED",
        "claim_id": f"claim-{field_path}",
        "evidence_ids": [evidence_id],
    }
    if target_id is not None:
        result["target_id"] = target_id
    return result


def _planning_input(*claims, manifest_sha=MANIFEST_SHA, target_id="target-1"):
    project = {
        "project_id": "project-synthetic",
        "project_run_id": "run-synthetic-1",
        "manifest_sha256": manifest_sha,
    }
    if target_id is not None:
        project["target_id"] = target_id
    refs = {
        "source-a": _ref("source-a", SOURCE_A_SHA),
        "source-b": _ref("source-b", SOURCE_B_SHA),
    }
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": project,
        "provenance": {"manifest_sha256": manifest_sha},
        "scientific_goals": [],
        "systems": [],
        "task_intents": [],
        "model_requirements": list(claims),
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": list(refs.values()),
        "unresolved_or_unmapped": [],
    }


def _missing(field_path):
    return {
        "status": "BLOCKED",
        "evidence_gaps": [{
            "code": "MODEL_CONSTRUCTION_INPUT_MISSING",
            "field_path": field_path,
            "message": f"The selected registered capability requires {field_path}.",
            "recommended_action": f"Provide the explicit value for {field_path}.",
            "value_contract": "One explicit scalar value; preserve the declared source unit.",
            "unit": "angstrom",
        }],
        "implementation_gaps": [],
        "owner_decision_requirements": [],
        "decision_proposals": [],
        "model_recipe": None,
    }


class _RunScopedTestLoop(InformationGapLoop):
    def evaluate(self, **kwargs):
        # Most fixture cases intentionally test explicit inheritance of Run/Profile
        # inputs into one selected target. The isolation test below uses the
        # strict default directly.
        kwargs.setdefault("allow_run_scoped_sources", True)
        return super().evaluate(**kwargs)


def _loop(workflow_store, context_store):
    return _RunScopedTestLoop(workflow_store, context_store=context_store)


def test_only_missing_field_is_asked_and_manifest_values_are_not_repeated(workflow_store):
    context = FakeScientificContextStore()
    planning_input = _planning_input(
        _claim("model_requirements.parameter_a", 10),
        _claim("model_requirements.parameter_b", 20),
    )
    result = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=planning_input,
        planner_result=_missing("model_recipe.construction_steps.parameters.parameter_c"),
        profile={},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )

    assert [item["field_path"] for item in result["pending_questions"]] == [
        "model_recipe.construction_steps.parameters.parameter_c"
    ]
    assert result["pending_questions"][0]["accepted_value_shape"].startswith("One explicit")
    assert result["pending_questions"][0]["unit"] == "angstrom"
    assert result["replan_status"] == "WAITING_FOR_USER"


def test_scientific_clarification_contains_owner_facing_choice_and_word_clue(workflow_store):
    context = FakeScientificContextStore()
    planner_result = _missing("model_requirements.charge")
    planner_result["evidence_gaps"][0]["source_refs"] = [{
        "source_kind": "MANIFEST",
        "title": "Frozen computational plan",
        "locator": {"page": 3, "table": 1},
    }]
    result = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=_planning_input(),
        planner_result=planner_result,
        profile={},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )

    question = result["pending_questions"][0]
    display = question["owner_facing"]
    assert display["audience"] == "OWNER"
    assert display["decision_required"] is True
    assert "体系总电荷" in display["question_zh"]
    assert "第3页" in display["word_source_clue_zh"]
    assert [item["option_id"] for item in display["options"]] == ["A", "B", "C"]
    assert display["recommended_option_id"] == "C"
    assert all(item["accuracy_impact"] and item["runtime_impact"] and item["core_hour_impact"]
               for item in display["options"])
    assert "JSON" in display["answer_format"]
    assert "model_requirements.charge" not in display["question_zh"]
    assert "schema" not in display["question_zh"].casefold()


def test_engineering_clarification_is_not_escalated_to_owner(workflow_store):
    context = FakeScientificContextStore()
    result = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=_planning_input(),
        planner_result=_missing("integrations.owner_authorizer.factory_path"),
        profile={},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )

    assert result["pending_questions"] == []
    assert result["owner_decision_requirements"] == []
    assert result["replan_status"] == "BLOCKED_TECHNICAL"
    assert any(
        item["kind"] == "INTERNAL_ENGINEERING_HANDLED_BY_EXECUTION_AGENT"
        for item in result["classified_blockers"]
    )
    assert result["blocking_technical_failures"]


def test_compact_owner_choices_are_recorded_as_user_answers_not_approval(workflow_store):
    context = FakeScientificContextStore()
    loop = _loop(workflow_store, context)
    planning_input = _planning_input(_claim("model_requirements.charge", 1))
    result = loop.evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=planning_input,
        planner_result=_missing("model_requirements.charge"),
        profile={"charge": 2},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )

    assert result["pending_questions"][0]["blocker_kind"] == "SOURCE_CONFLICT"
    submitted = loop.submit_compact_choices(result["pending_questions"], "1A")

    assert submitted["status"] == "ANSWERS_RECORDED"
    assert len(context.records) == 1
    assert context.records[0]["source_kind"] == "USER_ANSWER"
    assert context.records[0]["field_path"] == "model_requirements.charge"
    assert context.records[0]["normalized_value"] in {1, 2}
    assert submitted["authorization_granted"] is False
    assert submitted["freeze_granted"] is False
    assert submitted["submission_authorized"] is False


def test_compact_owner_choices_do_not_partially_record_when_choice_needs_follow_up(workflow_store):
    context = FakeScientificContextStore()
    loop = _loop(workflow_store, context)
    result = loop.evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=_planning_input(),
        planner_result=_missing("model_requirements.charge"),
        profile={},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )

    submitted = loop.submit_compact_choices(result["pending_questions"], "1C")

    assert submitted["status"] == "NEEDS_FOLLOW_UP"
    assert submitted["recorded_answers"] == []
    assert context.records == []


def test_engineering_owner_requirement_remains_a_technical_blocker(workflow_store):
    context = FakeScientificContextStore()
    planner_result = _missing("model_requirements.model_family")
    planner_result["evidence_gaps"] = []
    planner_result["owner_decision_requirements"] = [{
        "decision_key": "owner_authorizer",
        "message": "The trusted integration callback is missing.",
    }]
    result = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=_planning_input(),
        planner_result=planner_result,
        profile={},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )

    assert result["pending_questions"] == []
    assert result["owner_decision_requirements"] == []
    assert result["replan_status"] == "BLOCKED_TECHNICAL"
    assert result["blocking_technical_failures"]
    assert any(
        item["kind"] == "INTERNAL_ENGINEERING_HANDLED_BY_EXECUTION_AGENT"
        for item in result["classified_blockers"]
    )


def test_existing_supplied_structure_bypasses_builder_geometry_questions(workflow_store):
    context = FakeScientificContextStore()
    planning_input = _planning_input()
    planner_result = _missing("model_recipe.construction_steps.parameters.shape")
    planner_result["model_recipe"] = {
        "target_definition": {"model_origin": "SUPPLIED"},
        "input_artifact_refs": [{
            "object_type": "DataAnalysisArtifact",
            "object_id": "synthetic-structure",
            "schema_version": "1.0.0",
            "sha256": SOURCE_A_SHA,
        }],
    }

    result = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=planning_input,
        planner_result=planner_result,
        profile={},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )

    assert result["pending_questions"] == []
    assert any(
        item["kind"] == "IRRELEVANT_BUILDER_INPUT_BYPASSED_BY_SUPPLIED_STRUCTURE"
        for item in result["classified_blockers"]
    )


def test_conflicting_manifest_and_profile_values_keep_both_provenances(workflow_store):
    context = FakeScientificContextStore()
    planning_input = _planning_input(_claim("model_requirements.charge", 1))
    result = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=planning_input,
        planner_result=_missing("model_requirements.charge"),
        profile={"charge": 2},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )

    question = result["pending_questions"][0]
    assert question["blocker_kind"] == "SOURCE_CONFLICT"
    assert {item["source_kind"] for item in question["conflicting_options"]} == {
        "MANIFEST", "PROJECT_PROFILE"
    }
    assert len(question["source_refs"]) == 2
    assert all(item["source_refs"] for item in question["conflicting_options"])
    stored = workflow_store._db.execute(
        "SELECT question_json FROM information_gap_questions WHERE question_id=?",
        (question["question_id"],),
    ).fetchone()["question_json"]
    assert '"value":1' not in stored
    assert '"value":2' not in stored
    assert "conflicting_options" not in stored
    assert "source_blocker" not in stored
    # Re-evaluation rebuilds the live options from their original source records.
    repeated = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=planning_input,
        planner_result=_missing("model_requirements.charge"),
        profile={"charge": 2},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )
    assert len(repeated["pending_questions"][0]["conflicting_options"]) == 2


def test_missing_builder_suppresses_all_user_questions(workflow_store):
    context = FakeScientificContextStore()
    planner_result = _missing("model_recipe.construction_steps.parameters.shape")
    planner_result["implementation_gaps"] = [{
        "code": "MODEL_BUILDER_UNAVAILABLE",
        "message": "The registered Builder plugin is not installed.",
    }]

    result = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=_planning_input(),
        planner_result=planner_result,
        profile={},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )

    assert result["pending_questions"] == []
    assert result["blocking_software_gaps"]
    assert result["replan_status"] == "BLOCKED_SOFTWARE"


def test_missing_context_store_does_not_expose_non_persistable_questions(workflow_store):
    result = InformationGapLoop(workflow_store).evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=_planning_input(),
        planner_result=_missing("model_recipe.construction_steps.parameters.parameter_c"),
        profile={},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )
    assert result["pending_questions"] == []
    assert result["replan_status"] == "BLOCKED_CONTEXT_STORE_UNAVAILABLE"
    assert any(
        item["code"] == "SCIENTIFIC_CONTEXT_STORE_UNAVAILABLE"
        for item in result["blocking_software_gaps"]
    )


def test_ordinary_answer_is_user_answer_only_and_suppresses_duplicate_question(workflow_store):
    context = FakeScientificContextStore()
    loop = _loop(workflow_store, context)
    planning_input = _planning_input()
    planner_result = _missing("model_recipe.construction_steps.parameters.distance")
    first = loop.evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=planning_input,
        planner_result=planner_result,
        profile={},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )
    question = first["pending_questions"][0]
    recorded = loop.submit_answer(question["question_id"], "2.5 angstrom")

    assert recorded["status"] == "ANSWER_RECORDED"
    assert recorded["source_kind"] == "USER_ANSWER"
    assert recorded["literature_evidence_created"] is False
    assert recorded["owner_decision_record_created"] is False
    assert recorded["owner_approval_granted"] is False
    assert context.records[0]["original_answer"] == "2.5 angstrom"
    assert context.records[0]["trust_level"] == "USER_SUPPLIED"

    second = loop.evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=planning_input,
        planner_result=planner_result,
        profile={},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )
    assert second["pending_questions"] == []
    assert any(item["field_path"].endswith("distance") for item in second["answered_questions"])
    request = loop.build_replan_request(
        session_id=first["session_id"],
        planning_input=planning_input,
        profile_sha256=PROFILE_SHA,
        planner_result=planner_result,
    )
    assert request["status"] == "READY"
    assert request["user_answers_are_not_evidence"] is True
    assert request["user_answers_are_not_owner_approval"] is True
    assert request["user_answer_context"][0]["original_answer"] == "2.5 angstrom"


def test_changed_manifest_invalidates_same_run_answer_context(workflow_store):
    context = FakeScientificContextStore()
    loop = _loop(workflow_store, context)
    original_input = _planning_input()
    planner_result = _missing("model_recipe.construction_steps.parameters.distance")
    first = loop.evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=original_input, planner_result=planner_result,
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    loop.submit_answer(first["pending_questions"][0]["question_id"], "2.5 angstrom")

    changed_input = _planning_input(manifest_sha="5" * 64)
    second = loop.evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=changed_input, planner_result=planner_result,
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    assert second["stale_answer_records"]
    assert second["session_id"] != first["session_id"]
    assert second["pending_questions"]


def test_formal_owner_decision_cannot_be_answered_as_chat_text(workflow_store):
    context = FakeScientificContextStore()
    planner_result = _missing("model_recipe.target_definition.scientific_role")
    planner_result["owner_decision_requirements"] = [{
        "decision_key": "model_recipe.target_definition.scientific_role",
        "question": "Which role should this model represent?",
        "value_contract": "Explicit scientific role plus trusted authorization.",
    }]
    result = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=_planning_input(), planner_result=planner_result,
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    assert result["pending_questions"] == []
    owner_question = result["owner_decision_requirements"][0]
    assert owner_question["response_mode"] == "TRUSTED_OWNER_AUTHORIZATION"
    with pytest.raises(InformationGapError):
        _loop(workflow_store, context).submit_answer(owner_question["question_id"], "approved")


def test_all_question_state_uses_the_existing_workflowstore_database(workflow_store):
    loop = _loop(workflow_store, FakeScientificContextStore())
    result = loop.evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=_planning_input(),
        planner_result=_missing("model_recipe.construction_steps.parameters.distance"),
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    databases = workflow_store._db.execute("PRAGMA database_list").fetchall()
    attached_files = [row["file"] for row in databases if row["file"]]
    assert attached_files == [str(workflow_store.path)]
    assert workflow_store._db.execute(
        "SELECT COUNT(*) FROM information_gap_sessions WHERE session_id=?",
        (result["session_id"],),
    ).fetchone()[0] == 1


def test_replan_requires_a_separate_user_answer_source_adapter(workflow_store):
    context = FakeScientificContextStore()
    loop = _loop(workflow_store, context)
    planning_input = _planning_input()
    planner_result = _missing("model_recipe.construction_steps.parameters.distance")
    result = loop.evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=planning_input, planner_result=planner_result,
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    loop.submit_answer(result["pending_questions"][0]["question_id"], "2.5 angstrom")
    blocked = loop.replan(
        session_id=result["session_id"], planning_input=planning_input,
        profile_sha256=PROFILE_SHA, planner_result=planner_result,
        planner_adapter=lambda planning_input: {"status": "READY"},
    )
    assert blocked["status"] == "BLOCKED_SOFTWARE"
    assert blocked["replan_status"] == "REPLAN_ADAPTER_UNSUPPORTED"


def test_context_store_is_required_for_answer_submission(workflow_store):
    loop = InformationGapLoop(workflow_store)
    with pytest.raises(ContextStoreUnavailable):
        loop.submit_answer("unknown-question", "answer")


def test_unlinked_confirmed_manifest_claim_does_not_suppress_a_question(workflow_store):
    context = FakeScientificContextStore()
    planning_input = _planning_input(
        _claim("model_requirements.distance", 9, evidence_id="not-registered")
    )
    result = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=planning_input,
        planner_result=_missing("model_recipe.construction_steps.parameters.distance"),
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    assert len(result["pending_questions"]) == 1
    assert result["pending_questions"][0]["field_path"].endswith("distance")


def test_no_blockers_does_not_require_context_store(workflow_store):
    result = InformationGapLoop(workflow_store).evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=_planning_input(),
        planner_result={
            "status": "READY",
            "evidence_gaps": [],
            "implementation_gaps": [],
            "owner_decision_requirements": [],
            "decision_proposals": [],
            "model_recipe": {"status": "READY_FOR_REVIEW"},
        },
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    assert result["replan_status"] == "NO_CLARIFICATION_NEEDED"
    assert result["blocking_software_gaps"] == []


def test_question_identity_changes_when_planner_result_changes(workflow_store):
    context = FakeScientificContextStore()
    loop = _loop(workflow_store, context)
    planning_input = _planning_input()
    first_planner_result = _missing("model_recipe.construction_steps.parameters.distance")
    second_planner_result = _missing("model_recipe.construction_steps.parameters.distance")
    second_planner_result["evidence_gaps"][0]["message"] = "The Planner's requirement text changed."

    first = loop.evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=planning_input, planner_result=first_planner_result,
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    second = loop.evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=planning_input, planner_result=second_planner_result,
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    assert first["session_id"] != second["session_id"]
    assert first["pending_questions"][0]["question_id"] != second["pending_questions"][0]["question_id"]


def test_run_scoped_manifest_claim_is_not_implicitly_inherited_by_a_target(workflow_store):
    context = FakeScientificContextStore()
    planning_input = _planning_input(
        _claim("model_requirements.distance", 6, target_id=None)
    )
    result = InformationGapLoop(workflow_store, context_store=context).evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=planning_input,
        planner_result=_missing("model_recipe.construction_steps.parameters.distance"),
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    assert len(result["pending_questions"]) == 1


def test_compatible_replanner_receives_user_answers_separately_and_suppresses_field():
    context = FakeScientificContextStore()
    path = __import__("pathlib").Path(":memory:")
    store = WorkflowStore(path)
    try:
        loop = _loop(store, context)
        planning_input = _planning_input()
        planner_result = _missing("model_recipe.construction_steps.parameters.distance")
        evaluation = loop.evaluate(
            project_id="project-synthetic", project_run_id="run-synthetic-1",
            planning_input=planning_input, planner_result=planner_result,
            profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
        )
        loop.submit_answer(evaluation["pending_questions"][0]["question_id"], "2.5 angstrom")
        received = {}

        def adapter(
            *, planning_input, user_answer_context, target_id,
            suppressed_field_paths, suppressed_question_ids,
        ):
            received.update({
                "planning_input": planning_input,
                "user_answer_context": user_answer_context,
                "target_id": target_id,
                "suppressed_field_paths": suppressed_field_paths,
                "suppressed_question_ids": suppressed_question_ids,
            })
            return {"status": "READY", "evidence_gaps": []}

        result = loop.replan(
            session_id=evaluation["session_id"],
            planning_input=planning_input,
            profile_sha256=PROFILE_SHA,
            planner_result=planner_result,
            planner_adapter=adapter,
        )
        assert result["status"] == "REPLANNED"
        assert received["target_id"] == "target-1"
        assert received["suppressed_field_paths"] == [
            "model_recipe.construction_steps.parameters.distance"
        ]
        assert received["user_answer_context"][0]["source_kind"] == "USER_ANSWER"
        assert received["planning_input"] == planning_input
    finally:
        store.close()


def test_user_answer_is_never_reused_across_targets_in_same_run(workflow_store):
    context = FakeScientificContextStore()
    loop = _loop(workflow_store, context)
    planning_input = _planning_input(target_id=None)
    planner_result = _missing("model_recipe.construction_steps.parameters.distance")
    first = loop.evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=planning_input, planner_result=planner_result,
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    loop.submit_answer(first["pending_questions"][0]["question_id"], "2.5 angstrom")

    second = loop.evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=planning_input, planner_result=planner_result,
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-2",
    )
    assert second["pending_questions"]
    assert second["pending_questions"][0]["target_id"] == "target-2"
    assert second["answered_questions"] == []


def test_declared_supplied_structure_without_digest_pinned_artifact_does_not_bypass(workflow_store):
    context = FakeScientificContextStore()
    planner_result = _missing("model_recipe.construction_steps.parameters.shape")
    planner_result["model_recipe"] = {
        "target_definition": {"model_origin": "SUPPLIED"},
        "input_artifact_refs": [],
    }
    result = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=_planning_input(), planner_result=planner_result,
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    assert len(result["pending_questions"]) == 1
    assert not any(
        item["kind"] == "IRRELEVANT_BUILDER_INPUT_BYPASSED_BY_SUPPLIED_STRUCTURE"
        for item in result["classified_blockers"]
    )


def test_manifest_selected_target_mismatch_is_rejected(workflow_store):
    with pytest.raises(InformationGapError, match="does not match"):
        _loop(workflow_store, FakeScientificContextStore()).evaluate(
            project_id="project-synthetic", project_run_id="run-synthetic-1",
            planning_input=_planning_input(target_id="target-1"),
            planner_result=_missing("model_recipe.construction_steps.parameters.distance"),
            profile={}, profile_sha256=PROFILE_SHA, target_id="target-2",
        )


def test_supplied_structure_in_manifest_is_recognized_when_planner_recipe_is_blocked(workflow_store):
    context = FakeScientificContextStore()
    planning_input = _planning_input(
        _claim("model_requirements.model_origin", "SUPPLIED")
    )
    planning_input["input_artifact_refs"] = [{
        "object_type": "DataAnalysisArtifact",
        "object_id": "synthetic-structure-from-manifest",
        "schema_version": "1.0.0",
        "sha256": SOURCE_A_SHA,
    }]
    result = _loop(workflow_store, context).evaluate(
        project_id="project-synthetic", project_run_id="run-synthetic-1",
        planning_input=planning_input,
        planner_result=_missing("model_recipe.construction_steps.parameters.shape"),
        profile={}, profile_sha256=PROFILE_SHA, target_id="target-1",
    )
    assert result["pending_questions"] == []
    assert any(
        item["kind"] == "IRRELEVANT_BUILDER_INPUT_BYPASSED_BY_SUPPLIED_STRUCTURE"
        for item in result["classified_blockers"]
    )

def test_answer_literal_round_trips_through_real_context_store(workflow_store):
    context = ScientificContextStore(workflow_store)
    loop = _loop(workflow_store, context)
    first = loop.evaluate(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        planning_input=_planning_input(),
        planner_result=_missing("model_recipe.construction_steps.parameters.smiles"),
        profile={},
        profile_sha256=PROFILE_SHA,
        target_id="target-1",
    )
    question = first["pending_questions"][0]
    recorded = loop.submit_answer(question["question_id"], "[H][H]")

    assert recorded["status"] == "ANSWER_RECORDED"
    records = context.get_records(
        project_id="project-synthetic",
        project_run_id="run-synthetic-1",
        target_id="target-1",
        source_kind="USER_ANSWER",
    )
    assert len(records) == 1
    assert records[0]["value"] == "[H][H]"
    assert records[0]["original_answer"] == "[H][H]"
    assert records[0]["trust_level"] == "UNVERIFIED"
    assert records[0]["confirmation_status"] == "UNCONFIRMED"
    assert records[0]["created_by"] is None
