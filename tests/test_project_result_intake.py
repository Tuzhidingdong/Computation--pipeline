"""Synthetic contract tests only; no live Data_analysis checkout is claimed here."""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

from pipeline_contracts.job_records import build_job_artifact_manifest
from pipeline_contracts.models import Diagnostic, TaskStatus
from pipeline_contracts.project_result_intake import _classify_analysis
from pipeline_contracts.project_result_intake import (
    COMPUTATIONAL_OUTPUT_SOURCE_CLASS,
    ProjectResultIntakeRequest,
    ProjectResultIntakeService,
)

SYNTHETIC_ONLY = True


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class SyntheticDataAnalysisPublicAPI:
    """Test double for the pinned public API boundary, not an analysis provider."""

    def __init__(self, root: Path):
        self.root = root
        self.records: dict[str, dict[str, Any]] = {}
        self.register_calls: list[dict[str, Any]] = []
        self.read_calls: list[dict[str, Any]] = []
        self.resolve_calls: list[str] = []
        self.load_calls: list[str] = []
        self.job_analysis_calls: list[dict[str, Any]] = []
        self._next_id = 1
        self._next_derived_id = 1

    def _register_record(
        self, source: Path, *, source_class: str, received_from: str | None,
        format_id: str = "cp2k_output", parents: list[str] | None = None,
        destination: Path | None = None,
    ) -> dict[str, Any]:
        artifact_id = f"ART-SYN-{self._next_id:04d}"
        self._next_id += 1
        stored = destination or (
            self.root / "data" / "original_received" / f"batch-{self._next_id:04d}" / source.name
        )
        stored.parent.mkdir(parents=True, exist_ok=True)
        if stored.resolve() != source.resolve():
            shutil.copyfile(source, stored)
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "batch_id": "BATCH-SYNTHETIC",
            "custody_class": "original_as_received",
            "storage_mode": "local_copy",
            "source_class": source_class,
            "original_name": source.name,
            "received_relative_path": source.name,
            "stored_relative_path": stored.relative_to(self.root).as_posix(),
            "size_bytes": stored.stat().st_size,
            "sha256": _sha(stored),
            "format": {
                "format_id": format_id,
                "confidence": "content_signature",
                "method": "SYNTHETIC_TEST_ONLY",
                "notes": [],
            },
            "format_id": format_id,
            "receipt_time": "2026-12-03T00:00:00+00:00",
            "received_from": received_from,
            "parent_artifact_ids": list(parents or []),
            "parse_status": "not_attempted",
            "parse_assurance": "not_applicable",
            "quality_status": "not_assessed",
            "analysis_eligibility": "not_assessed",
            "use_status": "undecided",
            "warnings": [],
        }
        self.records[artifact_id] = record
        record_path = self.root / "registry" / "artifacts" / f"{artifact_id}.json"
        record_path.parent.mkdir(parents=True, exist_ok=True)
        record_path.write_text(json.dumps(record, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        return record

    def add_existing(self, source: Path, *, source_class: str = COMPUTATIONAL_OUTPUT_SOURCE_CLASS) -> str:
        return self._register_record(source, source_class=source_class, received_from="SYNTHETIC_EXISTING_ARTIFACT")["artifact_id"]

    def register_inputs(self, project_root: str, input_path: str, *, source_class: str, received_from: str | None, **registration_context) -> dict[str, Any]:
        source = Path(input_path)
        self.register_calls.append({
            "source_class": source_class,
            "received_from": received_from,
            "sha256_before": _sha(source),
            **registration_context,
        })
        record = self._register_record(
            source, source_class=source_class, received_from=received_from,
            format_id=registration_context.get("format_id") or "cp2k_output",
        )
        for key in ("project_id", "project_run_id", "task_id", "calculation_family", "metadata", "provenance"):
            if registration_context.get(key) is not None:
                record[key] = registration_context[key]
        record_path = self.root / "registry" / "artifacts" / f"{record['artifact_id']}.json"
        record_path.write_text(json.dumps(record, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        self.register_calls[-1]["artifact_id"] = record["artifact_id"]
        return {
            "schema_version": "1.0.0",
            "batch_id": record["batch_id"],
            "registered_count": 1,
            "artifact_ids": [record["artifact_id"]],
            "failures": [],
        }

    def load_artifact_record(self, project_root: str, artifact_id: str) -> dict[str, Any]:
        self.load_calls.append(artifact_id)
        return dict(self.records[artifact_id])

    def resolve_artifact_path(self, project_root: str, artifact_id: str) -> Path:
        self.resolve_calls.append(artifact_id)
        return self.root / self.records[artifact_id]["stored_relative_path"]

    def open_artifact(self, project_root: str, artifact_id: str):
        return self.resolve_artifact_path(project_root, artifact_id).open("rb")

    def list_artifact_records(self, project_root: str):
        return [dict(record) for record in self.records.values()]

    def list_dft_operations(self) -> list[dict[str, Any]]:
        return [
            {"operation_id": "dft.artifact.read", "operation_version": "1.0.0", "status": "implemented"},
            {"operation_id": "dft.normalized_result.package", "operation_version": "1.0.0", "status": "implemented"},
        ]

    def get_dft_operation(self, operation_id: str) -> dict[str, Any] | None:
        return next((item for item in self.list_dft_operations() if item["operation_id"] == operation_id), None)

    def list_dft_readers(self, format_id: str | None = None) -> list[dict[str, Any]]:
        if format_id != "cp2k_output":
            return []
        return [{
            "format_id": "cp2k_output",
            "reader_id": "synthetic-reader",
            "registered_status": "implemented",
            "available": True,
            "availability_reason": "SYNTHETIC_TEST_ONLY",
        }]

    def read_dft_file(self, path: str | Path, *, format_id: str, reader_id: str | None = None, **kwargs) -> dict[str, Any]:
        source = Path(path)
        self.read_calls.append({
            "path": source, "format_id": format_id, "reader_id": reader_id, "sha256": _sha(source),
        })
        return {
            "schema_version": "1.0.0",
            "status": "parsed",
            "source_sha256": _sha(source),
            "format": {"format_id": format_id, "confidence": "content_signature"},
            "reader_id": reader_id or "synthetic-reader",
            "reader_version": "synthetic-1.0",
            "data": {"synthetic_fixture": True},
            "warnings": [],
        }

    def register_derived_artifact(
        self, project_root: str, file_path: str, *, source_artifact_ids: list[str],
        format_id: str, parser_id: str, parser_version: str, parse_status: str,
        parse_assurance: str, quality_status: str, analysis_eligibility: str,
        use_status: str, warnings: list[str], provenance: Mapping[str, Any],
    ) -> dict[str, Any]:
        path = Path(file_path)
        artifact_id = f"ART-SYN-DERIVED-{self._next_derived_id:04d}"
        self._next_derived_id += 1
        relative = path.relative_to(self.root).as_posix()
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "storage_mode": "project",
            "source_class": "other",
            "stored_relative_path": relative,
            "size_bytes": path.stat().st_size,
            "sha256": _sha(path),
            "format_id": format_id,
            "parent_artifact_ids": list(source_artifact_ids),
            "provenance": dict(provenance),
        }
        self.records[artifact_id] = record
        record_path = self.root / "registry" / "artifacts" / f"{artifact_id}.json"
        record_path.parent.mkdir(parents=True, exist_ok=True)
        record_path.write_text(json.dumps(record), encoding="utf-8")
        return {
            "artifact_id": artifact_id,
            "sha256": record["sha256"],
            "format_id": format_id,
            "source_locator": {"stored_relative_path": relative},
            "artifact": record,
            "record_path": str(record_path),
        }

    def create_dft_analysis_run_from_project(self, *, project_root: str, input_artifact_ids: list[str],
        output_artifacts: list[Mapping[str, Any]], operation_id: str, operation_version: str,
        parameters: Mapping[str, Any], software: Mapping[str, Any], persist: bool, status: str,
        structure_artifact_id: str | None, structure_sha256: str | None,
        approved_model_sha256: str | None, upstream_job_reference: str | None, parser_id: str,
        parser_version: str, units: Mapping[str, Any], assumptions: tuple[str, ...],
        warnings: tuple[str, ...], qc_status: str, environment: Mapping[str, Any]) -> dict[str, Any]:
        output_ids = [str(item["artifact_id"]) for item in output_artifacts]
        output_hashes = {str(item["artifact_id"]): str(item["sha256"]) for item in output_artifacts}
        record = {
            "analysis_run_id": f"analysis-synthetic-{len(self.read_calls):03d}",
            "input_artifact_ids": input_artifact_ids,
            "input_hashes": {item: self.records[item]["sha256"] for item in input_artifact_ids},
            "output_artifact_ids": output_ids,
            "output_hashes": output_hashes,
            "software": dict(software),
        }
        record_path = self.root / "analysis_runs" / f"{record['analysis_run_id']}.json"
        record_path.parent.mkdir(parents=True, exist_ok=True)
        record_path.write_text(json.dumps(record), encoding="utf-8")
        return {"analysis_run": record, "record_path": str(record_path)}

    def run_dft_operation(self, operation_id: str, **parameters: Any) -> dict[str, Any]:
        assert operation_id == "dft.normalized_result.package"
        return {"status": "completed", "operation_id": operation_id, "operation_version": "1.0.0", "result": {"synthetic": True}}

    def build_evidence_package(self, *, dft_analysis_runs: list[str], question: str) -> dict[str, Any]:
        return {
            "evidence_package_id": f"EVIDENCE-SYN-{len(self.read_calls):03d}",
            "contract_id": "synthetic-test-only",
            "contract_version": "1.0.0",
        }

    def run_job_analysis(self, request: Mapping[str, Any], *, project_root: str) -> dict[str, Any]:
        self.job_analysis_calls.append(dict(request))
        members = {item["artifact_id"]: item for item in request["job_artifacts"]}
        consumed = [{
            "artifact_id": artifact_id,
            "sha256": members[artifact_id]["sha256"],
            "format_id": members[artifact_id]["format_id"],
            "role": members[artifact_id]["role"],
        } for artifact_id in request["selected_input_artifact_ids"]]
        return {
            "request_id": request["request_id"],
            "contract_id": request["contract_id"],
            "contract_version": request["contract_version"],
            "job_record_id": request["job_reference"]["job_record_id"],
            "job_artifact_manifest_sha256": request["job_artifact_manifest_sha256"],
            "project_run_id": request["project_run_id"],
            "task_id": request["task_id"],
            "status": "completed",
            "analysis_run_id": "analysis-job-synthetic-001",
            "analysis_run_locator": "analysis-runs/analysis-job-synthetic-001.json",
            "consumed_input_artifacts": consumed,
            "derived_artifacts": [{
                "artifact_id": "ART-JOB-DERIVED-001", "sha256": "9" * 64,
                "format_id": "json_records", "role": "analysis_result",
                "parent_artifact_ids": [item["artifact_id"] for item in consumed],
            }],
            "operation": {
                "operation_id": request["operation_id"],
                "operation_version": request["operation_version"],
                "effective_parameters": dict(request["parameters"]),
            },
            "qc": {"status": "not_assessed", "checks": [], "scientific_qc": "not_assessed"},
            "evidence_package": {
                "evidence_package_id": "EVIDENCE-JOB-SYN-001",
                "sha256": "8" * 64, "schema_version": "1.0.0",
                "locator": "evidence/job-synthetic.json",
            },
            "warnings": [],
            "blocking_reasons": [],
            "provenance": {"data_analysis_version": "SYNTHETIC_TEST_ONLY"},
        }


class SyntheticWorkflowStore:
    """Test double exposing an existing durable #176 JobRecord snapshot."""

    def __init__(self, record: Mapping[str, Any]):
        self.record = dict(record)
        self.lookups: list[str] = []

    def get_job_record(self, job_record_id: str) -> dict[str, Any]:
        self.lookups.append(job_record_id)
        if job_record_id != self.record.get("job_record_id"):
            raise KeyError(job_record_id)
        return dict(self.record)


def _service(
    root: Path,
    api: SyntheticDataAnalysisPublicAPI,
    workflow_store: SyntheticWorkflowStore | None = None,
) -> ProjectResultIntakeService:
    return ProjectResultIntakeService(
        api=api,
        workflow_store=workflow_store,
        allow_unpinned_api_for_tests=True,
    )


def _source(tmp_path: Path) -> Path:
    path = tmp_path / "incoming" / "synthetic-cp2k-result.out"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "SYNTHETIC_TEST_ONLY CP2K output fixture\n"
        "ENERGY| Total FORCE_EVAL ( QS ) energy [a.u.]: -1.0\n",
        encoding="utf-8",
    )
    return path


def _request(root: Path, *, artifact_id: str | None = None, input_path: Path | None = None, **kwargs):
    return ProjectResultIntakeRequest(
        project_root=root,
        artifact_id=artifact_id,
        input_path=input_path,
        project_id="project-synthetic-001",
        project_run_id="project-run-synthetic-001",
        engine_name=kwargs.pop("engine_name", "cp2k"),
        **kwargs,
    )


def test_new_local_result_registers_reads_back_and_uses_existing_non_job_runner(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)

    receipt = _service(root, api).intake(_request(root, input_path=source))

    assert receipt.status == "ANALYSIS_COMPLETED"
    assert receipt.source_type == "computational_output"
    assert receipt.original_sha256 == _sha(source)
    assert receipt.original_size_bytes == source.stat().st_size
    assert receipt.artifact is not None
    assert receipt.artifact.artifact_id == api.register_calls[0]["artifact_id"]
    assert receipt.artifact.sha256 == _sha(source)
    assert api.register_calls[0]["source_class"] == "computational_output"
    assert api.load_calls and api.resolve_calls
    assert api.read_calls and api.read_calls[0]["sha256"] == _sha(source)
    assert api.job_analysis_calls == []
    assert receipt.analysis_result["job_context"] == "absent"
    assert receipt.analysis_request_id is not None
    assert receipt.analysis_response_id is not None


def test_existing_artifact_id_uses_official_record_and_byte_readback(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    artifact_id = api.add_existing(source)

    receipt = _service(root, api).intake(
        _request(root, artifact_id=artifact_id, expected_sha256=_sha(source), format_id="cp2k_output")
    )

    assert receipt.status == "ANALYSIS_COMPLETED"
    assert receipt.artifact is not None and receipt.artifact.artifact_id == artifact_id
    assert receipt.read_back["verified"] is True
    assert receipt.read_back["independent_readback"] is True
    assert api.load_calls.count(artifact_id) >= 1
    assert api.resolve_calls.count(artifact_id) >= 1
    assert api.register_calls == []


def test_missing_project_run_returns_minimal_verified_intake_without_analysis(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    receipt = _service(root, api).intake(ProjectResultIntakeRequest(project_root=root, input_path=source, engine_name="cp2k"))

    assert receipt.status == "INTAKE_VERIFIED"
    assert receipt.artifact is not None
    assert receipt.analysis_result["status"] == "NOT_STARTED"
    assert receipt.analysis_request_id is None
    assert receipt.blockers[0].code == "PROJECT_RUN_REQUIRED"
    assert api.read_calls == []


def test_same_bytes_and_same_scope_reuse_one_canonical_artifact(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    service = _service(root, api)

    first = service.intake(_request(root, input_path=source))
    second = service.intake(_request(root, input_path=source))

    assert first.artifact is not None and second.artifact is not None
    assert first.artifact.artifact_id == second.artifact.artifact_id
    assert len(api.register_calls) == 1

    other_scope = ProjectResultIntakeRequest(
        project_root=root, input_path=source,
        project_id="project-synthetic-001", project_run_id="project-run-synthetic-002",
        engine_name="cp2k",
    )
    third = service.intake(other_scope)
    assert third.artifact is not None
    assert third.artifact.artifact_id != first.artifact.artifact_id
    assert len(api.register_calls) == 2


def test_expected_sha_mismatch_blocks_before_registration(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)

    receipt = _service(root, api).intake(_request(root, input_path=source, expected_sha256="0" * 64))

    assert receipt.status == "BLOCKED_INPUT"
    assert receipt.blockers[0].code == "SOURCE_SHA_MISMATCH"
    assert api.register_calls == []


def test_wrong_declared_artifact_source_type_fails_closed(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    artifact_id = api.add_existing(source, source_class="author_processed")

    receipt = _service(root, api).intake(_request(root, artifact_id=artifact_id))

    assert receipt.status == "BLOCKED_INPUT"
    assert receipt.blockers[0].code == "ARTIFACT_SOURCE_TYPE_MISMATCH"
    assert api.read_calls == []


def test_artifact_path_traversal_is_rejected_before_resolver_read(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    artifact_id = api.add_existing(source)
    api.records[artifact_id]["stored_relative_path"] = "../outside/result.out"

    receipt = _service(root, api).intake(_request(root, artifact_id=artifact_id))

    assert receipt.status == "BLOCKED_INPUT"
    assert receipt.blockers[0].code == "ARTIFACT_LOCATOR_INVALID"
    assert artifact_id not in api.resolve_calls


def test_reader_absence_is_capability_blocker_not_invalid_input(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    artifact_id = api.add_existing(source)
    api.list_dft_readers = lambda format_id=None: []

    receipt = _service(root, api).intake(_request(root, artifact_id=artifact_id))

    assert receipt.status == "BLOCKED_CAPABILITY"
    assert receipt.blockers[0].code == "NO_REGISTERED_READER"
    assert receipt.read_back["verified"] is True
    assert api.read_calls == []


def test_registered_project_run_mismatch_is_rejected(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    artifact_id = api.add_existing(source)
    api.records[artifact_id]["project_run_id"] = "another-run"

    receipt = _service(root, api).intake(_request(root, artifact_id=artifact_id))

    assert receipt.status == "BLOCKED_INPUT"
    assert receipt.blockers[0].code == "CROSS_RUN_ARTIFACT_REFERENCE"


def test_changed_source_during_registration_fails_closed(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    original_register = api.register_inputs

    def mutate_after_registration(project_root: str, input_path: str, **kwargs):
        response = original_register(project_root, input_path, **kwargs)
        Path(input_path).write_text("SYNTHETIC_TEST_ONLY changed after registration\n", encoding="utf-8")
        return response

    api.register_inputs = mutate_after_registration
    receipt = _service(root, api).intake(_request(root, input_path=source))

    assert receipt.status == "BLOCKED_INPUT"
    assert receipt.blockers[0].code == "SOURCE_CHANGED_DURING_REGISTRATION"
    assert api.read_calls == []


def test_complete_existing_job_context_uses_only_persisted_job_record_api(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    input_source = tmp_path / "incoming" / "synthetic-cp2k-input.inp"
    input_source.write_text(
        "&GLOBAL\\n  RUN_TYPE ENERGY\\n&END GLOBAL\\n"
        "&FORCE_EVAL\\n&END FORCE_EVAL\\n",
        encoding="utf-8",
    )
    input_record = api._register_record(
        input_source,
        source_class=COMPUTATIONAL_OUTPUT_SOURCE_CLASS,
        received_from="SYNTHETIC_JOB_INPUT",
        format_id="cp2k_input",
    )
    artifact_record = api._register_record(
        source,
        source_class=COMPUTATIONAL_OUTPUT_SOURCE_CLASS,
        received_from="SYNTHETIC_JOB_OUTPUT",
        format_id="cp2k_output",
        parents=[input_record["artifact_id"]],
    )
    artifact_id = artifact_record["artifact_id"]
    input_artifact_id = input_record["artifact_id"]
    job_reference = {
        "job_record_id": "jobrec-synthetic-001",
        "scheduler_job_id": "12345",
        "workflow_run_id": "workflow-synthetic-001",
        "project_run_id": "project-run-synthetic-001",
        "task_id": "task-synthetic-001",
        "stage_id": "CP2K",
        "backend_id": "synthetic-backend",
    }
    manifest, digest = build_job_artifact_manifest(job_reference, [
        {
            "artifact_id": input_artifact_id,
            "sha256": input_record["sha256"],
            "format_id": "cp2k_input",
            "role": "cp2k_input",
            "size_bytes": input_record["size_bytes"],
            "parent_artifact_ids": [],
            "direction": "input",
        },
        {
            "artifact_id": artifact_id,
            "sha256": artifact_record["sha256"],
            "format_id": "cp2k_output",
            "role": "cp2k_output",
            "size_bytes": artifact_record["size_bytes"],
            "parent_artifact_ids": [input_artifact_id],
            "direction": "output",
        },
    ])
    producer_provenance = {
        "pipeline_repository": "Tuzhidingdong/Computation--pipeline",
        "pipeline_branch": "synthetic-test-branch",
        "pipeline_commit": "f" * 40,
        "job_record_schema_version": "1.0.0",
        "project_run_id": "project-run-synthetic-001",
        "manifest_sha256": "a" * 64,
        "source_document_sha256": "b" * 64,
        "calculation_plan_id": "plan-synthetic-001",
        "calculation_plan_sha256": "c" * 64,
        "model_artifact_id": "ART-MODEL-SYNTHETIC",
        "model_artifact_sha256": "d" * 64,
    }
    job_record = {
        **job_reference,
        "manifest_frozen": 1,
        "manifest_ready": True,
        "job_record_ready": True,
        "provenance_complete": True,
        "job_artifact_manifest_sha256": digest,
        "job_artifacts": manifest["artifacts"],
        "manifest": manifest,
        "provenance": producer_provenance,
    }
    store = SyntheticWorkflowStore(job_record)
    job_context = {
        "job_record_id": "jobrec-synthetic-001",
        "selected_input_artifact_ids": [artifact_id],
    }
    request = _request(root, artifact_id=artifact_id, job_context=job_context)

    receipt = _service(root, api, store).intake(request)

    assert receipt.status == "ANALYSIS_COMPLETED", receipt.to_dict()
    assert receipt.analysis_result["job_context"] == "present"
    assert receipt.analysis_request_id.startswith("pja-request-")
    assert store.lookups == ["jobrec-synthetic-001"]
    assert len(api.job_analysis_calls) == 1
    assert api.read_calls == []



def test_incomplete_job_context_is_not_downgraded_to_unscoped_analysis(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    artifact_id = api.add_existing(source)

    receipt = _service(root, api).intake(_request(root, artifact_id=artifact_id, job_context={"job_reference": {}}))

    assert receipt.status == "BLOCKED_INPUT"
    assert receipt.blockers[0].code == "JOB_RECORD_ID_REQUIRED"
    assert api.job_analysis_calls == []
    assert api.read_calls == []



def test_job_scoped_request_requires_the_existing_workflow_store(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    artifact_id = api.add_existing(source)

    receipt = _service(root, api).intake(
        _request(root, artifact_id=artifact_id, job_context={"job_record_id": "jobrec-not-loaded"})
    )

    assert receipt.status == "BLOCKED_CAPABILITY"
    assert receipt.blockers[0].code == "JOB_RECORD_STORE_UNAVAILABLE"
    assert api.job_analysis_calls == []
    assert api.read_calls == []


def test_unready_persisted_job_record_cannot_enter_job_analysis(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    artifact_id = api.add_existing(source)
    store = SyntheticWorkflowStore({
        "job_record_id": "jobrec-unready",
        "manifest_frozen": 0,
        "manifest_ready": False,
        "job_record_ready": False,
    })

    receipt = _service(root, api, store).intake(
        _request(root, artifact_id=artifact_id, job_context={"job_record_id": "jobrec-unready"})
    )

    assert receipt.status == "BLOCKED_INPUT"
    assert receipt.blockers[0].code == "JOB_RECORD_NOT_READY"
    assert api.job_analysis_calls == []
    assert api.read_calls == []


def test_existing_intake_artifact_cannot_be_reused_under_another_project_run(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    first = _service(root, api).intake(_request(root, input_path=source))
    assert first.artifact is not None

    other_run = ProjectResultIntakeRequest(
        project_root=root,
        artifact_id=first.artifact.artifact_id,
        project_id="project-synthetic-001",
        project_run_id="project-run-synthetic-002",
        engine_name="cp2k",
    )
    second = _service(root, api).intake(other_run)

    assert second.status == "BLOCKED_INPUT"
    assert second.blockers[0].code == "CROSS_RUN_ARTIFACT_REFERENCE"
    assert len(api.register_calls) == 1


def test_missing_public_analysis_operation_api_is_a_capability_blocker(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    artifact_id = api.add_existing(source)
    api.register_derived_artifact = None

    receipt = _service(root, api).intake(_request(root, artifact_id=artifact_id))

    assert receipt.status == "BLOCKED_CAPABILITY"
    assert receipt.blockers[0].code == "DATA_ANALYSIS_CAPABILITY_API_MISSING"
    assert api.read_calls == []


def test_analysis_environment_and_capability_blockers_remain_distinct():
    def envelope(code: str):
        diagnostic = Diagnostic(code, "SYNTHETIC_TEST_ONLY blocker")
        outcome = SimpleNamespace(
            task_id="synthetic-task",
            status=TaskStatus.FAILED,
            result={},
            analysis_run_id=None,
            output_artifacts=(),
            evidence_refs=(),
            qc_status="blocked",
            qc={"scientific_qc": "not_assessed"},
            warnings=(),
            error="SYNTHETIC_TEST_ONLY blocker",
            diagnostics=(diagnostic,),
        )
        return SimpleNamespace(
            analysis_outcome=outcome,
            status=TaskStatus.FAILED,
            error="SYNTHETIC_TEST_ONLY blocker",
        )

    environment_status, _ = _classify_analysis(envelope("DATA_ANALYSIS_UNAVAILABLE"))
    dependency_status, _ = _classify_analysis(envelope("OPTIONAL_DEPENDENCY_UNAVAILABLE"))
    capability_status, _ = _classify_analysis(envelope("DFT_READER_UNAVAILABLE"))

    assert environment_status == "BLOCKED_ENVIRONMENT"
    assert dependency_status == "BLOCKED_ENVIRONMENT"
    assert capability_status == "BLOCKED_CAPABILITY"

def test_result_intake_provenance_drives_plan_progress_and_exact_reuse(tmp_path):
    from pipeline_contracts.plan_dedup_coordinator import coordinate_subtask_reuse
    from pipeline_contracts.plan_progress import evaluate_plan_progress

    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    structure_sha = hashlib.sha256(b"verified source structure bytes").hexdigest()
    method = {
        "functional": "PBE",
        "basis": "DZVP-MOLOPT-SR-GTH",
        "pseudopotential": "GTH-PBE",
        "cutoff_ry": 500,
    }
    request = _request(
        root,
        input_path=source,
        task_id="energy-task-01",
        parameters={
            "operation": "cp2k.energy",
            "input_structure_sha256": structure_sha,
            "method_parameters": method,
            "charge": 0,
            "multiplicity": 1,
            "qc_passed": True,
        },
    )

    receipt = _service(root, api).intake(request)
    assert receipt.status == "ANALYSIS_COMPLETED", receipt.to_dict()
    derived = next(
        record for record in api.records.values()
        if isinstance(record.get("provenance"), Mapping)
        and record["provenance"].get("task_id") == "energy-task-01"
    )
    provenance = derived["provenance"]
    assert provenance["project_id"] == "project-synthetic-001"
    assert provenance["project_run_id"] == "project-run-synthetic-001"
    assert provenance["input_structure_sha256"] == structure_sha
    assert provenance["method_parameters"] == method

    progress = evaluate_plan_progress(
        {
            "plan_id": "plan-from-intake",
            "project_id": "project-synthetic-001",
            "calculations": [{"id": "energy-task-01", "operation": "cp2k.energy"}],
        },
        task_states={
            "energy-task-01": {
                "status": "COMPLETED",
                "qc_passed": True,
                "registered_artifacts": [{
                    "artifact_id": derived["artifact_id"],
                    "kind": "cp2k_output",
                }],
            }
        },
        data_analysis_api=api,
        project_root=root,
    )
    assert progress.completed_tasks == 1
    assert progress.all_tasks_completed is True

    decision = coordinate_subtask_reuse(
        {
            "task_id": "energy-task-next",
            "project_id": "project-synthetic-001",
            "operation": "cp2k.energy",
            "input_structure_sha256": structure_sha,
            "charge": 0,
            "multiplicity": 1,
            "method_parameters": method,
        },
        api,
        root,
    )
    assert decision.reusable is True, decision.reason
    assert decision.match_status == "REUSABLE_HIT"
    assert derived["artifact_id"] in decision.matched_artifact_ids


def test_new_local_result_registration_passes_project_and_calculation_lineage(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    family_evidence = {
        "evidence_type": "owner_supplied_test_context",
        "calculation_family": "ground_state_dft",
    }

    receipt = _service(root, api).intake(_request(
        root,
        input_path=source,
        task_id="task-intake-001",
        parameters={
            "calculation_family": "ground_state_dft",
            "calculation_family_evidence": family_evidence,
        },
    ))

    assert receipt.status == "ANALYSIS_COMPLETED", receipt.to_dict()
    registration = api.register_calls[0]
    assert registration["project_id"] == "project-synthetic-001"
    assert registration["project_run_id"] == "project-run-synthetic-001"
    assert registration["task_id"] == "task-intake-001"
    assert registration["calculation_family"] == "ground_state_dft"
    record = api.records[registration["artifact_id"]]
    assert record["project_id"] == "project-synthetic-001"
    assert record["project_run_id"] == "project-run-synthetic-001"
    assert record["provenance"]["calculation_family_evidence"] == family_evidence


def test_result_intake_requires_known_explicit_engine_name_and_never_defaults_to_cp2k(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)

    for engine_name, expected_code in (
        (None, "ENGINE_NAME_REQUIRED"),
        ("vasp", "ENGINE_NAME_UNSUPPORTED"),
    ):
        receipt = _service(root, api).intake(
            _request(root, input_path=source, engine_name=engine_name)
        )
        assert receipt.status == "BLOCKED_INPUT"
        assert receipt.blockers[0].code == expected_code
    assert api.register_calls == []


def test_result_intake_rejects_engine_format_mismatch_before_registration(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = _source(tmp_path)
    api = SyntheticDataAnalysisPublicAPI(root)
    receipt = _service(root, api).intake(
        _request(root, input_path=source, engine_name="orca", format_id="cp2k_output")
    )
    assert receipt.status == "BLOCKED_INPUT"
    assert receipt.blockers[0].code == "ENGINE_FORMAT_MISMATCH"
    assert api.register_calls == []


def test_orca_result_intake_uses_orca_reporting_without_cp2k_reader(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = tmp_path / "incoming" / "synthetic-orca.out"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "                         Program Version 5.0.4\n"
        "INPUT FILE\n"
        "--------------------------------\n"
        "|  1> ! PBE def2-SVP SP TightSCF\n"
        "SCF CONVERGED AFTER 8 CYCLES\n"
        "FINAL SINGLE POINT ENERGY      -1.123456789012\n"
        "ORCA TERMINATED NORMALLY\n",
        encoding="utf-8",
    )
    api = SyntheticDataAnalysisPublicAPI(root)

    receipt = _service(root, api).intake(
        _request(root, input_path=source, engine_name="orca", format_id="orca_output")
    )

    assert receipt.status == "ANALYSIS_COMPLETED", receipt.to_dict()
    assert receipt.analysis_result["engine_name"] == "orca"
    assert receipt.analysis_result["analysis_mode"] == "engine_specific_reporting"
    assert receipt.analysis_result["structured_report"]["source_engine"] == "ORCA"
    assert receipt.analysis_result["structured_report"]["status"] == "COMPLETED_CONVERGED"
    assert api.read_calls == []
    assert api.register_calls[0]["metadata"]["project_result_intake"]["engine_name"] == "orca"


def test_lammps_result_intake_uses_lammps_reporting_without_cp2k_reader(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = tmp_path / "incoming" / "synthetic-lammps.log"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "LAMMPS (7 Aug 2019)\n"
        "units metal\n"
        "# pipeline operation: lammps.nvt\n"
        "Step Temp PotEng TotEng Press Vol\n"
        "0 300.0 -1.0 -0.9 1.0 1000.0\n"
        "10 301.0 -1.1 -1.0 1.1 1000.0\n"
        "Total wall time: 0:00:01\n",
        encoding="utf-8",
    )
    api = SyntheticDataAnalysisPublicAPI(root)

    receipt = _service(root, api).intake(
        _request(root, input_path=source, engine_name="lammps", format_id="lammps_log")
    )

    assert receipt.status == "ANALYSIS_COMPLETED", receipt.to_dict()
    assert receipt.analysis_result["engine_name"] == "lammps"
    assert receipt.analysis_result["analysis_mode"] == "engine_specific_reporting"
    assert receipt.analysis_result["structured_report"]["source_engine"] == "LAMMPS"
    assert receipt.analysis_result["structured_report"]["engine_version"] == "7 Aug 2019"
    assert api.read_calls == []
    assert api.register_calls[0]["metadata"]["project_result_intake"]["engine_name"] == "lammps"


def test_non_cp2k_job_context_fails_closed_without_cp2k_dispatch(tmp_path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    source = tmp_path / "incoming" / "synthetic-orca.out"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("ORCA TERMINATED NORMALLY\n", encoding="utf-8")
    api = SyntheticDataAnalysisPublicAPI(root)

    receipt = _service(root, api).intake(
        _request(
            root, input_path=source, engine_name="orca", format_id="orca_output",
            job_context={"job_record_id": "jobrec-not-supported"},
        )
    )

    assert receipt.status == "BLOCKED_CAPABILITY"
    assert receipt.blockers[0].code == "ENGINE_JOB_CONTEXT_ANALYSIS_UNAVAILABLE"
    assert api.job_analysis_calls == []
    assert api.read_calls == []
