"""Synthetic contract tests for Project result delivery.

These tests exercise the Pipeline contract boundary with a synthetic Artifact
Registry facade. They are not a live Data_analysis provider acceptance test.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

import pytest

from pipeline_contracts.project_result_delivery import (
    ProjectResultDeliveryRequest,
    VisualizationRequest,
    deliver_project_result,
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(payload), sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


class SyntheticDataAnalysisAPI:
    """Test-only stand-in for the official Data_analysis API surface."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.artifact_dir = self.root / "registry" / "artifacts"
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        (self.root / "registry" / "events").mkdir(parents=True, exist_ok=True)
        (self.root / "data" / "original_received").mkdir(parents=True, exist_ok=True)
        (self.root / "data" / "derived").mkdir(parents=True, exist_ok=True)
        self.register_calls: list[dict[str, Any]] = []

    def add_artifact(
        self,
        artifact_id: str,
        payload: bytes,
        *,
        format_id: str,
        role: str,
        parents: tuple[str, ...] = (),
        project_id: str = "PROJECT-SYNTHETIC",
        project_run_id: str = "RUN-SYNTHETIC",
    ) -> dict[str, Any]:
        path = self.root / "data" / "original_received" / f"{artifact_id}.dat"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "custody_class": "original_as_received",
            "source_class": "computational_output",
            "size_bytes": len(payload),
            "sha256": _sha(payload),
            "format_id": format_id,
            "stored_relative_path": path.relative_to(self.root).as_posix(),
            "parent_artifact_ids": list(parents),
            "provenance": {
                "project_id": project_id,
                "project_run_id": project_run_id,
            },
            "parse_status": "parsed",
            "parse_assurance": "unverified",
            "quality_status": "not_assessed",
            "analysis_eligibility": "not_assessed",
            "use_status": "undecided",
            "warnings": [],
            "limitations": [],
        }
        _write_json(self.artifact_dir / f"{artifact_id}.json", record)
        return {
            "object_ref": {
                "object_type": "DataAnalysisArtifact",
                "object_id": artifact_id,
                "schema_version": "1.0.0",
                "sha256": _sha(payload),
            },
            "format_id": format_id,
            "size_bytes": len(payload),
            "parent_artifact_ids": list(parents),
            "role": role,
        }

    def read_artifact_record(self, project_root: str | Path, artifact_id: str) -> dict[str, Any]:
        assert Path(project_root).resolve() == self.root
        return json.loads((self.artifact_dir / f"{artifact_id}.json").read_text(encoding="utf-8"))

    def resolve_artifact_path(self, project_root: str | Path, artifact_id: str) -> Path:
        assert Path(project_root).resolve() == self.root
        record = self.read_artifact_record(project_root, artifact_id)
        path = self.root / record["stored_relative_path"]
        assert _sha(path.read_bytes()) == record["sha256"]
        return path

    def register_derived_artifact(
        self,
        project_root: str | Path,
        file_path: str | Path,
        *,
        source_artifact_ids: list[str],
        format_id: str,
        source_class: str = "computational_output",
        provenance: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        assert Path(project_root).resolve() == self.root
        path = Path(file_path).resolve()
        path.relative_to((self.root / "data" / "derived").resolve())
        payload = path.read_bytes()
        artifact_id = f"DERIVED-{len(self.register_calls) + 1:03d}"
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "custody_class": "generated",
            "source_class": source_class,
            "size_bytes": len(payload),
            "sha256": _sha(payload),
            "format_id": format_id,
            "stored_relative_path": path.relative_to(self.root).as_posix(),
            "parent_artifact_ids": list(source_artifact_ids),
            "derived_from_artifact_ids": list(source_artifact_ids),
            "provenance": dict(provenance or {}),
            "parse_status": "not_attempted",
            "parse_assurance": "not_applicable",
            "quality_status": "not_assessed",
            "analysis_eligibility": "not_assessed",
            "use_status": "undecided",
            "warnings": list(kwargs.get("warnings") or []),
            "limitations": list(kwargs.get("limitations") or []),
        }
        _write_json(self.artifact_dir / f"{artifact_id}.json", record)
        self.register_calls.append({
            "artifact_id": artifact_id,
            "path": str(path),
            "parents": list(source_artifact_ids),
            "format_id": format_id,
        })
        return {"artifact_id": artifact_id, "sha256": _sha(payload), "artifact": record}


