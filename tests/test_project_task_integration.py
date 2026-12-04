from __future__ import annotations

from contextlib import contextmanager
import hashlib
import io
import json
from pathlib import Path

from pipeline_contracts.project_task_integration import (
    build_dedup_target,
    evaluate_workflow_recovery,
    generate_project_final_report,
)


class FakeDataAnalysis:
    def __init__(self, root: Path, project_id: str):
        self.root = root
        self.project_id = project_id
        self.supports_dft_analysis = True
        self.records = {}
        self.paths = {}
        self.operation_calls = []

    def add(self, artifact_id: str, name: str, payload: bytes, format_id: str):
        path = self.root / name
        path.write_bytes(payload)
        self.paths[artifact_id] = path
        self.records[artifact_id] = {
            "artifact_id": artifact_id,
            "schema_version": "1.0.0",
            "sha256": hashlib.sha256(payload).hexdigest(),
            "size_bytes": len(payload),
            "format_id": format_id,
            "source_class": "original_as_received",
            "parent_artifact_ids": [],
            "stored_relative_path": name,
            "project_id": self.project_id,
        }

    def load_artifact_record(self, project_root: str, artifact_id: str):
        return dict(self.records[artifact_id])

    def read_artifact_record(self, project_root: str, artifact_id: str):
        return self.load_artifact_record(project_root, artifact_id)

    def resolve_artifact_path(self, project_root: str, artifact_id: str):
        return self.paths[artifact_id]

    @contextmanager
    def open_artifact(self, project_root: str, artifact_id: str):
        with self.paths[artifact_id].open("rb") as stream:
            yield stream

    def run_dft_operation(self, operation_id: str, **parameters):
        self.operation_calls.append((operation_id, dict(parameters)))
        if operation_id == "dft.provenance.package":
            return {
                "status": "completed",
                "analysis_run": {
                    "analysis_run_id": "analysis-package-synthetic",
                    "operation_id": operation_id,
                    "operation_version": "1.0.0",
                    "parameters": dict(parameters.get("parameters") or {}),
                    "status": "completed",
                    "dft_provenance": {"qc_status": "passed"},
                    "warnings": [],
                },
            }
        assert operation_id == "dft.artifact.read"
        assert parameters["project_root"] == str(self.root)
        assert parameters["artifact_id"] == "ART-OUT"
        return {
            "result": {
                "total_energy_hartree": -12.345,
                "optimization_steps": 14,
            }
        }


class FakeWorkflowStore:
    def __init__(self, rows):
        self._rows = rows
        self.events = []

    def tasks(self, workflow_run_id: str):
        assert workflow_run_id == "workflow-1"
        return self._rows

    def event(self, workflow_run_id, task_id, event, payload):
        self.events.append({
            "workflow_run_id": workflow_run_id,
            "task_id": task_id,
            "event": event,
            "payload": dict(payload),
        })


def test_build_dedup_target_preserves_full_method_and_task_physics():
    plan = {
        "structure": {"artifact_id": "ART-STRUCT", "sha256": "a" * 64},
        "method": {
            "functional": "PBE",
            "basis": "DZVP-MOLOPT-SR-GTH",
            "pseudopotential": "GTH-PBE",
            "cutoff_ry": 500,
            "relative_cutoff": 60,
        },
    }
    task = {
        "task_id": "geo-1",
        "operation": "cp2k.geo_opt",
        "input": {"artifact_id": "ART-STRUCT", "sha256": "a" * 64},
        "parameters": {"charge": 0, "multiplicity": 3},
    }

    target = build_dedup_target(plan, "project-1", task)

    assert target["operation"] == "cp2k.geo_opt"
    assert target["project_id"] == "project-1"
    assert target["input_structure_sha256"] == "a" * 64
    assert target["charge"] == 0
    assert target["multiplicity"] == 3
    assert target["method_parameters"] == plan["method"]


