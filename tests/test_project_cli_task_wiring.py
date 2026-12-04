from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pipeline_contracts.cli as cli
import pipeline_contracts.project_pipeline as project_pipeline
import pipeline_contracts.integrations.data_analysis as data_analysis_integration


class FakeProjectPipeline:
    last_instance = None

    def __init__(self, state_db, output_root):
        self.state_db = state_db
        self.output_root = output_root
        self.calls = []
        FakeProjectPipeline.last_instance = self

    def _run_root(self, project_run_id):
        return Path(self.output_root) / project_run_id

    def check_dedup(self, project_run_id, **kwargs):
        self.calls.append(("check_dedup", project_run_id, kwargs))
        return {
            "status": "REUSABLE_HIT",
            "results": [{"task_id": "geo-1", "matched_artifact_ids": ["ART-OUT"]}],
            "submission_authorized": False,
        }

    def deliver_final_report(self, project_run_id, **kwargs):
        self.calls.append(("deliver_final_report", project_run_id, kwargs))
        return {
            "status": "BLOCKED_WAITING_FOR_SUBTASKS",
            "missing_subtasks": [{"task_id": "geo-1", "status": "PENDING"}],
        }

    def close(self):
        self.calls.append(("close",))


def _fake_data_analysis(**kwargs):
    _fake_data_analysis.last_kwargs = kwargs
    return {
        "data_analysis_api": object(),
        "data_analysis_project_root": Path(kwargs["data_analysis_project_root"]),
    }


def test_project_check_dedup_cli_wires_exact_roots_and_task_filter(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(project_pipeline, "ProjectPipeline", FakeProjectPipeline)
    monkeypatch.setattr(data_analysis_integration, "build_data_analysis_integration", _fake_data_analysis)
    source_root = tmp_path / "data-analysis-source"
    project_root = tmp_path / "data-analysis-project"
    source_root.mkdir()
    project_root.mkdir()

    exit_code = cli.main([
        "project", "check-dedup", "project-run-1",
        "--state-db", str(tmp_path / "state.sqlite"),
        "--output-root", str(tmp_path / "runs"),
        "--data-analysis-source-root", str(source_root),
        "--data-analysis-project-root", str(project_root),
        "--task-id", "geo-1",
    ])

    assert exit_code == 0
    call = FakeProjectPipeline.last_instance.calls[0]
    assert call[0:2] == ("check_dedup", "project-run-1")
    assert call[2]["task_id"] == "geo-1"
    assert call[2]["data_analysis_project_root"] == project_root
    assert _fake_data_analysis.last_kwargs["source_root"] == str(source_root)
    assert json.loads(capsys.readouterr().out)["status"] == "REUSABLE_HIT"


def test_project_deliver_final_report_cli_exposes_partial_flag_and_blocked_exit(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(project_pipeline, "ProjectPipeline", FakeProjectPipeline)
    monkeypatch.setattr(data_analysis_integration, "build_data_analysis_integration", _fake_data_analysis)
    source_root = tmp_path / "data-analysis-source"
    project_root = tmp_path / "data-analysis-project"
    source_root.mkdir()
    project_root.mkdir()

    exit_code = cli.main([
        "project", "deliver-final-report", "project-run-2",
        "--state-db", str(tmp_path / "state.sqlite"),
        "--output-root", str(tmp_path / "runs"),
        "--data-analysis-source-root", str(source_root),
        "--data-analysis-project-root", str(project_root),
        "--force-partial-report",
    ])

    assert exit_code == 2
    call = FakeProjectPipeline.last_instance.calls[0]
    assert call[0:2] == ("deliver_final_report", "project-run-2")
    assert call[2]["force_partial_report"] is True
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "BLOCKED_WAITING_FOR_SUBTASKS"
    assert cli._project_result_exit_code(payload) == 2


def test_project_final_report_blocking_is_nonzero_without_force_flag():
    assert cli._project_result_exit_code({"status": "BLOCKED_WAITING_FOR_SUBTASKS"}) == 2
