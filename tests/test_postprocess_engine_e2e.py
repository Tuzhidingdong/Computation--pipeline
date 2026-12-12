from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

from pipeline_contracts.postprocess import PostprocessRequest, PostprocessRequestError, postprocess_project_run
from pipeline_contracts.project_result_intake import ProjectResultIntakeService


FIXTURES = Path(__file__).parent / "fixtures" / "engine_results"
PROJECT_ID = "project-postprocess-e2e"
PROJECT_RUN_ID = "project-run-postprocess-e2e"
WORKFLOW_RUN_ID = "workflow-postprocess-e2e"


class OfflineArtifactAPI:
    """Small, byte-verifying Data_analysis API double for offline contract tests."""

    def __init__(self, root: Path):
        self.root = root
        self.records = {}
        self.reader_calls = 0

    def add_output(self, source: Path, *, format_id: str) -> tuple[str, str]:
        stored = self.root / "data" / "original_received" / source.name
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_bytes(source.read_bytes())
        digest = hashlib.sha256(stored.read_bytes()).hexdigest()
        artifact_id = f"ART-{digest[:16].upper()}"
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "batch_id": "BATCH-POSTPROCESS-E2E",
            "custody_class": "original_as_received",
            "storage_mode": "local_copy",
            "source_class": "computational_output",
            "original_name": source.name,
            "stored_relative_path": stored.relative_to(self.root).as_posix(),
            "size_bytes": stored.stat().st_size,
            "sha256": digest,
            "format_id": format_id,
            "format": {
                "format_id": format_id,
                "confidence": "content_signature",
                "method": "OFFLINE_ENGINE_FIXTURE",
                "notes": [],
            },
            "receipt_time": "2026-12-12T00:00:00+00:00",
            "received_from": "OFFLINE_ENGINE_FIXTURE",
            "parent_artifact_ids": [],
            "parse_status": "not_attempted",
            "parse_assurance": "not_applicable",
            "quality_status": "not_assessed",
            "analysis_eligibility": "not_assessed",
            "use_status": "undecided",
            "project_id": PROJECT_ID,
            "project_run_id": PROJECT_RUN_ID,
            "warnings": [],
        }
        self.records[artifact_id] = record
        registry_record = self.root / "registry" / "artifacts" / f"{artifact_id}.json"
        registry_record.parent.mkdir(parents=True, exist_ok=True)
        registry_record.write_text(json.dumps(record), encoding="utf-8")
        return artifact_id, digest

    def integration_info(self):
        from pipeline_contracts.integrations.data_analysis import (
            EXPECTED_DATA_ANALYSIS_COMMIT,
            EXPECTED_DATA_ANALYSIS_TREE,
        )
        return {
            "api_commit": EXPECTED_DATA_ANALYSIS_COMMIT,
            "api_tree": EXPECTED_DATA_ANALYSIS_TREE,
            "expected_commit": EXPECTED_DATA_ANALYSIS_COMMIT,
            "expected_tree": EXPECTED_DATA_ANALYSIS_TREE,
            "pin_verification": "commit",
            "module_origins": {},
        }

    def register_inputs(self, *_args, **_kwargs):
        raise AssertionError("e2e test must reuse an already registered output Artifact")

    def load_artifact_record(self, project_root: str, artifact_id: str):
        assert Path(project_root).resolve() == self.root.resolve()
        return dict(self.records[artifact_id])

    read_artifact_record = load_artifact_record

    def resolve_artifact_path(self, project_root: str, artifact_id: str):
        assert Path(project_root).resolve() == self.root.resolve()
        return self.root / self.records[artifact_id]["stored_relative_path"]

    @contextmanager
    def open_artifact(self, project_root: str, artifact_id: str):
        with self.resolve_artifact_path(project_root, artifact_id).open("rb") as stream:
            yield stream

    def list_dft_readers(self, *_args, **_kwargs):
        self.reader_calls += 1
        return []

    def read_dft_file(self, *_args, **_kwargs):
        self.reader_calls += 1
        raise AssertionError("ORCA/LAMMPS must never invoke a CP2K reader")


class FakePipelineStore:
    def __init__(self, plan: dict, task: dict, result: dict):
        self._plan = plan
        self._rows = [{
            "task_id": task["task_id"],
            "status": "COMPLETED",
            "job_id": "job-already-finished",
            "task_json": json.dumps(task),
            "result_json": json.dumps(result),
        }]

    def run_info(self, workflow_id: str):
        assert workflow_id == WORKFLOW_RUN_ID
        return {"plan_json": json.dumps(self._plan), "status": "COMPLETED"}

    def tasks(self, workflow_id: str):
        assert workflow_id == WORKFLOW_RUN_ID
        return list(self._rows)


