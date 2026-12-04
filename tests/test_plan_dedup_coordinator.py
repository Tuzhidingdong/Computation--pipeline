from __future__ import annotations

from contextlib import contextmanager
import hashlib
import io
import json
from pathlib import Path

import pytest

from pipeline_contracts.plan_dedup_coordinator import (
    coordinate_subtask_reuse,
    sync_plan_after_subtask_recovery,
)
from pipeline_contracts.project_task_integration import coordinate_workflow_task_reuse
from pipeline_contracts.plan_progress import evaluate_plan_progress, _list_artifact_records


METHOD = {
    "functional": "PBE",
    "basis": "DZVP-MOLOPT-SR-GTH",
    "pseudopotential": "GTH-PBE",
    "cutoff_ry": 500,
}
PROJECT_ID = "project-oxide-01"
INPUT_BYTES = b"same input structure bytes"
INPUT_SHA = hashlib.sha256(INPUT_BYTES).hexdigest()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeDataAnalysis:
    """Data_analysis public read-back API test double; no private DB access."""

    supports_dft_analysis = False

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
        input_sha: str = INPUT_SHA,
        charge: int = 0,
        multiplicity: int = 2,
        method_parameters: dict | None = None,
        qc_passed: bool = True,
        converged: bool = True,
        subtask_result_id: str = "prior-result-001",
        payload: bytes | None = None,
    ) -> None:
        content = payload if payload is not None else f"{artifact_id} original bytes".encode()
        relative = Path("Data_analysis") / f"{artifact_id}.dat"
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
                "workflow_run_id": "wf-prior-batch-001",
                "task_id": "prior-geo-opt-task",
                "subtask_result_id": subtask_result_id,
                "operation": operation,
                "input_structure_sha256": input_sha,
                "charge": charge,
                "multiplicity": multiplicity,
                "method_parameters": dict(method_parameters or METHOD),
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
        "project_id": PROJECT_ID,
        "operation": "cp2k.geo_opt",
        "input_structure_sha256": INPUT_SHA,
        "input_structure_bytes": INPUT_BYTES,
        "charge": 0,
        "multiplicity": 2,
        "method_parameters": dict(METHOD),
    }
    value.update(overrides)
    return value


def _add_matching_result(api: FakeDataAnalysis, **overrides):
    shared = dict(overrides)
    api.add_artifact("ART-OUTPUT-PRIOR-0001", kind="cp2k_output", **shared)
    api.add_artifact("ART-STRUCT-PRIOR-0001", kind="optimized_structure", **shared)


def _recovery_plan():
    return {
        "plan_id": "plan-recovery-01",
        "project_id": PROJECT_ID,
        "calculations": [
            {
                "id": "geo-a",
                "task_id": "geo-a",
                "name": "Adsorbate A geometry optimization",
                "operation": "cp2k.geo_opt",
                "parallel_group": "adsorbates",
            },
            {
                "id": "energy-a",
                "task_id": "energy-a",
                "name": "Adsorbate A single point",
                "operation": "cp2k.energy",
                "depends_on": ["geo-a"],
            },
            {
                "id": "pdos-a",
                "task_id": "pdos-a",
                "name": "Adsorbate A PDOS",
                "operation": "cp2k.pdos",
                "depends_on": ["energy-a"],
            },
        ],
    }


def _add_recovery_artifacts(api: FakeDataAnalysis, prefix: str):
    output_id = f"ART-{prefix}-OUTPUT"
    structure_id = f"ART-{prefix}-STRUCT"
    api.add_artifact(output_id, kind="cp2k_output", subtask_result_id=f"{prefix}-result")
    api.add_artifact(structure_id, kind="optimized_structure", subtask_result_id=f"{prefix}-result")
    return {"cp2k_output": output_id, "optimized_structure": structure_id}


