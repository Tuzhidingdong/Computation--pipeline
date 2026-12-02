from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.user_answer_context import (
    USER_ANSWER_CONTEXT_SCHEMA,
    USER_ANSWER_CONTEXT_VERSION,
    UserAnswerContextError,
    build_user_answer_context,
    build_user_answer_context_for_run,
    create_user_answer_planner_adapter,
    validate_user_answer_context,
)


MANIFEST_SHA = "1" * 64
PROFILE_SHA = "2" * 64


def _planning_input() -> dict:
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "project-synthetic",
            "project_run_id": "run-synthetic-001",
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": "3" * 64,
        },
        "evidence_refs": [],
    }


def _record(
    planning_input: dict,
    *,
    value=42,
    target_id: str | None = "target-1",
    field_path: str = "model_recipe.construction_steps.parameters.random_seed",
    record_id: str = "scr-synthetic-001",
    dependencies: dict | None = None,
) -> dict:
    project = planning_input["project"]
    deps = dependencies or {
        "parent_manifest_sha256": MANIFEST_SHA,
        "parent_planning_input_sha256": canonical_sha256(planning_input),
        "profile_sha256": PROFILE_SHA,
        "target_id": target_id,
    }
    payload = {
        "record_id": record_id,
        "schema_version": "1.0.0",
        "project_id": project["project_id"],
        "project_run_id": project["project_run_id"],
        "target_id": target_id,
        "field_path": field_path,
        "value": value,
        "original_answer": "The explicit answer supplied by the user",
        "unit": None,
        "data_type": None,
        "source_kind": "USER_ANSWER",
        "source_ref": None,
        "source_refs": [{"kind": "clarification_question", "ref": "question-synthetic-001"}],
        "source_sha256": None,
        "locator": None,
        "source_metadata": {"question_id": "question-synthetic-001"},
        "trust_level": "UNVERIFIED",
        "confirmation_status": "UNCONFIRMED",
        "generated_by": None,
        "stage": None,
        "created_at": "2026-12-02T00:00:00Z",
        "created_by": None,
        "dependencies": deps,
        "dependency_summary": None,
        "version": 1,
        "supersedes_record_id": None,
    }
    return {
        **payload,
        "record_sha256": canonical_sha256(payload),
        "lifecycle_state": "ACTIVE",
    }


class _FakeContextStore:
    def __init__(self, records):
        self.records = tuple(deepcopy(records))
        self.calls = []

    def get_records(
        self, *, project_id, project_run_id, target_id,
        source_kind, field_paths=None, include_superseded=True,
    ):
        self.calls.append({
            "project_id": project_id,
            "project_run_id": project_run_id,
            "target_id": target_id,
            "source_kind": source_kind,
            "field_paths": tuple(field_paths or ()),
            "include_superseded": include_superseded,
        })
        return tuple(
            deepcopy(item)
            for item in self.records
            if item["project_id"] == project_id
            and item["project_run_id"] == project_run_id
            and item["target_id"] == target_id
            and item["source_kind"] == source_kind
            and (field_paths is None or item["field_path"] in field_paths)
        )


def _summary(record):
    return {
        "record_id": record["record_id"],
        "record_sha256": record["record_sha256"],
        "source_kind": "USER_ANSWER",
        "field_path": record["field_path"],
        "original_answer": record["original_answer"],
        "normalized_value": record["value"],
        "unit": record["unit"],
        "target_id": record["target_id"],
        "dependencies": deepcopy(record["dependencies"]),
    }


def test_versioned_user_answer_context_preserves_full_provenance_and_scope():
    planning_input = _planning_input()
    record = _record(planning_input)
    context = build_user_answer_context(
        planning_input, target_id="target-1", records=[record],
    )

    assert context["schema"] == USER_ANSWER_CONTEXT_SCHEMA
    assert context["schema_version"] == USER_ANSWER_CONTEXT_VERSION
    assert context["project_id"] == "project-synthetic"
    assert context["run_id"] == "run-synthetic-001"
    assert context["target_id"] == "target-1"
    assert context["records"][0]["record_id"] == record["record_id"]
    assert context["records"][0]["original_answer"] == record["original_answer"]
    assert context["records"][0]["trust_level"] == "UNVERIFIED"
    assert context["records"][0]["record_sha256"] == record["record_sha256"]
    assert context["dependency_fingerprints"]["profile_sha256"] == PROFILE_SHA