class FakePipeline:
    def __init__(self, plan: dict, task: dict, result: dict):
        self.lifecycle = SimpleNamespace(
            run_info=lambda project_run_id: {
                "project_id": PROJECT_ID,
                "project_run_id": project_run_id,
            }
        )
        self.store = FakePipelineStore(plan, task, result)

    def status(self, project_run_id: str):
        return {"project_run_id": project_run_id, "workflow_run_id": WORKFLOW_RUN_ID}


def _install_pipeline_api(monkeypatch, tmp_path: Path, calls: dict):
    package = ModuleType("data_analysis")
    package.__path__ = []
    module = ModuleType("data_analysis.pipeline_api")
    module.__file__ = str(tmp_path / "data_analysis" / "pipeline_api.py")

    def analyze(engine_name, output_path, output_dir, summary=None):
        assert Path(output_path).is_file()
        assert summary["engine_name"] == engine_name
        calls.setdefault("analyze", []).append(engine_name)
        target = Path(output_dir)
        target.mkdir(parents=True, exist_ok=True)
        return {
            "status": "parsed",
            "engine_name": engine_name,
            "summary": {"engine_name": engine_name, "offline_contract_test": True},
            "analysis_json": str(target / f"{engine_name}_postprocess.json"),
            "analysis_csv": str(target / f"{engine_name}_postprocess.csv"),
        }

    def plot(engine_name, output_path, output_dir, *, project_root, source_artifact_ids, summary=None, export_mode="publication"):
        assert Path(output_path).is_file()
        assert Path(project_root).is_dir()
        assert source_artifact_ids
        assert export_mode == "publication"
        calls.setdefault("plot", []).append(engine_name)
        target = Path(output_dir) / "figure-001"
        target.mkdir(parents=True, exist_ok=True)
        source_data = target / "source_data.csv"
        manifest = target / "figure_manifest.json"
        source_data.write_text("x,y\n1,2\n2,3\n", encoding="utf-8")
        manifest.write_text(json.dumps({
            "engine_name": engine_name,
            "source_artifact_ids": list(source_artifact_ids),
            "source_data": source_data.name,
            "export_mode": export_mode,
        }), encoding="utf-8")
        return {
            "status": "completed",
            "engine_name": engine_name,
            "figures": [{
                "manifest_path": str(manifest),
                "source_data": {
                    "path": str(source_data),
                    "sha256": hashlib.sha256(source_data.read_bytes()).hexdigest(),
                },
                "registered_artifacts": [{
                    "artifact_id": "ART-DERIVED-FIGURE-001",
                    "format_id": "figure_manifest",
                }],
            }],
        }

    module.analyze = analyze
    module.plot = plot
    monkeypatch.setitem(sys.modules, "data_analysis", package)
    monkeypatch.setitem(sys.modules, "data_analysis.pipeline_api", module)


def _plan(engine: str, method: dict, operation: str) -> dict:
    return {
        "schema_version": "1.0",
        "plan_id": f"plan-{engine}-e2e",
        "title": f"{engine.upper()} offline postprocess fixture",
        "scientific_question": "Verify all five post-processing stages offline.",
        "project_root": ".",
        "structure": {"path": "structure.xyz"},
        "method": method,
        "calculations": [{"id": "task-001", "operation": operation}],
        "execution": {
            "backend": engine,
            "engine_name": engine,
            "resources": {"cores": 1},
        },
        "analysis": {},
        "quality_gates": {},
        "retry_policy": {},
        "metadata": {"engine_name": engine},
    }


