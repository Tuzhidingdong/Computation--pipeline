from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pipeline_contracts.job_analysis import (
    JOB_ANALYSIS_CONTRACT_ID,
    JOB_ANALYSIS_CONTRACT_VERSION,
    build_job_analysis_request,
    validate_job_analysis_response,
)
from pipeline_contracts.job_records import build_job_artifact_manifest
from pipeline_contracts.models import AnalysisRequest, ArtifactRef, TaskStatus
from pipeline_contracts.real_adapters import RealDataAnalysisAdapter


def make_request(*, parameters=None, metadata=None):
    reference = {
        "job_record_id": "jobrec-contract-001",
        "scheduler_job_id": "80001",
        "workflow_run_id": "wf-contract-001",
        "project_run_id": "project-contract-001",
        "task_id": "energy-task",
        "stage_id": "ENERGY",
        "backend_id": "ucas",
    }
    members, digest = build_job_artifact_manifest(reference, [
        {
            "artifact_id": "ART-INPUT-001",
            "sha256": "a" * 64,
            "format_id": "xyz",
            "role": "structure",
            "size_bytes": 10,
            "parent_artifact_ids": [],
            "direction": "input",
        },
        {
            "artifact_id": "ART-OUTPUT-001",
            "sha256": "b" * 64,
            "format_id": "cp2k_output",
            "role": "cp2k_output",
            "size_bytes": 20,
            "parent_artifact_ids": ["ART-INPUT-001"],
            "direction": "output",
        },
    ])
    return AnalysisRequest(
        task_id="energy-task-analysis",
        operation="dft.artifact.read",
        input_artifacts=(
            ArtifactRef(
                artifact_id="ART-OUTPUT-001",
                sha256="b" * 64,
                format_id="cp2k_output",
                size_bytes=20,
                parent_artifact_ids=("ART-INPUT-001",),
                source_system="Data_analysis",
            ),
        ),
        analysis_task={"operation_id": "dft.artifact.read", "question": "fixture"},
        parameters=dict(parameters or {"reader_id": "cp2k-output-tools"}),
        metadata=dict(metadata or {}),
        job_record_id=reference["job_record_id"],
        job_artifacts=tuple(members["artifacts"]),
        job_artifact_manifest_sha256=digest,
        job_reference=reference,
        producer_provenance={
            "pipeline_repository": "Tuzhidingdong/Computation--pipeline",
            "pipeline_branch": "feat/job-scoped-data-analysis-caller-20261130",
            "pipeline_commit": "f" * 40,
            "job_record_schema_version": "1.0.0",
            "project_run_id": reference["project_run_id"],
            # manifest_id intentionally omitted: exact content SHA is the identity.
            "manifest_sha256": "c" * 64,
            "source_document_sha256": "d" * 64,
            "calculation_plan_id": "plan-contract-001",
            "calculation_plan_sha256": "e" * 64,
            "model_artifact_id": "ART-INPUT-001",
            "model_artifact_sha256": "a" * 64,
        },
        operation_version="1.0.0",
    )


def response_for(payload):
    members = {item["artifact_id"]: item for item in payload["job_artifacts"]}
    consumed = [{
        "artifact_id": item_id,
        "sha256": members[item_id]["sha256"],
        "format_id": members[item_id]["format_id"],
        "role": members[item_id]["role"],
    } for item_id in payload["selected_input_artifact_ids"]]
    return {
        "request_id": payload["request_id"],
        "contract_id": payload["contract_id"],
        "contract_version": payload["contract_version"],
        "job_record_id": payload["job_reference"]["job_record_id"],
        "job_artifact_manifest_sha256": payload["job_artifact_manifest_sha256"],
        "project_run_id": payload["project_run_id"],
        "task_id": payload["task_id"],
        "status": "completed",
        "analysis_run_id": "analysis-run-001",
        "analysis_run_locator": "analysis-runs/analysis-run-001.json",
        "consumed_input_artifacts": consumed,
        "derived_artifacts": [{
            "artifact_id": "ART-DERIVED-001",
            "sha256": "9" * 64,
            "format_id": "json_records",
            "role": "analysis_result",
            "parent_artifact_ids": [item["artifact_id"] for item in consumed],
        }],
        "operation": {
            "operation_id": payload["operation_id"],
            "operation_version": payload["operation_version"],
            "effective_parameters": dict(payload["parameters"]),
        },
        "qc": {"status": "not_assessed", "checks": []},
        "evidence_package": {
            "evidence_package_id": "evidence-001",
            "sha256": "8" * 64,
            "schema_version": "1.0.0",
            "locator": "evidence/evidence-001.json",
        },
        "warnings": [],
        "blocking_reasons": [],
        "provenance": {"data_analysis_version": "fixture-1.0"},
    }


