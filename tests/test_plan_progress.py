from __future__ import annotations

from contextlib import contextmanager
import hashlib
import io
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline_contracts.plan_progress import (
    evaluate_plan_progress,
    find_reusable_subtask_result,
)


METHOD = {
    "functional": "PBE",
    "basis": "DZVP-MOLOPT-SR-GTH",
    "pseudopotential": "GTH-PBE",
    "cutoff_ry": 500,
}
INPUT_SHA = hashlib.sha256(b"same input structure").hexdigest()
PROJECT_ID = "project-oxide-01"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeArtifactAPI:
    """Synthetic read-only Data_analysis public API contract double."""

    def __init__(self, root: Path):
        self.root = root
        self.records: dict[str, dict] = {}
        self.paths: dict[str, Path] = {}

    def add_artifact(
        self,
        artifact_id: str,
        *,
        kind: str,
        project_id: str = PROJECT_ID,
        operation: str = "cp2k.geo_opt",
        multiplicity: int = 2,
        qc_passed: bool = True,
        converged: bool = True,
        payload: bytes | None = None,
    ) -> None:
        content = payload if payload is not None else f"{artifact_id} bytes".encode()
        relative = Path("data") / f"{artifact_id}.dat"
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "custody_class": "original_as_received",
            "storage_mode": "local_copy",
            "source_class": "computational_output",
            "stored_relative_path": relative.as_posix(),
            "size_bytes": len(content),
            "sha256": _sha(content),
            "format_id": "cp2k_output" if kind == "cp2k_output" else "xyz",
            "parent_artifact_ids": [],
            "project_id": project_id,
            "output_kind": kind,
            "provenance": {
                "project_id": project_id,
                "workflow_run_id": "wf-prior-001",
                "task_id": "prior-geo-opt",
                "operation": operation,
                "input_structure_sha256": INPUT_SHA,
                "charge": 0,
                "multiplicity": multiplicity,
                "method_parameters": dict(METHOD),
                "qc_passed": qc_passed,
                "converged": converged,
                "output_kind": kind,
            },
        }
        self.records[artifact_id] = record
        self.paths[artifact_id] = path

    def list_artifact_records(self, project_root):
        return [dict(record) for record in self.records.values()]

    def load_artifact_record(self, project_root, artifact_id):
        if artifact_id not in self.records:
            raise FileNotFoundError(artifact_id)
        return dict(self.records[artifact_id])

    def resolve_artifact_path(self, project_root, artifact_id):
        if artifact_id not in self.paths:
            raise FileNotFoundError(artifact_id)
        return self.paths[artifact_id]

    @contextmanager
    def open_artifact(self, project_root, artifact_id):
        if artifact_id not in self.paths:
            raise FileNotFoundError(artifact_id)
        yield io.BytesIO(self.paths[artifact_id].read_bytes())


def _target(**overrides):
    value = {
        "task_id": "new-geo-opt-task",
        "operation": "cp2k.geo_opt",
        "input_structure_sha256": INPUT_SHA,
        "charge": 0,
        "multiplicity": 2,
        "method_parameters": dict(METHOD),
        "project_id": PROJECT_ID,
    }
    value.update(overrides)
    return value


def _make_matching_artifacts(api: FakeArtifactAPI, **kwargs):
    api.add_artifact("ART-OUTPUT-00000001", kind="cp2k_output", **kwargs)
    api.add_artifact("ART-STRUCT-00000001", kind="optimized_structure", **kwargs)
    api.add_artifact("ART-ANALYSIS-00000001", kind="analysis_derived", **kwargs)


