"""Typed, fail-closed handoff for an already registered CP2K input Artifact."""
from __future__ import annotations
import hashlib, json, math, re
from typing import Any, Mapping, TypedDict, cast

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED_TEXT = (
    "project_run_id", "task_id", "stage_id", "plan_id", "plan_path",
    "structure_artifact_id", "input_artifact_id", "input_resolved_path",
    "data_analysis_project_root", "backend_id", "resource_profile",
)

class PreparedInputHandoffError(ValueError):
    """A prepared CP2K input handoff is incomplete or internally inconsistent."""

class PreparedInputDependency(TypedDict):
    role: str
    path: str
    basename: str
    size_bytes: int
    sha256: str


class PreparedInputHandoff(TypedDict, total=False):
    schema_version: str
    project_run_id: str
    workflow_run_id: str | None
    task_id: str
    stage_id: str
    plan_id: str
    plan_sha256: str
    plan_path: str
    plan_file_sha256: str
    structure_artifact_id: str
    structure_sha256: str
    input_artifact_id: str
    input_sha256: str
    input_format_id: str
    input_parent_artifact_ids: list[str]
    input_resolved_path: str
    input_artifact_record: dict[str, Any]
    input_artifact_record_sha256: str
    preparation_report_sha256: str
    input_linter_result: dict[str, Any]
    data_analysis_project_root: str
    backend_id: str
    resource_profile: str
    resource_profile_sha256: str
    dependencies: list[PreparedInputDependency]
    cp2k_advisor_receipt: dict[str, Any]
    resource_overrides: dict[str, Any]
    authorization_source: str