class SyntheticRegisteredRenderer:
    """Test-only renderer adapter returning deterministic fixture bytes."""

    def __init__(self):
        self.calls = 0

    def list_registered_operations(self):
        return [{
            "operation_id": "fixture.visualization",
            "operation_version": "1.0.0",
            "status": "implemented",
            "delivery_kind": "visualization",
        }]

    def execute(self, operation, *, input_paths, output_dir, parameters):
        self.calls += 1
        assert operation["operation_id"] == "fixture.visualization"
        assert len(input_paths) == 1
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / "fixture.png"
        # A tiny valid PNG fixture; it contains no scientific data points.
        path.write_bytes(bytes.fromhex(
            "89504e470d0a1a0a0000000d494844520000000100000001"
            "08060000001f15c4890000000b49444154789c636000020000"
            "050001a5f645400000000049454e44ae426082"
        ))
        return {
            "operation_id": "fixture.visualization",
            "operation_version": "1.0.0",
            "source_artifact_ids": ["ANALYSIS-OUTPUT-001"],
            "outputs": [{"path": str(path), "format_id": "png", "role": "figure"}],
            "warnings": [],
        }


def _case(tmp_path: Path):
    root = tmp_path / "data-analysis-project"
    root.mkdir()
    api = SyntheticDataAnalysisAPI(root)
    input_ref = api.add_artifact(
        "SOURCE-001", b"synthetic source bytes\n", format_id="cp2k_output",
        role="input",
    )
    output_ref = api.add_artifact(
        "ANALYSIS-OUTPUT-001", b"synthetic normalized result table\n",
        format_id="csv", role="table", parents=("SOURCE-001",),
    )
    evidence = {
        "schema_version": "1.0.0",
        "evidence_package_id": "EV-SYNTHETIC-001",
        "source_artifact_ids": ["SOURCE-001"],
    }
    evidence_path = root / "registry" / "evidence_packages" / "EV-SYNTHETIC-001.json"
    _write_json(evidence_path, evidence)
    evidence_ref = {
        "evidence_package_id": evidence["evidence_package_id"],
        "sha256": _sha(evidence_path.read_bytes()),
        "schema_version": evidence["schema_version"],
        "locator": str(evidence_path.relative_to(root)),
    }
    receipt = {
        "status": "completed",
        "analysis_run_id": "ANALYSIS-RUN-SYNTHETIC-001",
        "analysis_run_locator": "registry/analysis_runs/ANALYSIS-RUN-SYNTHETIC-001.json",
        "operation": {
            "operation_id": "dft.artifact.read",
            "operation_version": "1.0.0",
            "effective_parameters": {"format_id": "cp2k_output"},
        },
        "reader_receipts": [{"reader_id": "fixture-reader", "reader_version": "1.0.0"}],
        "consumed_input_artifacts": [input_ref],
        "derived_artifacts": [output_ref],
        "qc": {"status": "passed", "checks": [{"check_id": "fixture-qc", "status": "passed"}]},
        "evidence_package": evidence_ref,
        "warnings": [],
        "blocking_reasons": [],
        "provenance": {"project_id": "PROJECT-SYNTHETIC", "project_run_id": "RUN-SYNTHETIC"},
    }
    request = ProjectResultDeliveryRequest(
        project_id="PROJECT-SYNTHETIC",
        project_run_id="RUN-SYNTHETIC",
        analysis_receipt=receipt,
        source_provenance={
            "source_kind": "synthetic_contract_test",
            "source_manifest_sha256": "a" * 64,
        },
        stage_records=({"stage": "WORKFLOW_EXECUTION", "status": "COMPLETED"},),
    )
    return root, api, request


def test_verified_analysis_artifacts_produce_immutable_bundle_and_report(tmp_path):
    root, api, request = _case(tmp_path)
    result = deliver_project_result(request, data_analysis_api=api, project_root=root)

    assert result.status == "COMPLETED"
    assert result.result_delivery_complete is True
    assert result.bundle_artifact["object_type"] == "DataAnalysisArtifact"
    assert result.report_artifact["object_type"] == "DataAnalysisArtifact"
    assert result.visualization_manifest_artifact["object_type"] == "DataAnalysisArtifact"
    assert len(api.register_calls) == 3
    assert all(call["parents"] for call in api.register_calls)
    report_path = root / api.read_artifact_record(root, result.report_artifact["object_id"])["stored_relative_path"]
    report = report_path.read_text(encoding="utf-8")
    assert "ANALYSIS-OUTPUT-001" in report
    assert "ANALYSIS-RUN-SYNTHETIC-001" in report
    assert "fixture-reader 1.0.0" in report
    assert "not scientific validation" in report


def test_identical_retry_reuses_only_after_registry_and_byte_readback(tmp_path):
    root, api, request = _case(tmp_path)
    first = deliver_project_result(request, data_analysis_api=api, project_root=root)
    second = deliver_project_result(request, data_analysis_api=api, project_root=root)

    assert first.status == "COMPLETED"
    assert second.status == "COMPLETED"
    assert second.reused_existing is True
    assert first.delivery_id == second.delivery_id
    assert len(api.register_calls) == 3