class JobAnalysisContractTests(unittest.TestCase):
    def test_request_is_content_addressed_and_manifest_id_is_optional(self):
        request = make_request()
        payload = build_job_analysis_request(request)
        duplicate = build_job_analysis_request(make_request())
        changed = build_job_analysis_request(
            make_request(parameters={"reader_id": "different-reader"})
        )
        self.assertEqual(payload["contract_id"], JOB_ANALYSIS_CONTRACT_ID)
        self.assertEqual(payload["contract_version"], JOB_ANALYSIS_CONTRACT_VERSION)
        self.assertNotIn("manifest_id", payload["producer_provenance"])
        self.assertEqual(payload["job_artifact_manifest_sha256"], request.job_artifact_manifest_sha256)
        self.assertEqual(payload["selected_input_artifact_ids"], ["ART-OUTPUT-001"])
        self.assertEqual(payload["request_id"], duplicate["request_id"])
        self.assertEqual(payload["idempotency_key"], duplicate["idempotency_key"])
        self.assertNotEqual(payload["idempotency_key"], changed["idempotency_key"])

    def test_success_response_requires_full_correlated_analysis_and_evidence_receipt(self):
        payload = build_job_analysis_request(make_request())
        response = validate_job_analysis_response(response_for(payload), payload)
        self.assertEqual(response["analysis_run_id"], "analysis-run-001")
        self.assertEqual(response["derived_artifacts"][0]["artifact_id"], "ART-DERIVED-001")
        self.assertEqual(response["evidence_package"]["evidence_package_id"], "evidence-001")

    def test_response_with_wrong_job_or_missing_qc_is_rejected(self):
        payload = build_job_analysis_request(make_request())
        wrong_job = response_for(payload)
        wrong_job["job_record_id"] = "jobrec-other"
        with self.assertRaises(ValueError):
            validate_job_analysis_response(wrong_job, payload)
        missing_qc = response_for(payload)
        missing_qc.pop("qc")
        with self.assertRaises(ValueError):
            validate_job_analysis_response(missing_qc, payload)

    def test_real_adapter_routes_job_records_only_to_scoped_api(self):
        request = make_request()
        calls = []
        def run_job_analysis(payload, *, project_root):
            calls.append((payload, project_root))
            return response_for(payload)
        with tempfile.TemporaryDirectory() as tmp:
            adapter = RealDataAnalysisAdapter(
                tmp,
                api=SimpleNamespace(run_job_analysis=run_job_analysis),
            )
            outcome = adapter.analyze(request)
        self.assertEqual(outcome.status, TaskStatus.SUCCEEDED)
        self.assertEqual(outcome.analysis_run_id, "analysis-run-001")
        self.assertEqual(len(outcome.output_artifacts), 1)
        self.assertEqual(calls[0][1], str(Path(tmp).resolve()))
        self.assertEqual(outcome.result["job_analysis_response"]["job_record_id"], request.job_record_id)

    def test_missing_scoped_api_fails_closed_without_legacy_fallback(self):
        request = make_request()
        def legacy_must_not_run(*args, **kwargs):
            raise AssertionError("legacy unscoped Data_analysis path must not be called")
        with tempfile.TemporaryDirectory() as tmp:
            adapter = RealDataAnalysisAdapter(
                tmp,
                api=SimpleNamespace(
                    register_derived_artifact=legacy_must_not_run,
                    list_dft_operations=legacy_must_not_run,
                ),
            )
            outcome = adapter.analyze(request)
        self.assertEqual(outcome.status, TaskStatus.FAILED)
        self.assertIn("run_job_analysis() is unavailable", outcome.error)


if __name__ == "__main__":
    unittest.main()