def test_user_answer_cannot_be_reused_after_planning_input_digest_changes():
    planning_input = _planning_input()
    context = build_user_answer_context(
        planning_input, target_id="target-1", records=[_record(planning_input)],
    )
    changed = deepcopy(planning_input)
    changed["task_intents"] = [{"field_path": "task", "value": "changed"}]

    with pytest.raises(UserAnswerContextError, match="scope or parent digest"):
        validate_user_answer_context(context, changed, target_id="target-1")


def test_user_answer_cannot_cross_project_run_or_target_scope():
    planning_input = _planning_input()
    context = build_user_answer_context(
        planning_input, target_id="target-1", records=[_record(planning_input)],
    )
    wrong_target = deepcopy(context)
    wrong_target["target_id"] = "target-2"
    with pytest.raises(UserAnswerContextError, match="Project/Run/target scope mismatch"):
        validate_user_answer_context(wrong_target, planning_input, target_id="target-2")

    wrong_run = deepcopy(planning_input)
    wrong_run["project"]["project_run_id"] = "run-other"
    with pytest.raises(UserAnswerContextError):
        validate_user_answer_context(context, wrong_run, target_id="target-1")


def test_changed_dependency_fingerprint_is_rejected():
    planning_input = _planning_input()
    record = _record(planning_input)
    context = build_user_answer_context(
        planning_input, target_id="target-1", records=[record],
    )
    current_dependencies = dict(context["dependency_fingerprints"])
    current_dependencies["profile_sha256"] = "9" * 64
    with pytest.raises(UserAnswerContextError, match="differ from the records"):
        build_user_answer_context(
            planning_input,
            target_id="target-1",
            records=[record],
            dependency_fingerprints=current_dependencies,
        )


def test_conflicting_active_records_are_not_resolved_by_order_or_priority():
    planning_input = _planning_input()
    first = _record(planning_input, value=42, record_id="scr-answer-a")
    second = _record(planning_input, value=43, record_id="scr-answer-b")
    context = build_user_answer_context(
        planning_input, target_id="target-1", records=[first, second],
    )

    assert [item["value"] for item in context["records"]] == [42, 43]
    assert {item["record_id"] for item in context["records"]} == {
        "scr-answer-a", "scr-answer-b",
    }


def test_information_gap_adapter_reloads_exact_store_records_before_planner_call():
    planning_input = _planning_input()
    record = _record(planning_input)
    store = _FakeContextStore([record])
    captured = {}

    def planner(input_value, **kwargs):
        captured["planning_input"] = input_value
        captured.update(kwargs)
        return {"status": "captured"}

    adapter = create_user_answer_planner_adapter(store, planner=planner)
    result = adapter(
        planning_input,
        user_answer_context=[_summary(record)],
        target_id="target-1",
    )

    assert result == {"status": "captured"}
    assert store.calls == [{
        "project_id": "project-synthetic",
        "project_run_id": "run-synthetic-001",
        "target_id": "target-1",
        "source_kind": "USER_ANSWER",
        "field_paths": (),
        "include_superseded": True,
    }]
    assert captured["user_answer_context"]["schema"] == USER_ANSWER_CONTEXT_SCHEMA
    assert captured["user_answer_context"]["records"][0]["record_sha256"] == record["record_sha256"]
    assert captured["target_id"] == "target-1"


def test_information_gap_summary_must_match_persisted_record_digest_and_value():
    planning_input = _planning_input()
    record = _record(planning_input)
    store = _FakeContextStore([record])
    summary = _summary(record)
    summary["normalized_value"] = 99
    adapter = create_user_answer_planner_adapter(store, planner=lambda *_a, **_k: None)

    with pytest.raises(UserAnswerContextError, match="normalized value changed"):
        adapter(
            planning_input,
            user_answer_context=[summary],
            target_id="target-1",
        )


def test_store_record_digest_or_lifecycle_tampering_fails_closed():
    planning_input = _planning_input()
    record = _record(planning_input)
    changed = deepcopy(record)
    changed["value"] = "tampered"
    with pytest.raises(UserAnswerContextError, match="canonical digest"):
        build_user_answer_context(
            planning_input, target_id="target-1", records=[changed],
        )

    stale = deepcopy(record)
    stale["lifecycle_state"] = "STALE"
    with pytest.raises(UserAnswerContextError, match="not active"):
        build_user_answer_context(
            planning_input, target_id="target-1", records=[stale],
        )


