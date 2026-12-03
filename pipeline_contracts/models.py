"""Versioned, dependency-free contracts for future scientific Skill adapters.

These are Pipeline-side models. They do not claim to be upstream Skill APIs.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Sequence


class ContractError(ValueError):
    """Raised when a request, response, or reference violates the contract."""


_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _require_text(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"{name} must be a non-empty string")


def _require_mapping(name: str, value: Mapping[str, Any]) -> None:
    if not isinstance(value, Mapping):
        raise ContractError(f"{name} must be a mapping")


class TaskStatus(str, Enum):
    PENDING = "pending"
    SUBMITTED = "submitted"
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_VALIDATION = "awaiting_validation"
    SUCCEEDED = "succeeded"
    WARNING = "warning"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class DiagnosticSeverity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True)
class ArtifactRef:
    """Opaque reference to an artifact managed by an upstream system."""

    artifact_id: str
    sha256: str | None = None
    format_id: str | None = None
    media_type: str | None = None
    uri: str | None = None
    storage_mode: str | None = None
    source_system: str | None = None
    mock: bool = False
    size_bytes: int | None = None
    parent_artifact_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_text("artifact_id", self.artifact_id)
        if self.sha256 is not None and not _SHA256_RE.fullmatch(self.sha256):
            raise ContractError("sha256 must be 64 hexadecimal characters when supplied")
        if self.size_bytes is not None and (type(self.size_bytes) is not int or self.size_bytes < 0):
            raise ContractError("size_bytes must be a non-negative integer when supplied")
        if not isinstance(self.parent_artifact_ids, tuple) or any(
            not isinstance(item, str) or not item.strip() for item in self.parent_artifact_ids
        ):
            raise ContractError("parent_artifact_ids must be a tuple of non-empty strings")
        if len(set(self.parent_artifact_ids)) != len(self.parent_artifact_ids):
            raise ContractError("parent_artifact_ids must be unique")
        if self.mock and self.uri is not None and not self.uri.startswith("mock://"):
            raise ContractError("mock artifact URIs must use the mock:// scheme")


@dataclass(frozen=True)
class Diagnostic:
    code: str
    message: str
    severity: DiagnosticSeverity = DiagnosticSeverity.INFO

    def __post_init__(self) -> None:
        _require_text("diagnostic.code", self.code)
        _require_text("diagnostic.message", self.message)


@dataclass(frozen=True)
class ProvenanceRecord:
    task_id: str
    component: str
    operation: str
    operation_version: str | None = None
    input_artifacts: tuple[ArtifactRef, ...] = ()
    output_artifacts: tuple[ArtifactRef, ...] = ()
    upstream_job_reference: str | None = None
    parameters: Mapping[str, Any] = field(default_factory=dict)
    software: Mapping[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_text("provenance.task_id", self.task_id)
        _require_text("provenance.component", self.component)
        _require_text("provenance.operation", self.operation)
        _require_mapping("provenance.parameters", self.parameters)
        _require_mapping("provenance.software", self.software)


@dataclass(frozen=True)
class CSTTaskRequest:
    task_id: str
    operation: str
    task_config: Mapping[str, Any] = field(default_factory=dict)
    input_artifacts: tuple[ArtifactRef, ...] = ()
    parameters: Mapping[str, Any] = field(default_factory=dict)
    upstream_job_reference: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_text("task_id", self.task_id)
        if self.upstream_job_reference is not None:
            _require_text("upstream_job_reference", self.upstream_job_reference)
        _require_text("operation", self.operation)
        _require_mapping("task_config", self.task_config)
        _require_mapping("parameters", self.parameters)
        _require_mapping("metadata", self.metadata)
        if not self.input_artifacts and not self.task_config:
            raise ContractError("CST request requires task_config or at least one input artifact")


@dataclass(frozen=True)
class AdapterOutcome:
    task_id: str
    status: TaskStatus
    structured_result: Mapping[str, Any]
    output_artifacts: tuple[ArtifactRef, ...]
    diagnostics: tuple[Diagnostic, ...]
    provenance: ProvenanceRecord
    error: str | None = None
    execution_mode: str = "real"
    scientific_validation: str = "not_evaluated"

    def __post_init__(self) -> None:
        _require_text("outcome.task_id", self.task_id)
        _require_mapping("structured_result", self.structured_result)
        if self.status in {TaskStatus.FAILED, TaskStatus.UNAVAILABLE} and not self.error:
            raise ContractError("failed or unavailable adapter outcome requires an error message")
        if self.status not in {TaskStatus.FAILED, TaskStatus.UNAVAILABLE} and self.error is not None:
            raise ContractError("error is allowed only for failed or unavailable adapter outcomes")
        if self.status == TaskStatus.WARNING and not any(
            item.severity == DiagnosticSeverity.WARNING for item in self.diagnostics
        ):
            raise ContractError("warning outcome requires at least one warning diagnostic")
        if self.execution_mode == "mock" and self.scientific_validation != "not_evaluated":
            raise ContractError("mock outcomes cannot claim scientific validation")


@dataclass(frozen=True)
class AnalysisRequest:
    task_id: str
    operation: str
    input_artifacts: tuple[ArtifactRef, ...]
    analysis_task: Mapping[str, Any]
    parameters: Mapping[str, Any] = field(default_factory=dict)
    structure_metadata: Mapping[str, Any] = field(default_factory=dict)
    upstream_job_reference: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    job_record_id: str | None = None
    job_artifacts: tuple[Mapping[str, Any], ...] = ()
    job_artifact_manifest_sha256: str | None = None
    job_reference: Mapping[str, Any] = field(default_factory=dict)
    producer_provenance: Mapping[str, Any] = field(default_factory=dict)
    operation_version: str | None = None
    output_policy: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_text("analysis.task_id", self.task_id)
        if self.upstream_job_reference is not None:
            _require_text("analysis.upstream_job_reference", self.upstream_job_reference)
        _require_text("analysis.operation", self.operation)
        if not self.input_artifacts:
            raise ContractError("analysis request requires at least one input artifact")
        _require_mapping("analysis_task", self.analysis_task)
        if not self.analysis_task:
            raise ContractError("analysis_task must not be empty")
        _require_mapping("analysis.parameters", self.parameters)
        _require_mapping("structure_metadata", self.structure_metadata)
        _require_mapping("analysis.metadata", self.metadata)
        _require_mapping("analysis.output_policy", self.output_policy)
        if self.job_record_id is not None:
            _require_text("analysis.job_record_id", self.job_record_id)
        if self.job_artifact_manifest_sha256 is not None and not _SHA256_RE.fullmatch(
            self.job_artifact_manifest_sha256
        ):
            raise ContractError("job_artifact_manifest_sha256 must be 64 hexadecimal characters")
        if (self.job_artifact_manifest_sha256 is None) != (not self.job_artifacts):
            raise ContractError("job artifact manifest SHA and members must be supplied together")
        if not isinstance(self.job_artifacts, tuple):
            raise ContractError("analysis.job_artifacts must be an immutable tuple")
        if self.job_artifacts:
            if self.job_record_id is None:
                raise ContractError("job_artifacts requires a stable job_record_id")
            _require_mapping("analysis.job_reference", self.job_reference)
            if self.job_reference.get("job_record_id") != self.job_record_id:
                raise ContractError("analysis.job_reference does not identify the supplied job_record_id")
            _require_mapping("analysis.producer_provenance", self.producer_provenance)
            required_provenance = (
                "project_run_id", "manifest_sha256", "source_document_sha256",
                "calculation_plan_id", "calculation_plan_sha256",
                "model_artifact_id", "model_artifact_sha256",
            )
            missing_provenance = [
                key for key in required_provenance
                if not isinstance(self.producer_provenance.get(key), str)
                or not self.producer_provenance[key].strip()
            ]
            if missing_provenance:
                raise ContractError(
                    "analysis producer provenance is incomplete: " + ", ".join(missing_provenance)
                )
            optional_manifest_id = self.producer_provenance.get("manifest_id")
            if optional_manifest_id is not None:
                _require_text("analysis producer_provenance.manifest_id", optional_manifest_id)
            if self.producer_provenance["project_run_id"] != self.job_reference.get("project_run_id"):
                raise ContractError("analysis producer project_run_id differs from the Job Record reference")
            if self.operation_version is None:
                raise ContractError("job-scoped AnalysisRequest requires an explicit operation_version")
            _require_text("analysis.operation_version", self.operation_version)
            for key in (
                "manifest_sha256", "source_document_sha256",
                "calculation_plan_sha256", "model_artifact_sha256",
            ):
                if not _SHA256_RE.fullmatch(str(self.producer_provenance[key])):
                    raise ContractError(f"analysis producer_provenance.{key} must be a SHA-256")
            member_ids = []
            member_by_id = {}
            for member in self.job_artifacts:
                _require_mapping("analysis.job_artifact", member)
                if member.get("job_reference") != dict(self.job_reference):
                    raise ContractError("analysis job_artifact belongs to a different Job Record")
                _require_text("analysis.job_artifact.artifact_id", member.get("artifact_id"))
                member_id = member["artifact_id"]
                member_ids.append(member_id)
                member_by_id[member_id] = member
            if len(set(member_ids)) != len(member_ids):
                raise ContractError("analysis.job_artifacts contains duplicate Artifact IDs")
            selected_ids = {item.artifact_id for item in self.input_artifacts}
            if not selected_ids.issubset(set(member_ids)):
                raise ContractError("selected analysis inputs must be a subset of the same-Job Artifact Manifest")
            for selected in self.input_artifacts:
                member = member_by_id[selected.artifact_id]
                if selected.sha256 is None or selected.sha256.lower() != str(member.get("sha256") or "").lower():
                    raise ContractError("selected analysis input SHA-256 differs from its same-Job manifest member")
                if selected.format_id != member.get("format_id"):
                    raise ContractError("selected analysis input format differs from its same-Job manifest member")
                if selected.size_bytes != member.get("size_bytes"):
                    raise ContractError("selected analysis input size differs from its same-Job manifest member")
                if tuple(sorted(selected.parent_artifact_ids)) != tuple(sorted(member.get("parent_artifact_ids") or ())):
                    raise ContractError("selected analysis input parent IDs differ from its same-Job manifest member")
            from .job_records import JobRecordError, build_job_artifact_manifest

            try:
                canonical_manifest, actual_digest = build_job_artifact_manifest(
                    self.job_reference, list(self.job_artifacts),
                )
            except JobRecordError as exc:
                raise ContractError(f"analysis Job Artifact Manifest is invalid: {exc}") from exc
            directions = {item["direction"] for item in canonical_manifest["artifacts"]}
            if not {"input", "output"}.issubset(directions):
                raise ContractError("analysis Job Manifest must contain both registered inputs and outputs")
            if actual_digest != self.job_artifact_manifest_sha256:
                raise ContractError("job_artifact_manifest_sha256 does not match the supplied canonical Job Manifest")


@dataclass(frozen=True)
class EvidenceRef:
    evidence_id: str
    source_artifact_ids: tuple[str, ...]
    source_hashes: Mapping[str, str] = field(default_factory=dict)
    source_locator: str | None = None
    contract_id: str | None = None
    contract_version: str | None = None

    def __post_init__(self) -> None:
        _require_text("evidence_id", self.evidence_id)
        if not self.source_artifact_ids:
            raise ContractError("evidence reference must retain source artifact IDs")
        _require_mapping("evidence.source_hashes", self.source_hashes)
        for artifact_id, digest in self.source_hashes.items():
            _require_text("evidence source artifact ID", artifact_id)
            if not _SHA256_RE.fullmatch(digest):
                raise ContractError(f"invalid SHA-256 for evidence source {artifact_id}")


@dataclass(frozen=True)
class AnalysisOutcome:
    task_id: str
    analysis_run_id: str | None
    status: TaskStatus
    output_artifacts: tuple[ArtifactRef, ...]
    evidence_refs: tuple[EvidenceRef, ...]
    provenance: ProvenanceRecord
    qc_status: str = "not_evaluated"
    qc: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    error: str | None = None
    execution_mode: str = "real"
    result: Mapping[str, Any] = field(default_factory=dict)
    analysis_run_record: Mapping[str, Any] = field(default_factory=dict)
    evidence_package: Mapping[str, Any] | None = None
    diagnostics: tuple[Diagnostic, ...] = ()

    def __post_init__(self) -> None:
        _require_text("analysis outcome.task_id", self.task_id)
        if self.analysis_run_id is not None:
            _require_text("analysis_run_id", self.analysis_run_id)
        _require_mapping("analysis.qc", self.qc)
        _require_mapping("analysis.result", self.result)
        _require_mapping("analysis_run_record", self.analysis_run_record)
        if self.evidence_package is not None:
            _require_mapping("evidence_package", self.evidence_package)
        if self.status in {TaskStatus.FAILED, TaskStatus.UNAVAILABLE} and not self.error:
            raise ContractError("failed or unavailable analysis outcome requires an error message")
        if self.status not in {TaskStatus.FAILED, TaskStatus.UNAVAILABLE} and self.error is not None:
            raise ContractError("analysis error is allowed only for failed or unavailable outcomes")
        if self.execution_mode == "mock" and self.qc_status != "not_evaluated":
            raise ContractError("mock analysis cannot claim a scientific QC result")


class HpcState(str, Enum):
    SUBMITTED = "submitted"
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_VALIDATION = "awaiting_validation"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class HpcTaskManifest:
    task_id: str
    input_artifacts: tuple[ArtifactRef, ...]
    payload: Mapping[str, Any] = field(default_factory=dict)
    expected_outputs: tuple[ArtifactRef, ...] = ()

    def __post_init__(self) -> None:
        _require_text("HPC task_id", self.task_id)
        if not self.input_artifacts:
            raise ContractError("HPC task manifest requires input artifacts")
        _require_mapping("HPC manifest payload", self.payload)


@dataclass(frozen=True)
class HpcPreflight:
    backend_id: str
    ready: bool
    capabilities: tuple[str, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True)
class HpcStageResult:
    task_id: str
    staged_artifacts: tuple[ArtifactRef, ...]
    stage_reference: str


@dataclass(frozen=True)
class JobReference:
    job_id: str
    task_id: str
    backend_id: str
    job_record_id: str | None = None
    workflow_run_id: str | None = None
    project_run_id: str | None = None
    stage_id: str | None = None

    def __post_init__(self) -> None:
        _require_text("job_id", self.job_id)
        _require_text("job_reference.task_id", self.task_id)
        _require_text("backend_id", self.backend_id)
        for name in ("job_record_id", "workflow_run_id", "project_run_id", "stage_id"):
            value = getattr(self, name)
            if value is not None:
                _require_text(f"job_reference.{name}", value)


@dataclass(frozen=True)
class JobRecord:
    """Stable Pipeline-owned record for exactly one real scheduler submission."""

    job_record_id: str
    workflow_run_id: str
    task_id: str
    stage_id: str
    backend_id: str
    scheduler_job_id: str | None
    status: str
    calculation_plan_id: str
    calculation_plan_sha256: str
    project_run_id: str | None = None
    manifest_id: str | None = None
    manifest_sha256: str | None = None
    source_document_sha256: str | None = None
    model_artifact_id: str | None = None
    model_artifact_sha256: str | None = None
    job_artifacts: tuple[Mapping[str, Any], ...] = ()
    job_artifact_manifest_sha256: str | None = None
    manifest_ready: bool = False
    missing_lineage: tuple[str, ...] = ()
    provenance_complete: bool = False
    job_record_ready: bool = False

    def __post_init__(self) -> None:
        for name in ("job_record_id", "workflow_run_id", "task_id", "stage_id",
                     "backend_id", "status", "calculation_plan_id"):
            _require_text(f"job_record.{name}", getattr(self, name))
        if self.scheduler_job_id is not None:
            _require_text("job_record.scheduler_job_id", self.scheduler_job_id)
        for name in ("calculation_plan_sha256", "manifest_sha256",
                     "source_document_sha256", "model_artifact_sha256",
                     "job_artifact_manifest_sha256"):
            value = getattr(self, name)
            if value is not None and not _SHA256_RE.fullmatch(value):
                raise ContractError(f"job_record.{name} must be 64 hexadecimal characters")
        for name in ("project_run_id", "manifest_id", "model_artifact_id"):
            value = getattr(self, name)
            if value is not None:
                _require_text(f"job_record.{name}", value)
        if self.manifest_ready and not self.job_artifact_manifest_sha256:
            raise ContractError("manifest_ready requires a durable manifest SHA-256")
        if self.job_record_ready and (not self.manifest_ready or not self.provenance_complete or self.missing_lineage):
            raise ContractError("job_record_ready requires a frozen manifest and complete source provenance")


@dataclass(frozen=True)
class HpcStatus:
    job_reference: JobReference
    state: HpcState
    scheduler_state: str
    application_state: str = "unknown"
    hashes_verified: bool = False
    diagnostics: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True)
class HpcJobRecord:
    job_reference: JobReference
    scheduler_state: str
    application_state: str
    application_exit_code: int | None = None
    completion_evidence: str | None = None
    output_artifacts: tuple[ArtifactRef, ...] = ()
    job_record_id: str | None = None
    job_artifacts: tuple[Mapping[str, Any], ...] = ()
    job_artifact_manifest_sha256: str | None = None


@dataclass(frozen=True)
class HashVerification:
    verified: bool
    checked_artifact_ids: tuple[str, ...]
    failures: tuple[str, ...] = ()
    verification_mode: str = "real_sha256"

    def __post_init__(self) -> None:
        if self.verified and self.failures:
            raise ContractError("successful hash verification cannot contain failures")
        if not self.checked_artifact_ids:
            raise ContractError("hash verification must identify the checked artifacts")