def _make_workflow_store(tmp_path: Path):
    """A SQLite fixture with the same read-only WorkflowStore table contract."""
    connection = sqlite3.connect(tmp_path / "workflow.sqlite")
    connection.row_factory = sqlite3.Row
    connection.executescript(
        """
        CREATE TABLE workflow_runs(
            run_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, plan_hash TEXT NOT NULL,
            plan_json TEXT NOT NULL, status TEXT NOT NULL, execution_mode TEXT NOT NULL,
            created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE TABLE workflow_tasks(
            run_id TEXT NOT NULL, task_id TEXT NOT NULL, stage_id TEXT NOT NULL,
            operation TEXT NOT NULL, dependencies_json TEXT NOT NULL, task_json TEXT NOT NULL,
            status TEXT NOT NULL, job_id TEXT, result_json TEXT, error TEXT,
            updated_at REAL NOT NULL, PRIMARY KEY(run_id, task_id)
        );
        """
    )
    plan = {"plan_id": "prior-plan-01", "metadata": {"project_id": PROJECT_ID}}
    task = {
        "task_id": "prior-geo-opt",
        "operation": "cp2k.geo_opt",
        "input_structure_sha256": INPUT_SHA,
        "charge": 0,
        "multiplicity": 2,
        "method_parameters": dict(METHOD),
        "project_id": PROJECT_ID,
    }
    result = {
        "qc_passed": True,
        "converged": True,
        # The energy workflow's compatibility field contains the
        # Data_analysis-derived output. Original CP2K bytes are persisted
        # separately and must still be visible to deduplication.
        "output_artifacts": [
            {"artifact_id": "ART-ANALYSIS-00000001", "kind": "analysis_derived"},
        ],
        "execution_output_artifacts": [
            {"artifact_id": "ART-OUTPUT-00000001", "kind": "cp2k_output"},
            {"artifact_id": "ART-STRUCT-00000001", "kind": "optimized_structure"},
        ],
    }
    connection.execute(
        "INSERT INTO workflow_runs VALUES(?,?,?,?,?,?,?,?)",
        ("wf-prior-001", "prior-plan-01", "plan-hash", json.dumps(plan),
         "COMPLETED", "real", 1.0, 2.0),
    )
    connection.execute(
        "INSERT INTO workflow_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("wf-prior-001", "prior-geo-opt", "geo-opt", "cp2k.geo_opt", "[]",
         json.dumps(task), "COMPLETED", "job-01", json.dumps(result), None, 2.0),
    )
    connection.commit()
    return SimpleNamespace(_db=connection)


def _progress_plan():
    return {
        "plan_id": "plan-progress-01",
        "project_id": PROJECT_ID,
        "calculations": [
            {"id": "geo-a", "task_id": "geo-a", "name": "Adsorbate A geometry",
             "system_label": "A*", "operation": "cp2k.geo_opt", "parallel_group": "adsorbates"},
            {"id": "geo-b", "task_id": "geo-b", "name": "Adsorbate B geometry",
             "system_label": "B*", "operation": "cp2k.geo_opt", "parallel_group": "adsorbates"},
            {"id": "energy-a", "task_id": "energy-a", "name": "Adsorbate A single point",
             "operation": "cp2k.energy", "depends_on": ["geo-a"]},
            {"id": "pdos-a", "task_id": "pdos-a", "name": "Adsorbate A PDOS",
             "operation": "cp2k.pdos", "depends_on": ["energy-a"]},
            {"id": "cube-a", "task_id": "cube-a", "name": "Adsorbate A cube",
             "operation": "cp2k.cube", "depends_on": ["geo-a"]},
        ],
    }


def test_mixed_parallel_serial_dag_reports_progress_and_unlocks_dependents():
    states = {
        "geo-a": {
            "status": "COMPLETED", "qc_passed": True, "converged": True,
            "registered_artifact_ids": ["ART-GEO-A"],
        },
        "geo-b": {"status": "RUNNING"},
        "energy-a": {"status": "PENDING"},
        "pdos-a": {"status": "PENDING"},
        "cube-a": {"status": "PENDING"},
    }
    report = evaluate_plan_progress(_progress_plan(), states)

    assert report.total_tasks == 5
    assert report.completed_tasks == 1
    assert report.running_or_queued_tasks == 1
    assert report.ready_to_submit_tasks == 2
    assert report.ready_to_submit_task_ids == ("energy-a", "cube-a")
    assert report.blocked_by_dependency_tasks == 1
    assert report.blocked_task_ids == ("pdos-a",)
    assert report.failed_or_unconverged_tasks == 0
    assert report.completion_ratio == 20.0
    assert report.all_tasks_completed is False
    assert report.task_details[0]["registered_artifact_ids"] == ["ART-GEO-A"]
    assert "| Task ID | Name / system |" in report.to_markdown()
    assert report.to_dict()["ready_to_submit_tasks"] == 2


def test_unconverged_geo_opt_blocks_every_serial_downstream_task():
    states = {
        "geo-a": {
            "status": "COMPLETED", "qc_passed": True, "converged": False,
            "registered_artifact_ids": ["ART-GEO-A"],
        },
        "geo-b": {"status": "RUNNING"},
        "energy-a": {"status": "PENDING"},
        "pdos-a": {"status": "PENDING"},
        "cube-a": {"status": "PENDING"},
    }
    report = evaluate_plan_progress(_progress_plan(), states)

    assert report.failed_or_unconverged_tasks == 1
    assert report.failed_task_ids == ("geo-a",)
    assert report.ready_to_submit_tasks == 0
    assert report.blocked_by_dependency_tasks == 3
    assert report.blocked_task_ids == ("energy-a", "pdos-a", "cube-a")
    assert report.all_tasks_completed is False
    assert "geo-a" in report.task_details[2]["dependency_block_reason"]