def test_single_recovered_subtask_updates_progress_and_unlocks_only_qualified_successor(tmp_path: Path):
    api = FakeDataAnalysis(tmp_path)
    artifacts = _add_recovery_artifacts(api, "geo-a")

    snapshot = sync_plan_after_subtask_recovery(
        _recovery_plan(),
        recovered_subtasks=[
            {
                "subtask": {"task_id": "geo-a", "run_type": "GEO_OPT"},
                "artifacts": artifacts,
                "cst_qc": {
                    "program_normal_termination": True,
                    "scf_converged": True,
                    "geometry_optimization_completed": True,
                },
            }
        ],
        data_analysis_api=api,
        project_root=tmp_path,
    )

    assert snapshot.completed_tasks == 1
    assert snapshot.completion_ratio == pytest.approx(33.33)
    assert snapshot.unlocked_follow_on_task_ids == ("energy-a",)
    assert snapshot.ready_to_submit_task_ids == ("energy-a",)
    assert "pdos-a" not in snapshot.unlocked_follow_on_task_ids
    assert snapshot.phase_statuses[0]["status"] == "COMPLETED"
    assert snapshot.to_dict()["recovered_subtasks"][0]["quality_control"]["qc_verdict"] == "PASSED_CONVERGED"
    assert "energy-a" in snapshot.to_markdown()


def test_unconverged_recovery_blocks_serial_descendants_and_explains_blocker(tmp_path: Path):
    api = FakeDataAnalysis(tmp_path)
    artifacts = _add_recovery_artifacts(api, "geo-a")

    snapshot = sync_plan_after_subtask_recovery(
        _recovery_plan(),
        recovered_subtasks=[
            {
                "subtask": {"task_id": "geo-a", "run_type": "GEO_OPT"},
                "artifacts": artifacts,
                "cst_qc": {
                    "program_normal_termination": True,
                    "scf_converged": True,
                    "geometry_optimization_completed": False,
                },
            }
        ],
        data_analysis_api=api,
        project_root=tmp_path,
    )

    assert snapshot.failed_or_unconverged_tasks == 1
    assert snapshot.unlocked_follow_on_task_ids == ()
    assert snapshot.ready_to_submit_tasks == 0
    assert snapshot.blocked_by_dependency_tasks == 2
    assert "geo-a" in snapshot.blocked_reasons["energy-a"]
    assert snapshot.task_details[0]["state"] == "FAILED_OR_UNCONVERGED"



def test_snapshot_writer_receives_synced_plan_status(tmp_path: Path):
    api = FakeDataAnalysis(tmp_path)
    artifacts = _add_recovery_artifacts(api, "geo-a")
    persisted = []

    snapshot = sync_plan_after_subtask_recovery(
        _recovery_plan(),
        recovered_subtasks=[
            {
                "subtask": {"task_id": "geo-a", "run_type": "GEO_OPT"},
                "artifacts": artifacts,
                "cst_qc": {
                    "program_normal_termination": True,
                    "scf_converged": True,
                    "geometry_optimization_completed": True,
                },
            }
        ],
        data_analysis_api=api,
        project_root=tmp_path,
        snapshot_writer=persisted.append,
    )

    assert snapshot.snapshot_persisted is True
    assert len(persisted) == 1
    assert persisted[0]["unlocked_follow_on_task_ids"] == ["energy-a"]

def test_multiple_recovered_parallel_subtasks_sync_into_one_snapshot(tmp_path: Path):
    api = FakeDataAnalysis(tmp_path)
    plan = {
        "plan_id": "plan-multi-recovery",
        "project_id": PROJECT_ID,
        "calculations": [
            {"id": "geo-a", "operation": "cp2k.geo_opt", "parallel_group": "parallel-geo"},
            {"id": "geo-b", "operation": "cp2k.geo_opt", "parallel_group": "parallel-geo"},
            {"id": "energy-a", "operation": "cp2k.energy", "depends_on": ["geo-a"]},
            {"id": "energy-b", "operation": "cp2k.energy", "depends_on": ["geo-b"]},
        ],
    }
    envelopes = []
    for task_id in ("geo-a", "geo-b"):
        envelopes.append({
            "subtask": {"task_id": task_id, "run_type": "GEO_OPT"},
            "artifacts": _add_recovery_artifacts(api, task_id),
            "cst_qc": {
                "program_normal_termination": True,
                "scf_converged": True,
                "geometry_optimization_completed": True,
            },
        })

    snapshot = sync_plan_after_subtask_recovery(
        plan, envelopes, data_analysis_api=api, project_root=tmp_path
    )

    assert snapshot.completed_tasks == 2
    assert set(snapshot.unlocked_follow_on_task_ids) == {"energy-a", "energy-b"}
    assert snapshot.recovered_subtasks[0]["task_id"] == "geo-a"
    assert snapshot.recovered_subtasks[1]["task_id"] == "geo-b"


