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
            pipeline, "_docx_next_step_decision",
            return_value={"status": "BLOCKED_TECHNICAL", "next_step_id": "manifest-evidence-review"},
        ) as evaluate_docx:
            result = pipeline.start_input(
                "DOCX", project_id="P1", source_path=tmp_path / "plan.docx",
                request_mode="NEXT_STEP",
            )
            assert result["input_mode"] == "DOCX"
            assert result["request_mode"] == "NEXT_STEP"
            assert result["next_step"]["next_step_id"] == "manifest-evidence-review"
            start_docx.assert_called_once_with(tmp_path / "plan.docx", project_id="P1")
            evaluate_docx.assert_called_once_with("docx-run-P1", request_mode="NEXT_STEP")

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


def test_docx_resume_uses_lifecycle_frontier_and_keeps_owner_authorization_separate(tmp_path):
    pipeline = _pipeline(tmp_path)
    try:
        run_id = pipeline.lifecycle.create("P5", {
            "project": {"project_id": "P5"},
            "source_document": {"source_type": "document"},
            "evidence": [{"evidence_id": "docx-evidence-1"}],
        })
        pipeline.lifecycle.transition(run_id, "DOCX_INGEST", "COMPLETED", outputs={
            "source_sha256": "a" * 64,
        })
        pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED", outputs={
            "manifest_sha256": "b" * 64,
        })
        pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "RUNNING", outputs={
            "review_required": True,
        })

        with patch.object(pipeline, "resume_mock") as resume_mock:
            waiting = pipeline.resume_input(run_id, mode="DOCX")
        resume_mock.assert_not_called()
        assert waiting["status"] == "BLOCKED_TECHNICAL"
        assert waiting["project_run_id"] == run_id
        assert waiting["next_step"]["next_step_id"] == "manifest-evidence-review"
        assert waiting["blockers"][0]["code"] == "OWNER_AUTHORIZATION_REQUIRED"
        assert waiting["blockers"][0]["kind"] == "OWNER_AUTHORIZATION"
        assert waiting["next_step"]["user_question"] is None
        assert waiting["next_step"]["user_answer_supported"] is False
        assert waiting["user_answer_context_status"] == "NOT_USED"
        assert waiting["workflow_dispatched"] is False

        # Once the formal review gate is complete, DOCX continuation enters the
        # existing Manifest -> ModelRecipe flow on the same Run. The test double
        # stands in only for that high-level integration seam; no Mock workflow,
        # new Run, or hidden Builder dispatch is allowed by the router itself.
        pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "COMPLETED", outputs={
            "confirmed_evidence_ids": ["docx-evidence-1"],
        })
        next_policy = {
            "status": "WAITING_FOR_NEXT_STEP_INPUT",
            "next_step_id": "model-recipe-definition",
            "required_field_paths": ["model_recipe.model_type"],
            "blockers": [],
        }
        with patch.object(
            pipeline,
            "_generate_models_from_manifest_planning",
            side_effect=[
                {
                    "status": "WAITING_FOR_NEXT_STEP_INPUT",
                    "information_gap_policy": next_policy,
                    "information_gap": {
                        "session_id": "ig-P5",
                        "pending_questions": [{"field_path": "model_recipe.model_type"}],
                    },
                    "user_answer_context_status": "NOT_USED",
                    "workflow_created": False,
                },
                {
                    "status": "BLOCKED_CAPABILITY",
                    "diagnostics": [{"code": "FULL_WORKFLOW_PLAN_ADAPTER_REQUIRED"}],
                    "information_gap_policy": {
                        "status": "BLOCKED_CAPABILITY",
                        "blockers": [{"code": "FULL_WORKFLOW_PLAN_ADAPTER_REQUIRED"}],
                    },
                    "workflow_created": False,
                },
            ],
        ) as continue_docx:
            resumed = pipeline.resume_input(run_id, mode="DOCX", request_mode="NEXT_STEP")
            full = pipeline.resume_input(run_id, mode="DOCX", request_mode="FULL_WORKFLOW")
        assert resumed["status"] == "WAITING_FOR_NEXT_STEP_INPUT"
        assert resumed["next_step"]["next_step_id"] == "model-recipe-definition"
        assert resumed["information_gap"]["session_id"] == "ig-P5"
        assert resumed["workflow_dispatched"] is False
        assert full["status"] == "BLOCKED_CAPABILITY"
        assert full["blockers"][0]["code"] == "FULL_WORKFLOW_PLAN_ADAPTER_REQUIRED"
        assert continue_docx.call_count == 2
        assert continue_docx.call_args_list[0].kwargs["request_mode"] == "NEXT_STEP"
        assert continue_docx.call_args_list[1].kwargs["request_mode"] == "FULL_WORKFLOW"
        count = pipeline.lifecycle.db.execute(
            "SELECT COUNT(*) FROM project_lifecycle_runs WHERE project_id='P5'"
        ).fetchone()[0]
        assert count == 1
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