@pytest.mark.parametrize("engine", ["orca", "lammps"])
def test_postprocess_project_run_executes_all_five_engine_stages_with_real_output_fixtures(
    engine, tmp_path, monkeypatch
):
    project_root = tmp_path / "data-analysis-project"
    project_root.mkdir()
    if engine == "orca":
        source = FIXTURES / "orca_opt_freq.out"
        format_id = "orca_output"
        operation = "orca.opt+freq"
        input_text = "! B3LYP def2-SVP Opt Freq TightSCF\n"
        method = {
            "functional": "B3LYP",
            "basis_set": "def2-SVP",
            "dispersion_correction": "D3BJ",
            "solvation_model": "none",
            "convergence_criteria": {"scf": "TightSCF", "geometry": "TightOpt"},
        }
    else:
        source = FIXTURES / "lammps_thermo.log"
        format_id = "lammps_log"
        operation = "lammps.npt"
        input_text = (
            "# pipeline operation: lammps.npt\n"
            "units metal\n"
            "atom_style atomic\n"
            "timestep 0.001\n"
            "run 300\n"
        )
        method = {
            "units": "metal",
            "force_field": {
                "family": "eam/alloy",
                "required_packages": ["MANYBODY"],
                "files": [{
                    "path": "Cu.eam.alloy",
                    "input_name": "Cu.eam.alloy",
                    "sha256": "a" * 64,
                }],
            },
            "compile_packages": [{
                "name": "MANYBODY",
                "sha256": "b" * 64,
            }],
            "ensemble": {
                "kind": "NPT",
                "parameters": {
                    "temp_start": 300.0,
                    "temp_stop": 300.0,
                    "temp_damp": 0.1,
                    "pressure_start": 1.0,
                    "pressure_stop": 1.0,
                    "pressure_damp": 1.0,
                    "pressure_mode": "iso",
                    "timestep": 0.001,
                },
            },
        }

    api = OfflineArtifactAPI(project_root)
    artifact_id, digest = api.add_output(source, format_id=format_id)
    task = {
        "task_id": "task-001",
        "operation": operation,
        "parameters": {"engine_input_text": input_text},
    }
    result = {
        "status": "COMPLETED",
        "output_artifacts": [{
            "artifact_id": artifact_id,
            "sha256": digest,
            "format_id": format_id,
            "kind": format_id,
        }],
    }
    pipeline = FakePipeline(_plan(engine, method, operation), task, result)
    calls = {}
    _install_pipeline_api(monkeypatch, tmp_path, calls)

    postprocessed = postprocess_project_run(
        pipeline,
        PROJECT_RUN_ID,
        engine_name=engine,
        data_analysis_api=api,
        data_analysis_project_root=str(project_root),
        stages=("collect", "qc", "analyze", "plot", "report"),
        requested_analyses=("engine_results",),
        requested_plots=("publication_figures",),
    )

    assert postprocessed["engine_name"] == engine
    assert postprocessed["status"] == "COMPLETED"
    assert [stage["stage"] for stage in postprocessed["stages"]] == [
        "collect", "qc", "analyze", "plot", "report"
    ]
    assert all(stage["status"] == "COMPLETED" for stage in postprocessed["stages"])
    assert calls == {"analyze": [engine], "plot": [engine]}
    if engine == "orca":
        qc_result = postprocessed["stages"][1]["quality_checks"][0]["outputs"][0]
        assert qc_result["imaginary_frequency_count"] == 1
        assert qc_result["imaginary_frequency_check"] == "imaginary_frequencies_present"
    assert api.reader_calls == 0
    assert postprocessed["stages"][2]["analyses"][0]["intake"]["analysis_result"]["engine_name"] == engine

    plot_record = postprocessed["stages"][3]["plots"][0]
    manifest_index = Path(plot_record["figure_manifest_index"])
    assert manifest_index.is_file()
    manifest_payload = json.loads(manifest_index.read_text(encoding="utf-8"))
    assert manifest_payload["figures"]
    manifest_path = project_root / manifest_payload["figures"][0]["path"]
    assert manifest_path.is_file()
    assert (manifest_path.parent / "source_data.csv").is_file()

    report = postprocessed["stages"][4]["reports"][0]
    assert Path(report["methods_path"]).is_file()
    assert Path(report["references_path"]).is_file()
    assert {"computational_methods.md", "references.bib", "structured_summary.json"} <= {
        item["name"] for item in report["report_artifacts"]
    }
    summary = json.loads(Path(report["structured_summary_path"]).read_text(encoding="utf-8"))
    assert summary["engine_name"] == engine
    assert summary["source_artifact"]["artifact_id"] == artifact_id
    assert summary["references_bib_path"] == report["references_path"]
    assert summary["citations_resolved_count"] > 0
    assert isinstance(summary["unresolved_citations"], list)
    assert "## References" in Path(report["methods_path"]).read_text(encoding="utf-8")


def test_project_postprocess_fails_closed_when_engine_name_is_missing_or_unknown(tmp_path):
    from pipeline_contracts.postprocess import PostprocessRequestError

    with pytest.raises(PostprocessRequestError, match="engine_name is required"):
        postprocess_project_run(
            object(), "project-run",
            data_analysis_api=object(),
            data_analysis_project_root=str(tmp_path),
        )
    with pytest.raises(PostprocessRequestError, match="unsupported engine_name"):
        postprocess_project_run(
            object(), "project-run",
            engine_name="vasp",
            data_analysis_api=object(),
            data_analysis_project_root=str(tmp_path),
        )