def test_cross_batch_exact_fingerprint_returns_canonical_verified_artifact_references(tmp_path: Path):
    api = FakeDataAnalysis(tmp_path)
    _add_matching_result(api)

    decision = coordinate_subtask_reuse(_target(), api, tmp_path)

    assert decision.reusable is True
    assert decision.match_status == "REUSABLE_HIT"
    assert decision.matched_workflow_run_id == "wf-prior-batch-001"
    assert {item["kind"] for item in decision.artifact_references} == {
        "cp2k_output", "optimized_structure"
    }
    assert all(item["verified"] is True for item in decision.artifact_references)
    assert all(item["sha256"] == item["bytes_sha256"] for item in decision.artifact_references)


@pytest.mark.parametrize(
    "candidate_overrides,target_overrides",
    [
        ({"project_id": "different-project"}, {}),
        ({"method_parameters": {**METHOD, "cutoff_ry": 600}}, {}),
        ({"charge": 1}, {}),
        ({"multiplicity": 4}, {}),
        ({"input_sha": "f" * 64}, {}),
        ({}, {"method_parameters": {**METHOD, "cutoff_ry": 600}}),
    ],
)
def test_project_or_scientific_fingerprint_mismatch_never_reuses(
    tmp_path: Path, candidate_overrides, target_overrides
):
    api = FakeDataAnalysis(tmp_path)
    _add_matching_result(api, **candidate_overrides)

    decision = coordinate_subtask_reuse(_target(**target_overrides), api, tmp_path)

    assert decision.reusable is False
    assert decision.match_status == "NO_MATCH"
    assert decision.artifact_references == ()



def test_input_structure_bytes_must_match_the_declared_sha256(tmp_path: Path):
    api = FakeDataAnalysis(tmp_path)
    _add_matching_result(api)

    decision = coordinate_subtask_reuse(
        _target(input_structure_bytes=b"different structure bytes"), api, tmp_path
    )

    assert decision.reusable is False
    assert decision.match_status == "INPUT_STRUCTURE_BYTES_SHA_MISMATCH"
    assert decision.artifact_references == ()

def test_historical_qc_failure_or_unconverged_result_is_explicitly_not_reusable(tmp_path: Path):
    api = FakeDataAnalysis(tmp_path)
    _add_matching_result(api, qc_passed=False, converged=False)

    decision = coordinate_subtask_reuse(_target(), api, tmp_path)

    assert decision.reusable is False
    assert decision.match_status == "INCOMPLETE_OR_UNCONVERGED_FOUND"
    assert "QC" in decision.reason or "converged" in decision.reason
    assert decision.artifact_references == ()


def test_tampered_data_analysis_bytes_fail_closed_without_reuse_reference(tmp_path: Path):
    api = FakeDataAnalysis(tmp_path)
    _add_matching_result(api)
    api.paths["ART-OUTPUT-PRIOR-0001"].write_bytes(b"tampered after registration")

    decision = coordinate_subtask_reuse(_target(), api, tmp_path)

    assert decision.reusable is False
    assert decision.match_status == "INCOMPLETE_OR_UNCONVERGED_FOUND"
    assert "Artifact verification failed" in decision.reason
    assert decision.artifact_references == ()


def test_missing_data_analysis_capability_disables_reuse_and_plan_unlock(tmp_path: Path):
    reuse = coordinate_subtask_reuse(_target(), None, tmp_path)
    assert reuse.reusable is False
    assert reuse.match_status == "NO_MATCH"

    with pytest.raises(ValueError, match="data_analysis_api is required"):
        sync_plan_after_subtask_recovery(_recovery_plan(), data_analysis_api=None, project_root=tmp_path)


class FakeWorkflowStore:
    def __init__(self):
        self.updates = []
        self.events = []
        self.task_rows = {}

    def tasks(self, run_id):
        return list(self.task_rows.get(run_id, ()))

    def update_task(self, run_id, task_id, status, *, job_id=None, result=None, error=None, merge_result=False):
        self.updates.append({
            "run_id": run_id,
            "task_id": task_id,
            "status": status,
            "result": dict(result or {}),
            "error": error,
            "merge_result": merge_result,
        })

    def event(self, run_id, task_id, event, payload):
        self.events.append({
            "run_id": run_id,
            "task_id": task_id,
            "event": event,
            "payload": dict(payload),
        })


