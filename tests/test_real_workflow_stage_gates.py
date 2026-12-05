from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

from pipeline_contracts.hpc_callable import file_uri_to_path
from pipeline_contracts.models import ArtifactRef
from pipeline_contracts.real_workflow import RealCP2KWorkflowAdapter


class _CollectOnlyHpc:
    def __init__(self, root: Path):
        self.root = root
        self.attach_calls = []
        self.retrieve_calls = []
        self.verify_calls = 0

    def attach_task(self, manifest, **kwargs):
        self.attach_calls.append((manifest, kwargs))

    def get_status(self, job):
        return SimpleNamespace(
            state=SimpleNamespace(value="COMPLETED"),
            scheduler_state="COMPLETED",
            diagnostics=(),
        )

    def execution_state(self, task_id):
        return {"task_id": task_id, "backend_id": "synthetic"}

    def get_record(self, job):
        return SimpleNamespace(scheduler_state="COMPLETED", application_exit_code=0)

    def retrieve_selected_outputs(self, job, roles):
        self.retrieve_calls.append(tuple(roles))
        output_dir = self.root / "retrieved"
        output_dir.mkdir(parents=True, exist_ok=True)
        files = {
            "cp2k_output": ("cp2k.out", b"synthetic cp2k output"),
            "optimized_structure": ("optimized_structure.xyz", b"2\noptimized\nH 0 0 0\nH 0.7 0 0\n"),
            "cp2k_pdos": ("task-k1.pdos", b"synthetic PDOS data"),
        }
        refs = []
        for role in roles:
            name, payload = files[role]
            path = output_dir / name
            path.write_bytes(payload)
            refs.append(ArtifactRef(
                artifact_id=f"STAGED-{role}",
                sha256=hashlib.sha256(payload).hexdigest(),
                uri=path.resolve().as_uri(),
                source_system="HPC:synthetic",
            ))
        return tuple(refs)

    def verify_hashes(self, refs):
        self.verify_calls += 1
        for ref in refs:
            path = file_uri_to_path(ref.uri).resolve(strict=True)
            if hashlib.sha256(path.read_bytes()).hexdigest() != ref.sha256:
                return SimpleNamespace(verified=False, failures=("hash mismatch",))
        return SimpleNamespace(verified=True, failures=())


class _CstMustNotRun:
    def __init__(self):
        self.calls = 0

    def execute(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("collect-only must never invoke RealCSTAdapter")


def test_real_adapter_status_sync_attaches_and_polls_without_submit_or_retrieve(tmp_path):
    adapter = RealCP2KWorkflowAdapter.__new__(RealCP2KWorkflowAdapter)

    class StatusOnlyHpc:
        def __init__(self):
            self.attach_calls = []
            self.status_calls = 0
            self.submit_calls = 0
            self.retrieve_calls = 0

        def attach_task(self, manifest, **kwargs):
            self.attach_calls.append((manifest, kwargs))

        def get_status(self, job):
            self.status_calls += 1
            return SimpleNamespace(
                state=SimpleNamespace(value="RUNNING"),
                scheduler_state="RUNNING",
                diagnostics=(),
            )

        def execution_state(self, task_id):
            return {"task_id": task_id, "opaque_id": "persisted-job-9"}

        def submit(self, *args, **kwargs):
            self.submit_calls += 1
            raise AssertionError("status synchronization must never submit")

        def retrieve_selected_outputs(self, *args, **kwargs):
            self.retrieve_calls += 1
            raise AssertionError("status synchronization must never retrieve outputs")

    adapter.backend_id = "synthetic"
    adapter.hpc = StatusOnlyHpc()
    adapter._prepare_task = lambda task, runtime: {
        "pipeline_reference": {"task_id": task["task_id"]},
    }
    adapter._hpc_manifest = lambda task, prepared: SimpleNamespace(task_id=task["task_id"])

    result = adapter.synchronize_job_status(
        {"task_id": "task-status-sync", "stage_id": "stage-status-sync"},
        "persisted-job-9",
    )

    assert result["status"] == "RUNNING"
    assert result["job_id"] == "persisted-job-9"
    assert result["scheduler_state"] == "RUNNING"
    assert adapter.hpc.status_calls == 1
    assert len(adapter.hpc.attach_calls) == 1
    assert adapter.hpc.submit_calls == 0
    assert adapter.hpc.retrieve_calls == 0


def test_real_adapter_collect_only_registers_every_bounded_output_without_qc(tmp_path):
    adapter = RealCP2KWorkflowAdapter.__new__(RealCP2KWorkflowAdapter)
    adapter.backend_id = "synthetic"
    adapter.hpc = _CollectOnlyHpc(tmp_path)
    adapter.cst = _CstMustNotRun()
    registered_roles = []

    def prepare(task, runtime_state):
        return {
            "requested_outputs": ["cp2k_output", "optimized_structure", "cp2k_pdos"],
            "run_type": "GEO_OPT",
            "pipeline_reference": {"task_id": task["task_id"]},
        }

    def register(role, staged_ref, job_id):
        registered_roles.append((role, job_id))
        return SimpleNamespace(
            artifact_id=f"REGISTERED-{role}",
            sha256=staged_ref.sha256,
        )

    adapter._prepare_task = prepare
    adapter._hpc_manifest = lambda task, prepared: SimpleNamespace(task_id=task["task_id"])
    adapter._register_retrieved = register

    task = {
        "task_id": "task-collect-only",
        "stage_id": "geometry-optimization",
        "operation": "cp2k.geo_opt",
    }
    result = adapter.execute(
        task,
        existing_job_id="persisted-job-42",
        runtime_state={"_postprocess_stages": ["collect"]},
    )

    assert result.status == "COMPLETED"
    assert result.qc == {"status": "NOT_RUN", "stage": "collect_only"}
    assert adapter.cst.calls == 0
    assert adapter.hpc.retrieve_calls == [
        ("cp2k_output", "optimized_structure", "cp2k_pdos")
    ]
    assert {role for role, _ in registered_roles} == {
        "cp2k_output", "optimized_structure", "cp2k_pdos",
    }
    assert {item["kind"] for item in result.output_artifacts} == {
        "cp2k_output", "optimized_structure", "cp2k_pdos",
    }
    assert all(item["artifact_id"].startswith("REGISTERED-") for item in result.output_artifacts)