def test_same_project_exact_fingerprint_and_verified_outputs_are_reusable(tmp_path: Path):
    api = FakeArtifactAPI(tmp_path)
    _make_matching_artifacts(api)
    store = _make_workflow_store(tmp_path)
    try:
        result = find_reusable_subtask_result(_target(), api, tmp_path, store)
    finally:
        store._db.close()

    assert result.reusable is True
    assert result.match_status == "REUSABLE_HIT"
    assert set(result.matched_artifact_ids) == {
        "ART-OUTPUT-00000001", "ART-STRUCT-00000001"
    }
    assert result.matched_workflow_run_id == "wf-prior-001"


def test_spin_multiplicity_mismatch_never_reuses_prior_result(tmp_path: Path):
    api = FakeArtifactAPI(tmp_path)
    _make_matching_artifacts(api)

    result = find_reusable_subtask_result(_target(multiplicity=4), api, tmp_path)

    assert result.reusable is False
    assert result.match_status == "NO_MATCH"


def test_qc_failure_or_unconverged_geometry_is_incomplete_not_reusable(tmp_path: Path):
    api = FakeArtifactAPI(tmp_path)
    _make_matching_artifacts(api, qc_passed=False, converged=False)

    result = find_reusable_subtask_result(_target(), api, tmp_path)

    assert result.reusable is False
    assert result.match_status == "INCOMPLETE_OR_UNCONVERGED_FOUND"
    assert "passed QC" in result.reason or "converged" in result.reason


def test_tampered_registered_artifact_bytes_never_reuse(tmp_path: Path):
    api = FakeArtifactAPI(tmp_path)
    _make_matching_artifacts(api)
    api.paths["ART-OUTPUT-00000001"].write_bytes(b"tampered output bytes")

    result = find_reusable_subtask_result(_target(), api, tmp_path)

    assert result.reusable is False
    assert result.match_status == "INCOMPLETE_OR_UNCONVERGED_FOUND"
    assert "Artifact verification failed" in result.reason


def test_cross_project_artifacts_are_not_reusable(tmp_path: Path):
    api = FakeArtifactAPI(tmp_path)
    _make_matching_artifacts(api, project_id="another-project")

    result = find_reusable_subtask_result(_target(), api, tmp_path)

    assert result.reusable is False
    assert result.match_status == "NO_MATCH"


def test_missing_qc_evidence_does_not_unlock_or_complete_task():
    plan = {
        "plan_id": "plan-qc-gate",
        "calculations": [
            {"id": "geo", "operation": "cp2k.geo_opt"},
            {"id": "energy", "operation": "cp2k.energy", "depends_on": ["geo"]},
        ],
    }
    report = evaluate_plan_progress(
        plan,
        {
            "geo": {
                "status": "COMPLETED", "converged": True,
                "registered_artifact_ids": ["ART-GEO"],
            },
            "energy": {"status": "PENDING"},
        },
    )

    assert report.completed_tasks == 0
    assert report.failed_or_unconverged_tasks == 1
    assert report.ready_to_submit_tasks == 0
    assert report.blocked_by_dependency_tasks == 1


def test_dependency_cycle_is_rejected():
    plan = {
        "calculations": [
            {"id": "a", "operation": "cp2k.energy", "depends_on": ["b"]},
            {"id": "b", "operation": "cp2k.energy", "depends_on": ["a"]},
        ],
    }
    with pytest.raises(ValueError, match="cycle"):
        evaluate_plan_progress(plan)



def test_completed_task_inside_noncompleted_workflow_run_is_not_reusable(tmp_path: Path):
    api = FakeArtifactAPI(tmp_path)
    _make_matching_artifacts(api)
    store = _make_workflow_store(tmp_path)
    store._db.execute("UPDATE workflow_runs SET status='FAILED' WHERE run_id='wf-prior-001'")
    store._db.commit()
    try:
        result = find_reusable_subtask_result(_target(), api, tmp_path, store)
    finally:
        store._db.close()

    assert result.reusable is False
    assert result.match_status == "INCOMPLETE_OR_UNCONVERGED_FOUND"
    assert "WorkflowRun was not COMPLETED" in result.reason