def test_recovery_is_written_back_to_owning_workflow_run_and_snapshot_event(tmp_path: Path):
    api = FakeDataAnalysis(tmp_path)
    artifacts = _add_recovery_artifacts(api, "geo-a")
    store = FakeWorkflowStore()

    snapshot = sync_plan_after_subtask_recovery(
        _recovery_plan(),
        recovered_subtasks=[
            {
                "workflow_run_id": "wf-current-run",
                "subtask": {"task_id": "geo-a", "run_type": "GEO_OPT"},
                "artifacts": artifacts,
                "cst_qc": {
                    "program_normal_termination": True,
                    "scf_converged": True,
                    "geometry_optimization_completed": True,
                },
            }
        ],
        workflow_store=store,
        data_analysis_api=api,
        project_root=tmp_path,
    )

    assert len(store.updates) == 1
    update = store.updates[0]
    assert update["run_id"] == "wf-current-run"
    assert update["task_id"] == "geo-a"
    assert update["status"] == "COMPLETED"
    assert update["result"]["qc_passed"] is True
    assert update["result"]["converged"] is True
    assert {item["artifact_id"] for item in update["result"]["output_artifacts"]} == set(artifacts.values())
    assert len(store.events) == 1
    assert store.events[0]["event"] == "PLAN_PROGRESS_SNAPSHOT_UPDATED"
    assert store.events[0]["payload"]["unlocked_follow_on_task_ids"] == ["energy-a"]
    assert snapshot.snapshot_persisted is True

def test_project_task_reuse_bridge_returns_only_canonical_verified_refs(tmp_path: Path):
    import json
    from pipeline_contracts.project_task_integration import _task_outputs

    api = FakeDataAnalysis(tmp_path)
    artifacts = _add_recovery_artifacts(api, "prior-geo-opt")
    store = FakeWorkflowStore()
    prior_task = {
        "task_id": "prior-geo-opt-task",
        "stage_id": "prior-geo-opt-task",
        "operation": "cp2k.geo_opt",
        "parameters": {"charge": 0, "multiplicity": 2},
    }
    prior_result = {
        "status": "COMPLETED",
        "execution_mode": "real",
        "converged": True,
        "qc": {"cst": {
            "program_normal_termination": True,
            "scf_converged": True,
            "geometry_optimization_completed": True,
        }},
        "output_artifacts": [
            {"artifact_id": artifacts["cp2k_output"], "kind": "cp2k_output"},
            {"artifact_id": artifacts["optimized_structure"], "kind": "optimized_structure"},
        ],
    }
    store.task_rows["wf-prior-batch-001"] = [{
        "task_id": prior_task["task_id"],
        "task_json": json.dumps(prior_task),
        "result_json": json.dumps(prior_result),
    }]
    plan = {
        "plan_id": "plan-current",
        "project_id": PROJECT_ID,
        "structure": {"sha256": INPUT_SHA},
        "method": dict(METHOD),
        "calculations": [],
    }
    target = {
        "task_id": "new-geo-opt-task",
        "stage_id": "new-geo-opt-task",
        "operation": "cp2k.geo_opt",
        "input_structure_sha256": INPUT_SHA,
        "charge": 0,
        "multiplicity": 2,
    }

    reuse = coordinate_workflow_task_reuse(
        plan, PROJECT_ID, target, api, tmp_path, store,
    )

    assert reuse["reusable"] is True
    payload = reuse["result"]
    assert payload["source_kind"] == "REUSED_SUBTASK_RESULT"
    assert payload["scientific_qc"] == "NOT_ASSESSED"
    assert payload["converged"] is True
    output_ids = {item["artifact_id"] for item in _task_outputs(payload)}
    assert output_ids == set(reuse["decision"]["matched_artifact_ids"])
    assert all(item["verified"] is True for item in payload["output_artifacts"])