def test_tampered_analysis_artifact_bytes_fail_closed(tmp_path):
    root, api, request = _case(tmp_path)
    (root / "data" / "original_received" / "SOURCE-001.dat").write_bytes(b"tampered\n")

    result = deliver_project_result(request, data_analysis_api=api, project_root=root)

    assert result.status == "BLOCKED"
    assert result.result_delivery_complete is False
    assert "SHA-256" in result.blockers[0]["message"]


def test_cross_project_run_artifact_scope_mismatch_fails_closed(tmp_path):
    root, api, request = _case(tmp_path)
    record = api.read_artifact_record(root, "SOURCE-001")
    record["provenance"]["project_run_id"] = "OTHER-RUN"
    _write_json(api.artifact_dir / "SOURCE-001.json", record)

    result = deliver_project_result(request, data_analysis_api=api, project_root=root)

    assert result.status == "BLOCKED"
    assert "scope mismatch" in result.blockers[0]["message"]


def test_missing_independent_qc_produces_partial_not_completed_delivery(tmp_path):
    root, api, request = _case(tmp_path)
    receipt = dict(request.analysis_receipt)
    receipt.pop("qc")
    changed = ProjectResultDeliveryRequest(
        project_id=request.project_id, project_run_id=request.project_run_id,
        analysis_receipt=receipt,
    )

    result = deliver_project_result(changed, data_analysis_api=api, project_root=root)

    assert result.status == "PARTIAL"
    assert result.result_delivery_complete is False
    assert any(item["code"] == "INDEPENDENT_QC_RECEIPT_MISSING" for item in result.blockers)


def test_missing_visualization_capability_produces_partial_and_no_fake_plot(tmp_path):
    root, api, request = _case(tmp_path)
    changed = ProjectResultDeliveryRequest(
        project_id=request.project_id, project_run_id=request.project_run_id,
        analysis_receipt=request.analysis_receipt,
        requested_visualizations=(VisualizationRequest(
            operation_id="eis.plot",
            operation_version="1.0.0",
            input_artifact_ids=("ANALYSIS-OUTPUT-001",),
            parameters={},
        ),),
    )

    result = deliver_project_result(changed, data_analysis_api=api, project_root=root)

    assert result.status == "PARTIAL"
    assert result.result_delivery_complete is False
    assert any(item["code"] == "VISUALIZATION_EXECUTOR_UNAVAILABLE" for item in result.blockers)
    assert not result.visual_artifacts


def test_registered_visualization_output_is_registered_with_exact_parent_and_read_back(tmp_path):
    root, api, request = _case(tmp_path)
    renderer = SyntheticRegisteredRenderer()
    changed = ProjectResultDeliveryRequest(
        project_id=request.project_id, project_run_id=request.project_run_id,
        analysis_receipt=request.analysis_receipt,
        requested_visualizations=(VisualizationRequest(
            operation_id="fixture.visualization",
            operation_version="1.0.0",
            input_artifact_ids=("ANALYSIS-OUTPUT-001",),
            parameters={},
        ),),
    )

    result = deliver_project_result(
        changed, data_analysis_api=api, project_root=root,
        visualization_executor=renderer,
    )

    assert result.status == "COMPLETED"
    assert result.result_delivery_complete is True
    assert renderer.calls == 1
    figure = result.visual_artifacts[0]
    record = api.read_artifact_record(root, figure["object_id"])
    assert record["parent_artifact_ids"] == ["ANALYSIS-OUTPUT-001"]
    assert api.resolve_artifact_path(root, figure["object_id"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_evidence_bytes_digest_mismatch_blocks_completion(tmp_path):
    root, api, request = _case(tmp_path)
    receipt = dict(request.analysis_receipt)
    evidence = dict(receipt["evidence_package"])
    evidence["sha256"] = "0" * 64
    receipt["evidence_package"] = evidence
    changed = ProjectResultDeliveryRequest(
        project_id=request.project_id, project_run_id=request.project_run_id,
        analysis_receipt=receipt,
    )

    result = deliver_project_result(changed, data_analysis_api=api, project_root=root)

    assert result.status == "PARTIAL"
    assert any(item["code"] == "EVIDENCE_PACKAGE_READBACK_FAILED" for item in result.blockers)


def test_non_completed_analysis_is_not_marked_complete(tmp_path):
    root, api, request = _case(tmp_path)
    receipt = dict(request.analysis_receipt)
    receipt["status"] = "partial"
    changed = ProjectResultDeliveryRequest(
        project_id=request.project_id, project_run_id=request.project_run_id,
        analysis_receipt=receipt,
    )

    result = deliver_project_result(changed, data_analysis_api=api, project_root=root)

    assert result.status == "PARTIAL"
    assert not result.result_delivery_complete
    assert any(item["code"] == "ANALYSIS_RUN_NOT_COMPLETED" for item in result.blockers)
