"""Stable Job Record and immutable same-Job Artifact Manifest contracts.

The module deliberately contains no filesystem discovery: callers must supply
Artifact descriptors obtained from Pipeline references or the official registry.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

JOB_RECORD_SCHEMA_VERSION = "1.0.0"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
ARTIFACT_ROLES = frozenset({
    "structure", "optimized_structure", "cp2k_input", "cp2k_output",
    "restart", "energy", "energy_trajectory", "position_trajectory",
    "force_trajectory", "stdout", "stderr",
})


class JobRecordError(ValueError):
    """Raised when a Job Record or its Artifact membership is ambiguous."""


def canonical_json(value: Any) -> str:
    """Return the one canonical JSON encoding used for manifest digests."""
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise JobRecordError(f"value is not canonical-JSON serializable: {exc}") from exc


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _required_text(mapping: Mapping[str, Any], key: str, label: str | None = None) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise JobRecordError(f"{label or key} must be a non-empty string")
    return value


def validate_job_reference(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise JobRecordError("job_reference must be an object")
    normalized = {
        "job_record_id": _required_text(value, "job_record_id"),
        "scheduler_job_id": _required_text(value, "scheduler_job_id"),
        "workflow_run_id": _required_text(value, "workflow_run_id"),
        "task_id": _required_text(value, "task_id"),
        "stage_id": _required_text(value, "stage_id"),
        "backend_id": _required_text(value, "backend_id"),
        "project_run_id": value.get("project_run_id"),
    }
    project_run_id = normalized["project_run_id"]
    if project_run_id is not None and (
        not isinstance(project_run_id, str) or not project_run_id.strip()
    ):
        raise JobRecordError("project_run_id must be null or a non-empty string")
    return normalized


def validate_artifact_member(
    value: Mapping[str, Any],
    job_reference: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise JobRecordError("each job artifact must be an object")
    member = {
        "artifact_id": _required_text(value, "artifact_id"),
        "sha256": str(value.get("sha256") or "").lower(),
        "format_id": _required_text(value, "format_id"),
        "role": _required_text(value, "role"),
        "size_bytes": value.get("size_bytes"),
        "parent_artifact_ids": value.get("parent_artifact_ids"),
        "direction": _required_text(value, "direction"),
    }
    if not _SHA256.fullmatch(member["sha256"]):
        raise JobRecordError(f"{member['artifact_id']}: sha256 must be 64 lowercase hexadecimal characters")
    if member["role"] not in ARTIFACT_ROLES:
        raise JobRecordError(f"{member['artifact_id']}: unsupported semantic role {member['role']!r}")
    if member["direction"] not in {"input", "output"}:
        raise JobRecordError(f"{member['artifact_id']}: direction must be input or output")
    if type(member["size_bytes"]) is not int or member["size_bytes"] < 0:
        raise JobRecordError(f"{member['artifact_id']}: size_bytes must be a non-negative integer")
    parents = member["parent_artifact_ids"]
    if not isinstance(parents, (list, tuple)) or any(
        not isinstance(parent, str) or not parent.strip() for parent in parents
    ):
        raise JobRecordError(f"{member['artifact_id']}: parent_artifact_ids must be a string list")
    if len(set(parents)) != len(parents) or member["artifact_id"] in parents:
        raise JobRecordError(f"{member['artifact_id']}: invalid or duplicate parent Artifact IDs")
    supplied_reference = value.get("job_reference")
    if supplied_reference is not None and validate_job_reference(supplied_reference) != dict(job_reference):
        raise JobRecordError(f"{member['artifact_id']}: cross-Job Artifact membership")
    member["parent_artifact_ids"] = sorted(parents)
    member["job_reference"] = dict(job_reference)
    return member


def build_job_artifact_manifest(
    job_reference: Mapping[str, Any],
    artifacts: Sequence[Mapping[str, Any]],
    *,
    selected_input_artifact_ids: Sequence[str] = (),
) -> tuple[dict[str, Any], str]:
    """Validate and canonicalize a complete same-Job manifest and its digest."""
    reference = validate_job_reference(job_reference)
    if not isinstance(artifacts, (list, tuple)) or not artifacts:
        raise JobRecordError("a complete Job Artifact Manifest must contain at least one member")
    members = [validate_artifact_member(item, reference) for item in artifacts]
    ids = [item["artifact_id"] for item in members]
    if len(set(ids)) != len(ids):
        raise JobRecordError("duplicate Artifact IDs in one Job Artifact Manifest")
    selected = list(selected_input_artifact_ids)
    if any(not isinstance(item, str) or not item.strip() for item in selected):
        raise JobRecordError("selected_input_artifact_ids must contain non-empty strings")
    if len(set(selected)) != len(selected):
        raise JobRecordError("selected_input_artifact_ids must be unique")
    member_ids = set(ids)
    if not set(selected).issubset(member_ids):
        raise JobRecordError("selected_input_artifact_ids must be a subset of this Job's complete registered Artifact Manifest")
    members.sort(key=lambda item: (item["direction"], item["role"], item["artifact_id"]))
    manifest = {
        "schema_version": JOB_RECORD_SCHEMA_VERSION,
        "job_reference": reference,
        "artifacts": members,
    }
    return manifest, canonical_sha256(manifest)


def missing_lineage_fields(provenance: Mapping[str, Any]) -> list[str]:
    """Report missing upstream references; never synthesize IDs or hashes."""
    required_hashes = (
        "manifest_sha256", "source_document_sha256", "calculation_plan_sha256",
    )
    required_ids = ("project_run_id", "calculation_plan_id")
    missing = [
        key for key in required_ids
        if not isinstance(provenance.get(key), str) or not provenance[key].strip()
    ]
    for key in required_hashes:
        value = provenance.get(key)
        if not isinstance(value, str) or not _SHA256.fullmatch(value.lower()):
            missing.append(f"{key} (missing or invalid SHA-256)")
    conflicts = provenance.get("lineage_conflicts")
    if isinstance(conflicts, (list, tuple)):
        missing.extend(
            "lineage conflict: " + str(item)
            for item in conflicts
            if isinstance(item, str) and item.strip()
        )
    model_id = provenance.get("model_artifact_id")
    model_sha = provenance.get("model_artifact_sha256")
    if not isinstance(model_id, str) or not model_id.strip():
        missing.append("model_artifact_id")
    if not isinstance(model_sha, str) or not _SHA256.fullmatch(str(model_sha).lower()):
        missing.append("model_artifact_sha256 (missing or invalid SHA-256)")
    return missing
