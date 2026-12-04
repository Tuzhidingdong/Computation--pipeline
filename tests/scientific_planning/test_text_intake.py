from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("jsonschema")

from pipeline_contracts.scientific_planning.manifest_adapter import (
    adapt_manifest_for_scientific_planning,
)
from pipeline_contracts.scientific_planning.semantic_intent_frontend import (
    compile_semantic_intent,
)
from pipeline_contracts.text_intake import (
    _canonical_sha256,
    attach_semantic_intent_to_planning_input,
    build_user_request_manifest,
    resume_text_project_run,
    start_text_project_run,
    validate_user_request_provenance,
)


def _manifest_and_input(prompt: str, project_run_id: str = "project-synthetic"):
    manifest, raw = build_user_request_manifest(
        prompt, project_id="sample-project", submitted_at="2026-12-02T12:00:00Z",
    )
    manifest["user_request_provenance"]["project_run_id"] = project_run_id
    manifest["project"]["project_run_id"] = project_run_id
    manifest_sha = hashlib.sha256(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    ).hexdigest()
    planning_input = adapt_manifest_for_scientific_planning(
        manifest, project_id="sample-project", project_run_id=project_run_id,
        manifest_sha256=manifest_sha,
    )
    return manifest, raw, planning_input


def _semantic_intent(prompt: str, planning_input: dict):
    evidence_ref = planning_input["evidence_refs"][0]
    evidence_id = evidence_ref["evidence_id"]
    quote = "compare candidate models"
    proposal = {
        "component_roles": [],
        "source_facts": [{
            "field_path": "structure.intent",
            "raw_value": quote,
            "evidence_quote": quote,
            "evidence_ids": [evidence_id],
        }],
        "interpretations": [{
            "field_path": "target.role",
            "candidate_value": "general planning role",
            "rationale": "This remains a model interpretation, not a literal source fact.",
            "evidence_ids": [evidence_id],
        }],
        "constraints": [],
        "declared_unknowns": [],
        "unresolved_slots": [],
    }
    result = compile_semantic_intent(
        [{"evidence_ref": evidence_ref, "excerpt": prompt}],
        intent_request=prompt,
        transport=lambda _request: proposal,
    )
    assert result["intent"] is not None, result
    return result["intent"]


def test_user_text_manifest_binds_exact_utf8_bytes_and_project_scope():
    prompt = "Please plan from the supplied context.\r\nKeep unspecified values unresolved.\r\n"
    manifest, raw = build_user_request_manifest(
        prompt, project_id="sample-project", submitted_by="synthetic-owner",
        submitted_at="2026-12-02T12:00:00Z",
    )
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    assert raw == prompt.encode("utf-8")
    assert manifest["source_document"]["source_type"] == "user_statement"
    assert manifest["source_document"]["sha256"] == digest
    assert manifest["user_request_provenance"]["content_sha256"] == digest
    assert manifest["user_request_provenance"]["scope"] == {
        "kind": "PROJECT", "project_id": "sample-project",
    }
    manifest["user_request_provenance"]["project_run_id"] = "project-synthetic"
    validate_user_request_provenance(
        manifest, project_id="sample-project", project_run_id="project-synthetic", raw_text=raw,
    )


def test_manifest_adapter_keeps_user_statement_as_primary_source_ref():
    manifest, raw, planning_input = _manifest_and_input(
        "The intended task is to compare candidate models.",
    )
    assert manifest["source_document"]["source_type"] == "user_statement"
    assert planning_input["provenance"]["source_type"] == "user_statement"
    assert planning_input["provenance"]["frozen_docx_sha256"] is None
    ref = planning_input["evidence_refs"][0]
    assert ref["source_type"] == "user_statement"
    assert ref["source_sha256"] == hashlib.sha256(raw).hexdigest()
    assert ref["source_uri"] == manifest["user_request_provenance"]["source_uri"]
    assert ref["locator"] == {"kind": "record", "value": "user-request-text"}


def test_changed_text_or_cross_run_provenance_is_rejected():
    manifest, raw = build_user_request_manifest(
        "Keep the original statement exact.", project_id="sample-project",
    )
    manifest["user_request_provenance"]["project_run_id"] = "run-one"
    with pytest.raises(ValueError, match="different Project Run"):
        validate_user_request_provenance(
            manifest, project_id="sample-project", project_run_id="run-two", raw_text=raw,
        )
    with pytest.raises(ValueError, match="digest"):
        validate_user_request_provenance(
            manifest, project_id="sample-project", project_run_id="run-one",
            raw_text=raw + b"tampered",
        )


def test_semantic_intent_projection_maps_only_quote_backed_facts():
    prompt = "The intended task is to compare candidate models."
    _manifest, _raw, planning_input = _manifest_and_input(prompt)
    intent = _semantic_intent(prompt, planning_input)
    mapped = attach_semantic_intent_to_planning_input(planning_input, intent)

    assert mapped["semantic_intent"] == intent
    fact = next(
        row for row in mapped["model_requirements"]
        if row.get("record_kind") == "semantic_intent_source_fact"
    )
    assert fact["field_path"] == "structure.intent"
    assert fact["value"] == "compare candidate models"
    assert fact["claim_status"] == "SOURCE_CONFIRMED"
    assert fact["evidence_ids"] == [planning_input["evidence_refs"][0]["evidence_id"]]
    assert fact["evidence_quote"] == "compare candidate models"
    interpretation = next(
        row for row in mapped["unresolved_or_unmapped"]
        if row.get("source_manifest_path") == "semantic_intent.interpretations"
    )["raw_value"]
    assert interpretation["status"] == "CANDIDATE"
    assert interpretation["value"] == "general planning role"
    assert any(
        row.get("source_manifest_path") == "semantic_intent.unresolved_slots"
        for row in mapped["unresolved_or_unmapped"]
    )
    assert intent["decision_record_refs"] == []
    assert intent["execution_authority"]["scientific_approval"] is False


def test_explicit_user_source_family_reaches_planner_model_type_and_role():
    prompt = "请生成气相 H2 分子的结构，化学式 H2，共 2 个原子。"
    quote = "请生成气相 H2 分子的结构"
    _manifest, _raw, planning_input = _manifest_and_input(prompt)
    evidence_ref = planning_input["evidence_refs"][0]
    evidence_id = evidence_ref["evidence_id"]
    proposal = {
        "component_roles": [{
            "role": "target molecular structure",
            "description": "Gas-phase H2 molecule requested for structural generation",
            "evidence_quote": quote,
            "evidence_ids": [evidence_id],
        }],
        "source_facts": [
            {
                "field_path": "structure.intent",
                "raw_value": quote,
                "evidence_quote": quote,
                "evidence_ids": [evidence_id],
            },
            {
                "field_path": "composition.formula",
                "raw_value": "H2",
                "evidence_quote": "化学式 H2",
                "evidence_ids": [evidence_id],
            },
            {
                "field_path": "composition.atom_count",
                "raw_value": "2",
                "evidence_quote": "共 2 个原子",
                "evidence_ids": [evidence_id],
            },
        ],
        "interpretations": [{
            "field_path": "target.model_family",
            "candidate_value": "small gas-phase diatomic molecule",
            "rationale": "The request names a molecule but no crystal or surface.",
            "evidence_ids": [evidence_id],
        }],
        "constraints": [],
        "declared_unknowns": [],
        "unresolved_slots": [],
    }
    intent_result = compile_semantic_intent(
        [{"evidence_ref": evidence_ref, "excerpt": prompt}],
        intent_request=prompt,
        transport=lambda _request: proposal,
    )
    assert intent_result["status"] == "CANDIDATE", intent_result
    mapped = attach_semantic_intent_to_planning_input(
        planning_input, intent_result["intent"],
    )
    family = next(
        row for row in mapped["model_requirements"]
        if row["field_path"] == "model_recipe.model_type"
    )
    assert family["value"] == "MOLECULE"
    assert family["claim_status"] == "SOURCE_CONFIRMED"
    assert family["evidence_quote"] == quote
    role = next(
        row for row in mapped["model_requirements"]
        if row["field_path"] == "model_recipe.target_definition.scientific_role"
    )
    assert role["value"] == quote
    assert role["claim_status"] == "SOURCE_CONFIRMED"
    # The LLM interpretation itself remains a candidate, never an approval.
    assert all(
        row.get("raw_value", {}).get("status") == "CANDIDATE"
        for row in mapped["unresolved_or_unmapped"]
        if row.get("source_manifest_path") == "semantic_intent.interpretations"
    )


