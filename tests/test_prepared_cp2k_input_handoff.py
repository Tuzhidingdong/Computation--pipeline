from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline_contracts.prepared_input import (
    PreparedInputHandoffError,
    canonical_json_sha256,
    validate_prepared_input_handoff,
)
from pipeline_contracts.real_workflow import RealCP2KWorkflowAdapter, RealWorkflowUnavailable
from pipeline_contracts.models import HpcState, JobReference


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _Resolver:
    def __init__(self, paths):
        self.paths = paths

    def resolve_artifact_path(self, artifact):
        return self.paths[artifact.artifact_id]


def _prepared_context(tmp_path: Path):
    project_root = tmp_path / "data-analysis-project"
    project_root.mkdir()
    active_root = tmp_path / "active-project"
    active_root.mkdir()
    structure = project_root / "approved.extxyz"
    structure.write_text("2\napproved\nCu 0 0 0\nO 2 0 0\n", encoding="utf-8")
    cp2k_input = project_root / "relax.inp"
    cp2k_input.write_text("&GLOBAL\n  RUN_TYPE GEO_OPT\n&END GLOBAL\n", encoding="utf-8")
    basis = tmp_path / "BASIS_MOLOPT"
    basis.write_text("BASIS DATA\n", encoding="utf-8")
    potential = tmp_path / "GTH_POTENTIALS"
    potential.write_text("POTENTIAL DATA\n", encoding="utf-8")
    plan_file = tmp_path / "calculation_plan.json"
    plan_file.write_text('{"frozen":true}\n', encoding="utf-8")
    resources = {"nodes": 1, "ntasks": 1, "cpus_per_task": 4, "time": "00:10:00"}
    plan = SimpleNamespace(
        plan_id="plan-prepared-01",
        sha256="a" * 64,
        execution={"resources": {"profile": "cpu-small"}},
        method={"basis_file_name": basis.name, "potential_file_name": potential.name},
        calculations=[{
            "id": "geo-opt",
            "operation": "cp2k.geo_opt",
            "output_files": {
                "cp2k_output": "cp2k.out",
                "optimized_structure": "optimized_structure.xyz",
            },
        }],
    )
    record = {
        "schema_version": "1.0.0",
        "artifact_id": "ART-INPUT-001",
        "sha256": _sha(cp2k_input),
        "format_id": "cp2k_input",
        "parent_artifact_ids": ["ART-STRUCT-001"],
        "size_bytes": cp2k_input.stat().st_size,
    }
    dependencies = []
    for role, path in (("basis", basis), ("potential", potential)):
        dependencies.append({
            "role": role,
            "path": str(path.resolve()),
            "basename": path.name,
            "size_bytes": path.stat().st_size,
            "sha256": _sha(path),
        })
    handoff = {
        "schema_version": "1.0.0",
        "project_run_id": "project-run-001",
        "workflow_run_id": "workflow-run-001",
        "task_id": "task-geo-opt-001",
        "stage_id": "geo-opt",
        "plan_id": plan.plan_id,
        "plan_sha256": plan.sha256,
        "plan_path": str(plan_file),
        "plan_file_sha256": _sha(plan_file),
        "structure_artifact_id": "ART-STRUCT-001",
        "structure_sha256": _sha(structure),
        "input_artifact_id": record["artifact_id"],
        "input_sha256": record["sha256"],
        "input_format_id": "cp2k_input",
        "input_parent_artifact_ids": ["ART-STRUCT-001"],
        "input_resolved_path": str(cp2k_input.resolve()),
        "input_artifact_record": record,
        "input_artifact_record_sha256": canonical_json_sha256(record),
        "preparation_report_sha256": "b" * 64,
        "input_linter_result": {"status": "passed"},
        "data_analysis_project_root": str(project_root.resolve()),
        "backend_id": "ucas",
        "resource_profile": "cpu-small",
        "resource_profile_sha256": canonical_json_sha256(resources),
        "resource_overrides": {"ntasks": 8, "cpus_per_task": 2, "memory": "64G"},
        "dependencies": dependencies,
    }
    adapter = object.__new__(RealCP2KWorkflowAdapter)
    adapter.plan = plan
    adapter.backend_id = "ucas"
    adapter.resources = resources
    adapter.da_project_root = project_root.resolve()
    adapter.project_root = project_root.resolve()
    adapter.active_project_root = active_root
    adapter.backend_config = {}
    adapter.runtime = {
        "input_files": {"basis": str(basis), "potential": str(potential)},
        "python_executable": "python",
    }
    adapter.da = _Resolver({
        "ART-STRUCT-001": structure,
        "ART-INPUT-001": cp2k_input,
    })
    adapter._prepared = {}
    task = {"task_id": "task-geo-opt-001", "stage_id": "geo-opt", "operation": "cp2k.geo_opt"}
    return adapter, task, handoff, cp2k_input


