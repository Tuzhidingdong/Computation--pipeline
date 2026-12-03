"""Synthetic routing tests for the unified Project input boundary.

These tests verify routing, Run identity and fail-closed resume behavior only.
They do not claim live Data_analysis or scientific execution acceptance.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pipeline_contracts.project_pipeline import ProjectPipeline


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
        with patch.object(pipeline, "start_docx", return_value={"status": "DOCX_STARTED"}) as start_docx:
            result = pipeline.start_input("DOCX", project_id="P1", source_path=tmp_path / "plan.docx")
            assert result["input_mode"] == "DOCX"
            start_docx.assert_called_once_with(tmp_path / "plan.docx", project_id="P1")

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
                data_analysis_api=object(),
                data_analysis_project_root=tmp_path,
            )
            package = pipeline.start_input(
                "STRUCTURE_AND_INPUTS", project_id="P2",
                source_root=tmp_path, structure_file="cluster.xyz",
                input_files=["case-a.inp", "case-b.inp"],
                data_analysis_api=object(),
                data_analysis_project_root=tmp_path,
            )

        assert only["project_run_id"] == "synthetic-structure-run"
        assert package["project_run_id"] == "synthetic-package-run"
        assert [item.calls[0][0] for item in _FakeProjectInputIntake.instances] == [
            "structure", "structure_and_inputs",
        ]
        assert all(item.kwargs["request_mode"] == "NEXT_STEP" for item in _FakeProjectInputIntake.instances)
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
                format_id="cp2k_output",
            )
            second = pipeline.start_input(
                "RESULT_FILE", project_id="P3", result_file=source,
                data_analysis_project_root=tmp_path / "data-analysis",
                format_id="cp2k_output",
            )
            resumed = pipeline.resume_input(
                first["project_run_id"], mode="RESULT_FILE",
                data_analysis_project_root=tmp_path / "data-analysis",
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


def test_docx_resume_reports_missing_adapter_and_never_invokes_mock_workflow(tmp_path):
    pipeline = _pipeline(tmp_path)
    try:
        run_id = pipeline.lifecycle.create("P5", {"source_document": {"source_type": "document"}})
        with patch.object(pipeline, "resume_mock") as resume_mock:
            result = pipeline.resume_input(run_id, mode="DOCX")
        resume_mock.assert_not_called()
        assert result["status"] == "CONTINUATION_ADAPTER_REQUIRED"
        assert result["blockers"][0]["code"] == "DOCX_NEXT_STEP_RESUME_NOT_YET_ADAPTED"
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
