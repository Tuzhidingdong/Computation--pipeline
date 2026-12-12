from __future__ import annotations

import json
from pathlib import Path

import pipeline_contracts.cli as cli
import pipeline_contracts.project_pipeline as project_pipeline
import pipeline_contracts.postprocess as postprocess
import pipeline_contracts.integrations.data_analysis as data_analysis_integration


class FakeProjectPipeline:
    def __init__(self, state_db, output_root):
        self.state_db = state_db
        self.output_root = Path(output_root)

    def _run_root(self, project_run_id):
        return self.output_root / project_run_id

    def close(self):
        pass


def _fake_data_analysis(**kwargs):
    return {
        "data_analysis_api": object(),
        "data_analysis_project_root": Path(kwargs["data_analysis_project_root"]),
    }


def test_project_postprocess_cli_wires_only_explicit_stages_and_plots(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(project_pipeline, "ProjectPipeline", FakeProjectPipeline)
    monkeypatch.setattr(data_analysis_integration, "build_data_analysis_integration", _fake_data_analysis)
    calls = []

    def fake_postprocess(pipeline, project_run_id, **kwargs):
        calls.append((project_run_id, kwargs))
        return {"status": "COMPLETED", "selected_stages": kwargs["stages"]}

    monkeypatch.setattr(postprocess, "postprocess_project_run", fake_postprocess)
    source_root = tmp_path / "data-analysis-source"
    project_root = tmp_path / "data-analysis-project"
    source_root.mkdir()
    project_root.mkdir()

    exit_code = cli.main([
        "project", "postprocess", "project-run-plot",
        "--state-db", str(tmp_path / "state.sqlite"),
        "--output-root", str(tmp_path / "runs"),
        "--data-analysis-source-root", str(source_root),
        "--data-analysis-project-root", str(project_root),
        "--engine-name", "cp2k",
        "--stages", "collect,plot",
        "--plots", "pdos",
    ])

    assert exit_code == 0
    assert len(calls) == 1
    run_id, kwargs = calls[0]
    assert run_id == "project-run-plot"
    assert kwargs["stages"] == ("collect", "plot")
    assert kwargs["engine_name"] == "cp2k"
    assert kwargs["requested_plots"] == ("pdos",)
    assert kwargs["requested_analyses"] == ()
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "COMPLETED"