def test_prepared_handoff_requires_exact_registered_parent_and_dependencies(tmp_path):
    adapter, task, handoff, _ = _prepared_context(tmp_path)
    validated = validate_prepared_input_handoff(handoff)
    assert validated["input_artifact_id"] == "ART-INPUT-001"
    assert validated["input_parent_artifact_ids"] == ["ART-STRUCT-001"]
    assert validated["resource_overrides"] == {
        "ntasks": 8, "cpus_per_task": 2, "memory": "64G",
    }
    legacy_handoff = dict(handoff)
    legacy_handoff.pop("resource_overrides")
    assert validate_prepared_input_handoff(legacy_handoff)["input_artifact_id"] == "ART-INPUT-001"
    invalid_overrides = dict(handoff)
    invalid_overrides["resource_overrides"] = {"ntasks": 0}
    with pytest.raises(PreparedInputHandoffError, match="positive integer"):
        validate_prepared_input_handoff(invalid_overrides)

    wrong_parent = dict(handoff)
    wrong_parent["input_parent_artifact_ids"] = ["ART-OTHER"]
    with pytest.raises(PreparedInputHandoffError, match="sole parent"):
        validate_prepared_input_handoff(wrong_parent)

    missing_potential = dict(handoff)
    missing_potential["dependencies"] = [handoff["dependencies"][0]]
    with pytest.raises(PreparedInputHandoffError, match="basis and potential"):
        validate_prepared_input_handoff(missing_potential)


def test_real_adapter_reuses_resolved_input_without_cst_builder_or_artifact_registration(tmp_path, monkeypatch):
    adapter, task, handoff, cp2k_input = _prepared_context(tmp_path)
    prepared = adapter._prepare_prepared_task(
        task, {"prepared_input_handoff": handoff}
    )
    assert prepared["prepared_input_reused"] is True
    assert prepared["resource_overrides"] == handoff["resource_overrides"]
    assert prepared["cp2k_input_artifact_id"] == "ART-INPUT-001"
    assert prepared["cp2k_input_sha256"] == _sha(cp2k_input)
    assert Path(prepared["local_files"][0]["path"]).resolve() == cp2k_input.resolve()
    assert _sha(Path(prepared["local_files"][0]["path"])) == handoff["input_sha256"]
    assert [item["artifact_id"] for item in prepared["registered_input_artifacts"]] == [
        "ART-STRUCT-001", "ART-INPUT-001",
    ]
    # The object intentionally has no CST adapter or register_derived_artifact API:
    # this path can only stage the existing Data_analysis Artifact.


def test_prepared_adapter_blocks_input_tampering_before_hpc_preflight(tmp_path):
    adapter, task, handoff, cp2k_input = _prepared_context(tmp_path)
    cp2k_input.write_text("&GLOBAL\n  RUN_TYPE ENERGY\n&END GLOBAL\n", encoding="utf-8")
    result = adapter.preflight_prepared(task, handoff, hpc_preflight=False)
    assert result["ready"] is False
    assert "SHA verification" in result["reason"]


