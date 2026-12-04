"""Synthetic routing tests for the unified Project input boundary.

These tests verify routing, Run identity and fail-closed resume behavior only.
They do not claim live Data_analysis or scientific execution acceptance.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from unittest.mock import patch

from pipeline_contracts.project_pipeline import ProjectPipeline



class _FakeProviderAPI:
    def register_inputs(self, *args, **kwargs):
        raise AssertionError("provider registration should be owned by the patched intake service")

    def load_artifact_record(self, *args, **kwargs):
        raise AssertionError("records must be read through the #303 facade")

    def resolve_artifact_path(self, *args, **kwargs):
        raise AssertionError("paths must be resolved through the #303 facade")

    def open_artifact(self, *args, **kwargs):
        raise AssertionError("bytes must be opened through the #303 facade")


class _FakeProjectInputIntake:
    instances = []

    def __init__(self, state_db, output_root, **kwargs):
        self.state_db = state_db
        self.output_root = output_root
        self.kwargs = kwargs
        self.calls = []
        type(self).instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return None

    def intake_structure(self, structure_path, **kwargs):
        self.calls.append(("structure", structure_path, kwargs))
        return {"status": "SYNTHETIC_ROUTE_ACCEPTED", "project_run_id": "synthetic-structure-run"}

    def intake_structure_with_inputs(self, source_root, **kwargs):
        self.calls.append(("structure_and_inputs", source_root, kwargs))
        return {"status": "SYNTHETIC_ROUTE_ACCEPTED", "project_run_id": "synthetic-package-run"}

    def resume(self, project_run_id, **kwargs):
        self.calls.append(("resume", project_run_id, kwargs))
        return {"status": "SYNTHETIC_RESUME_ACCEPTED", "project_run_id": project_run_id}


class _FakeResultReceipt:
    def to_dict(self):
        return {
            "status": "BLOCKED_CAPABILITY",
            "artifact": None,
            "analysis_result": {"status": "NOT_STARTED"},
            "blockers": [{
                "code": "OFFICIAL_ARTIFACT_API_MISSING",
                "message": "Synthetic test: official read-back capability is not supplied.",
            }],
        }


class _FakeProjectResultIntakeService:
    calls = []

    def __init__(self, *, api=None, workflow_store=None):
        self.api = api
        self.workflow_store = workflow_store

    def intake(self, request):
        type(self).calls.append(request)
        return _FakeResultReceipt()


def _pipeline(tmp_path: Path) -> ProjectPipeline:
    return ProjectPipeline(tmp_path / "state.sqlite", tmp_path / "runs")


def test_docx_and_text_modes_delegate_without_reinterpreting_source(tmp_path):
    pipeline = _pipeline(tmp_path)
    try:
        with patch.object(
            pipeline, "start_docx",
            return_value={"status": "DOCX_STARTED", "project_run_id": "docx-run-P1"},
        ) as start_docx, patch.object(
            pipeline, "_continue_docx_run",
            return_value={"status": "WAITING_FOR_NEXT_STEP_INPUT", "next_step": {"next_step_id": "model-recipe-definition"}},
        ) as continue_docx:
            result = pipeline.start_input(
                "DOCX", project_id="P1", source_path=tmp_path / "plan.docx",
                request_mode="NEXT_STEP",
            )
            assert result["input_mode"] == "DOCX"
            assert result["request_mode"] == "NEXT_STEP"
            assert result["next_step"]["next_step_id"] == "model-recipe-definition"
            assert result["status"] == "WAITING_FOR_NEXT_STEP_INPUT"
            start_docx.assert_called_once_with(tmp_path / "plan.docx", project_id="P1")
            continue_docx.assert_called_once()
            assert continue_docx.call_args.args[0] == "docx-run-P1"
            assert continue_docx.call_args.kwargs["request_mode"] == "NEXT_STEP"

        exact_text = "Build Cu20 from the supplied structure and retain unresolved choices."
        with patch.object(pipeline, "start_text", return_value={"status": "NEXT_STEP"}) as start_text:
            result = pipeline.start_input("TEXT", project_id="P1", text=exact_text)
            assert result["input_mode"] == "TEXT"
            assert result["status"] == "NEXT_STEP"
            assert start_text.call_args.args[0] == exact_text
            assert start_text.call_args.kwargs["request_mode"] == "NEXT_STEP"
    finally:
        pipeline.close()


def test_structure_only_and_structure_with_inputs_use_the_existing_intake_service(tmp_path):
    _FakeProjectInputIntake.instances.clear()
    pipeline = _pipeline(tmp_path)
    try:
        with patch("pipeline_contracts.project_input_intake.ProjectInputIntake", _FakeProjectInputIntake):
            only = pipeline.start_input(
                "STRUCTURE_ONLY", project_id="P2",
                structure_path=tmp_path / "cluster.xyz",
                data_analysis_api=_FakeProviderAPI(),
                data_analysis_project_root=tmp_path,
                request_mode="FULL_WORKFLOW",
            )
            package = pipeline.start_input(
                "STRUCTURE_AND_INPUTS", project_id="P2",
                source_root=tmp_path, structure_file="cluster.xyz",
                input_files=["case-a.inp", "case-b.inp"],
                data_analysis_api=_FakeProviderAPI(),
                data_analysis_project_root=tmp_path,
            )

        assert only["project_run_id"] == "synthetic-structure-run"
        assert package["project_run_id"] == "synthetic-package-run"
        assert [item.calls[0][0] for item in _FakeProjectInputIntake.instances] == [
            "structure", "structure_and_inputs",
        ]
        assert [item.kwargs["request_mode"] for item in _FakeProjectInputIntake.instances] == [
            "FULL_WORKFLOW", "NEXT_STEP",
        ]
        assert all(Path(item.state_db) == tmp_path / "state.sqlite" for item in _FakeProjectInputIntake.instances)
    finally:
        pipeline.close()


def test_result_file_intake_is_idempotent_and_resumes_the_same_run(tmp_path):
    source = tmp_path / "existing-result.out"
    source.write_bytes(b"synthetic result bytes\n")
    (tmp_path / "data-analysis").mkdir()
    _FakeProjectResultIntakeService.calls.clear()
    pipeline = _pipeline(tmp_path)
    try:
        with patch(
            "pipeline_contracts.project_result_intake.ProjectResultIntakeService",
            _FakeProjectResultIntakeService,
        ):
            first = pipeline.start_input(
                "RESULT_FILE", project_id="P3", result_file=source,
                data_analysis_project_root=tmp_path / "data-analysis",
                format_id="cp2k_output", data_analysis_api=_FakeProviderAPI(),
            )
            second = pipeline.start_input(
                "RESULT_FILE", project_id="P3", result_file=source,
                data_analysis_project_root=tmp_path / "data-analysis",
                format_id="cp2k_output", data_analysis_api=_FakeProviderAPI(),
            )
            resumed = pipeline.resume_input(
                first["project_run_id"], mode="RESULT_FILE",
                data_analysis_project_root=tmp_path / "data-analysis",
                data_analysis_api=_FakeProviderAPI(),
            )

        assert first["status"] == "BLOCKED_CAPABILITY"
        assert first["project_run_created"] is True
        assert second["project_run_created"] is False
        assert first["project_run_id"] == second["project_run_id"] == resumed["project_run_id"]
        assert len(_FakeProjectResultIntakeService.calls) == 3
        request = _FakeProjectResultIntakeService.calls[0]
        assert request.project_run_id == first["project_run_id"]
        assert request.expected_sha256 == hashlib.sha256(source.read_bytes()).hexdigest()
    finally:
        pipeline.close()


def test_result_resume_blocks_changed_bytes_without_forking_run(tmp_path):
    source = tmp_path / "mutable-result.out"
    source.write_bytes(b"original bytes")
    (tmp_path / "data-analysis").mkdir()
    pipeline = _pipeline(tmp_path)
    try:
        with patch(
            "pipeline_contracts.project_result_intake.ProjectResultIntakeService",
            _FakeProjectResultIntakeService,
        ):
            started = pipeline.start_input(
                "RESULT_FILE", project_id="P4", result_file=source,
                data_analysis_project_root=tmp_path / "data-analysis",
                data_analysis_api=_FakeProviderAPI(),
            )
            source.write_bytes(b"changed bytes")
            resumed = pipeline.resume_input(
                started["project_run_id"], mode="RESULT_FILE",
                data_analysis_project_root=tmp_path / "data-analysis",
            )
        assert resumed["status"] == "BLOCKED_INPUT"
        assert resumed["project_run_id"] == started["project_run_id"]
        assert resumed["blockers"][0]["code"] == "RESULT_SOURCE_CHANGED"
        count = pipeline.lifecycle.db.execute(
            "SELECT COUNT(*) FROM project_lifecycle_runs WHERE project_id='P4'"
        ).fetchone()[0]
        assert count == 1
    finally:
        pipeline.close()


def _start_synthetic_docx_run(pipeline: ProjectPipeline, tmp_path: Path, *, project_id: str):
    source = tmp_path / f"{project_id.lower()}-plan.docx"
    source.write_bytes(b"synthetic immutable DOCX source bytes")
    manifest = {
        "project": {"project_id": project_id},
        "source_document": {"source_type": "document"},
        "evidence": [{
            "evidence_id": f"{project_id}-docx-evidence-1",
            "text": "Synthetic DOCX evidence retained for routing regression only.",
            "source": {"part": "word/document.xml", "paragraph": 1},
        }],
        "claims": [],
        "diagnostics": [],
    }
    started = pipeline.start_from_compilation(
        source,
        project_id=project_id,
        compilation=SimpleNamespace(manifest=manifest),
        compiler="generic",
    )
    run_id = started["project_run_id"]
    retained_source = Path(
        pipeline.lifecycle.stage(run_id, "DOCX_INGEST")["outputs"]["source_docx"]
    )
    return run_id, source, retained_source


def test_docx_resume_uses_shared_manifest_continuation_before_owner_review(tmp_path):
    pipeline = _pipeline(tmp_path)
    try:
        run_id, _, retained_source = _start_synthetic_docx_run(
            pipeline, tmp_path, project_id="P5",
        )
        assert pipeline.lifecycle.stage(run_id, "EVIDENCE_REVIEW")["status"] == "RUNNING"

        next_policy = {
            "status": "WAITING_FOR_NEXT_STEP_INPUT",
            "next_step_id": "model-recipe-definition",
            "required_field_paths": ["model_recipe.model_type"],
            "blockers": [],
        }
        with patch.object(
            pipeline,
            "_generate_models_from_manifest_planning",
            return_value={
                "status": "WAITING_FOR_NEXT_STEP_INPUT",
                "information_gap_policy": next_policy,
                "information_gap": {
                    "session_id": "ig-P5",
                    "pending_questions": [{"field_path": "model_recipe.model_type"}],
                },
                "user_answer_context_status": "NOT_USED",
                "workflow_created": False,
            },
        ) as continue_docx:
            resumed = pipeline.resume_input(
                run_id, mode="DOCX", request_mode="NEXT_STEP",
                model_config={"synthetic": True},
                data_analysis_api=_FakeProviderAPI(),
                data_analysis_project_root=tmp_path,
            )
            full = pipeline.resume_input(
                run_id, mode="DOCX", request_mode="FULL_WORKFLOW",
            )

        assert resumed["status"] == "WAITING_FOR_NEXT_STEP_INPUT"
        assert resumed["next_step"]["next_step_id"] == "model-recipe-definition"
        assert resumed["information_gap"]["session_id"] == "ig-P5"
        assert resumed["workflow_dispatched"] is False
        assert continue_docx.call_count == 1
        assert continue_docx.call_args.args[0] == run_id
        assert continue_docx.call_args.kwargs["request_mode"] == "NEXT_STEP"
        assert full["status"] == "BLOCKED_CAPABILITY"
        assert full["blockers"][0]["code"] == "FULL_WORKFLOW_PLAN_ADAPTER_REQUIRED"
        assert retained_source.is_file()
        count = pipeline.lifecycle.db.execute(
            "SELECT COUNT(*) FROM project_lifecycle_runs WHERE project_id='P5'"
        ).fetchone()[0]
        assert count == 1
    finally:
        pipeline.close()


def test_docx_next_step_round_trips_user_answer_and_advances_same_run(tmp_path):
    import json

    from pipeline_contracts.scientific_context import ScientificContextStore
    from pipeline_contracts.scientific_planning.bundle import canonical_sha256
    from pipeline_contracts.scientific_planning.information_gap_loop import InformationGapLoop
    from pipeline_contracts.scientific_planning.user_answer_context import (
        build_user_answer_context_for_run,
        validate_user_answer_context,
    )
    from pipeline_contracts.text_intake import (
        _default_text_workflow_plan_adapter,
        _evaluate_typed_next_step_policy,
    )

    pipeline = _pipeline(tmp_path)
    try:
        source = tmp_path / "e2e-plan.docx"
        source.write_bytes(b"synthetic DOCX bytes for same-Run resume acceptance")
        manifest = {
            "project": {"project_id": "P-DOCX-E2E"},
            "source_document": {"source_type": "document"},
            "evidence": [{
                "evidence_id": "docx-e2e-evidence-1",
                "text": "Synthetic source evidence; not an Owner decision.",
                "source": {"part": "word/document.xml", "paragraph": 1},
            }],
            "claims": [],
            "diagnostics": [],
        }

        def start_docx(source_path, *, project_id):
            return pipeline.start_from_compilation(
                source_path,
                project_id=project_id,
                compilation=SimpleNamespace(manifest=manifest),
                compiler="generic",
            )

        artifact_root = tmp_path / "data-analysis-project"
        artifact_root.mkdir()
        class _PlanningAPI:
            def register_inputs(self, *args, **kwargs):
                raise AssertionError("synthetic planning must not register artifacts")
            def read_artifact_record(self, *args, **kwargs):
                raise AssertionError("synthetic planning must not read external artifacts")
            def resolve_artifact_path(self, *args, **kwargs):
                raise AssertionError("synthetic planning must not resolve external artifacts")

        context_store = ScientificContextStore(pipeline.store)
        information_gap_loop = InformationGapLoop(
            pipeline.store, context_store=context_store,
        )
        profile_sha = "2" * 64
        target_id = "target-docx-e2e"
        first_gap = {
            "code": "MODEL_CONSTRUCTION_INPUT_MISSING",
            "field_path": "model_recipe.model_type",
            "message": "Synthetic current-step model type is required.",
            "recommended_action": "Provide the explicit model type.",
            "value_contract": "One explicit model type string.",
        }
        second_gap = {
            "code": "MODEL_CONSTRUCTION_INPUT_MISSING",
            "field_path": "model_recipe.construction_steps.parameters.distance",
            "message": "Synthetic next-step distance is required.",
            "recommended_action": "Provide the explicit distance.",
            "value_contract": "One explicit scalar value; preserve the declared source unit.",
            "unit": "angstrom",
        }
        prepare_calls = []

        def planning_input_for(run_id):
            root = pipeline._run_root(run_id)
            retained = Path(
                pipeline.lifecycle.stage(run_id, "DOCX_INGEST")["outputs"]["source_docx"]
            )
            manifest_sha = hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest()
            source_sha = hashlib.sha256(retained.read_bytes()).hexdigest()
            return {
                "schema_version": "manifest-planning-input/v1",
                "project": {
                    "project_id": "P-DOCX-E2E",
                    "project_run_id": run_id,
                    "target_id": target_id,
                    "manifest_sha256": manifest_sha,
                },
                "provenance": {
                    "manifest_sha256": manifest_sha,
                    "source_type": "document",
                    "frozen_docx_sha256": source_sha,
                },
                "scientific_goals": [],
                "systems": [],
                "task_intents": [],
                "model_requirements": [],
                "scientific_constraints": [],
                "method_requirements": [],
                "evidence_refs": [{
                    "evidence_id": "docx-e2e-evidence-1",
                    "source_type": "document",
                    "source_uri": f"project-run://{run_id}/source/e2e-plan.docx",
                    "source_sha256": source_sha,
                    "locator": {"kind": "docx-paragraph", "paragraph": 1},
                    "scope": "SYNTHETIC TEST ONLY",
                    "notes": "Synthetic frozen DOCX evidence.",
                }],
                "unresolved_or_unmapped": [],
            }

        def planner_result_for(*gaps):
            return {
                "status": "BLOCKED",
                "evidence_gaps": [dict(item) for item in gaps],
                "implementation_gaps": [],
                "owner_decision_requirements": [],
                "decision_proposals": [],
                "rejected_capabilities": [],
                "model_recipe": None,
            }

        def prepare_synthetic_manifest_planning(active_pipeline, run_id, **kwargs):
            assert active_pipeline is pipeline
            prepare_calls.append(run_id)
            assert kwargs["request_mode"] == "NEXT_STEP"
            assert kwargs["scientific_context_store"] is context_store
            assert kwargs["information_gap_loop"] is information_gap_loop
            planning_input = planning_input_for(run_id)

            if len(prepare_calls) == 1:
                planner_result = planner_result_for(first_gap)
                user_answer_status = "NOT_USED"
                information_gap_replan = None
            else:
                saved = json.loads(
                    (pipeline._run_root(run_id) / "manifest_model_flow_status.json")
                    .read_text(encoding="utf-8")
                )
                previous_gap = saved["information_gap"]
                previous_planner = saved["information_gap_planner_result"]
                replan_request = information_gap_loop.build_replan_request(
                    session_id=previous_gap["session_id"],
                    planning_input=planning_input,
                    profile_sha256=profile_sha,
                    planner_result=previous_planner,
                )
                assert replan_request["status"] == "READY"
                assert replan_request["user_answers_are_not_evidence"] is True
                assert replan_request["user_answers_are_not_owner_approval"] is True
                assert replan_request["preserve_manifest_and_evidence_bytes"] is True
                raw_context = build_user_answer_context_for_run(
                    project_id="P-DOCX-E2E",
                    project_run_id=run_id,
                    target_id=target_id,
                    planning_input=planning_input,
                    planning_input_sha256=canonical_sha256(planning_input),
                    context_store=context_store,
                    information_gap_result=replan_request,
                )
                user_answer_context = validate_user_answer_context(
                    raw_context, planning_input, target_id=target_id,
                )
                assert user_answer_context["status"] == "READY"
                assert user_answer_context["records"][0]["source_kind"] == "USER_ANSWER"
                assert user_answer_context["records"][0]["field_path"] == first_gap["field_path"]
                assert user_answer_context["records"][0]["original_answer"] == "molecule"
                user_answer_status = "READY"
                information_gap_replan = {
                    "status": replan_request["status"],
                    "verified_user_answer_count": len(user_answer_context["records"]),
                    "preserve_manifest_and_evidence_bytes": replan_request["preserve_manifest_and_evidence_bytes"],
                    "user_answers_are_not_evidence": replan_request["user_answers_are_not_evidence"],
                    "user_answers_are_not_owner_approval": replan_request["user_answers_are_not_owner_approval"],
                }
                # The Planner receives the ordinary answer separately and now
                # reports the next Builder-parameter requirement as its frontier.
                planner_result = planner_result_for(second_gap)

            policy = _evaluate_typed_next_step_policy(
                _default_text_workflow_plan_adapter,
                planner_result=planner_result,
                planning_input=planning_input,
                profile={},
                project_id="P-DOCX-E2E",
                project_run_id=run_id,
                target_id=target_id,
                request_mode="NEXT_STEP",
                profile_sha256=profile_sha,
            )
            scoped_planner = policy["scoped_planner_result"]
            scoped_input = policy["scoped_planning_input"]
            gap_result = information_gap_loop.evaluate(
                project_id="P-DOCX-E2E",
                project_run_id=run_id,
                target_id=target_id,
                planning_input=scoped_input,
                planner_result=scoped_planner,
                profile={},
                profile_sha256=profile_sha,
                allow_run_scoped_sources=True,
            )
            return {
                "status": policy["status"],
                "planning": {},
                "planning_input": planning_input,
                "planning_input_path": str(pipeline._run_root(run_id) / "manifest_planning_input.json"),
                "planning_input_sha256": canonical_sha256(planning_input),
                "information_gap_policy": policy,
                "information_gap": gap_result,
                "information_gap_planner_result": scoped_planner,
                "information_gap_replan": information_gap_replan,
                "user_answer_context_status": user_answer_status,
                "model_recipe_planner_status": planner_result["status"],
                "model_recipe_planner_result": planner_result,
                "workflow_created": False,
                "no_builder_invoked": True,
                "no_artifact_registered": True,
            }

        initial_manifest_bytes = None
        with patch.object(pipeline, "start_docx", side_effect=start_docx), patch(
            "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning",
            side_effect=prepare_synthetic_manifest_planning,
        ):
            started = pipeline.start_input(
                "DOCX",
                project_id="P-DOCX-E2E",
                source_path=source,
                request_mode="NEXT_STEP",
                data_analysis_api=_PlanningAPI(),
                data_analysis_project_root=artifact_root,
                information_gap_loop=information_gap_loop,
                context_store=context_store,
            )
            run_id = started["project_run_id"]
            run_root = pipeline._run_root(run_id)
            manifest_path = run_root / "manifest.json"
            initial_manifest_bytes = manifest_path.read_bytes()
            retained = Path(
                pipeline.lifecycle.stage(run_id, "DOCX_INGEST")["outputs"]["source_docx"]
            )
            initial_source_sha = hashlib.sha256(retained.read_bytes()).hexdigest()

            assert started["status"] == "WAITING_FOR_NEXT_STEP_INPUT"
            assert started["next_step"]["next_step_id"] == "model-recipe-definition"
            assert [item["field_path"] for item in started["information_gap"]["pending_questions"]] == [
                first_gap["field_path"]
            ]
            assert "CONTINUATION_ADAPTER_REQUIRED" not in str(started)

            question = started["information_gap"]["pending_questions"][0]
            recorded = information_gap_loop.submit_answer(
                question["question_id"], "molecule",
            )
            assert recorded["status"] == "ANSWER_RECORDED"
            assert recorded["source_kind"] == "USER_ANSWER"
            assert recorded["literature_evidence_created"] is False
            assert recorded["owner_decision_record_created"] is False
            assert recorded["owner_approval_granted"] is False

            resumed = pipeline.resume_input(
                run_id,
                mode="DOCX",
                request_mode="NEXT_STEP",
                data_analysis_api=_PlanningAPI(),
                data_analysis_project_root=artifact_root,
                information_gap_loop=information_gap_loop,
                context_store=context_store,
            )

        assert resumed["project_run_id"] == run_id
        assert resumed["status"] == "WAITING_FOR_NEXT_STEP_INPUT"
        assert resumed["next_step"]["next_step_id"] == "builder-parameter-readiness"
        assert [item["field_path"] for item in resumed["information_gap"]["pending_questions"]] == [
            second_gap["field_path"]
        ]
        assert resumed["user_answer_context_status"] == "READY"
        assert resumed["information_gap_replan"]["verified_user_answer_count"] == 1
        assert resumed["information_gap_replan"]["user_answers_are_not_evidence"] is True
        assert resumed["information_gap_replan"]["user_answers_are_not_owner_approval"] is True
        assert resumed["workflow_dispatched"] is False
        assert len(prepare_calls) == 2 and set(prepare_calls) == {run_id}
        assert (pipeline._run_root(run_id) / "manifest.json").read_bytes() == initial_manifest_bytes
        assert hashlib.sha256(retained.read_bytes()).hexdigest() == initial_source_sha
        persisted_answers = context_store.get_records(
            project_id="P-DOCX-E2E",
            project_run_id=run_id,
            target_id=target_id,
            source_kind="USER_ANSWER",
        )
        assert len(persisted_answers) == 1
        assert persisted_answers[0]["source_kind"] == "USER_ANSWER"
        assert persisted_answers[0]["trust_level"] == "UNVERIFIED"
        assert persisted_answers[0]["confirmation_status"] == "UNCONFIRMED"
        assert pipeline.lifecycle.owner_scientific_decision_records_for_run(run_id) == []
        assert pipeline.lifecycle.run_info(run_id)["project_id"] == "P-DOCX-E2E"
    finally:
        pipeline.close()


def test_docx_resume_fails_closed_when_retained_source_bytes_change(tmp_path):
    pipeline = _pipeline(tmp_path)
    try:
        run_id, _, retained_source = _start_synthetic_docx_run(
            pipeline, tmp_path, project_id="P-DOCX-TAMPER",
        )
        retained_source.write_bytes(b"tampered after immutable DOCX intake")
        with patch.object(pipeline, "_generate_models_from_manifest_planning") as continuation:
            result = pipeline.resume_input(run_id, mode="DOCX", request_mode="NEXT_STEP")
        continuation.assert_not_called()
        assert result["status"] == "BLOCKED_INPUT"
        assert result["project_run_id"] == run_id
        assert result["blockers"][0]["code"] == "DOCX_SOURCE_CHANGED"
        assert pipeline.lifecycle.db.execute(
            "SELECT COUNT(*) FROM project_lifecycle_runs WHERE project_id='P-DOCX-TAMPER'"
        ).fetchone()[0] == 1
    finally:
        pipeline.close()


def test_unknown_mode_is_rejected_before_any_run_is_created(tmp_path):
    pipeline = _pipeline(tmp_path)
    try:
        result = pipeline.start_input("GUESS_FROM_SUFFIX", project_id="P6")
        assert result["status"] == "BLOCKED_INPUT"
        assert result["blockers"][0]["code"] == "PROJECT_INPUT_MODE_UNSUPPORTED"
        count = pipeline.lifecycle.db.execute(
            "SELECT COUNT(*) FROM project_lifecycle_runs WHERE project_id='P6'"
        ).fetchone()[0]
        assert count == 0
    finally:
        pipeline.close()


def test_shared_artifact_readback_facade_verifies_records_and_resolved_paths(tmp_path):
    from pipeline_contracts.project_pipeline import _verified_data_analysis_api

    provider = _FakeProviderAPI()
    path = tmp_path / "registered.dat"
    canonical_record = {
        "artifact_id": "ART-1", "schema_version": "1.0.0",
        "sha256": "a" * 64, "size_bytes": 4,
        "format_id": "cp2k_output", "source_class": "computational_output",
        "parent_artifact_ids": [],
    }
    readback = SimpleNamespace(canonical_record=canonical_record, resolved_path=path)
    with patch(
        "pipeline_contracts.data_analysis_artifact_readback.read_data_analysis_artifact",
        return_value=readback,
    ) as facade:
        verified = _verified_data_analysis_api(provider)
        assert verified.load_artifact_record(str(tmp_path), "ART-1") == canonical_record
        assert verified.read_artifact_record(str(tmp_path), "ART-1") == canonical_record
        assert verified.resolve_artifact_path(str(tmp_path), "ART-1") == path
    assert facade.call_count == 3
    assert all(call.kwargs["api"] is provider for call in facade.call_args_list)


def test_missing_provider_open_artifact_is_a_typed_capability_blocker(tmp_path):
    from pipeline_contracts.data_analysis_artifact_readback import DataAnalysisArtifactCapabilityError
    from pipeline_contracts.project_pipeline import _verified_data_analysis_api

    class ProviderWithoutByteRead(_FakeProviderAPI):
        open_artifact = None

    with pytest.raises(DataAnalysisArtifactCapabilityError) as captured:
        _verified_data_analysis_api(ProviderWithoutByteRead())
    assert captured.value.status == "BLOCKED_CAPABILITY"
    assert "open_artifact" in captured.value.missing_capabilities


def _ready_builder_planning_result(project_id, run_id, target_id):
    recipe = {
        "project_id": project_id, "project_run_id": run_id, "target_id": target_id,
        "model_type": "MOLECULE",
        "status": "READY_FOR_REVIEW", "evidence_gaps": [],
        "construction_steps": [{"step_id": "build-conformer"}],
    }
    return {
        "project_run_id": run_id,
        "planner_result": {"model_recipe": recipe},
        "information_gap_policy": {
            "status": "READY_TO_EXECUTE_NEXT_STEP",
            "request_mode": "NEXT_STEP",
        },
    }


def test_registered_builder_runs_only_when_policy_marks_its_frontier_ready(tmp_path):
    from pipeline_contracts.scientific_planning import molecule_conformer_execution

    pipeline = _pipeline(tmp_path)
    try:
        run_id = pipeline.lifecycle.create("P7", {"project": {"project_id": "P7"}})
        ready = _ready_builder_planning_result("P7", run_id, "target-7")
        calls = []
        def fake_execute(**kwargs):
            calls.append(kwargs)
            return {
                "status": "STRUCTURE_BUILT_FOR_REVIEW",
                "code": "MOLECULE_CONFORMER_READY_FOR_REVIEW",
                "builder_invocations": 1,
                "artifact_registration": "REGISTERED",
            }

        waiting = {
            **ready,
            "information_gap_policy": {
                **ready["information_gap_policy"],
                "policy_decision": {
                    "request_mode": "NEXT_STEP",
                    "status": "WAITING_FOR_NEXT_STEP_INPUT",
                    "next_step_id": "model-recipe-definition",
                    "missing_external_field_paths": ["model_recipe.composition"],
                    "blockers": [],
                },
            },
        }
        with patch.object(molecule_conformer_execution, "execute_molecule_conformer_step", side_effect=fake_execute):
            blocked = pipeline.execute_builder_step_if_ready(
                run_id, waiting, target_id="target-7",
            )
            assert blocked["status"] == "WAITING_FOR_NEXT_STEP_INPUT"
            assert blocked["builder_invocations"] == 0
            assert calls == []

            default_policy_ready = {
                **ready,
                "information_gap_policy": {
                    "status": "READY",
                    "request_mode": "NEXT_STEP",
                    "policy_decision": {
                        "request_mode": "NEXT_STEP",
                        "status": "READY_TO_EXECUTE_NEXT_STEP",
                        "next_step_id": None,
                        "missing_external_field_paths": [],
                        "blockers": [],
                    },
                },
            }
            result = pipeline.execute_builder_step_if_ready(
                run_id, default_policy_ready, target_id="target-7",
                evidence_resolver="evidence-resolver",
                artifact_registrar="official-artifact-registrar",
                use_default_workflow_policy=True,
                capability_registry=SimpleNamespace(operation_descriptors=lambda _model_type: [{
                    "operation_id": "build_molecule_conformer_from_smiles",
                    "capability_id": "structure.molecule.rdkit_etkdg_conformer",
                    "capability_version": "1.0.0",
                    "execution_status": "AVAILABLE",
                    "integration_status": "VERIFIED_FOR_SCOPE",
                }]),
            )

        assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW"
        assert result["scientific_approval"] is False
        assert len(calls) == 1
        assert calls[0]["project_id"] == "P7"
        assert calls[0]["project_run_id"] == run_id
        assert calls[0]["target_id"] == "target-7"
        assert calls[0]["evidence_resolver"] == "evidence-resolver"
        assert calls[0]["artifact_registrar"] == "official-artifact-registrar"
    finally:
        pipeline.close()


def test_registered_builder_rejects_cross_run_recipe_and_full_workflow(tmp_path):
    from pipeline_contracts.scientific_planning import molecule_conformer_execution

    pipeline = _pipeline(tmp_path)
    try:
        run_id = pipeline.lifecycle.create("P8", {"project": {"project_id": "P8"}})
        ready = _ready_builder_planning_result("P8", run_id, "target-8")
        wrong_scope = _ready_builder_planning_result("P8", run_id, "another-target")
        wrong_mode = {
            **ready,
            "information_gap_policy": {
                **ready["information_gap_policy"],
                "request_mode": "FULL_WORKFLOW",
                "policy_decision": {
                    "request_mode": "FULL_WORKFLOW",
                    "status": "READY_TO_EXECUTE_NEXT_STEP",
                    "next_step_id": "molecule-conformer-execution",
                },
            },
        }
        with patch.object(molecule_conformer_execution, "execute_molecule_conformer_step") as execute:
            mismatch = pipeline.execute_builder_step_if_ready(run_id, wrong_scope, target_id="target-8")
            full = pipeline.execute_builder_step_if_ready(run_id, wrong_mode, target_id="target-8")
        assert mismatch["status"] == "BLOCKED_PROVENANCE"
        assert full["status"] == "NOT_DISPATCHED"
        execute.assert_not_called()
    finally:
        pipeline.close()


def test_text_input_automatically_reaches_builder_dispatch_boundary(tmp_path):
    pipeline = _pipeline(tmp_path)
    try:
        planning_result = {
            "status": "READY",
            "project_run_id": "run-auto",
            "planner_result": {
                "model_recipe": {"model_type": "MOLECULE", "target_id": "target-auto"},
            },
        }
        with patch.object(pipeline, "start_text", return_value=planning_result):
            with patch.object(
                pipeline, "execute_builder_step_if_ready",
                return_value={"status": "ARTIFACT_REGISTRATION_BLOCKED", "builder_invocations": 1},
            ) as dispatch:
                result = pipeline.start_input(
                    "TEXT", project_id="P9", text="Build the source-confirmed molecule.",
                    request_mode="NEXT_STEP",
                    builder_evidence_resolver="resolver",
                    builder_artifact_registrar="registrar",
                )
        assert result["builder_invoked"] is True
        assert result["builder_execution"]["status"] == "ARTIFACT_REGISTRATION_BLOCKED"
        assert result["input_mode"] == "TEXT"
        dispatch.assert_called_once()
        assert dispatch.call_args.kwargs["target_id"] == "target-auto"
        assert dispatch.call_args.kwargs["evidence_resolver"] == "resolver"
        assert dispatch.call_args.kwargs["artifact_registrar"] == "registrar"
        assert dispatch.call_args.kwargs["use_default_workflow_policy"] is True
    finally:
        pipeline.close()


def test_structure_resume_returns_typed_blocker_when_official_artifact_reader_is_missing(tmp_path):
    from pipeline_contracts.project_pipeline import ProjectPipeline

    class ProviderWithoutByteRead:
        def register_inputs(self, *args, **kwargs):
            return {}

        def load_artifact_record(self, *args, **kwargs):
            return {}

        def resolve_artifact_path(self, *args, **kwargs):
            return tmp_path / "artifact.bin"

        open_artifact = None

    pipeline = _pipeline(tmp_path)
    try:
        run_id = pipeline.lifecycle.create("P10", {
            "intake_source": {"mode": "STRUCTURE_ONLY"},
        })
        result = pipeline.resume_input(
            run_id, mode="STRUCTURE_ONLY",
            data_analysis_project_root=tmp_path,
            data_analysis_api=ProviderWithoutByteRead(),
        )
        assert result["status"] == "BLOCKED_CAPABILITY"
        assert result["project_run_id"] == run_id
        assert result["blockers"][0]["code"] == "DATA_ANALYSIS_ARTIFACT_READBACK_UNAVAILABLE"
        assert result["scientific_workflow_started"] is False
    finally:
        pipeline.close()


def test_structure_verification_error_is_returned_as_typed_failure_not_cli_exception(tmp_path):
    from pipeline_contracts.data_analysis_artifact_readback import DataAnalysisArtifactVerificationError

    class FailingIntake(_FakeProjectInputIntake):
        def intake_structure(self, structure_path, **kwargs):
            raise DataAnalysisArtifactVerificationError(
                "ARTIFACT_BYTES_CORRUPTED", "provider byte stream does not match the canonical record"
            )

    pipeline = _pipeline(tmp_path)
    try:
        with patch("pipeline_contracts.project_input_intake.ProjectInputIntake", FailingIntake):
            result = pipeline.start_input(
                "STRUCTURE_ONLY", project_id="P11",
                structure_path=tmp_path / "cluster.xyz",
                data_analysis_api=_FakeProviderAPI(),
                data_analysis_project_root=tmp_path,
            )
        assert result["status"] == "FAILED_VERIFICATION"
        assert result["blockers"][0]["code"] == "ARTIFACT_BYTES_CORRUPTED"
        assert result["scientific_workflow_started"] is False
    finally:
        pipeline.close()


def test_docx_start_input_uses_the_registered_project_document_compiler(tmp_path):
    pipeline = _pipeline(tmp_path)
    try:
        with patch.object(
            pipeline, "start_docx",
            return_value={"status": "DOCX_STARTED", "project_run_id": "docx-v41-run"},
        ) as start_docx, patch.object(pipeline, "_continue_docx_run", return_value={"status": "OK"}):
            pipeline.start_input(
                "DOCX", project_id="corr_dft_v4_1", source_path=tmp_path / "plan.docx",
                request_mode="NEXT_STEP",
            )
        _, kwargs = start_docx.call_args
        assert kwargs["compiler"] == "corr_dft_v4_1"
        assert kwargs["project_adapter_id"] == "corr_dft_v4_1"
    finally:
        pipeline.close()
