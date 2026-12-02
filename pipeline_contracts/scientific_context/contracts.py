"""Versioned public contracts for the shared scientific context store."""
from __future__ import annotations

from typing import Any, Literal, TypedDict


SCHEMA_VERSION = "1.0.0"
RESOLUTION_STATUSES = ("FOUND", "MISSING", "CONFLICT", "STALE")
SOURCE_KINDS = (
    "MANIFEST_EVIDENCE",
    "PROJECT_PROFILE",
    "DOCUMENT_EXTRACTION",
    "ARTIFACT_REFERENCE",
    "USER_ANSWER",
    "RUNTIME_OBSERVATION",
    "DERIVED_VALUE",
    "OWNER_DECISION_RECORD",
)


class ContextRecord(TypedDict, total=False):
    record_id: str
    schema_version: str
    project_id: str
    project_run_id: str | None
    target_id: str | None
    field_path: str
    value: Any
    normalized_value: Any
    original_answer: str | None
    unit: str | None
    data_type: str | None
    source_kind: str
    source_ref: str | None
    source_refs: list[Any]
    source_sha256: str | None
    locator: Any
    source_metadata: dict[str, Any]
    trust_level: str
    confirmation_status: str
    generated_by: str | None
    stage: str | None
    created_at: str
    created_by: str | None
    dependencies: dict[str, Any]
    dependency_summary: str | None
    version: int
    supersedes_record_id: str | None
    record_sha256: str
    lifecycle_state: str


class ContextSnapshot(TypedDict, total=False):
    schema_version: str
    snapshot_version: int
    scope: dict[str, str | None]
    fields: dict[str, dict[str, Any]]
    records: list[ContextRecord]
    created_at: str
    snapshot_sha256: str


class ContextResolution(TypedDict, total=False):
    status: Literal["FOUND", "MISSING", "CONFLICT", "STALE"]
    project_id: str
    project_run_id: str | None
    target_id: str | None
    field_path: str
    value: Any
    candidates: list[ContextRecord]
    stale_candidates: list[ContextRecord]
    reason: str


class ScientificContextError(RuntimeError):
    """Base class for context-store contract and persistence failures."""


class ContextSchemaError(ScientificContextError):
    """The context schema is unknown, incomplete, or incompatible."""


class ContextValidationError(ScientificContextError, ValueError):
    """An input violates the context record or provenance contract."""


class CorruptContextRecordError(ScientificContextError):
    """A stored record or event failed independent digest verification."""


class StaleDependencyError(ScientificContextError):
    """A requested revalidation still has changed or missing dependencies."""