def test_real_execute_stages_and_submits_the_registered_input_exactly_once(tmp_path, monkeypatch):
    adapter, task, handoff, cp2k_input = _prepared_context(tmp_path)

    class RecordingHpc:
        def __init__(self):
            self.stage_calls = 0
            self.submit_calls = 0
            self.staged_sha = None
            self.context = {}

        def execution_state(self, task_id):
            return dict(self.context)

        def stage_inputs(self, manifest):
            self.stage_calls += 1
            input_entry = next(item for item in manifest.payload["local_files"] if item["name"] == "input.inp")
            self.staged_sha = _sha(Path(input_entry["path"]))
            assert self.staged_sha == handoff["input_sha256"]
            assert next(
                item for item in manifest.input_artifacts
                if item.artifact_id == handoff["input_artifact_id"]
            ).sha256 == handoff["input_sha256"]
            self.context = {
                "backend_id": "ucas", "invocation_id": "inv-prepared",
                "idempotency_key": "idem-prepared", "package_sha256": "a" * 64,
                "pipeline_reference": {"task_id": task["task_id"]},
                "prepared_reference": "PREP-OPAQUE",
            }
            return SimpleNamespace(stage_reference="PREP-OPAQUE")

        def submit(self, manifest, *, on_submission_intent=None, on_job_submitted=None):
            self.submit_calls += 1
            self.context["job_reference"] = {"opaque_id": "12345"}
            details = {**self.context, "backend_job_reference": dict(self.context["job_reference"])}
            if on_submission_intent:
                on_submission_intent(dict(self.context))
            if on_job_submitted:
                on_job_submitted("12345", details)
            return JobReference("12345", task["task_id"], "ucas")

        def attach_task(self, manifest, prepared_reference=None, runtime_state=None, backend_job_reference=None):
            self.context = dict(runtime_state or {})

        def get_status(self, job):
            return SimpleNamespace(
                state=HpcState.SUBMITTED,
                scheduler_state="SUBMITTED",
                diagnostics=(),
            )

    hpc = RecordingHpc()
    adapter.hpc = hpc
    adapter.cst = None
    adapter.da_api = None
    adapter.register_inputs = None
    intents, submitted = [], []
    result = adapter.execute_prepared(
        task,
        handoff,
        runtime_state={"prepared_input_handoff": handoff},
        on_submission_intent=lambda details: intents.append(dict(details)),
        on_job_submitted=lambda job_id, details: submitted.append((job_id, dict(details))),
    )
    assert result.status == "SUBMITTED"
    assert result.job_id == "12345"
    assert hpc.stage_calls == 1
    assert hpc.submit_calls == 1
    assert hpc.staged_sha == handoff["input_sha256"]
    assert intents and intents[0]["idempotency_key"] == "idem-prepared"
    assert submitted and submitted[0][0] == "12345"
    assert submitted[0][1]["backend_job_reference"]["opaque_id"] == "12345"


def test_real_execute_rejects_tampered_registered_input_before_stage_or_submit(tmp_path, monkeypatch):
    adapter, task, handoff, cp2k_input = _prepared_context(tmp_path)

    class RecordingHpc:
        stage_calls = 0
        submit_calls = 0

        def stage_inputs(self, manifest):
            self.stage_calls += 1
            raise AssertionError("tampered input must be rejected before stage_inputs")

        def submit(self, manifest, **kwargs):
            self.submit_calls += 1
            raise AssertionError("tampered input must be rejected before submit")

    hpc = RecordingHpc()
    adapter.hpc = hpc
    adapter.cst = None
    adapter.da_api = None
    adapter.register_inputs = None
    cp2k_input.write_text("&GLOBAL\\n  RUN_TYPE ENERGY\\n&END GLOBAL\\n", encoding="utf-8")
    result = adapter.execute_prepared(
        task, handoff, runtime_state={"prepared_input_handoff": handoff}
    )
    assert result.status == "FAILED_PERMANENT"
    assert "SHA verification" in " ".join(result.diagnostics)
    assert hpc.stage_calls == 0
    assert hpc.submit_calls == 0