def test_semantic_intent_evidence_ref_must_match_run_input():
    prompt = "The intended task is to compare candidate models."
    _manifest, _raw, planning_input = _manifest_and_input(prompt)
    intent = _semantic_intent(prompt, planning_input)
    different = json.loads(json.dumps(planning_input))
    different["evidence_refs"][0]["source_sha256"] = "c" * 64
    with pytest.raises(ValueError, match="EvidenceRef"):
        attach_semantic_intent_to_planning_input(different, intent)


class _MemoryLifecycle:
    def __init__(self):
        self.manifests = {}
        self.stage_rows = {}
        self.create_count = 0
        self.store = type("WorkflowStore", (), {})()
        self.store._db = sqlite3.connect(":memory:")

    def create(self, project_id, manifest):
        self.create_count += 1
        run_id = f"project-synthetic-{self.create_count}"
        self.manifests[run_id] = (project_id, dict(manifest))
        self.stage_rows[run_id] = {}
        return run_id

    def update_manifest(self, run_id, manifest):
        project_id, _ = self.manifests[run_id]
        self.manifests[run_id] = (project_id, dict(manifest))

    def transition(self, run_id, stage, status, *, outputs=None, **_kwargs):
        self.stage_rows[run_id][stage] = {
            "stage": stage, "status": status, "outputs": dict(outputs or {}),
        }

    def run_info(self, run_id):
        project_id, manifest = self.manifests[run_id]
        return {"project_run_id": run_id, "project_id": project_id, "manifest": manifest}

    def stages(self, run_id):
        return list(self.stage_rows[run_id].values())

    def discard_created_run(self, run_id):
        self.manifests.pop(run_id, None)
        self.stage_rows.pop(run_id, None)


class _MemoryPipeline:
    def __init__(self, root: Path):
        self.output_root = root
        self.output_root.mkdir(parents=True, exist_ok=True)
        self.lifecycle = _MemoryLifecycle()

    def _run_root(self, run_id):
        return self.output_root / run_id


class _SyntheticSemanticRegistry:
    def __init__(self, transport):
        self.transport = transport

    def list_available_candidates(self):
        return [{
            "provider_id": "synthetic-provider",
            "model_id": "synthetic-structured-model",
            "display_name": "Synthetic structured model",
            "capabilities": ["text", "json_schema"],
            "credential_profile_ref": "test:synthetic-provider",
        }]

    def create_transport(self, candidate):
        return self.transport


def _select_synthetic_model(registry, catalog_path):
    from pipeline_contracts.scientific_planning.semantic_model_selector import resolve_semantic_model

    selection = resolve_semantic_model(provider_registry=registry, catalog_path=catalog_path)
    assert selection["status"] == "MODEL_SELECTION_REQUIRED", selection
    assert len(selection["choices"]) == 1
    return selection["choices"][0]["candidate_id"]