def canonical_json_sha256(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()

def validate_prepared_input_handoff(value: Mapping[str, Any]) -> PreparedInputHandoff:
    """Validate handoff identity and registration receipt. Artifact bytes are re-resolved separately."""
    if not isinstance(value, Mapping):
        raise PreparedInputHandoffError("prepared_input_handoff must be an object")
    item = dict(value)
    if item.get("schema_version") != "1.0.0":
        raise PreparedInputHandoffError("prepared input handoff schema_version must be '1.0.0'")
    missing = [key for key in _REQUIRED_TEXT if not isinstance(item.get(key), str) or not item[key].strip()]
    if missing:
        raise PreparedInputHandoffError("prepared input handoff is missing: " + ", ".join(missing))
    for key in (
        "plan_sha256", "plan_file_sha256", "structure_sha256", "input_sha256",
        "input_artifact_record_sha256", "preparation_report_sha256", "resource_profile_sha256",
    ):
        digest = str(item.get(key) or "").lower()
        if not _SHA256.fullmatch(digest):
            raise PreparedInputHandoffError(f"{key} must be a 64-character SHA-256")
        item[key] = digest
    advisor_receipt = item.get("cp2k_advisor_receipt")
    if advisor_receipt is not None:
        if not isinstance(advisor_receipt, Mapping):
            raise PreparedInputHandoffError("cp2k_advisor_receipt must be an object when supplied")
        advisor_status = str(advisor_receipt.get("status") or "").upper()
        if advisor_status not in {"PASS", "PASS_AFTER_REWRITE"}:
            raise PreparedInputHandoffError(
                "prepared CP2K input requires a passing CP2K advisor receipt; "
                "NEEDS_OWNER_DECISION cannot enter the prepared-input handoff"
            )
        advisor_revision_count = advisor_receipt.get("revision_count")
        if (
            isinstance(advisor_revision_count, bool)
            or not isinstance(advisor_revision_count, int)
            or advisor_revision_count < 0
            or advisor_revision_count > 1
        ):
            raise PreparedInputHandoffError("cp2k_advisor_receipt revision_count must be an integer from 0 to 1")
        item["cp2k_advisor_receipt"] = dict(advisor_receipt)
    overrides = item.get("resource_overrides")
    if overrides is not None:
        if not isinstance(overrides, Mapping):
            raise PreparedInputHandoffError("resource_overrides must be an object when supplied")
        normalized_overrides = {}
        for key, raw_value in dict(overrides).items():
            if key not in {"ntasks", "cpus_per_task", "memory"}:
                raise PreparedInputHandoffError(f"unsupported resource override field: {key}")
            if key in {"ntasks", "cpus_per_task"}:
                if isinstance(raw_value, bool) or not isinstance(raw_value, int) or raw_value <= 0:
                    raise PreparedInputHandoffError(f"resource_overrides.{key} must be a positive integer")
                normalized_overrides[key] = raw_value
            else:
                if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float, str)):
                    raise PreparedInputHandoffError("resource_overrides.memory must be a positive number or unit-bearing string")
                if isinstance(raw_value, str):
                    memory_text = raw_value.strip()
                    memory_match = re.fullmatch(
                        r"([0-9]+(?:\.[0-9]+)?)\s*[KMGTP]?(?:B)?",
                        memory_text,
                        re.IGNORECASE,
                    )
                    if memory_match is None:
                        raise PreparedInputHandoffError("resource_overrides.memory has an invalid format")
                    memory_amount = float(memory_match.group(1))
                    if not math.isfinite(memory_amount) or memory_amount <= 0:
                        raise PreparedInputHandoffError("resource_overrides.memory must be positive")
                    normalized_overrides[key] = memory_text
                else:
                    if (
                        (isinstance(raw_value, float) and not math.isfinite(raw_value))
                        or raw_value <= 0
                    ):
                        raise PreparedInputHandoffError("resource_overrides.memory must be positive")
                    normalized_overrides[key] = raw_value
        item["resource_overrides"] = normalized_overrides

    authorization_source = item.get("authorization_source")
    if authorization_source is not None:
        if not isinstance(authorization_source, str) or not authorization_source.strip():
            raise PreparedInputHandoffError("authorization_source must be a non-empty string")
        authorization = item.get("authorization")
        if isinstance(authorization, Mapping):
            nested_source = authorization.get("authorization_source")
            if nested_source is not None and nested_source != authorization_source:
                raise PreparedInputHandoffError(
                    "authorization_source differs from the nested authorization provenance"
                )

    if item.get("input_format_id") != "cp2k_input":
        raise PreparedInputHandoffError("prepared input Artifact format must be cp2k_input")
    if item.get("backend_id") not in {"ucas", "beilong"}:
        raise PreparedInputHandoffError("backend_id must explicitly be ucas or beilong")
    if item.get("input_parent_artifact_ids") != [item["structure_artifact_id"]]:
        raise PreparedInputHandoffError("cp2k_input must have the approved source structure as its sole parent")
    record = item.get("input_artifact_record")
    if not isinstance(record, Mapping):
        raise PreparedInputHandoffError("the immutable Data_analysis registration receipt is required")
    record = dict(record)
    if canonical_json_sha256(record) != item["input_artifact_record_sha256"]:
        raise PreparedInputHandoffError("Data_analysis Artifact registration receipt SHA-256 mismatch")
    if (
        record.get("artifact_id") != item["input_artifact_id"]
        or str(record.get("sha256", "")).lower() != item["input_sha256"]
        or record.get("format_id") != "cp2k_input"
        or record.get("parent_artifact_ids") != [item["structure_artifact_id"]]
    ):
        raise PreparedInputHandoffError("Data_analysis Artifact receipt identity, format or parent lineage mismatch")
    dependencies = item.get("dependencies")
    if not isinstance(dependencies, list):
        raise PreparedInputHandoffError("dependencies must be a list")
    by_role = {}
    for dependency in dependencies:
        if not isinstance(dependency, Mapping):
            raise PreparedInputHandoffError("each dependency must be an object")
        dep = dict(dependency)
        role = str(dep.get("role") or "")
        if role not in {"basis", "potential"} or role in by_role:
            raise PreparedInputHandoffError("dependencies must contain unique basis and potential roles")
        path, basename, size = dep.get("path"), dep.get("basename"), dep.get("size_bytes")
        digest = str(dep.get("sha256") or "").lower()
        if not isinstance(path, str) or not path.strip() or not isinstance(basename, str) or not basename.strip():
            raise PreparedInputHandoffError(f"{role} dependency requires a path and basename")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise PreparedInputHandoffError(f"{role} dependency size_bytes must be a positive integer")
        if not _SHA256.fullmatch(digest):
            raise PreparedInputHandoffError(f"{role} dependency SHA-256 is invalid")
        by_role[role] = {**dep, "sha256": digest}
    if set(by_role) != {"basis", "potential"}:
        raise PreparedInputHandoffError("both basis and potential dependencies are required")
    item["dependencies"] = [by_role["basis"], by_role["potential"]]
    item["input_artifact_record"] = record
    if item.get("workflow_run_id") is not None and not str(item["workflow_run_id"]).strip():
        raise PreparedInputHandoffError("workflow_run_id must be non-empty when supplied")
    return cast(PreparedInputHandoff, item)

__all__ = ["PreparedInputDependency", "PreparedInputHandoff", "PreparedInputHandoffError", "canonical_json_sha256", "validate_prepared_input_handoff"]