@pytest.mark.parametrize(
    ("field_path", "replacement", "message"),
    [
        ("plan_sha256", "b" * 64, "Plan identity/SHA"),
        ("input_artifact_id", "ART-WRONG", "receipt identity"),
        ("input_sha256", "c" * 64, "receipt identity"),
        ("backend_id", "beilong", "backend/resource profile"),
        ("resource_profile", "cpu-large", "backend/resource profile"),
        ("resource_profile_sha256", "d" * 64, "resource profile contents"),
    ],
)
def test_prepared_adapter_rejects_identity_and_backend_mismatches(
    tmp_path, field_path, replacement, message,
):
    adapter, task, handoff, _ = _prepared_context(tmp_path)
    changed = dict(handoff)
    changed[field_path] = replacement
    result = adapter.preflight_prepared(task, changed, hpc_preflight=False)
    assert result["ready"] is False
    assert message.lower() in result["reason"].lower()


def test_prepared_adapter_rejects_dependency_hash_and_missing_file(tmp_path):
    adapter, task, handoff, _ = _prepared_context(tmp_path)
    changed = dict(handoff)
    changed["dependencies"] = [dict(x) for x in handoff["dependencies"]]
    changed["dependencies"][0]["sha256"] = "e" * 64
    result = adapter.preflight_prepared(task, changed, hpc_preflight=False)
    assert result["ready"] is False
    assert "dependency path/size/SHA" in result["reason"]

    missing_root = tmp_path / "missing-dependency"
    missing_root.mkdir()
    adapter, task, handoff, _ = _prepared_context(missing_root)
    adapter.runtime["input_files"]["potential"] = str(tmp_path / "missing-POTENTIALS")
    result = adapter.preflight_prepared(task, handoff, hpc_preflight=False)
    assert result["ready"] is False


def test_workflow_controller_dispatches_persisted_handoff_to_execute_prepared():
    from pipeline_contracts.workflow import WorkflowController

    calls = []

    class Adapter:
        def execute(self, *args, **kwargs):
            raise AssertionError("ordinary execute must not consume the prepared handoff")

        def execute_prepared(self, task, handoff, **kwargs):
            calls.append((task, handoff, kwargs))
            return "prepared"

    task = {"task_id": "task-prepared"}
    handoff = {"schema_version": "1.0.0", "input_artifact_id": "ART-INPUT-001"}
    result = WorkflowController._execute(
        Adapter(), task, None, {"prepared_input_handoff": handoff}, None, None,
    )
    assert result == "prepared"
    assert len(calls) == 1
    assert calls[0][0] == task
    assert calls[0][1] == handoff
def test_local_preflight_is_read_only_and_never_touches_hpc(tmp_path):
    adapter, task, handoff, _ = _prepared_context(tmp_path)

    class ForbiddenHpc:
        def preflight(self, *args, **kwargs):
            raise AssertionError("local prepared-input preflight must not contact HPC")

        def stage(self, *args, **kwargs):
            raise AssertionError("local prepared-input preflight must not stage files")

        def submit(self, *args, **kwargs):
            raise AssertionError("local prepared-input preflight must not submit a job")

    adapter.hpc = ForbiddenHpc()
    result = adapter.preflight_prepared(task, handoff, hpc_preflight=False)

    assert result["ready"] is True
    assert result["status"] == "LOCAL_PREPARED_INPUT_VERIFIED"
    assert result["backend_invoked"] is False
    assert result["scheduler_submission"] == "NOT_REQUESTED"
    assert adapter._prepared == {}


def test_execute_prepared_cli_requires_explicit_authorization_flag():
    from pipeline_contracts.cli import main

    with pytest.raises(SystemExit) as exc:
        main([
            "project", "execute-prepared-inputs", "project-run-001",
            "--state-db", "state.sqlite",
            "--output-root", "run-root",
            "--runtime-config", "runtime.json",
            "--integration-factory", "example:factory",
            "--data-analysis-source-root", "data-analysis-source",
        ])

    assert exc.value.code == 2
