from __future__ import annotations

import json

import pytest

from pipeline_contracts.scientific_planning.next_step_policy import (
    BlockerKind, CapabilityReadiness, DecisionStatus, EvidenceStatus,
    ExecutionBlocker, FieldEvidence, GeneratedOutput, NextStepExecutionPolicy,
    NextStepPolicyError, RequestMode, RunStageState, WorkflowPlan, WorkflowStep,
    canonical_sha256, scope_planner_result_for_information_gap_loop,
)


def cap(identity="builder", available=True):
    return CapabilityReadiness(identity, "2026.1", True, available)


def step(step_id, order, *, deps=(), required=(), produces=(), capability=None, blockers=()):
    return WorkflowStep(step_id, order, tuple(deps), tuple(required), tuple(produces), capability or cap(), tuple(blockers))


def state(**kwargs):
    base = dict(project_id="p-1", project_run_id="run-1", target_id="t-1")
    base.update(kwargs)
    return RunStageState(**base)


def test_next_step_is_default_and_defers_later_inputs():
    plan = WorkflowPlan((step("geometry", 1, required=("structure.atoms",)),
                         step("energy", 2, deps=("geometry",), required=("energy.method",))))
    result = NextStepExecutionPolicy().evaluate(plan, state())
    assert result.request_mode == RequestMode.NEXT_STEP
    assert result.status == DecisionStatus.WAITING_FOR_NEXT_STEP_INPUT
    assert result.next_step_id == "geometry"
    assert result.missing_external_field_paths == ("structure.atoms",)
    assert result.deferred_field_paths == ("energy.method",)
    assert result.missing_inputs_by_step == {"geometry": ("structure.atoms",)}


def test_valid_source_evidence_makes_next_step_ready_without_future_prompts():
    plan = WorkflowPlan((step("import", 1, required=("structure.file",)),
                         step("opt", 2, deps=("import",), required=("optimizer.code",))))
    result = NextStepExecutionPolicy().evaluate(plan, state(
        field_evidence=(FieldEvidence("structure.file", "MANIFEST"),)))
    assert result.status == DecisionStatus.READY_TO_EXECUTE_NEXT_STEP
    assert result.next_step_id == "import"
    assert result.deferred_field_paths == ("optimizer.code",)


def test_pipeline_generated_upstream_input_is_not_requested():
    plan = WorkflowPlan((step("build", 1, required=("structure.spec",), produces=("structure.xyz",)),
                         step("energy", 2, deps=("build",), required=("structure.xyz", "energy.method"))))
    result = NextStepExecutionPolicy().evaluate(plan, state(
        completed_step_ids=("build",),
        generated_outputs=(GeneratedOutput("build", "structure.xyz", "artifact://1", "a"*64),)))
    assert result.next_step_id == "energy"
    assert result.missing_external_field_paths == ("energy.method",)
    assert result.generated_by_pipeline_field_paths == ("structure.xyz",)


def test_full_workflow_requests_external_inputs_by_first_consumer():
    plan = WorkflowPlan((step("build", 1, required=("structure.spec",), produces=("structure.xyz",)),
                         step("energy", 2, deps=("build",), required=("structure.xyz", "energy.method")),
                         step("report", 3, deps=("energy",), required=("report.format",))), ("report",))
    result = NextStepExecutionPolicy().evaluate(plan, state(), RequestMode.FULL_WORKFLOW)
    assert result.status == DecisionStatus.FULL_WORKFLOW_INPUTS_REQUIRED
    assert result.missing_inputs_by_step == {
        "build": ("structure.spec",), "energy": ("energy.method",), "report": ("report.format",)}
    assert "structure.xyz" in result.generated_by_pipeline_field_paths


