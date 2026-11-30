"""Versioned Pipeline -> Data_analysis Job-scoped Analysis contract.

This module maps Pipeline-owned records into the shared public API contract.
It does not resolve files or implement readers: Data_analysis remains the
Artifact Registry, Reader, Operation, QC and Evidence owner.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from .job_records import build_job_artifact_manifest
from .models import AnalysisRequest, ContractError

JOB_ANALYSIS_CONTRACT_ID = "pipeline-job-analysis"
JOB_ANALYSIS_CONTRACT_VERSION = "1.0.0"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ContractError(f"Job Analysis payload is not canonical JSON: {exc}") from exc


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"Job Analysis {field} must be a non-empty string")
    return value


def _required_sha(value: Any, field: str) -> str:
    text = _required_text(value, field).lower()
    if not _SHA256.fullmatch(text):
        raise ContractError(f"Job Analysis {field} must be a 64-character SHA-256")
    return text


def _merge_confirmed_metadata(*sources: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for source in sources:
        if not isinstance(source, Mapping):
            raise ContractError("confirmed metadata sources must be mappings")
        for key, value in source.items():
            if value is None:
                continue
            if key in merged and _canonical_json(merged[key]) != _canonical_json(value):
                raise ContractError(f"confirmed metadata conflict for field {key!r}")
            merged[key] = value
    return merged


def build_job_analysis_request(request: AnalysisRequest) -> dict[str, Any]:
    """Build the deterministic v1.0.0 envelope from a validated Pipeline request."""
    if not isinstance(request, AnalysisRequest):
        raise ContractError("Job Analysis mapping requires an AnalysisRequest")
    if not request.job_record_id or not request.job_artifacts or not request.job_artifact_manifest_sha256:
        raise ContractError("Job-scoped analysis requires a durable Job Record and its complete Manifest")
    if not isinstance(request.job_reference, Mapping):
        raise ContractError("Job Analysis job_reference must be an object")
    reference = dict(request.job_reference)
    if reference.get("job_record_id") != request.job_record_id:
        raise ContractError("Job Analysis job_reference/job_record_id mismatch")
    manifest, digest = build_job_artifact_manifest(reference, list(request.job_artifacts))
    if digest != request.job_artifact_manifest_sha256:
        raise ContractError("Job Analysis Manifest digest differs from the canonical Pipeline digest")

    provenance = dict(request.producer_provenance)
    conflicts = provenance.get("lineage_conflicts")
    if isinstance(conflicts, (list, tuple)) and any(
        isinstance(item, str) and item.strip() for item in conflicts
    ):
        raise ContractError(
            "Job Analysis source lineage is conflicted: "
            + "; ".join(str(item) for item in conflicts if str(item).strip())
        )
    required_text_fields = (
        "pipeline_repository", "pipeline_branch", "pipeline_commit",
        "job_record_schema_version", "project_run_id", "calculation_plan_id",
        "model_artifact_id",
    )
    for field in required_text_fields:
        _required_text(provenance.get(field), "producer_provenance." + field)
    if provenance["job_record_schema_version"] != "1.0.0":
        raise ContractError("Job Analysis producer Job Record schema must be 1.0.0")
    for field in (
        "manifest_sha256", "source_document_sha256",
        "calculation_plan_sha256", "model_artifact_sha256",
    ):
        provenance[field] = _required_sha(
            provenance.get(field), "producer_provenance." + field
        )
    if provenance["project_run_id"] != reference.get("project_run_id"):
        raise ContractError("Job Analysis producer Project Run differs from job_reference")
    if not reference.get("workflow_run_id"):
        raise ContractError("Job Analysis job_reference requires workflow_run_id")
    if not re.fullmatch(r"[0-9a-fA-F]{40,64}", provenance["pipeline_commit"]):
        raise ContractError("Job Analysis producer pipeline_commit must be a full Git commit SHA")
    optional_manifest_id = provenance.get("manifest_id")
    if optional_manifest_id is not None:
        _required_text(optional_manifest_id, "producer_provenance.manifest_id")
    # The ProjectLifecycle context may carry an internal empty conflict list.
    # Emit only the public v1.0.0 producer provenance fields.
    provenance_keys = (
        "pipeline_repository", "pipeline_branch", "pipeline_commit",
        "job_record_schema_version", "project_run_id", "manifest_sha256",
        "source_document_sha256", "calculation_plan_id",
        "calculation_plan_sha256", "model_artifact_id", "model_artifact_sha256",
    )
    if optional_manifest_id is not None:
        provenance_keys += ("manifest_id",)
    provenance = {key: provenance[key] for key in provenance_keys}

    member_by_id = {item["artifact_id"]: item for item in manifest["artifacts"]}
    selected_ids = [item.artifact_id for item in request.input_artifacts]
    if not selected_ids or len(selected_ids) != len(set(selected_ids)):
        raise ContractError("Job Analysis selected inputs must be non-empty and unique")
    if not set(selected_ids).issubset(member_by_id):
        raise ContractError("Job Analysis selected inputs are not a subset of the complete Job Manifest")
    for selected in request.input_artifacts:
        member = member_by_id[selected.artifact_id]
        if selected.sha256 is None or selected.sha256.lower() != member["sha256"]:
            raise ContractError(f"selected Artifact {selected.artifact_id} SHA differs from the full Manifest")
        if selected.format_id != member["format_id"]:
            raise ContractError(f"selected Artifact {selected.artifact_id} format differs from the full Manifest")
        if selected.size_bytes != member["size_bytes"]:
            raise ContractError(f"selected Artifact {selected.artifact_id} size differs from the full Manifest")
        if sorted(selected.parent_artifact_ids) != member["parent_artifact_ids"]:
            raise ContractError(f"selected Artifact {selected.artifact_id} parent lineage differs from the full Manifest")

    operation_id = _required_text(
        request.analysis_task.get("operation_id") or request.operation, "operation_id"
    )
    if operation_id != request.operation:
        raise ContractError("AnalysisRequest operation and analysis_task.operation_id differ")
    operation_version = _required_text(request.operation_version, "operation_version")
    parameters = dict(request.parameters)
    confirmed_metadata = _merge_confirmed_metadata(
        request.structure_metadata, request.metadata
    )
    output_policy = dict(request.output_policy) or {
        "persist_derived_artifacts": True,
        "create_evidence_package": True,
    }

    fingerprint_payload = {
        "job_record_id": request.job_record_id,
        "job_artifact_manifest_sha256": digest,
        "operation_id": operation_id,
        "operation_version": operation_version,
        "selected_inputs": [
            {"artifact_id": item.artifact_id, "sha256": item.sha256.lower()}
            for item in request.input_artifacts
        ],
        "parameters": parameters,
        "confirmed_metadata": confirmed_metadata,
        "output_policy": output_policy,
    }
    fingerprint = hashlib.sha256(_canonical_json(fingerprint_payload).encode("utf-8")).hexdigest()
    request_id = "pja-request-" + fingerprint
    idempotency_key = "pja-" + fingerprint
    if optional_manifest_id is None:
        provenance.pop("manifest_id", None)

    return {
        "contract_id": JOB_ANALYSIS_CONTRACT_ID,
        "contract_version": JOB_ANALYSIS_CONTRACT_VERSION,
        "request_id": request_id,
        "project_run_id": reference["project_run_id"],
        "workflow_run_id": reference["workflow_run_id"],
        "task_id": reference["task_id"],
        "stage_id": reference["stage_id"],
        "job_reference": reference,
        "job_artifacts": manifest["artifacts"],
        "job_artifact_manifest_sha256": digest,
        "selected_input_artifact_ids": selected_ids,
        "producer_provenance": provenance,
        "operation_id": operation_id,
        "operation_version": operation_version,
        "parameters": parameters,
        "confirmed_metadata": confirmed_metadata,
        "idempotency_key": idempotency_key,
        "output_policy": output_policy,
    }


def _valid_locator(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    return isinstance(value, Mapping) and bool(value)


def validate_job_analysis_response(
    response: Mapping[str, Any],
    request_payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Reject response correlation mismatches and incomplete success receipts."""
    if not isinstance(response, Mapping):
        raise ContractError("Data_analysis Job Analysis response must be an object")
    result = dict(response)
    for field in (
        "request_id", "contract_id", "contract_version", "job_record_id",
        "job_artifact_manifest_sha256", "project_run_id", "task_id", "status",
    ):
        _required_text(result.get(field), "response." + field)
    for field in (
        "request_id", "contract_id", "contract_version", "job_record_id",
        "job_artifact_manifest_sha256", "project_run_id", "task_id",
    ):
        expected = (
            request_payload["job_reference"]["job_record_id"]
            if field == "job_record_id" else request_payload[field]
        )
        if result[field] != expected:
            raise ContractError(f"Data_analysis response {field} does not match the submitted request")
    status = result["status"]
    if status not in {"completed", "partial", "blocked", "failed"}:
        raise ContractError(f"Data_analysis returned unsupported Job Analysis status {status!r}")
    if status != "completed":
        blockers = result.get("blocking_reasons", [])
        if not isinstance(blockers, list):
            raise ContractError("non-completed Job Analysis response blocking_reasons must be a list")
        _canonical_json(result)
        return result

    _required_text(result.get("analysis_run_id"), "response.analysis_run_id")
    if not _valid_locator(result.get("analysis_run_locator")):
        raise ContractError("completed Job Analysis response requires analysis_run_locator")

    members = {item["artifact_id"]: item for item in request_payload["job_artifacts"]}
    selected = set(request_payload["selected_input_artifact_ids"])
    consumed = result.get("consumed_input_artifacts")
    if not isinstance(consumed, list) or not consumed:
        raise ContractError("completed Job Analysis response requires consumed_input_artifacts")
    consumed_ids: set[str] = set()
    for item in consumed:
        if not isinstance(item, Mapping):
            raise ContractError("consumed_input_artifacts entries must be objects")
        artifact_id = _required_text(item.get("artifact_id"), "consumed Artifact ID")
        if artifact_id not in selected or artifact_id not in members or artifact_id in consumed_ids:
            raise ContractError("Data_analysis consumed an unselected, unknown, or duplicate Artifact")
        consumed_ids.add(artifact_id)
        member = members[artifact_id]
        if _required_sha(item.get("sha256"), "consumed Artifact SHA") != member["sha256"]:
            raise ContractError(f"consumed Artifact {artifact_id} SHA differs from the request")
        if item.get("format_id") != member["format_id"] or item.get("role") != member["role"]:
            raise ContractError(f"consumed Artifact {artifact_id} format/role differs from the request")

    derived = result.get("derived_artifacts")
    if not isinstance(derived, list) or not derived:
        raise ContractError("completed Job Analysis response requires at least one derived Artifact")
    derived_ids: set[str] = set()
    for item in derived:
        if not isinstance(item, Mapping):
            raise ContractError("derived_artifacts entries must be objects")
        artifact_id = _required_text(item.get("artifact_id"), "derived Artifact ID")
        if artifact_id in derived_ids:
            raise ContractError("Data_analysis returned duplicate derived Artifact IDs")
        derived_ids.add(artifact_id)
        _required_sha(item.get("sha256"), "derived Artifact SHA")
        _required_text(item.get("format_id"), "derived Artifact format_id")
        _required_text(item.get("role"), "derived Artifact role")
        parents = item.get("parent_artifact_ids")
        if not isinstance(parents, list) or any(
            not isinstance(parent, str) or not parent.strip() for parent in parents
        ):
            raise ContractError(f"derived Artifact {artifact_id} requires parent_artifact_ids")
        if len(parents) != len(set(parents)):
            raise ContractError(f"derived Artifact {artifact_id} has duplicate parent Artifact IDs")
    available_parent_ids = set(members) | derived_ids
    for item in derived:
        if not set(item["parent_artifact_ids"]).issubset(available_parent_ids):
            raise ContractError(
                f"derived Artifact {item['artifact_id']} names an unknown parent"
            )

    operation = result.get("operation")
    if not isinstance(operation, Mapping):
        raise ContractError("completed Job Analysis response requires operation metadata")
    if operation.get("operation_id") != request_payload["operation_id"]:
        raise ContractError("Data_analysis response operation_id differs from request")
    if operation.get("operation_version") != request_payload["operation_version"]:
        raise ContractError("Data_analysis response operation_version differs from request")
    if not isinstance(operation.get("effective_parameters"), Mapping):
        raise ContractError("Data_analysis response requires effective_parameters")

    qc = result.get("qc")
    if not isinstance(qc, Mapping) or not isinstance(qc.get("status"), str) or not qc["status"].strip():
        raise ContractError("completed Job Analysis response requires an independent QC status")
    if not isinstance(qc.get("checks"), list):
        raise ContractError("completed Job Analysis response requires independent QC checks")

    evidence = result.get("evidence_package")
    if not isinstance(evidence, Mapping):
        raise ContractError("completed Job Analysis response requires evidence_package")
    _required_text(evidence.get("evidence_package_id"), "evidence_package.evidence_package_id")
    _required_sha(evidence.get("sha256"), "evidence_package.sha256")
    _required_text(evidence.get("schema_version"), "evidence_package.schema_version")
    if not _valid_locator(evidence.get("locator")):
        raise ContractError("completed Job Analysis response requires evidence_package.locator")
    if not isinstance(result.get("warnings"), list):
        raise ContractError("completed Job Analysis response warnings must be a list")
    if not isinstance(result.get("blocking_reasons"), list):
        raise ContractError("completed Job Analysis response blocking_reasons must be a list")
    if not isinstance(result.get("provenance"), Mapping):
        raise ContractError("completed Job Analysis response requires provenance")
    # result_json is the durable Workflow Task receipt; refuse non-JSON payloads.
    _canonical_json(result)
    return result