def test_text_intake_adapter_rehydrates_exact_user_answers_from_replan_envelope():
    planning_input = _planning_input()
    record = _record(planning_input)
    store = _FakeContextStore([record])
    request = {
        "schema_version": "information-gap-replan/v1",
        "status": "READY",
        "replan_status": "READY_FOR_REPLAN",
        "planning_input": deepcopy(planning_input),
        "planning_input_sha256": canonical_sha256(planning_input),
        "user_answer_context": [_summary(record)],
        "preserve_manifest_and_evidence_bytes": True,
        "user_answers_are_not_evidence": True,
        "user_answers_are_not_owner_approval": True,
    }

    result = build_user_answer_context_for_run(
        project_id="project-synthetic",
        project_run_id="run-synthetic-001",
        target_id="target-1",
        planning_input=planning_input,
        planning_input_sha256=canonical_sha256(planning_input),
        context_store=store,
        information_gap_result=request,
    )

    assert result["status"] == "READY"
    assert result["schema"] == USER_ANSWER_CONTEXT_SCHEMA
    assert result["schema_version"] == 1
    assert result["project_id"] == "project-synthetic"
    assert result["run_id"] == "run-synthetic-001"
    assert result["target_id"] == "target-1"
    assert result["records"][0]["source_kind"] == "USER_ANSWER"
    assert result["records"][0]["trust_level"] == "UNVERIFIED"
    assert result["records"][0]["confirmation_status"] == "UNCONFIRMED"
    assert result["records"][0]["created_by"] is None
    assert store.calls[0]["target_id"] == "target-1"
    assert store.calls[0]["source_kind"] == "USER_ANSWER"


def test_text_intake_adapter_returns_empty_context_without_prior_answer_request():
    planning_input = _planning_input()
    result = build_user_answer_context_for_run(
        project_id="project-synthetic",
        project_run_id="run-synthetic-001",
        target_id=None,
        planning_input=planning_input,
        planning_input_sha256=canonical_sha256(planning_input),
        context_store=None,
        information_gap_result=None,
    )
    assert result["status"] == "EMPTY"
    assert result["records"] == []
    assert result["dependency_fingerprints"]["parent_manifest_sha256"] == MANIFEST_SHA


def test_text_intake_adapter_rejects_stale_replan_digest_without_store_read():
    planning_input = _planning_input()
    store = _FakeContextStore([])
    request = {
        "schema_version": "information-gap-replan/v1",
        "status": "READY",
        "planning_input_sha256": "f" * 64,
        "user_answer_context": [],
        "preserve_manifest_and_evidence_bytes": True,
        "user_answers_are_not_evidence": True,
        "user_answers_are_not_owner_approval": True,
    }
    result = build_user_answer_context_for_run(
        project_id="project-synthetic",
        project_run_id="run-synthetic-001",
        target_id="target-1",
        planning_input=planning_input,
        planning_input_sha256=canonical_sha256(planning_input),
        context_store=store,
        information_gap_result=request,
    )
    assert result["status"] == "INVALID"
    assert result["blockers"][0]["code"] == "INFORMATION_GAP_REPLAN_INVALID"
    assert store.calls == []


def test_user_answer_context_rejects_asserted_actor_or_trust_metadata():
    planning_input = _planning_input()
    record = _record(planning_input)
    record["trust_level"] = "AUTHENTICATED"
    record["created_by"] = "claimed-user"
    # The digest is internally consistent, so this specifically tests the #274
    # trust boundary rather than a generic checksum failure.
    payload = {key: value for key, value in record.items() if key not in {"record_sha256", "lifecycle_state"}}
    record["record_sha256"] = canonical_sha256(payload)
    with pytest.raises(UserAnswerContextError, match="#274 trust boundary"):
        build_user_answer_context(
            planning_input, target_id="target-1", records=[record],
        )


def test_planner_boundary_rejects_stale_or_unavailable_adapter_statuses():
    planning_input = _planning_input()
    record = _record(planning_input)
    ready = build_user_answer_context(
        planning_input, target_id="target-1", records=[record],
    )
    for status in ("STALE", "INVALID", "UNAVAILABLE", "MISSING"):
        candidate = deepcopy(ready)
        candidate["status"] = status
        with pytest.raises(UserAnswerContextError, match="not eligible for Planner handoff"):
            validate_user_answer_context(
                candidate, planning_input, target_id="target-1",
            )

    empty = build_user_answer_context(
        planning_input, target_id="target-1", records=[],
    )
    empty["status"] = "EMPTY"
    assert validate_user_answer_context(
        empty, planning_input, target_id="target-1",
    )["records"] == []