def test_conflicts_block_instead_of_becoming_questions():
    plan = WorkflowPlan((step("energy", 1, required=("energy.method",)),))
    result = NextStepExecutionPolicy().evaluate(plan, state(field_evidence=(
        FieldEvidence("energy.method", "MANIFEST", EvidenceStatus.CONFLICT, ("manifest://a", "profile://b")),)))
    assert result.status == DecisionStatus.BLOCKED_TECHNICAL
    assert result.missing_external_field_paths == ()
    assert result.blockers[0].kind == BlockerKind.SOURCE_CONFLICT
    assert len(result.blockers[0].source_refs) == 2


def test_capability_and_owner_gates_are_non_user_blockers():
    plan = WorkflowPlan((step("energy", 1, required=("energy.method",), capability=cap(available=False),
                             blockers=(ExecutionBlocker("OWNER_APPROVAL_REQUIRED", BlockerKind.OWNER_AUTHORIZATION),)),))
    result = NextStepExecutionPolicy().evaluate(plan, state())
    assert result.status == DecisionStatus.BLOCKED_CAPABILITY
    assert result.blockers


def _user_answer_context():
    deps = {"parent_manifest_sha256": "1"*64,
            "parent_planning_input_sha256": "2"*64,
            "target_id": "t-1"}
    record = {
        "schema_version": "1.0.0", "source_kind": "USER_ANSWER", "lifecycle_state": "ACTIVE",
        "project_id": "p-1", "project_run_id": "run-1", "target_id": "t-1",
        "field_path": "energy.method", "record_id": "answer-1", "dependencies": deps,
        "original_answer": "Use the already approved method", "normalized_value": "method-x",
        "unit": None, "source_refs": [], "trust_level": "OWNER_INPUT",
    }
    record["record_sha256"] = canonical_sha256({k:v for k,v in record.items() if k not in {"record_sha256", "lifecycle_state"}})
    return {
        "schema": "pipeline.user_answer_context", "schema_version": "1.0.0",
        "project_id": "p-1", "run_id": "run-1", "target_id": "t-1",
        "parent_manifest_sha256": deps["parent_manifest_sha256"],
        "parent_planning_input_digest": deps["parent_planning_input_sha256"],
        "dependency_fingerprints": deps, "records": [record],
    }


def test_exact_current_run_user_answer_closes_only_its_path():
    plan = WorkflowPlan((step("energy", 1, required=("energy.method", "energy.cutoff")),))
    result = NextStepExecutionPolicy().evaluate(plan, state(
        dependency_fingerprints=_user_answer_context()["dependency_fingerprints"],
        user_answer_context=_user_answer_context()))
    assert result.missing_external_field_paths == ("energy.cutoff",)


def test_stale_user_answer_is_technical_blocker_not_fresh_question():
    context = _user_answer_context()
    context["run_id"] = "other-run"
    plan = WorkflowPlan((step("energy", 1, required=("energy.method",)),))
    result = NextStepExecutionPolicy().evaluate(plan, state(
        dependency_fingerprints=context["dependency_fingerprints"], user_answer_context=context))
    assert result.status == DecisionStatus.BLOCKED_TECHNICAL
    assert result.missing_external_field_paths == ()


def test_completed_producer_requires_valid_output_receipt():
    plan = WorkflowPlan((step("build", 1, produces=("structure.xyz",)),
                         step("energy", 2, deps=("build",), required=("structure.xyz",))))
    result = NextStepExecutionPolicy().evaluate(plan, state(completed_step_ids=("build",)))
    assert result.status == DecisionStatus.BLOCKED_TECHNICAL
    assert result.blockers[0].code == "PIPELINE_OUTPUT_RECEIPT_MISSING_OR_INVALID"


def test_orphan_dependency_state_fails_closed():
    plan = WorkflowPlan((step("a", 1, deps=("missing",)),))
    with pytest.raises(NextStepPolicyError):
        NextStepExecutionPolicy().evaluate(plan, state())