def test_recovery_emits_verified_metrics_and_plan_completion(tmp_path):
    api = FakeDataAnalysis(tmp_path, "project-1")
    api.add("ART-OUT", "job.out", b"CP2K output bytes", "cp2k_output")
    api.add("ART-STRUCT", "optimized.xyz", b"optimized structure bytes", "optimized_structure")
    output_refs = [
        {
            "artifact_id": "ART-OUT",
            "sha256": api.records["ART-OUT"]["sha256"],
            "kind": "cp2k_output",
        },
        {
            "artifact_id": "ART-STRUCT",
            "sha256": api.records["ART-STRUCT"]["sha256"],
            "kind": "optimized_structure",
        },
    ]
    task = {
        "task_id": "geo-1",
        "stage_id": "geo-1",
        "operation": "cp2k.geo_opt",
        "parameters": {"run_type": "GEO_OPT", "multiplicity": 3},
        "system_label": "Cu-20",
    }
    result = {
        "execution_mode": "real",
        "output_artifacts": output_refs,
        "converged": True,
        "qc": {
            "cst": {
                "cp2k_version": "2026.1",
                "program_normal_termination": True,
                "scf_converged": True,
                "geometry_optimization_completed": True,
            }
        },
    }
    store = FakeWorkflowStore([{
        "task_id": "geo-1",
        "stage_id": "geo-1",
        "status": "COMPLETED",
        "task_json": json.dumps(task),
        "result_json": json.dumps(result),
        "dependencies_json": "[]",
    }])
    plan = {
        "plan_id": "plan-1",
        "structure": {"artifact_id": "ART-STRUCT"},
        "method": {"functional": "PBE"},
        "calculations": [{"id": "geo-1", "task_id": "geo-1", "operation": "cp2k.geo_opt"}],
    }

    recovery = evaluate_workflow_recovery(
        store, "workflow-1", plan, api, tmp_path, project_id="project-1"
    )

    brief = recovery["subtask_briefs"][0]
    assert brief["qc_verdict"] == "PASSED_CONVERGED"
    assert brief["metrics"]["total_energy"] == -12.345
    progress = recovery["plan_progress"]
    assert progress["completion_ratio"] == 100.0
    assert progress["all_tasks_completed"] is True
    assert recovery["scientific_review"] == "NOT_ASSESSED"
    assert recovery["scientific_approval"] == "NOT_CLAIMED"
    assert any(item["event"] == "PLAN_PROGRESS_SNAPSHOT_UPDATED" for item in store.events)

def test_final_report_packages_subrecord_operation_id_inside_parameters(tmp_path, monkeypatch):
    import pipeline_contracts.manuscript_and_viz_delivery as delivery

    api = FakeDataAnalysis(tmp_path, "project-1")
    api.add("ART-IN", "input.xyz", b"input structure", "xyz")
    api.add("ART-OUT", "energy.out", b"verified CP2K output", "cp2k_output")
    store = FakeWorkflowStore([{
        "task_id": "energy-1",
        "stage_id": "energy-1",
        "status": "COMPLETED",
        "task_json": json.dumps({
            "task_id": "energy-1",
            "operation": "cp2k.energy",
            "input": {"artifact_id": "ART-IN"},
        }),
        "result_json": json.dumps({
            "execution_mode": "real",
            "output_artifacts": [{
                "artifact_id": "ART-OUT",
                "sha256": api.records["ART-OUT"]["sha256"],
                "kind": "cp2k_output",
            }],
            "qc": {
                "status": "PASSED",
                "cst": {
                    "program_normal_termination": True,
                    "scf_converged": True,
                },
            },
        }),
        "dependencies_json": "[]",
    }])
    monkeypatch.setattr(
        delivery,
        "build_manuscript_grade_deliverables",
        lambda request, **kwargs: {"status": "COMPLETED"},
    )

    result = generate_project_final_report(
        store,
        "workflow-1",
        project_id="project-1",
        project_run_id="project-run-1",
        calculation_plan={
            "plan_id": "plan-final-1",
            "structure": {"artifact_id": "ART-IN"},
            "calculations": [{"id": "energy-1", "operation": "cp2k.energy"}],
        },
        calculation_plan_frozen=True,
        data_analysis_api=api,
        project_root=tmp_path,
        visualization_executor=object(),
    )

    assert result["status"] == "COMPLETED"
    assert len(api.operation_calls) == 1
    operation_id, dispatched = api.operation_calls[0]
    assert operation_id == "dft.provenance.package"
    assert "operation_id" not in dispatched
    assert dispatched["parameters"]["operation_id"] == "pipeline.project.final-report-source"
    assert dispatched["parameters"]["project_id"] == "project-1"