class RegistryBackedDataAnalysis(FakeDataAnalysis):
    """Model Data_analysis' on-disk registry with no Artifact listing endpoint."""

    list_artifact_records = None

    def __init__(self, root: Path):
        super().__init__(root)
        self.registry = root / "registry" / "artifacts"
        self.registry.mkdir(parents=True, exist_ok=True)
        self.registry_load_calls = []

    def _persist_registry_record(self, artifact_id: str) -> None:
        path = self.registry / f"{artifact_id}.json"
        path.write_text(
            json.dumps(self.records[artifact_id], ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )

    def load_artifact_record(self, project_root, artifact_id):
        self.registry_load_calls.append(artifact_id)
        path = self.registry / f"{artifact_id}.json"
        if not path.is_file() or path.is_symlink():
            raise FileNotFoundError(artifact_id)
        value = json.loads(path.read_text(encoding="utf-8"))
        if value.get("artifact_id") != artifact_id:
            raise ValueError("registry Artifact ID mismatch")
        return value

    def add_raw_output_with_derived_records(self):
        raw_id = "ART-RAW-CP2K-0001"
        derived_id = "ART-DERIVED-JSON-0001"
        self.add_artifact(raw_id, kind="cp2k_output", operation="cp2k.energy")
        raw_record = self.records[raw_id]
        raw_record.pop("provenance", None)
        raw_record["custody_class"] = "original_as_received"
        raw_record["project_id"] = PROJECT_ID
        raw_record["parent_artifact_ids"] = []
        self._persist_registry_record(raw_id)

        self.add_artifact(
            derived_id,
            kind="json_records",
            operation="cp2k.energy",
            payload=b'{"total_energy_ha":-98.1406409353985}',
        )
        derived = self.records[derived_id]
        derived["custody_class"] = "derived"
        derived["source_class"] = "analysis_output"
        derived["format_id"] = "json_records"
        derived["parent_artifact_ids"] = [raw_id]
        derived["project_id"] = PROJECT_ID
        derived["provenance"] = {
            "project_id": PROJECT_ID,
            "workflow_run_id": "wf-prior-batch-001",
            "task_id": "prior-energy-task",
            "subtask_result_id": "prior-energy-result-0001",
            "operation": "cp2k.energy",
            "input_structure_sha256": INPUT_SHA,
            "charge": 0,
            "multiplicity": 2,
            "method_parameters": dict(METHOD),
            "qc_passed": True,
        }
        self._persist_registry_record(derived_id)
        return raw_id, derived_id


def _raw_parent_lineage_plan():
    return {
        "plan_id": "plan-raw-parent-lineage",
        "project_id": PROJECT_ID,
        "calculations": [{
            "id": "energy",
            "task_id": "energy",
            "operation": "cp2k.energy",
            "project_id": PROJECT_ID,
            "input_structure_sha256": INPUT_SHA,
            "charge": 0,
            "multiplicity": 2,
            "method_parameters": dict(METHOD),
        }],
    }


def _raw_parent_lineage_state(raw_id: str, derived_id: str):
    return {
        "status": "COMPLETED",
        "qc_passed": True,
        "workflow_run_id": "wf-prior-batch-001",
        "registered_artifacts": [
            {"artifact_id": raw_id, "kind": "cp2k_output"},
            {"artifact_id": derived_id, "kind": "json_records"},
        ],
    }


@pytest.mark.parametrize("registered_key", ["raw", "derived"])
def test_registry_fallback_proves_raw_parent_lineage_for_plan_progress(
    tmp_path: Path, registered_key: str
):
    api = RegistryBackedDataAnalysis(tmp_path)
    raw_id, derived_id = api.add_raw_output_with_derived_records()
    registered_id = raw_id if registered_key == "raw" else derived_id
    state = _raw_parent_lineage_state(raw_id, derived_id)
    state["registered_artifacts"] = [{"artifact_id": registered_id}]

    report = evaluate_plan_progress(
        _raw_parent_lineage_plan(),
        task_states={"energy": state},
        data_analysis_api=api,
        project_root=tmp_path,
    )

    assert report.completion_ratio == 100.0
    assert report.all_tasks_completed is True
    assert report.completed_tasks == 1
    assert raw_id in api.registry_load_calls
    assert derived_id in api.registry_load_calls


def test_raw_parent_lineage_syncs_and_second_reuse_hits_real_registry_fallback(tmp_path: Path):
    api = RegistryBackedDataAnalysis(tmp_path)
    raw_id, derived_id = api.add_raw_output_with_derived_records()
    state = _raw_parent_lineage_state(raw_id, derived_id)

    snapshot = sync_plan_after_subtask_recovery(
        _raw_parent_lineage_plan(),
        recovered_subtasks=[{"task_id": "energy", "task_state": state}],
        data_analysis_api=api,
        project_root=tmp_path,
    )

    assert snapshot.completion_ratio == 100.0
    assert snapshot.all_tasks_completed is True
    assert snapshot.completed_tasks == 1

    decision = coordinate_subtask_reuse(
        _target(operation="cp2k.energy"),
        api,
        tmp_path,
    )
    assert decision.reusable is True
    assert decision.match_status == "REUSABLE_HIT"
    assert decision.matched_artifact_ids == (raw_id,)
    assert decision.artifact_references[0]["sha256"] == decision.artifact_references[0]["bytes_sha256"]


@pytest.mark.parametrize("tampered_kind", ["raw", "derived"])
def test_raw_parent_lineage_remains_fail_closed_when_either_artifact_is_tampered(
    tmp_path: Path, tampered_kind: str
):
    api = RegistryBackedDataAnalysis(tmp_path)
    raw_id, derived_id = api.add_raw_output_with_derived_records()
    tampered_id = raw_id if tampered_kind == "raw" else derived_id
    api.paths[tampered_id].write_bytes(b"tampered after registration")
    state = _raw_parent_lineage_state(raw_id, derived_id)

    report = evaluate_plan_progress(
        _raw_parent_lineage_plan(),
        task_states={"energy": state},
        data_analysis_api=api,
        project_root=tmp_path,
    )
    assert report.completion_ratio == 0.0
    assert report.failed_or_unconverged_tasks == 1
    assert report.all_tasks_completed is False

    decision = coordinate_subtask_reuse(
        _target(operation="cp2k.energy"),
        api,
        tmp_path,
    )
    assert decision.reusable is False
    assert decision.match_status != "REUSABLE_HIT"


@pytest.mark.parametrize("mismatch", ["project_id", "input_structure_sha256", "method_parameters"])
def test_raw_parent_lineage_rejects_derived_provenance_fingerprint_mismatch(
    tmp_path: Path, mismatch: str
):
    api = RegistryBackedDataAnalysis(tmp_path)
    raw_id, derived_id = api.add_raw_output_with_derived_records()
    derived = api.records[derived_id]
    if mismatch == "project_id":
        derived["provenance"]["project_id"] = "another-project"
    elif mismatch == "input_structure_sha256":
        derived["provenance"]["input_structure_sha256"] = "f" * 64
    else:
        derived["provenance"]["method_parameters"]["cutoff_ry"] = 600
    api._persist_registry_record(derived_id)
    state = _raw_parent_lineage_state(raw_id, derived_id)

    report = evaluate_plan_progress(
        _raw_parent_lineage_plan(),
        task_states={"energy": state},
        data_analysis_api=api,
        project_root=tmp_path,
    )
    assert report.completion_ratio == 0.0
    assert report.failed_or_unconverged_tasks == 1

    decision = coordinate_subtask_reuse(_target(operation="cp2k.energy"), api, tmp_path)
    assert decision.reusable is False
    assert decision.match_status != "REUSABLE_HIT"


def test_registry_artifact_scan_rejects_illegal_json_filename(tmp_path: Path):
    api = RegistryBackedDataAnalysis(tmp_path)
    api.add_raw_output_with_derived_records()
    (api.registry / "invalid artifact name.json").write_text("{}", encoding="utf-8")

    assert _list_artifact_records(api, tmp_path) == []


def test_registry_artifact_scan_rejects_symlink_entries(tmp_path: Path):
    api = RegistryBackedDataAnalysis(tmp_path)
    raw_id, _ = api.add_raw_output_with_derived_records()
    link = api.registry / "ART-SYMLINK.json"
    try:
        link.symlink_to(api.registry / f"{raw_id}.json")
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable on this runner")

    assert _list_artifact_records(api, tmp_path) == []