def test_scoping_filters_downstream_gaps_and_preserves_input_digest():
    plan = WorkflowPlan((step("a", 1, required=("a.input",)),
                         step("b", 2, deps=("a",), required=("b.input",))))
    decision = NextStepExecutionPolicy().evaluate(plan, state())
    planner = {"evidence_gaps": [
        {"code": "MODEL_CONSTRUCTION_INPUT_MISSING", "field_path": "a.input"},
        {"code": "MODEL_CONSTRUCTION_INPUT_MISSING", "field_path": "b.input"}],
        "implementation_gaps": [{"code": "BUILDER_MISSING"}],
        "owner_decision_requirements": [{"decision_key": "approve"}]}
    source_input = {"scientific_goals": [
        {"raw_claim": {"field": "a.input", "value": None}},
        {"raw_claim": {"field": "b.input", "value": None}}]}
    result = scope_planner_result_for_information_gap_loop(planner, decision,
        planning_input=source_input, profile={"a": {"input": "", "other": "hidden"}, "b": {"input": "later"}})
    assert result.should_evaluate
    assert [x["field_path"] for x in result.planner_result["evidence_gaps"]] == ["a.input"]
    assert result.planner_result["implementation_gaps"] == []
    assert result.planning_input.get("scientific_goals") == [source_input["scientific_goals"][0]]
    assert json.dumps(result.planning_input, sort_keys=True) == json.dumps(source_input, sort_keys=True)
    assert result.profile == {"a": {"input": ""}}


def test_only_full_workflow_mode_gathers_downstream_missing_paths():
    plan = WorkflowPlan((step("a", 1, required=("a.input",)),
                         step("b", 2, deps=("a",), required=("b.input",))))
    decision = NextStepExecutionPolicy().evaluate(plan, state(), RequestMode.NEXT_STEP)
    assert decision.missing_external_field_paths == ("a.input",)
    assert decision.deferred_field_paths == ("b.input",)
    result = scope_planner_result_for_information_gap_loop({"evidence_gaps": []}, decision,
        planning_input={})
    assert not result.should_evaluate


def test_public_decision_is_versioned_and_hash_bound():
    decision = NextStepExecutionPolicy().evaluate(WorkflowPlan((step("a", 1),)), state())
    data = decision.to_dict()
    assert data["schema"] == "pipeline.next_step_execution_policy"
    assert data["schema_version"] == "1.0.0"
    assert len(data["decision_sha256"]) == 64


def test_next_step_prefers_earliest_ready_step_with_available_capability():
    plan = WorkflowPlan((
        step("unavailable", 1, capability=cap(identity="missing-plugin", available=False)),
        step("available", 2, required=("available.input",)),
    ))
    result = NextStepExecutionPolicy().evaluate(plan, state())
    assert result.next_step_id == "available"
    assert result.status == DecisionStatus.WAITING_FOR_NEXT_STEP_INPUT
    assert any(
        blocker.step_id == "unavailable" and blocker.kind == BlockerKind.SOFTWARE_CAPABILITY
        for blocker in result.deferred_blockers
    )


def test_downstream_source_conflict_is_deferred_not_lost_or_asked():
    plan = WorkflowPlan((
        step("build", 1, required=("structure.spec",)),
        step("energy", 2, deps=("build",), required=("energy.method",)),
    ))
    result = NextStepExecutionPolicy().evaluate(plan, state(field_evidence=(
        FieldEvidence("energy.method", "MANIFEST", EvidenceStatus.CONFLICT,
                      ("manifest://one", "profile://two")),
    )))
    assert result.status == DecisionStatus.WAITING_FOR_NEXT_STEP_INPUT
    assert result.missing_external_field_paths == ("structure.spec",)
    assert result.deferred_field_paths == ()
    assert any(
        blocker.step_id == "energy" and blocker.kind == BlockerKind.SOURCE_CONFLICT
        and len(blocker.source_refs) == 2
        for blocker in result.deferred_blockers
    )