def test_start_and_resume_keep_one_run_and_report_independent_missing_gates(tmp_path, monkeypatch):
    for key in (
        "PIPELINE_SEMANTIC_LLM_ENDPOINT",
        "PIPELINE_SEMANTIC_LLM_MODEL",
        "PIPELINE_SEMANTIC_LLM_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    pipeline = _MemoryPipeline(tmp_path)
    prompt = "Please plan from the supplied context.\r\nLeave unknown information unresolved.\r\n"
    profile_resolver = lambda **_kwargs: {
        "status": "MISSING", "profile": None, "profile_ref": None,
        "missing_required_fields": ["planning_defaults"],
    }

    started = start_text_project_run(
        pipeline, prompt, project_id="sample-project",
        profile_resolver=profile_resolver,
    )
    run_id = started["project_run_id"]
    assert started["project_run_created"] is True
    assert started["status"] == "BLOCKED"
    assert pipeline.lifecycle.create_count == 1
    retained = Path(started["source_path"]).read_bytes()
    assert retained == prompt.encode("utf-8")
    codes = {item["code"] for item in started["blockers"]}
    assert "SEMANTIC_PROVIDER_UNAVAILABLE" in codes
    assert "PROJECT_PROFILE_MISSING" in codes
    assert "CLARIFICATION_ADAPTER_UNAVAILABLE" not in codes

    resumed = resume_text_project_run(
        pipeline, run_id, profile_resolver=profile_resolver,
    )
    assert resumed["project_run_id"] == run_id
    assert resumed["project_run_created"] is False
    assert resumed["resumed_same_project_run"] is True
    assert pipeline.lifecycle.create_count == 1
    assert Path(resumed["source_path"]).read_bytes() == prompt.encode("utf-8")


def test_start_passes_typed_semantic_context_and_stage_scoped_gaps_to_planner(tmp_path):
    pipeline = _MemoryPipeline(tmp_path)
    prompt = "The intended task is to compare candidate models."
    manifest, _raw = build_user_request_manifest(prompt, project_id="sample-project")
    source_digest = manifest["user_request_provenance"]["content_sha256"]
    evidence_id = manifest["evidence"][0]["evidence_id"]
    quote = "compare candidate models"
    proposal = {
        "component_roles": [],
        "source_facts": [{
            "field_path": "structure.intent",
            "raw_value": quote,
            "evidence_quote": quote,
            "evidence_ids": [evidence_id],
        }],
        "interpretations": [],
        "constraints": [],
        "declared_unknowns": [],
        "unresolved_slots": [],
    }
    seen = {}

    def transport(_request):
        seen["transport_calls"] = seen.get("transport_calls", 0) + 1
        return proposal

    registry = _SyntheticSemanticRegistry(transport)
    catalog_path = tmp_path / "model_candidates.json"
    selected_candidate_id = _select_synthetic_model(registry, catalog_path)

    def profile_resolver(**kwargs):
        profile = {"schema_version": "1.0.0", "planning": {}}
        return {
            "status": "FOUND", "profile": profile,
            "profile_ref": {
                "project_id": "sample-project",
                "project_run_id": kwargs["project_run_id"],
                "schema_version": "1.0.0",
                "canonical_sha256": _canonical_sha256(profile),
                "source_uri": "synthetic-profile://sample-project",
            },
        }

    class ContextStore:
        def __init__(self, connection):
            self.connection = connection
        def get_records(self, **_kwargs):
            return ()

    context_store = ContextStore(pipeline.lifecycle.store._db)

    class GapLoop:
        def __init__(self):
            self._db = pipeline.lifecycle.store._db
            self.context_store = context_store
        def evaluate(self, **kwargs):
            seen["gap_run_id"] = kwargs["project_run_id"]
            seen["gap_planning_input"] = kwargs["planning_input"]
            seen["gap_profile"] = kwargs["profile"]
            seen["gap_profile_sha256"] = kwargs["profile_sha256"]
            seen["scoped_planner_result"] = kwargs["planner_result"]
            return {
                "schema_version": "scientific-information-gap-loop/v1",
                "status": "WAITING_FOR_USER",
                "session_id": "ig-synthetic-session",
                "pending_questions": [{
                    "question_id": "q-synthetic",
                    "field_path": "model_recipe.construction_steps.parameters.random_seed",
                    "blocker_kind": "SCIENTIFIC_INFORMATION_MISSING",
                }],
                "answered_questions": [],
                "blocking_software_gaps": [],
                "blocking_technical_failures": [],
                "replan_status": "WAITING_FOR_USER",
            }
        def build_replan_request(self, **_kwargs):
            return {"status": "NO_NEW_ANSWERS"}

    def planner(planning_input, *, semantic_intent=None, user_answer_context=None, target_id=None):
        seen["planning_input"] = planning_input
        seen["semantic_context"] = semantic_intent
        seen["user_answer_context"] = user_answer_context
        return {
            "status": "WAITING_FOR_USER",
            "evidence_gaps": [
                {
                    "code": "SCIENTIFIC_INFORMATION_MISSING",
                    "field_path": "model_recipe.construction_steps.parameters.random_seed",
                },
                {
                    "code": "SCIENTIFIC_INFORMATION_MISSING",
                    "field_path": "calculation.method",
                },
            ],
            "implementation_gaps": [],
        }

    from pipeline_contracts.scientific_planning.next_step_policy import (
        CapabilityReadiness, RunStageState, WorkflowPlan, WorkflowStep,
    )

    def workflow_plan_adapter(**kwargs):
        seen["policy_mode"] = kwargs["request_mode"]
        seen["policy_run_id"] = kwargs["project_run_id"]
        return {
            "workflow_plan": WorkflowPlan((
                WorkflowStep(
                    "model-recipe-planning", 1,
                    required_external_inputs=("model_recipe.construction_steps.parameters.random_seed",),
                    capability=CapabilityReadiness("pipeline.model_recipe_planner", "1.0.0"),
                ),
                WorkflowStep(
                    "calculation-preparation", 2,
                    dependencies=("model-recipe-planning",),
                    required_external_inputs=("calculation.method",),
                    capability=CapabilityReadiness("pipeline.calculation_planner", "1.0.0"),
                ),
            )),
            "run_stage_state": RunStageState(
                project_id=kwargs["project_id"],
                project_run_id=kwargs["project_run_id"],
                target_id=kwargs.get("target_id"),
            ),
        }

    result = start_text_project_run(
        pipeline, prompt, project_id="sample-project",
        profile_resolver=profile_resolver,
        information_gap_loop=GapLoop(), context_store=context_store,
        workflow_plan_adapter=workflow_plan_adapter,
        provider_registry=registry, model_catalog_path=catalog_path,
        selected_model_candidate_id=selected_candidate_id, planner=planner,
    )
    assert result["status"] == "WAITING_FOR_NEXT_STEP_INPUT", result.get("blockers")
    assert result["model_selection"]["status"] == "READY"
    assert result["model_selection"]["candidate"]["candidate_id"] == selected_candidate_id
    assert result["information_gap"]["pending_questions"][0]["question_id"] == "q-synthetic"
    assert seen["gap_run_id"] == result["project_run_id"]
    assert type(seen["gap_planning_input"]).__name__ == "_DigestPreservingPlanningInput"
    assert seen["gap_profile"] == {}
    assert seen["gap_profile_sha256"] == _canonical_sha256({"schema_version": "1.0.0", "planning": {}})
    assert seen["gap_planning_input"]["semantic_intent"] == seen["semantic_context"]
    assert seen["transport_calls"] == 1
    assert seen["planning_input"]["provenance"]["source_type"] == "user_statement"
    assert seen["planning_input"]["semantic_intent"] == seen["semantic_context"]
    assert seen["semantic_context"]["source_evidence_refs"][0]["source_sha256"] == source_digest
    assert seen["user_answer_context"] is None
    assert seen["policy_mode"] == "NEXT_STEP"
    assert seen["policy_run_id"] == result["project_run_id"]
    assert [item["field_path"] for item in seen["scoped_planner_result"]["evidence_gaps"]] == [
        "model_recipe.construction_steps.parameters.random_seed"
    ]
    assert result["information_gap_policy"]["policy_decision"]["deferred_field_paths"] == [
        "calculation.method"
    ]
    assert result["information_gap_policy"]["scope_reason"] == "SCOPED_TO_POLICY_ACTIONABLE_FIELDS"
    assert result["no_builder_invoked"] is True
    assert result["no_artifact_registered"] is True
    assert result["no_scientific_approval"] is True


def test_profile_resolver_receives_confirmed_adapter_contract_and_returns_clarification_request(tmp_path):
    pipeline = _MemoryPipeline(tmp_path)
    seen = {}
    profile_adapter = object()

    def resolver(**kwargs):
        seen.update(kwargs)
        return {
            "status": "MISSING",
            "profile": None,
            "profile_ref": None,
            "missing_required_fields": ["planning_defaults"],
            "clarification_request": {
                "schema_version": "project-profile-clarification/v1",
                "questions": [{
                    "field_path": "planning_defaults",
                    "reason": "No active value was found.",
                }],
            },
        }

    project_root = tmp_path / "project-root"
    result = start_text_project_run(
        pipeline, "Keep all unspecified values unresolved.",
        project_id="sample-project", profile_resolver=resolver,
        project_profile_adapter=profile_adapter, project_root=project_root,
    )
    assert seen["project_root"] == str(project_root.resolve())
    assert seen["required_fields"] == ()
    assert seen["project_profile_adapter"] is profile_adapter
    assert result["project_profile_clarification_request"]["questions"][0]["field_path"] == "planning_defaults"
    assert result["status"] == "BLOCKED"


def test_information_gap_and_context_store_must_share_workflow_connection(tmp_path):
    pipeline = _MemoryPipeline(tmp_path)
    connection = pipeline.lifecycle.store._db

    class ContextStore:
        def __init__(self, conn):
            self.connection = conn

    class GapLoop:
        def __init__(self, conn, context_store):
            self._db = conn
            self.context_store = context_store

        def evaluate(self, **_kwargs):
            return {
                "schema_version": "scientific-information-gap-loop/v1",
                "session_id": "ig-synthetic",
                "pending_questions": [],
                "answered_questions": [],
                "blocking_software_gaps": [],
                "replan_status": "NO_CLARIFICATION_NEEDED",
            }

        def build_replan_request(self, **_kwargs):
            return {"status": "NO_NEW_ANSWERS"}

    from pipeline_contracts.text_intake import _resolve_information_gap_components
    good_store = ContextStore(connection)
    loop, resolved, blockers = _resolve_information_gap_components(
        pipeline, information_gap_loop=GapLoop(connection, good_store),
        context_store=good_store,
    )
    assert loop is not None
    assert resolved is good_store
    assert blockers == []

    wrong_store = ContextStore(sqlite3.connect(":memory:"))
    loop, resolved, blockers = _resolve_information_gap_components(
        pipeline, information_gap_loop=GapLoop(connection, wrong_store),
        context_store=wrong_store,
    )
    assert loop is not None
    assert resolved is None
    assert blockers[0]["code"] == "SCIENTIFIC_CONTEXT_STORE_DATABASE_MISMATCH"


def test_default_parallel_context_components_reuse_existing_workflow_store(tmp_path):
    pipeline = _MemoryPipeline(tmp_path)
    from pipeline_contracts.text_intake import _resolve_information_gap_components, _sqlite_connection
    connection = pipeline.lifecycle.store._db
    loop, context_store, blockers = _resolve_information_gap_components(pipeline)
    assert loop is not None
    assert context_store is not None
    assert blockers == []
    assert loop.context_store is context_store
    assert _sqlite_connection(loop) is connection
    assert _sqlite_connection(context_store) is connection

def test_information_gap_replan_uses_only_fresh_verified_user_answer_request(tmp_path):
    import json
    from pipeline_contracts.text_intake import (
        _build_information_gap_replan_request,
        _canonical_sha256,
    )

    run_root = tmp_path / "run"
    intake = run_root / "text_intake"
    intake.mkdir(parents=True)
    planning_input = {
        "schema_version": "manifest-planning-input/v1",
        "project": {"project_id": "sample-project", "project_run_id": "run-one"},
        "evidence_refs": [],
    }
    planner_result = {"status": "WAITING_FOR_USER", "evidence_gaps": []}
    (intake / "latest_result.json").write_text(json.dumps({
        "information_gap_loop": {"session_id": "ig-session-one"},
        "model_recipe_planner_result": planner_result,
    }), encoding="utf-8")
    replan_profile = {"schema_version": "1.0.0"}
    profile = {
        "status": "FOUND",
        "profile": replan_profile,
        "profile_ref": {"canonical_sha256": _canonical_sha256(replan_profile)},
    }
    answer = {
        "record_id": "user-answer-record-one",
        "record_sha256": "b" * 64,
        "source_kind": "USER_ANSWER",
        "field_path": "planning.scope",
        "original_answer": "A bounded synthetic answer",
        "normalized_value": "A bounded synthetic answer",
        "dependencies": {
            "parent_manifest_sha256": "c" * 64,
            "parent_planning_input_sha256": _canonical_sha256(planning_input),
            "profile_sha256": _canonical_sha256(replan_profile),
            "target_id": None,
        },
    }
    class FreshLoop:
        def build_replan_request(self, **kwargs):
            assert kwargs["session_id"] == "ig-session-one"
            assert kwargs["planning_input"] == planning_input
            assert kwargs["profile_sha256"] == _canonical_sha256(replan_profile)
            assert kwargs["planner_result"] == planner_result
            return {
                "schema_version": "information-gap-replan/v1",
                "status": "READY",
                "replan_status": "READY_FOR_REPLAN",
                "planning_input": planning_input,
                "planning_input_sha256": _canonical_sha256(planning_input),
                "user_answer_context": [answer],
                "suppressed_field_paths": ["planning.scope"],
                "suppressed_question_ids": ["question-one"],
                "preserve_manifest_and_evidence_bytes": True,
                "user_answers_are_not_evidence": True,
                "user_answers_are_not_owner_approval": True,
            }

    request, blockers = _build_information_gap_replan_request(
        FreshLoop(), run_root=run_root, planning_input=planning_input,
        profile_result=profile,
    )
    assert blockers == []
    assert request["status"] == "READY"
    assert request["user_answer_context"][0]["source_kind"] == "USER_ANSWER"
    assert request["preserve_manifest_and_evidence_bytes"] is True

    class StaleLoop:
        def build_replan_request(self, **_kwargs):
            return {
                "status": "STALE_INPUT",
                "replan_status": "REPLAN_REQUIRES_REEVALUATION",
                "reason": "The parent Planning Input changed.",
            }

    stale_request, stale_blockers = _build_information_gap_replan_request(
        StaleLoop(), run_root=run_root, planning_input=planning_input,
        profile_result=profile,
    )
    assert stale_request is None
    assert stale_blockers[0]["code"] == "INFORMATION_GAP_REPLAN_STALE_INPUT"


def test_information_gap_replan_uses_the_stage_scoped_planner_result(tmp_path):
    import json
    from pipeline_contracts.text_intake import (
        _build_information_gap_replan_request,
        _canonical_sha256,
    )

    run_root = tmp_path / "run"
    intake = run_root / "text_intake"
    intake.mkdir(parents=True)
    planning_input = {
        "schema_version": "manifest-planning-input/v1",
        "project": {"project_id": "sample-project", "project_run_id": "run-one"},
        "evidence_refs": [],
    }
    full_result = {"status": "BLOCKED", "evidence_gaps": [{"field_path": "all_fields"}]}
    scoped_result = {"status": "BLOCKED", "evidence_gaps": [{"field_path": "stage_field"}]}
    (intake / "latest_result.json").write_text(json.dumps({
        "information_gap_loop": {"session_id": "ig-session-scoped"},
        "model_recipe_planner_result": full_result,
        "information_gap_policy": {
            "status": "WAITING_FOR_NEXT_STEP_INPUT",
            "scoped_planner_result": scoped_result,
        },
    }), encoding="utf-8")
    replan_profile = {"schema_version": "1.0.0"}
    profile = {
        "status": "FOUND",
        "profile": replan_profile,
        "profile_ref": {"canonical_sha256": _canonical_sha256(replan_profile)},
    }
    answer = {
        "record_id": "user-answer-record-scoped",
        "record_sha256": "d" * 64,
        "source_kind": "USER_ANSWER",
        "field_path": "planning.stage_field",
        "original_answer": "explicit",
        "normalized_value": "explicit",
        "dependencies": {},
    }

    class ScopedLoop:
        def build_replan_request(self, **kwargs):
            assert kwargs["session_id"] == "ig-session-scoped"
            assert kwargs["planner_result"] == scoped_result
            return {
                "schema_version": "information-gap-replan/v1",
                "status": "READY",
                "replan_status": "READY_FOR_REPLAN",
                "planning_input": planning_input,
                "planning_input_sha256": _canonical_sha256(planning_input),
                "user_answer_context": [answer],
                "user_answers_are_not_evidence": True,
                "user_answers_are_not_owner_approval": True,
            }

    request, blockers = _build_information_gap_replan_request(
        ScopedLoop(), run_root=run_root, planning_input=planning_input,
        profile_result=profile,
    )
    assert blockers == []
    assert request["status"] == "READY"


def test_information_gap_binding_reuses_loop_context_store_and_requires_exact_connection(tmp_path):
    import sqlite3
    from pipeline_contracts.text_intake import _resolve_information_gap_components

    pipeline = _MemoryPipeline(tmp_path)
    connection = pipeline.lifecycle.store._db

    class ContextStore:
        def __init__(self, conn):
            self.connection = conn

    store = ContextStore(connection)

    class Loop:
        def __init__(self, conn, context_store):
            self._db = conn
            self.context_store = context_store
        def evaluate(self, **_kwargs):
            return {}
        def build_replan_request(self, **_kwargs):
            return {}

    loop = Loop(connection, store)
    resolved_loop, resolved_store, blockers = _resolve_information_gap_components(
        pipeline, information_gap_loop=loop,
    )
    assert resolved_loop is loop
    assert resolved_store is store
    assert blockers == []

    missing_connection_loop = type("MissingConnectionLoop", (), {
        "context_store": store,
        "evaluate": lambda self, **_kwargs: {},
        "build_replan_request": lambda self, **_kwargs: {},
    })()
    resolved_loop, resolved_store, blockers = _resolve_information_gap_components(
        pipeline, information_gap_loop=missing_connection_loop, context_store=store,
    )
    assert resolved_loop is None
    assert blockers[0]["code"] == "INFORMATION_GAP_LOOP_DATABASE_MISMATCH"

    other_db = sqlite3.connect(":memory:")
    wrong_store = ContextStore(other_db)
    resolved_loop, resolved_store, blockers = _resolve_information_gap_components(
        pipeline, information_gap_loop=loop, context_store=wrong_store,
    )
    assert resolved_loop is loop
    assert resolved_store is None
    assert blockers[0]["code"] == "SCIENTIFIC_CONTEXT_STORE_DATABASE_MISMATCH"

def test_full_same_run_clarification_answer_and_resume_uses_official_user_answer_adapter(tmp_path):
    import json

    from pipeline_contracts.scientific_planning.bundle import canonical_sha256

    pipeline = _MemoryPipeline(tmp_path)
    prompt = "Plan from this request and leave unspecified values unresolved."
    proposal = {
        "component_roles": [],
        "source_facts": [],
        "interpretations": [],
        "constraints": [],
        "declared_unknowns": [],
        "unresolved_slots": [{
            "field_path": "model_recipe.construction_steps.parameters.random_seed",
            "status": "MISSING",
            "reason": "The requested Builder parameter was not supplied.",
            "required_to_proceed": True,
        }],
    }
    seen = {"transport_calls": 0, "planner_calls": [], "evaluations": 0, "replan_calls": 0}

    def transport(_request):
        seen["transport_calls"] += 1
        return proposal

    registry = _SyntheticSemanticRegistry(transport)
    catalog_path = tmp_path / "model_candidates.json"
    selected_candidate_id = _select_synthetic_model(registry, catalog_path)

    profile = {"schema_version": "1.0.0", "project_id": "sample-project"}
    profile_sha = canonical_sha256(profile)
    profile_ref = {
        "project_id": "sample-project",
        "canonical_sha256": profile_sha,
        "source_ref": "synthetic-profile://sample-project",
    }

    def profile_resolver(**kwargs):
        current_ref = {**profile_ref, "project_run_id": kwargs["project_run_id"]}
        return {"status": "FOUND", "profile": profile, "profile_ref": current_ref}

    class ContextStore:
        def __init__(self, connection):
            self.connection = connection
            self.records = []
        def get_records(
            self, *, project_id, project_run_id, target_id,
            source_kind, field_paths=None, include_superseded=True,
        ):
            seen["store_read_scope"] = (project_id, project_run_id, target_id, source_kind)
            rows = [
                dict(row) for row in self.records
                if row["project_id"] == project_id
                and row["project_run_id"] == project_run_id
                and row.get("target_id") == target_id
                and row["source_kind"] == source_kind
            ]
            if field_paths is not None:
                rows = [row for row in rows if row["field_path"] in field_paths]
            return rows

    context_store = ContextStore(pipeline.lifecycle.store._db)
    result_run_id = [None]
    planning_input_holder = {}

    class GapLoop:
        def __init__(self):
            self._db = pipeline.lifecycle.store._db
            self.context_store = context_store

        def evaluate(self, **kwargs):
            seen["evaluations"] += 1
            assert kwargs["project_id"] == "sample-project"
            if result_run_id[0] is None:
                result_run_id[0] = kwargs["project_run_id"]
            assert kwargs["project_run_id"] == result_run_id[0]
            planning_input_holder.clear()
            planning_input_holder.update(kwargs["planning_input"])
            return {
                "schema_version": "scientific-information-gap-loop/v1",
                "status": "WAITING_FOR_USER",
                "session_id": "same-information-gap-session",
                "pending_questions": [{
                    "question_id": "question-seed-001",
                    "field_path": "model_recipe.construction_steps.parameters.random_seed",
                }],
                "answered_questions": [],
                "blocking_software_gaps": [],
                "blocking_technical_failures": [],
                "replan_status": "WAITING_FOR_USER",
            }

        def build_replan_request(self, **kwargs):
            seen["replan_calls"] += 1
            assert kwargs["session_id"] == "same-information-gap-session"
            assert kwargs["planning_input"]["project"]["project_run_id"] == result_run_id[0]
            record = context_store.records[0]
            deps = record["dependencies"]
            assert deps["parent_planning_input_sha256"] == canonical_sha256(kwargs["planning_input"])
            summary = {
                "record_id": record["record_id"],
                "record_sha256": record["record_sha256"],
                "source_kind": "USER_ANSWER",
                "field_path": record["field_path"],
                "original_answer": record["original_answer"],
                "normalized_value": record["normalized_value"],
                "unit": record["unit"],
                "target_id": record["target_id"],
                "dependencies": dict(deps),
            }
            return {
                "schema_version": "information-gap-replan/v1",
                "status": "READY",
                "replan_status": "READY_FOR_REPLAN",
                "planning_input": dict(kwargs["planning_input"]),
                "planning_input_sha256": canonical_sha256(kwargs["planning_input"]),
                "user_answer_context": [summary],
                "suppressed_field_paths": [record["field_path"]],
                "suppressed_question_ids": ["question-seed-001"],
                "preserve_manifest_and_evidence_bytes": True,
                "user_answers_are_not_evidence": True,
                "user_answers_are_not_owner_approval": True,
            }

    gap_loop = GapLoop()

    def planner(planning_input, *, semantic_intent=None, user_answer_context=None, target_id=None):
        seen["planner_calls"].append({
            "run_id": planning_input["project"]["project_run_id"],
            "context": user_answer_context,
            "semantic_intent": semantic_intent,
        })
        if len(seen["planner_calls"]) == 1:
            return {
                "status": "WAITING_FOR_USER",
                "evidence_gaps": [{
                    "code": "SCIENTIFIC_INFORMATION_MISSING",
                    "field_path": "model_recipe.construction_steps.parameters.random_seed",
                }],
                "implementation_gaps": [],
            }
        assert user_answer_context["records"][0]["source_kind"] == "USER_ANSWER"
        assert user_answer_context["records"][0]["field_path"] == "model_recipe.construction_steps.parameters.random_seed"
        assert user_answer_context["records"][0]["record_id"] == "context-user-answer-001"
        return {"status": "PLANNABLE_ONLY", "evidence_gaps": [], "implementation_gaps": []}

    from pipeline_contracts.scientific_planning.next_step_policy import (
        CapabilityReadiness, RunStageState, WorkflowPlan, WorkflowStep,
    )

    def workflow_plan_adapter(**kwargs):
        return {
            "workflow_plan": WorkflowPlan((
                WorkflowStep(
                    "model-recipe-planning", 1,
                    required_external_inputs=("model_recipe.construction_steps.parameters.random_seed",),
                    capability=CapabilityReadiness("pipeline.model_recipe_planner", "1.0.0"),
                ),
            )),
            "run_stage_state": RunStageState(
                project_id=kwargs["project_id"],
                project_run_id=kwargs["project_run_id"],
                target_id=kwargs.get("target_id"),
            ),
        }

    selection_result = start_text_project_run(
        pipeline, prompt, project_id="sample-project",
        profile_resolver=profile_resolver,
        information_gap_loop=gap_loop, context_store=context_store,
        workflow_plan_adapter=workflow_plan_adapter,
        provider_registry=registry, model_catalog_path=catalog_path,
        planner=planner,
    )
    assert selection_result["status"] == "MODEL_SELECTION_REQUIRED", selection_result
    assert selection_result["project_run_created"] is True
    assert selection_result["model_selection"]["choices"][0]["candidate_id"] == selected_candidate_id
    assert seen["transport_calls"] == 0
    assert seen["planner_calls"] == []
    run_id = selection_result["project_run_id"]

    first = resume_text_project_run(
        pipeline, run_id,
        profile_resolver=profile_resolver,
        information_gap_loop=gap_loop, context_store=context_store,
        workflow_plan_adapter=workflow_plan_adapter,
        provider_registry=registry, model_catalog_path=catalog_path,
        selected_model_candidate_id=selected_candidate_id, planner=planner,
    )
    assert first["status"] == "WAITING_FOR_NEXT_STEP_INPUT", first.get("blockers")
    assert first["project_run_created"] is False
    assert first["resumed_same_project_run"] is True
    assert first["project_run_id"] == run_id
    assert first["model_selection"]["status"] == "READY"
    assert first["model_selection"]["candidate"]["candidate_id"] == selected_candidate_id
    selection_record = json.loads(
        (pipeline._run_root(run_id) / "text_intake" / "semantic_model_selection.json").read_text(encoding="utf-8")
    )
    assert selection_record["candidate"]["candidate_id"] == selected_candidate_id
    assert selection_record["semantic_intent_sha256"] == first["semantic_intent_sha256"]
    assert set(selection_record["candidate"]) == {
        "candidate_id", "provider_id", "model_id", "display_name",
        "capabilities", "credential_profile_ref",
    }
    assert "api_key" not in json.dumps(selection_record).casefold()
    assert seen["transport_calls"] == 1
    assert len(seen["planner_calls"]) == 1

    # Simulate #267 submit_answer() writing one immutable #261 USER_ANSWER record.
    planning_input = json.loads(
        (pipeline._run_root(run_id) / "text_intake" / "manifest_planning_input.json").read_text(encoding="utf-8")
    )
    manifest_sha = (
        planning_input.get("provenance", {}).get("manifest_sha256")
        or planning_input["project"]["manifest_sha256"]
    )
    planning_sha = canonical_sha256(planning_input)
    record_payload = {
        "record_id": "context-user-answer-001",
        "schema_version": "1.0.0",
        "project_id": "sample-project",
        "project_run_id": run_id,
        "target_id": None,
        "field_path": "model_recipe.construction_steps.parameters.random_seed",
        "value": 2718,
        "normalized_value": 2718,
        "original_answer": "Use the explicitly supplied synthetic seed",
        "unit": None,
        "data_type": "integer",
        "source_kind": "USER_ANSWER",
        "source_ref": None,
        "source_refs": [{"kind": "clarification_question", "ref": "question-seed-001"}],
        "source_sha256": None,
        "locator": None,
        "source_metadata": {"question_id": "question-seed-001"},
        "trust_level": "UNVERIFIED",
        "confirmation_status": "UNCONFIRMED",
        "generated_by": None,
        "stage": None,
        "created_at": "2026-12-02T00:00:00Z",
        "created_by": None,
        "dependencies": {
            "parent_manifest_sha256": manifest_sha,
            "parent_planning_input_sha256": planning_sha,
            "profile_sha256": profile_sha,
            "target_id": None,
        },
        "dependency_summary": None,
        "version": 1,
        "supersedes_record_id": None,
    }
    record = {
        **record_payload,
        "record_sha256": canonical_sha256(record_payload),
        "lifecycle_state": "ACTIVE",
    }
    context_store.records.append(record)

    resumed = resume_text_project_run(
        pipeline, run_id,
        profile_resolver=profile_resolver,
        information_gap_loop=gap_loop, context_store=context_store,
        provider_registry=registry, model_catalog_path=catalog_path, planner=planner,
    )
    assert resumed["status"] == "READY_TO_EXECUTE_NEXT_STEP"
    assert resumed["user_answer_context_status"] == "READY"
    assert resumed["model_selection"]["status"] == "REUSED"
    assert resumed["model_selection"]["candidate"]["candidate_id"] == selected_candidate_id
    assert resumed["resumed_same_project_run"] is True
    assert resumed["project_run_created"] is False
    assert resumed["project_run_id"] == run_id
    assert pipeline.lifecycle.create_count == 1
    assert seen["transport_calls"] == 1
    assert seen["evaluations"] == 1
    assert seen["replan_calls"] == 1
    assert len(seen["planner_calls"]) == 2
    assert seen["planner_calls"][1]["run_id"] == run_id
    assert seen["planner_calls"][1]["context"]["records"][0]["record_id"] == "context-user-answer-001"
    assert seen["store_read_scope"] == ("sample-project", run_id, None, "USER_ANSWER")
    assert seen["planner_calls"][1]["context"]["schema_version"] == 1
    assert seen["planner_calls"][1]["context"]["status"] == "READY"
    assert seen["planner_calls"][1]["semantic_intent"]["intent_id"] == seen["planner_calls"][0]["semantic_intent"]["intent_id"]

    latest = (Path(first["source_path"]).parent.parent / "text_intake" / "latest_result.json").read_text(encoding="utf-8")
    assert "Use the explicitly supplied synthetic seed" not in latest
    assert "context-user-answer-001" not in latest

def test_planner_decision_required_without_gap_rows_never_becomes_ready_or_asks_user(tmp_path):
    pipeline = _MemoryPipeline(tmp_path)
    prompt = "Preserve unresolved formal decisions."
    manifest, _raw = build_user_request_manifest(prompt, project_id="sample-project")
    evidence_id = manifest["evidence"][0]["evidence_id"]
    quote = "unresolved formal decisions"
    proposal = {
        "component_roles": [],
        "source_facts": [{
            "field_path": "structure.intent",
            "raw_value": quote,
            "evidence_quote": quote,
            "evidence_ids": [evidence_id],
        }],
        "interpretations": [],
        "constraints": [],
        "declared_unknowns": [],
        "unresolved_slots": [],
    }

    def profile_resolver(**kwargs):
        profile = {"schema_version": "1.0.0", "planning": {}}
        return {
            "status": "FOUND",
            "profile": profile,
            "profile_ref": {
                "project_id": "sample-project",
                "project_run_id": kwargs["project_run_id"],
                "canonical_sha256": _canonical_sha256(profile),
                "source_uri": "synthetic-profile://sample-project",
            },
        }

    class ContextStore:
        def __init__(self, connection):
            self.connection = connection
        def get_records(self, **_kwargs):
            return ()

    context_store = ContextStore(pipeline.lifecycle.store._db)

    registry = _SyntheticSemanticRegistry(lambda _request: proposal)
    catalog_path = tmp_path / "model_candidates.json"
    selected_candidate_id = _select_synthetic_model(registry, catalog_path)

    class GapLoop:
        def __init__(self):
            self._db = pipeline.lifecycle.store._db
            self.context_store = context_store
            self.evaluate_calls = 0
        def evaluate(self, **_kwargs):
            self.evaluate_calls += 1
            raise AssertionError("formal Owner decision must not become a user question")
        def build_replan_request(self, **_kwargs):
            return {"status": "NO_NEW_ANSWERS"}

    loop = GapLoop()

    from pipeline_contracts.scientific_planning.next_step_policy import (
        CapabilityReadiness, RunStageState, WorkflowPlan, WorkflowStep,
    )

    def workflow_plan_adapter(**kwargs):
        return {
            "workflow_plan": WorkflowPlan((
                WorkflowStep(
                    "model-recipe-planning", 1,
                    capability=CapabilityReadiness("pipeline.model_recipe_planner", "1.0.0"),
                ),
            )),
            "run_stage_state": RunStageState(
                project_id=kwargs["project_id"],
                project_run_id=kwargs["project_run_id"],
                target_id=kwargs.get("target_id"),
            ),
        }

    result = start_text_project_run(
        pipeline, prompt, project_id="sample-project",
        profile_resolver=profile_resolver,
        information_gap_loop=loop, context_store=context_store,
        workflow_plan_adapter=workflow_plan_adapter,
        provider_registry=registry, model_catalog_path=catalog_path,
        selected_model_candidate_id=selected_candidate_id,
        planner=lambda planning_input, **_kwargs: {
            "status": "DECISION_REQUIRED",
            "evidence_gaps": [],
            "implementation_gaps": [],
            "owner_decision_requirements": [{
                "decision_key": "model_recipe.target_definition.scientific_role",
                "status": "NEEDS_OWNER_DECISION",
            }],
            "decision_proposals": [{"classification": "GENUINE_SCIENTIFIC_DECISION"}],
        },
    )
    assert result["status"] == "BLOCKED"
    assert any(item["code"] == "PLANNER_OWNER_DECISION_REQUIRED" for item in result["blockers"])
    assert result["information_gap"] is None
    assert loop.evaluate_calls == 0
    assert result["no_scientific_approval"] is True
    assert result["no_builder_invoked"] is True
    assert result["no_artifact_registered"] is True



def test_default_next_step_splits_model_recipe_inputs_from_builder_parameters(tmp_path):
    pipeline = _MemoryPipeline(tmp_path)
    prompt = "Use the supplied source and preserve all unspecified requirements."
    manifest, _raw = build_user_request_manifest(prompt, project_id="sample-project")
    proposal = {
        "component_roles": [],
        "source_facts": [],
        "interpretations": [],
        "constraints": [],
        "declared_unknowns": [],
        "unresolved_slots": [],
    }
    registry = _SyntheticSemanticRegistry(lambda _request: proposal)
    catalog_path = tmp_path / "model_candidates.json"
    selected_candidate_id = _select_synthetic_model(registry, catalog_path)

    def profile_resolver(**kwargs):
        profile = {"schema_version": "1.0.0", "planning": {}}
        return {
            "status": "FOUND",
            "profile": profile,
            "profile_ref": {
                "project_id": "sample-project",
                "project_run_id": kwargs["project_run_id"],
                "canonical_sha256": _canonical_sha256(profile),
                "source_uri": "synthetic-profile://sample-project",
            },
        }

    class ContextStore:
        def __init__(self, connection):
            self.connection = connection

        def get_records(self, **_kwargs):
            return ()

    context_store = ContextStore(pipeline.lifecycle.store._db)

    class GapLoop:
        def __init__(self):
            self._db = pipeline.lifecycle.store._db
            self.context_store = context_store

        def evaluate(self, **kwargs):
            seen["planning_input_type"] = type(kwargs["planning_input"]).__name__
            seen["planner_gaps"] = kwargs["planner_result"]["evidence_gaps"]
            return {
                "schema_version": "scientific-information-gap-loop/v1",
                "status": "WAITING_FOR_USER",
                "session_id": "default-next-step-session",
                "pending_questions": [{
                    "question_id": "definition-question",
                    "field_path": "model_recipe.topology",
                }],
                "answered_questions": [],
                "blocking_software_gaps": [],
                "blocking_technical_failures": [],
                "replan_status": "WAITING_FOR_USER",
            }

        def build_replan_request(self, **_kwargs):
            return {"status": "NO_NEW_ANSWERS"}

    seen = {}

    result = start_text_project_run(
        pipeline, prompt, project_id="sample-project",
        profile_resolver=profile_resolver,
        information_gap_loop=GapLoop(), context_store=context_store,
        provider_registry=registry, model_catalog_path=catalog_path,
        selected_model_candidate_id=selected_candidate_id,
        planner=lambda _planning_input, **_kwargs: {
            "status": "TOOL_UNAVAILABLE",
            "evidence_gaps": [
                {
                    "code": "SCIENTIFIC_INFORMATION_MISSING",
                    "field_path": "model_recipe.topology",
                },
                {
                    "code": "SCIENTIFIC_INFORMATION_MISSING",
                    "field_path": "model_recipe.construction_steps.parameters.random_seed",
                },
            ],
            "implementation_gaps": [{
                "code": "MODEL_BUILDER_NOT_INTEGRATED",
                "field_path": "model_recipe.plugin_id",
            }],
            "rejected_capabilities": [{
                "code": "MODEL_BUILDER_CAPABILITY_REJECTED",
                "capability_id": "BuilderModelRecipe",
                "field_path": "model_recipe.plugin_id",
            }],
            "owner_decision_requirements": [],
            "decision_proposals": [],
        },
    )
    assert result["status"] == "WAITING_FOR_NEXT_STEP_INPUT", result.get("blockers")
    assert seen["planning_input_type"] == "_DigestPreservingPlanningInput"
    assert [row["field_path"] for row in seen["planner_gaps"]] == ["model_recipe.topology"]
    policy = result["information_gap_policy"]
    assert policy["policy_decision"]["next_step_id"] == "model-recipe-definition"
    assert policy["missing_external_field_paths"] == ["model_recipe.topology"]
    assert policy["deferred_field_paths"] == [
        "model_recipe.construction_steps.parameters.random_seed"
    ]
    assert policy["deferred_planner_evidence_gaps"][0]["field_path"] == (
        "model_recipe.construction_steps.parameters.random_seed"
    )
    assert policy["deferred_planner_implementation_gaps"][0]["code"] == (
        "MODEL_BUILDER_NOT_INTEGRATED"
    )
    assert policy["deferred_planner_rejected_capabilities"][0]["capability_id"] == (
        "BuilderModelRecipe"
    )
    assert result["no_builder_invoked"] is True
    assert result["no_artifact_registered"] is True
    assert result["no_scientific_approval"] is True


def test_full_workflow_requires_explicit_complete_workflow_adapter(tmp_path):
    pipeline = _MemoryPipeline(tmp_path)
    prompt = "Plan the whole requested workflow."
    proposal = {
        "component_roles": [],
        "source_facts": [],
        "interpretations": [],
        "constraints": [],
        "declared_unknowns": [],
        "unresolved_slots": [],
    }
    registry = _SyntheticSemanticRegistry(lambda _request: proposal)
    catalog_path = tmp_path / "model_candidates.json"
    selected_candidate_id = _select_synthetic_model(registry, catalog_path)

    def profile_resolver(**kwargs):
        profile = {"schema_version": "1.0.0", "planning": {}}
        return {
            "status": "FOUND",
            "profile": profile,
            "profile_ref": {
                "project_id": "sample-project",
                "project_run_id": kwargs["project_run_id"],
                "canonical_sha256": _canonical_sha256(profile),
                "source_uri": "synthetic-profile://sample-project",
            },
        }

    class ContextStore:
        def __init__(self, connection):
            self.connection = connection

        def get_records(self, **_kwargs):
            return ()

    context_store = ContextStore(pipeline.lifecycle.store._db)

    class GapLoop:
        def __init__(self):
            self._db = pipeline.lifecycle.store._db
            self.context_store = context_store
            self.evaluate_calls = 0

        def evaluate(self, **_kwargs):
            self.evaluate_calls += 1
            raise AssertionError("FULL_WORKFLOW cannot ask without a complete workflow DAG")

    loop = GapLoop()
    result = start_text_project_run(
        pipeline, prompt, project_id="sample-project",
        profile_resolver=profile_resolver,
        information_gap_loop=loop, context_store=context_store,
        request_mode="FULL_WORKFLOW",
        provider_registry=registry, model_catalog_path=catalog_path,
        selected_model_candidate_id=selected_candidate_id,
        planner=lambda _planning_input, **_kwargs: {
            "status": "WAITING_FOR_USER",
            "evidence_gaps": [{
                "code": "SCIENTIFIC_INFORMATION_MISSING",
                "field_path": "model_recipe.topology",
            }],
            "implementation_gaps": [],
        },
    )
    assert result["status"] == "BLOCKED"
    assert any(item["code"] == "FULL_WORKFLOW_PLAN_ADAPTER_REQUIRED" for item in result["blockers"])
    assert result["information_gap"] is None
    assert loop.evaluate_calls == 0


    # A gap-free Planner result is not proof that an explicitly requested full
    # workflow has a complete DAG. The same fail-closed rule still applies.
    ready_result = start_text_project_run(
        pipeline, prompt, project_id="sample-project",
        profile_resolver=profile_resolver,
        information_gap_loop=loop, context_store=context_store,
        request_mode="FULL_WORKFLOW",
        provider_registry=registry, model_catalog_path=catalog_path,
        selected_model_candidate_id=selected_candidate_id,
        planner=lambda _planning_input, **_kwargs: {
            "status": "PLANNABLE_ONLY",
            "evidence_gaps": [],
            "implementation_gaps": [],
            "owner_decision_requirements": [],
            "decision_proposals": [],
        },
    )
    assert ready_result["status"] == "BLOCKED"
    assert any(
        item["code"] == "FULL_WORKFLOW_PLAN_ADAPTER_REQUIRED"
        for item in ready_result["blockers"]
    )
    assert ready_result["information_gap"] is None
    assert loop.evaluate_calls == 0


def test_rejected_builder_capability_blocks_when_builder_stage_is_current():
    from pipeline_contracts.scientific_planning.next_step_policy import DecisionStatus
    from pipeline_contracts.text_intake import (
        _default_text_workflow_plan_adapter,
        _evaluate_typed_next_step_policy,
    )

    planning_input = {
        "project": {
            "project_id": "sample-project",
            "project_run_id": "sample-run",
            "target_id": None,
        },
        "provenance": {},
    }
    planner_result = {
        "status": "BLOCKED",
        "evidence_gaps": [{
            "code": "SCIENTIFIC_INFORMATION_MISSING",
            "field_path": "model_recipe.construction_steps.parameters.random_seed",
        }],
        "implementation_gaps": [],
        "rejected_capabilities": [{
            "code": "MODEL_BUILDER_CAPABILITY_REJECTED",
            "capability_id": "BuilderModelRecipe",
            "field_path": "model_recipe.plugin_id",
        }],
    }

    result = _evaluate_typed_next_step_policy(
        _default_text_workflow_plan_adapter,
        planner_result=planner_result,
        planning_input=planning_input,
        profile=None,
        project_id="sample-project",
        project_run_id="sample-run",
        target_id=None,
        request_mode="NEXT_STEP",
    )
    assert result["status"] == DecisionStatus.BLOCKED_CAPABILITY.value
    assert result["scoped_planner_result"] is None
    assert any(
        item["code"] == "PLANNER_REJECTED_CAPABILITY"
        and item["kind"] == "SOFTWARE_CAPABILITY"
        for item in result["blockers"]
    )


def test_planner_blocked_with_typed_missing_input_still_uses_next_step_scoping():
    from pipeline_contracts.text_intake import (
        _default_text_workflow_plan_adapter,
        _evaluate_typed_next_step_policy,
    )

    project_id = "sample-project"
    run_id = "sample-run"
    planning_input = {
        "project": {"project_id": project_id, "project_run_id": run_id, "target_id": None},
        "provenance": {},
    }
    planner_result = {
        "status": "BLOCKED",
        "evidence_gaps": [{
            "code": "SCIENTIFIC_INFORMATION_MISSING",
            "field_path": "model_recipe.topology",
        }],
        "implementation_gaps": [],
        "owner_decision_requirements": [],
        "decision_proposals": [],
    }
    result = _evaluate_typed_next_step_policy(
        _default_text_workflow_plan_adapter,
        planner_result=planner_result,
        planning_input=planning_input,
        profile=None,
        project_id=project_id,
        project_run_id=run_id,
        target_id=None,
        request_mode="NEXT_STEP",
    )
    assert result["status"] == "WAITING_FOR_NEXT_STEP_INPUT"
    assert result["missing_external_field_paths"] == ["model_recipe.topology"]
    assert result["scoped_planner_result"]["evidence_gaps"] == planner_result["evidence_gaps"]
    assert result["blockers"] == []

def test_default_workflow_does_not_turn_missing_builder_plugin_id_into_a_user_question():
    from pipeline_contracts.text_intake import _default_text_workflow_plan_adapter
    from pipeline_contracts.scientific_planning.next_step_policy import (
        DecisionStatus, NextStepExecutionPolicy,
    )

    context = _default_text_workflow_plan_adapter(
        project_id="project-a", project_run_id="run-a", target_id=None,
        request_mode="NEXT_STEP",
        planner_result={
            "status": "BLOCKED",
            "evidence_gaps": [{
                "code": "SCIENTIFIC_INFORMATION_MISSING",
                "field_path": "model_recipe.plugin_id",
            }],
            "implementation_gaps": [],
        },
    )
    decision = NextStepExecutionPolicy().evaluate(
        context["workflow_plan"], context["run_stage_state"],
    )
    assert decision.status == DecisionStatus.BLOCKED_CAPABILITY
    assert decision.missing_external_field_paths == ()
    assert any(item.code == "BUILDER_CAPABILITY_UNRESOLVED" for item in decision.blockers)




def test_selected_model_sidecar_rejects_candidate_run_and_intent_tampering():
    import pytest

    from pipeline_contracts.text_intake import (
        _build_model_selection_record,
        _validate_model_selection_record,
    )
    from pipeline_contracts.scientific_planning.semantic_model_selector import (
        _normalize_registry_candidate,
    )

    candidate = _normalize_registry_candidate({
        "provider_id": "synthetic-provider",
        "model_id": "synthetic-model",
        "display_name": "Synthetic structured model",
        "capabilities": ["text", "json_schema"],
        "credential_profile_ref": "test-synthetic-provider",
    })
    semantic_intent = {
        "intent_id": "synthetic-intent-001",
        "intent_sha256": "a" * 64,
    }
    record = _build_model_selection_record(
        project_id="project-a",
        project_run_id="run-a",
        semantic_intent=semantic_intent,
        candidate=candidate,
    )

    reused = _validate_model_selection_record(
        record,
        project_id="project-a",
        project_run_id="run-a",
        semantic_intent=semantic_intent,
    )
    assert reused["status"] == "REUSED"
    assert reused["candidate"] == candidate

    changed_candidate = dict(record)
    changed_candidate["candidate"] = {**candidate, "model_id": "different-model"}
    with pytest.raises(ValueError, match="exact Project Run and SemanticIntent"):
        _validate_model_selection_record(
            changed_candidate,
            project_id="project-a",
            project_run_id="run-a",
            semantic_intent=semantic_intent,
        )

    changed_run = dict(record)
    changed_run["project_run_id"] = "run-b"
    with pytest.raises(ValueError, match="exact Project Run and SemanticIntent"):
        _validate_model_selection_record(
            changed_run,
            project_id="project-a",
            project_run_id="run-a",
            semantic_intent=semantic_intent,
        )

    changed_intent = {**semantic_intent, "intent_sha256": "b" * 64}
    with pytest.raises(ValueError, match="exact Project Run and SemanticIntent"):
        _validate_model_selection_record(
            record,
            project_id="project-a",
            project_run_id="run-a",
            semantic_intent=changed_intent,
        )

def test_cli_semantic_provider_registry_factory_uses_existing_registry_contract(monkeypatch):
    from pipeline_contracts import cli
    from pipeline_contracts import text_intake

    class Registry:
        def list_available_candidates(self):
            return [{
                "provider_id": "synthetic-provider",
                "model_id": "synthetic-model",
                "display_name": "Synthetic Model",
                "capabilities": ["text", "json_schema"],
                "credential_profile_ref": "test:synthetic",
            }]

        def create_transport(self, _candidate):
            return lambda _request: {"ok": True}

    registry = Registry()
    seen = []
    monkeypatch.setattr(text_intake, "load_callable_spec", lambda spec: (seen.append(spec) or (lambda: registry)))
    assert cli._load_semantic_provider_registry("existing_registry:build") is registry
    assert seen == ["existing_registry:build"]


def test_cli_semantic_provider_registry_factory_rejects_non_registry_result(monkeypatch):
    from pipeline_contracts import cli
    from pipeline_contracts import text_intake

    monkeypatch.setattr(text_intake, "load_callable_spec", lambda _spec: (lambda: object()))
    with pytest.raises(TypeError, match="list_available_candidates"):
        cli._load_semantic_provider_registry("bad_registry:build")




def test_incomplete_selected_model_sidecar_blocks_without_second_provider_call(tmp_path):
    pipeline = _MemoryPipeline(tmp_path)
    prompt = "Use the supplied request and keep missing requirements unresolved."
    proposal = {
        "component_roles": [],
        "source_facts": [],
        "interpretations": [],
        "constraints": [],
        "declared_unknowns": [],
        "unresolved_slots": [],
    }
    calls = {"discovery": 0, "transport": 0, "planner": 0}

    class CountingRegistry(_SyntheticSemanticRegistry):
        def list_available_candidates(self):
            calls["discovery"] += 1
            return super().list_available_candidates()

        def create_transport(self, candidate):
            calls["transport"] += 1
            return self.transport

    registry = CountingRegistry(lambda _request: proposal)
    catalog_path = tmp_path / "model_candidates.json"

    def profile_resolver(**kwargs):
        profile = {"schema_version": "1.0.0", "planning": {}}
        return {
            "status": "FOUND",
            "profile": profile,
            "profile_ref": {
                "project_id": "sample-project",
                "project_run_id": kwargs["project_run_id"],
                "canonical_sha256": _canonical_sha256(profile),
                "source_uri": "synthetic-profile://sample-project",
            },
        }

    first = start_text_project_run(
        pipeline, prompt, project_id="sample-project",
        profile_resolver=profile_resolver,
        provider_registry=registry, model_catalog_path=catalog_path,
        planner=lambda *_args, **_kwargs: calls.__setitem__("planner", calls["planner"] + 1),
    )
    assert first["status"] == "MODEL_SELECTION_REQUIRED", first.get("blockers")
    assert first["project_run_created"] is True
    assert calls == {"discovery": 1, "transport": 0, "planner": 0}

    sidecar = pipeline._run_root(first["project_run_id"]) / "text_intake" / "semantic_model_selection.json"
    sidecar.write_text("{\"interrupted\": true}\n", encoding="utf-8")

    resumed = resume_text_project_run(
        pipeline, first["project_run_id"],
        profile_resolver=profile_resolver,
        provider_registry=registry, model_catalog_path=catalog_path,
        planner=lambda *_args, **_kwargs: calls.__setitem__("planner", calls["planner"] + 1),
    )
    assert resumed["status"] == "BLOCKED"
    assert any(item["code"] == "SEMANTIC_MODEL_SELECTION_INCOMPLETE" for item in resumed["blockers"])
    assert resumed["project_run_id"] == first["project_run_id"]
    assert resumed["project_run_created"] is False
    # The incomplete sidecar blocks before any second provider discovery,
    # preventing a new implicit default or another LLM invocation.
    assert calls == {"discovery": 1, "transport": 0, "planner": 0}


def test_information_gap_loop_receives_exact_policy_target_scope():
    from pipeline_contracts.text_intake import _evaluate_information_gap_loop

    profile = {"schema_version": "1.0.0", "planning": {}}
    profile_sha = _canonical_sha256(profile)
    seen = {}

    class Loop:
        def evaluate(self, **kwargs):
            seen.update(kwargs)
            return {
                "schema_version": "scientific-information-gap-loop/v1",
                "status": "WAITING_FOR_USER",
                "session_id": "target-scoped-session",
                "pending_questions": [],
                "answered_questions": [],
                "blocking_software_gaps": [],
                "blocking_technical_failures": [],
                "replan_status": "WAITING_FOR_USER",
            }

    result, blockers = _evaluate_information_gap_loop(
        Loop(),
        project_id="project-a",
        run_id="run-a",
        planning_input={
            "project": {
                "project_id": "project-a",
                "project_run_id": "run-a",
            },
        },
        planner_result={"evidence_gaps": []},
        profile_result={"status": "FOUND", "profile": profile},
        target_id="target-a",
        profile_sha256_override=profile_sha,
    )
    assert blockers == []
    assert result["session_id"] == "target-scoped-session"
    assert seen["target_id"] == "target-a"
