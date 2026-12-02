"""Unified, provenance-first Project result delivery.

This module assembles already-registered Data_analysis outputs. It does not parse
scientific files, calculate metrics, implement plotting algorithms, create a
second Artifact registry, or transition ProjectLifecycle stages.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping, Protocol, Sequence

RESULT_DELIVERY_CONTRACT_ID = "project-result-delivery"
RESULT_DELIVERY_CONTRACT_VERSION = "1.0.0"
ARTIFACT_OBJECT_TYPE = "DataAnalysisArtifact"
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_FORMAT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_SAFE_COMPONENT_RE = re.compile(r"[^A-Za-z0-9_.-]+")


class ResultDeliveryError(ValueError):
    """Raised when an input violates the result-delivery contract."""


class DataAnalysisDeliveryAPI(Protocol):
    """The existing Data_analysis Artifact API used by the delivery service."""

    def resolve_artifact_path(self, project_root: str | Path, artifact_id: str) -> str | Path: ...

    def read_artifact_record(self, project_root: str | Path, artifact_id: str) -> Mapping[str, Any]: ...

    def register_derived_artifact(
        self, project_root: str | Path, file_path: str | Path, **kwargs: Any
    ) -> Mapping[str, Any]: ...


class RegisteredVisualizationExecutor(Protocol):
    """Adapter over registered Data_analysis visualization/export operations.

    The operation list must be read from the upstream registry. An adapter may
    add delivery_kind only when it exposes an existing visualization/export
    renderer. execute() must invoke that renderer, not calculate scientific data.
    """

    def list_registered_operations(self) -> Sequence[Mapping[str, Any]]: ...

    def execute(
        self,
        operation: Mapping[str, Any],
        *,
        input_paths: Sequence[Path],
        output_dir: Path,
        parameters: Mapping[str, Any],
    ) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class ArtifactObjectRef:
    """Canonical Data_analysis Artifact ObjectRef plus independently read metadata."""

    object_type: str
    object_id: str
    schema_version: str
    sha256: str
    format_id: str | None = None
    size_bytes: int | None = None
    parent_artifact_ids: tuple[str, ...] | None = None
    role: str = "artifact"

    def __post_init__(self) -> None:
        if self.object_type != ARTIFACT_OBJECT_TYPE:
            raise ResultDeliveryError(
                f"Artifact {self.object_id!r} has unsupported object_type {self.object_type!r}"
            )
        if not isinstance(self.object_id, str) or not _ARTIFACT_ID_RE.fullmatch(self.object_id):
            raise ResultDeliveryError("Artifact ObjectRef object_id is invalid")
        if not isinstance(self.schema_version, str) or not self.schema_version.strip():
            raise ResultDeliveryError("Artifact ObjectRef schema_version is required")
        if not isinstance(self.sha256, str) or not _SHA256_RE.fullmatch(self.sha256):
            raise ResultDeliveryError("Artifact ObjectRef sha256 must be 64 hexadecimal characters")
        if self.format_id is not None and (
            not isinstance(self.format_id, str) or not _FORMAT_ID_RE.fullmatch(self.format_id)
        ):
            raise ResultDeliveryError("Artifact supplied format_id is invalid")
        if self.size_bytes is not None and (
            type(self.size_bytes) is not int or self.size_bytes < 0
        ):
            raise ResultDeliveryError("Artifact supplied size_bytes is invalid")
        if self.parent_artifact_ids is not None:
            if not isinstance(self.parent_artifact_ids, tuple):
                raise ResultDeliveryError("Artifact parent_artifact_ids must be a tuple")
            if any(not isinstance(item, str) or not item.strip() for item in self.parent_artifact_ids):
                raise ResultDeliveryError("Artifact parent_artifact_ids contains an empty value")
            if len(set(self.parent_artifact_ids)) != len(self.parent_artifact_ids):
                raise ResultDeliveryError("Artifact parent_artifact_ids must be unique")
        if not isinstance(self.role, str) or not self.role.strip():
            raise ResultDeliveryError("Artifact semantic role is required")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any], *, role: str | None = None) -> "ArtifactObjectRef":
        if not isinstance(value, Mapping):
            raise ResultDeliveryError("Artifact reference must be an object")
        nested = value.get("object_ref")
        ref = nested if isinstance(nested, Mapping) else value
        object_type = ref.get("object_type") or value.get("object_type")
        object_id = ref.get("object_id") or value.get("artifact_id")
        parents_value = value.get("parent_artifact_ids", ref.get("parent_artifact_ids"))
        if parents_value is not None and not isinstance(parents_value, (list, tuple)):
            raise ResultDeliveryError("Artifact parent_artifact_ids must be a list")
        format_id = value.get("format_id", ref.get("format_id"))
        size_bytes = value.get("size_bytes", ref.get("size_bytes"))
        return cls(
            object_type=str(object_type or ""),
            object_id=str(object_id or ""),
            schema_version=str(ref.get("schema_version") or value.get("schema_version") or ""),
            sha256=str(ref.get("sha256") or value.get("sha256") or ""),
            format_id=str(format_id) if format_id is not None else None,
            size_bytes=size_bytes,
            parent_artifact_ids=(
                tuple(str(item) for item in parents_value) if parents_value is not None else None
            ),
            role=str(role or value.get("role") or "artifact"),
        )

    def to_object_ref(self) -> dict[str, Any]:
        return {
            "object_type": self.object_type,
            "object_id": self.object_id,
            "schema_version": self.schema_version,
            "sha256": self.sha256.lower(),
        }

    def to_dict(self) -> dict[str, Any]:
        value = {**self.to_object_ref(), "role": self.role}
        if self.format_id is not None:
            value["format_id"] = self.format_id
        if self.size_bytes is not None:
            value["size_bytes"] = self.size_bytes
        if self.parent_artifact_ids is not None:
            value["parent_artifact_ids"] = list(self.parent_artifact_ids)
        return value


@dataclass(frozen=True)
class VisualizationRequest:
    operation_id: str
    operation_version: str
    input_artifact_ids: tuple[str, ...]
    parameters: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.operation_id.strip() or not self.operation_version.strip():
            raise ResultDeliveryError("visualization operation_id and operation_version are required")
        if not self.input_artifact_ids:
            raise ResultDeliveryError("visualization requires at least one explicit input Artifact ID")
        if len(set(self.input_artifact_ids)) != len(self.input_artifact_ids):
            raise ResultDeliveryError("visualization input Artifact IDs must be unique")
        if not isinstance(self.parameters, Mapping):
            raise ResultDeliveryError("visualization parameters must be an object")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "VisualizationRequest":
        return cls(
            operation_id=str(value.get("operation_id") or ""),
            operation_version=str(value.get("operation_version") or ""),
            input_artifact_ids=tuple(str(item) for item in value.get("input_artifact_ids", ())),
            parameters=dict(value.get("parameters") or {}),
        )


@dataclass(frozen=True)
class ProjectResultDeliveryRequest:
    project_id: str
    project_run_id: str
    analysis_receipt: Mapping[str, Any]
    target_id: str | None = None
    workflow_run_id: str | None = None
    job_record_id: str | None = None
    scheduler_job_id: str | None = None
    stage_records: tuple[Mapping[str, Any], ...] = ()
    source_provenance: Mapping[str, Any] = field(default_factory=dict)
    requested_visualizations: tuple[VisualizationRequest, ...] = ()
    unresolved_fields: tuple[str, ...] = ()
    diagnostics: tuple[Any, ...] = ()

    def __post_init__(self) -> None:
        if not self.project_id.strip() or not self.project_run_id.strip():
            raise ResultDeliveryError("Project ID and Project Run ID are required")
        if not isinstance(self.analysis_receipt, Mapping):
            raise ResultDeliveryError("analysis_receipt must be an object")
        if not isinstance(self.source_provenance, Mapping):
            raise ResultDeliveryError("source_provenance must be an object")
        for name in ("target_id", "workflow_run_id", "job_record_id", "scheduler_job_id"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ResultDeliveryError(f"{name} must be non-empty when supplied")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ProjectResultDeliveryRequest":
        visualizations = tuple(
            item if isinstance(item, VisualizationRequest) else VisualizationRequest.from_mapping(item)
            for item in value.get("requested_visualizations", ())
        )
        return cls(
            project_id=str(value.get("project_id") or ""),
            project_run_id=str(value.get("project_run_id") or ""),
            analysis_receipt=dict(value.get("analysis_receipt") or {}),
            target_id=value.get("target_id"),
            workflow_run_id=value.get("workflow_run_id"),
            job_record_id=value.get("job_record_id"),
            scheduler_job_id=value.get("scheduler_job_id"),
            stage_records=tuple(dict(item) for item in value.get("stage_records", ())),
            source_provenance=dict(value.get("source_provenance") or {}),
            requested_visualizations=visualizations,
            unresolved_fields=tuple(str(item) for item in value.get("unresolved_fields", ())),
            diagnostics=tuple(value.get("diagnostics", ())),
        )


@dataclass(frozen=True)
class ResultDeliveryResult:
    status: str
    result_delivery_complete: bool
    delivery_id: str | None
    bundle_artifact: Mapping[str, Any] | None = None
    report_artifact: Mapping[str, Any] | None = None
    visualization_manifest_artifact: Mapping[str, Any] | None = None
    visual_artifacts: tuple[Mapping[str, Any], ...] = ()
    table_artifacts: tuple[Mapping[str, Any], ...] = ()
    blockers: tuple[Any, ...] = ()
    warnings: tuple[Any, ...] = ()
    bundle_path: str | None = None
    reused_existing: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_id": RESULT_DELIVERY_CONTRACT_ID,
            "contract_version": RESULT_DELIVERY_CONTRACT_VERSION,
            "status": self.status,
            "result_delivery_complete": self.result_delivery_complete,
            "delivery_id": self.delivery_id,
            "bundle_artifact": dict(self.bundle_artifact) if self.bundle_artifact else None,
            "report_artifact": dict(self.report_artifact) if self.report_artifact else None,
            "visualization_manifest_artifact": (
                dict(self.visualization_manifest_artifact)
                if self.visualization_manifest_artifact else None
            ),
            "visual_artifacts": [dict(item) for item in self.visual_artifacts],
            "table_artifacts": [dict(item) for item in self.table_artifacts],
            "blockers": list(self.blockers),
            "warnings": list(self.warnings),
            "bundle_path": self.bundle_path,
            "reused_existing": self.reused_existing,
        }


@dataclass(frozen=True)
class _VerifiedArtifact:
    reference: ArtifactObjectRef
    path: Path
    record: Mapping[str, Any]

    def snapshot(self) -> dict[str, Any]:
        record = self.record
        return {
            "object_ref": self.reference.to_dict(),
            "role": self.reference.role,
            "format_id": self.reference.format_id,
            "size_bytes": self.reference.size_bytes,
            "parent_artifact_ids": list(self.reference.parent_artifact_ids),
            "custody_class": record.get("custody_class"),
            "source_class": record.get("source_class"),
            "parser_id": record.get("parser_id"),
            "parser_version": record.get("parser_version"),
            "parse_status": record.get("parse_status"),
            "parse_assurance": record.get("parse_assurance"),
            "quality_status": record.get("quality_status"),
            "analysis_eligibility": record.get("analysis_eligibility"),
            "use_status": record.get("use_status"),
            "warnings": list(record.get("warnings") or []),
            "limitations": list(record.get("limitations") or []),
            "stored_relative_path": record.get("stored_relative_path") or record.get("relative_path"),
        }


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ResultDeliveryError(f"delivery payload is not canonical JSON: {exc}") from exc


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_component(value: str) -> str:
    result = _SAFE_COMPONENT_RE.sub("-", value).strip(".-_")
    return result[:72] or "operation"


def _check_no_symlink_components(root: Path, path: Path) -> None:
    try:
        relative = path.absolute().relative_to(root.absolute())
    except ValueError as exc:
        raise ResultDeliveryError(f"path is outside Data_analysis project: {path}") from exc
    current = root
    for component in relative.parts:
        current = current / component
        if current.exists() and current.is_symlink():
            raise ResultDeliveryError(f"symlink component is not allowed: {current}")


def _ensure_directory(root: Path, path: Path) -> None:
    _check_no_symlink_components(root, path)
    path.mkdir(parents=True, exist_ok=True)
    _check_no_symlink_components(root, path)
    resolved = path.resolve(strict=True)
    try:
        resolved.relative_to(root.resolve(strict=True))
    except ValueError as exc:
        raise ResultDeliveryError(f"directory escapes Data_analysis project: {path}") from exc
    if not resolved.is_dir():
        raise ResultDeliveryError(f"expected a directory: {path}")


def _write_new(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _normalise_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    analysis_run_id = receipt.get("analysis_run_id")
    if not isinstance(analysis_run_id, str) or not analysis_run_id.strip():
        raise ResultDeliveryError("analysis_receipt.analysis_run_id is required")
    operation = receipt.get("operation")
    if isinstance(operation, Mapping):
        operation_id = operation.get("operation_id") or receipt.get("operation_id")
        operation_version = operation.get("operation_version") or receipt.get("operation_version")
        parameters = operation.get("effective_parameters") or operation.get("parameters") or {}
    else:
        operation_id = receipt.get("operation_id")
        operation_version = receipt.get("operation_version")
        parameters = receipt.get("parameters") or {}
    if not isinstance(operation_id, str) or not operation_id.strip():
        raise ResultDeliveryError("analysis_receipt.operation_id is required")
    if not isinstance(operation_version, str) or not operation_version.strip():
        raise ResultDeliveryError("analysis_receipt.operation_version is required")
    if not isinstance(parameters, Mapping):
        raise ResultDeliveryError("analysis operation parameters must be an object")
    consumed = receipt.get("consumed_input_artifacts")
    derived = receipt.get("derived_artifacts")
    if not isinstance(consumed, (list, tuple)) or not isinstance(derived, (list, tuple)):
        raise ResultDeliveryError(
            "analysis_receipt requires consumed_input_artifacts and derived_artifacts arrays"
        )
    inputs = tuple(ArtifactObjectRef.from_mapping(item, role="input") for item in consumed)
    outputs = tuple(ArtifactObjectRef.from_mapping(item, role="output") for item in derived)
    ids = [item.object_id for item in (*inputs, *outputs)]
    if len(ids) != len(set(ids)):
        raise ResultDeliveryError("analysis receipt contains duplicate or cross-direction Artifact IDs")
    readers = receipt.get("reader_receipts") or []
    if not isinstance(readers, (list, tuple)):
        raise ResultDeliveryError("analysis_receipt.reader_receipts must be an array")
    for reader in readers:
        if not isinstance(reader, Mapping):
            raise ResultDeliveryError("reader receipt entries must be objects")
        if not (reader.get("reader_id") or reader.get("reader")):
            raise ResultDeliveryError("reader receipt requires reader_id")
        if not (reader.get("reader_version") or reader.get("version")):
            raise ResultDeliveryError("reader receipt requires reader_version")
    warnings = receipt.get("warnings") or []
    blockers = receipt.get("blocking_reasons") or receipt.get("blockers") or []
    if not isinstance(warnings, (list, tuple)) or not isinstance(blockers, (list, tuple)):
        raise ResultDeliveryError("analysis warnings and blocking_reasons must be arrays")
    status = receipt.get("status")
    if not isinstance(status, str) or not status.strip():
        raise ResultDeliveryError("analysis_receipt.status is required")
    return {
        "status": status,
        "analysis_run_id": analysis_run_id,
        "analysis_run_locator": receipt.get("analysis_run_locator"),
        "operation": {
            "operation_id": operation_id,
            "operation_version": operation_version,
            "effective_parameters": dict(parameters),
        },
        "reader_receipts": [dict(item) for item in readers],
        "consumed_input_artifacts": [item.to_dict() for item in inputs],
        "derived_artifacts": [item.to_dict() for item in outputs],
        "qc": dict(receipt["qc"]) if isinstance(receipt.get("qc"), Mapping) else None,
        "evidence_package": (
            dict(receipt["evidence_package"])
            if isinstance(receipt.get("evidence_package"), Mapping) else None
        ),
        "warnings": list(warnings),
        "blocking_reasons": list(blockers),
        "provenance": dict(receipt.get("provenance") or {}),
    }


def _verify_evidence_package(
    project_root: Path, evidence: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    """Verify Evidence Package bytes and identity inside the existing project."""
    locator = evidence.get("locator")
    if isinstance(locator, Mapping):
        raw_path = locator.get("path") or locator.get("relative_path") or locator.get("file_path")
    else:
        raw_path = locator
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None, "Evidence Package locator does not contain a readable file path."
    supplied = Path(raw_path).expanduser()
    candidate = supplied if supplied.is_absolute() else project_root / supplied
    _check_no_symlink_components(project_root, candidate)
    try:
        path = candidate.resolve(strict=True)
        path.relative_to(project_root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        return None, f"Evidence Package locator is missing or outside the Data_analysis project: {type(exc).__name__}"
    if not path.is_file():
        return None, "Evidence Package locator is not a regular file."
    actual_sha = _sha256_file(path)
    expected_sha = evidence.get("sha256")
    if not isinstance(expected_sha, str) or not _SHA256_RE.fullmatch(expected_sha):
        return None, "Evidence Package SHA-256 is missing or invalid."
    if actual_sha.lower() != expected_sha.lower():
        return None, "Evidence Package bytes SHA-256 differs from its receipt."
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return None, f"Evidence Package cannot be independently read as JSON: {type(exc).__name__}"
    if not isinstance(payload, Mapping):
        return None, "Evidence Package content is not an object."
    if payload.get("evidence_package_id") != evidence.get("evidence_package_id"):
        return None, "Evidence Package content ID differs from its receipt."
    if payload.get("schema_version") != evidence.get("schema_version"):
        return None, "Evidence Package content schema differs from its receipt."
    return {"path": str(path.relative_to(project_root)), "sha256": actual_sha}, None


def _scope_check(record: Mapping[str, Any], request: ProjectResultDeliveryRequest) -> None:
    provenance = record.get("provenance")
    provenance = provenance if isinstance(provenance, Mapping) else {}
    scope = {
        "project_id": request.project_id,
        "project_run_id": request.project_run_id,
        "target_id": request.target_id,
        "workflow_run_id": request.workflow_run_id,
        "job_record_id": request.job_record_id,
        "scheduler_job_id": request.scheduler_job_id,
    }
    for key, expected in scope.items():
        if expected is None:
            continue
        actual = record.get(key)
        if actual is None:
            actual = provenance.get(key)
        if actual is None:
            job_reference = record.get("job_reference") or provenance.get("job_reference")
            if isinstance(job_reference, Mapping):
                actual = job_reference.get(key)
        if actual is not None and str(actual) != str(expected):
            raise ResultDeliveryError(
                f"Artifact scope mismatch for {key}: expected {expected!r}, registry has {actual!r}"
            )


def _verify_artifact(
    api: DataAnalysisDeliveryAPI,
    project_root: Path,
    reference: ArtifactObjectRef,
    request: ProjectResultDeliveryRequest,
) -> _VerifiedArtifact:
    resolver = getattr(api, "resolve_artifact_path", None)
    if not callable(resolver):
        raise ResultDeliveryError("official Data_analysis resolve_artifact_path API is unavailable")
    resolved_value = resolver(str(project_root), reference.object_id)
    if resolved_value is None:
        raise ResultDeliveryError(f"Data_analysis resolver returned no path for {reference.object_id}")
    lexical_path = Path(resolved_value).expanduser()
    _check_no_symlink_components(project_root, lexical_path)
    path = lexical_path.resolve(strict=True)
    try:
        path.relative_to(project_root.resolve(strict=True))
    except ValueError as exc:
        raise ResultDeliveryError(f"resolved Artifact escapes Data_analysis project: {reference.object_id}") from exc
    if not path.is_file():
        raise ResultDeliveryError(f"resolved Artifact is not a regular file: {reference.object_id}")

    read_record = getattr(api, "read_artifact_record", None)
    if not callable(read_record):
        read_record = getattr(api, "load_artifact_record", None)
    if not callable(read_record):
        raise ResultDeliveryError(
            "official Data_analysis read_artifact_record/load_artifact_record API is unavailable"
        )
    record = read_record(str(project_root), reference.object_id)
    if not isinstance(record, Mapping):
        raise ResultDeliveryError(f"Artifact record is not an object: {reference.object_id}")
    if record.get("artifact_id") != reference.object_id:
        raise ResultDeliveryError(f"Artifact record ID mismatch: {reference.object_id}")
    if record.get("schema_version") != reference.schema_version:
        raise ResultDeliveryError(f"Artifact schema version mismatch: {reference.object_id}")
    record_sha = record.get("sha256")
    if not isinstance(record_sha, str) or not _SHA256_RE.fullmatch(record_sha):
        raise ResultDeliveryError(f"Artifact registry SHA-256 is invalid: {reference.object_id}")
    if record_sha.lower() != reference.sha256.lower():
        raise ResultDeliveryError(f"Artifact ObjectRef SHA-256 differs from registry: {reference.object_id}")
    record_size = record.get("size_bytes")
    if isinstance(record_size, bool) or not isinstance(record_size, int) or record_size < 0:
        raise ResultDeliveryError(f"Artifact registry size_bytes is missing or invalid: {reference.object_id}")
    if reference.size_bytes is not None and record_size != reference.size_bytes:
        raise ResultDeliveryError(f"Artifact size_bytes differs from registry: {reference.object_id}")
    record_format = record.get("format_id")
    if not isinstance(record_format, str) or not _FORMAT_ID_RE.fullmatch(record_format):
        raise ResultDeliveryError(f"Artifact format_id is missing or invalid: {reference.object_id}")
    if reference.format_id is not None and record_format != reference.format_id:
        raise ResultDeliveryError(f"Artifact format_id differs from registry: {reference.object_id}")

    parents = record.get("parent_artifact_ids")
    derived_parents = record.get("derived_from_artifact_ids")
    if parents is None:
        parents = derived_parents if derived_parents is not None else []
    if derived_parents is not None and list(derived_parents) != list(parents):
        raise ResultDeliveryError(f"Artifact parentage fields conflict: {reference.object_id}")
    if not isinstance(parents, list) or any(not isinstance(item, str) for item in parents):
        raise ResultDeliveryError(f"Artifact parent_artifact_ids is invalid: {reference.object_id}")
    if len(parents) != len(set(parents)):
        raise ResultDeliveryError(f"Artifact registry parentage contains duplicates: {reference.object_id}")
    if reference.parent_artifact_ids is not None and tuple(parents) != reference.parent_artifact_ids:
        raise ResultDeliveryError(f"Artifact parentage differs from supplied descriptor: {reference.object_id}")

    stored_relative = record.get("stored_relative_path") or record.get("relative_path")
    if not isinstance(stored_relative, str) or not stored_relative or "\\" in stored_relative:
        raise ResultDeliveryError(f"Artifact has no safe stored relative path: {reference.object_id}")
    stored_path = project_root.joinpath(*Path(stored_relative).parts)
    _check_no_symlink_components(project_root, stored_path)
    stored_path = stored_path.resolve(strict=True)
    if stored_path != path:
        raise ResultDeliveryError(f"Artifact resolver path disagrees with its registry record: {reference.object_id}")
    if path.stat().st_size != reference.size_bytes:
        raise ResultDeliveryError(f"resolved Artifact byte size mismatch: {reference.object_id}")
    actual_sha = _sha256_file(path)
    if actual_sha.lower() != reference.sha256.lower():
        raise ResultDeliveryError(f"resolved Artifact bytes SHA-256 mismatch: {reference.object_id}")
    _scope_check(record, request)
    verified_reference = ArtifactObjectRef(
        object_type=reference.object_type,
        object_id=reference.object_id,
        schema_version=reference.schema_version,
        sha256=reference.sha256.lower(),
        format_id=record_format,
        size_bytes=record_size,
        parent_artifact_ids=tuple(parents),
        role=reference.role,
    )
    return _VerifiedArtifact(verified_reference, path, dict(record))


def _register_derived(
    api: DataAnalysisDeliveryAPI,
    project_root: Path,
    file_path: Path,
    *,
    source_artifact_ids: Sequence[str],
    format_id: str,
    role: str,
    request: ProjectResultDeliveryRequest,
    operation: Mapping[str, Any],
    warnings: Sequence[Any] = (),
) -> _VerifiedArtifact:
    register = getattr(api, "register_derived_artifact", None)
    if not callable(register):
        raise ResultDeliveryError("official Data_analysis register_derived_artifact API is unavailable")
    parents = list(dict.fromkeys(str(item) for item in source_artifact_ids))
    result = register(
        str(project_root),
        str(file_path),
        source_artifact_ids=parents,
        format_id=format_id,
        source_class="computational_output",
        parser_id=None,
        parser_version=None,
        provenance={
            "contract_id": RESULT_DELIVERY_CONTRACT_ID,
            "contract_version": RESULT_DELIVERY_CONTRACT_VERSION,
            "project_id": request.project_id,
            "project_run_id": request.project_run_id,
            "target_id": request.target_id,
            "workflow_run_id": request.workflow_run_id,
            "job_record_id": request.job_record_id,
            "scheduler_job_id": request.scheduler_job_id,
            "operation": dict(operation),
            "role": role,
        },
        parse_status="not_attempted",
        parse_assurance="not_applicable",
        quality_status="not_assessed",
        analysis_eligibility="not_assessed",
        use_status="undecided",
        warnings=[str(item) for item in warnings],
        limitations=[
            "Result-delivery presentation output is not scientific validation.",
            "Artifact registration does not establish Owner approval or Freeze.",
        ],
    )
    if not isinstance(result, Mapping):
        raise ResultDeliveryError("Data_analysis derived Artifact registration returned no descriptor")
    artifact_id = result.get("artifact_id")
    artifact_record = result.get("artifact")
    if not isinstance(artifact_record, Mapping):
        raise ResultDeliveryError("Data_analysis derived Artifact response omitted its Artifact record")
    if artifact_record.get("artifact_id") != artifact_id:
        raise ResultDeliveryError("Data_analysis derived Artifact response ID/record mismatch")
    digest = result.get("sha256")
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
        raise ResultDeliveryError("Data_analysis derived Artifact response omitted a valid SHA-256")
    ref = ArtifactObjectRef(
        object_type=ARTIFACT_OBJECT_TYPE,
        object_id=str(artifact_id),
        schema_version=str(artifact_record.get("schema_version") or ""),
        sha256=digest,
        format_id=str(artifact_record.get("format_id") or ""),
        size_bytes=artifact_record.get("size_bytes"),
        parent_artifact_ids=tuple(artifact_record.get("parent_artifact_ids") or ()),
        role=role,
    )
    if ref.parent_artifact_ids != tuple(parents):
        raise ResultDeliveryError(f"registered Artifact did not retain exact parents: {ref.object_id}")
    if file_path.stat().st_size != ref.size_bytes or _sha256_file(file_path).lower() != ref.sha256.lower():
        raise ResultDeliveryError(f"registered Artifact output changed after registration: {ref.object_id}")
    return _verify_artifact(api, project_root, ref, request)


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    encoded = (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")
    _write_new(path, encoded)


def _format_blocker(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


def _make_report(
    request: ProjectResultDeliveryRequest,
    receipt: Mapping[str, Any],
    *,
    delivery_id: str,
    status: str,
    inputs: Sequence[_VerifiedArtifact],
    outputs: Sequence[_VerifiedArtifact],
    visuals: Sequence[_VerifiedArtifact],
    tables: Sequence[_VerifiedArtifact],
    blockers: Sequence[Any],
    warnings: Sequence[Any],
    manifest_ref: Mapping[str, Any],
) -> str:
    lines = [
        "# Project result report", "",
        f"- Delivery ID: {delivery_id}",
        f"- Contract: {RESULT_DELIVERY_CONTRACT_ID} {RESULT_DELIVERY_CONTRACT_VERSION}",
        f"- Status: {status}",
        f"- Project: {request.project_id}",
        f"- Project Run: {request.project_run_id}",
    ]
    for label, value in (
        ("Target", request.target_id), ("Workflow Run", request.workflow_run_id),
        ("Job Record", request.job_record_id), ("Scheduler Job", request.scheduler_job_id),
    ):
        if value:
            lines.append(f"- {label}: {value}")
    lines += [
        "", "## Analysis", "",
        f"- AnalysisRun: {receipt['analysis_run_id']}",
        f"- AnalysisRun locator: {receipt.get('analysis_run_locator') or 'not supplied'}",
        f"- Operation: {receipt['operation']['operation_id']} {receipt['operation']['operation_version']}",
        f"- Readers: {', '.join(str(x.get('reader_id') or x.get('reader')) + ' ' + str(x.get('reader_version') or x.get('version')) for x in receipt.get('reader_receipts', [])) or 'no reader receipt supplied'}",
        f"- QC status: {(receipt.get('qc') or {}).get('status', 'missing')}",
        f"- Evidence Package: {(receipt.get('evidence_package') or {}).get('evidence_package_id', 'missing')}",
        "", "## Input and output Artifact index", "",
        "| Direction | Role | Artifact ID | SHA-256 | Format | Size (bytes) |",
        "|---|---|---|---|---|---:|",
    ]
    for direction, items in (("Input", inputs), ("Analysis output", outputs)):
        for item in items:
            ref = item.reference
            lines.append(
                f"| {direction} | {ref.role} | {ref.object_id} | {ref.sha256} | {ref.format_id} | {ref.size_bytes} |"
            )
    lines += [
        "", "## Visualization and table index", "",
        f"- Visualization manifest Artifact: {manifest_ref.get('object_id')}",
        "| Kind | Role | Artifact ID | SHA-256 | Format |",
        "|---|---|---|---|---|",
    ]
    for kind, items in (("Figure", visuals), ("Table", tables)):
        for item in items:
            ref = item.reference
            lines.append(f"| {kind} | {ref.role} | {ref.object_id} | {ref.sha256} | {ref.format_id} |")
    if not visuals and not tables:
        lines.append("| None | No supported visualization/table output registered | — | — | — |")
    lines += ["", "## Source and run provenance", ""]
    provenance = dict(request.source_provenance)
    provenance.update(dict(receipt.get("provenance") or {}))
    for key in sorted(provenance):
        value = provenance[key]
        lines.append(f"- {key}: {json.dumps(value, ensure_ascii=False, sort_keys=True)}")
    lines += ["", "## Project stage records", ""]
    if request.stage_records:
        lines += ["| Stage | Status | Inputs/outputs summary |", "|---|---|---|"]
        for stage in request.stage_records:
            name = str(stage.get("stage") or stage.get("stage_id") or "unknown")
            stage_status = str(stage.get("status") or "not recorded")
            summary = {
                key: stage.get(key)
                for key in ("inputs", "outputs", "error", "warnings", "blocking_reasons")
                if stage.get(key) is not None
            }
            lines.append(f"| {name} | {stage_status} | {json.dumps(summary, ensure_ascii=False, sort_keys=True)} |")
    else:
        lines.append("No Project stage records were supplied.")
    lines += ["", "## Unresolved fields", ""]
    lines += [f"- {item}" for item in request.unresolved_fields] or ["- None recorded"]
    lines += ["", "## Warnings", ""]
    lines += [f"- {item}" for item in warnings] or ["- None"]
    lines += ["", "## Blockers and not-run items", ""]
    lines += [
        f"- {item.get('code')}: {item.get('message')}" if isinstance(item, Mapping) else f"- {item}"
        for item in blockers
    ] or ["- None"]
    lines += [
        "", "## Interpretation boundary", "",
        "Reader/parser success is not scientific validation. The recorded QC state is kept separate from parsing and visualization. This report does not imply Owner approval, model Freeze, or authorization to execute new calculations.",
        "", "## Report integrity", "",
        f"- Delivery ID: {delivery_id}",
        f"- Visualization manifest Artifact SHA-256: {manifest_ref.get('sha256')}", "",
    ]
    return "\n".join(lines)


def _result_from_index(index: Mapping[str, Any], *, reused: bool, bundle_path: Path) -> ResultDeliveryResult:
    result = dict(index["result"])
    return ResultDeliveryResult(
        status=result["status"],
        result_delivery_complete=bool(result["result_delivery_complete"]),
        delivery_id=result["delivery_id"],
        bundle_artifact=result.get("bundle_artifact"),
        report_artifact=result.get("report_artifact"),
        visualization_manifest_artifact=result.get("visualization_manifest_artifact"),
        visual_artifacts=tuple(result.get("visual_artifacts") or ()),
        table_artifacts=tuple(result.get("table_artifacts") or ()),
        blockers=tuple(result.get("blockers") or ()),
        warnings=tuple(result.get("warnings") or ()),
        bundle_path=str(bundle_path),
        reused_existing=reused,
    )


def _try_reuse(
    api: DataAnalysisDeliveryAPI,
    root: Path,
    bundle_dir: Path,
    request: ProjectResultDeliveryRequest,
    delivery_id: str,
    identity_sha256: str,
) -> ResultDeliveryResult:
    index_path = bundle_dir / "delivery-index.json"
    if not index_path.is_file():
        raise ResultDeliveryError(
            "an immutable delivery directory exists without a complete index; refusing to overwrite or reuse it"
        )
    index = json.loads(index_path.read_text(encoding="utf-8"))
    if not isinstance(index, Mapping) or index.get("delivery_id") != delivery_id:
        raise ResultDeliveryError("existing delivery index identity mismatch")
    if index.get("identity_sha256") != identity_sha256:
        raise ResultDeliveryError("existing delivery index provenance digest mismatch")
    for raw_ref in index.get("registered_artifacts", []):
        reference = ArtifactObjectRef.from_mapping(raw_ref, role=str(raw_ref.get("role") or "artifact"))
        _verify_artifact(api, root, reference, request)
    return _result_from_index(index, reused=True, bundle_path=bundle_dir)


def deliver_project_result(
    request: ProjectResultDeliveryRequest | Mapping[str, Any],
    *,
    data_analysis_api: DataAnalysisDeliveryAPI,
    project_root: str | Path,
    visualization_executor: RegisteredVisualizationExecutor | None = None,
) -> ResultDeliveryResult:
    """Build an immutable result bundle and Markdown report from registered outputs.

    The service verifies all input/output ArtifactRefs via Data_analysis's
    resolver and the canonical read-only registry record. Unsupported visual
    operations become explicit blockers, never a fallback drawing. The returned
    completion flag is the only signal #288 should use to complete RESULT_DELIVERY.
    """
    try:
        selected = (
            request if isinstance(request, ProjectResultDeliveryRequest)
            else ProjectResultDeliveryRequest.from_mapping(request)
        )
        root = Path(project_root).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ResultDeliveryError("Data_analysis project_root must be an existing directory")
        receipt = _normalise_receipt(selected.analysis_receipt)
        initial_blockers: list[Any] = []
        if str(receipt["status"]).lower() != "completed":
            initial_blockers.append(_format_blocker(
                "ANALYSIS_RUN_NOT_COMPLETED",
                f"AnalysisRun status is {receipt['status']!r}, not completed.",
            ))
        if not receipt["analysis_run_locator"]:
            initial_blockers.append(_format_blocker(
                "ANALYSIS_RUN_LOCATOR_MISSING",
                "AnalysisRun identity exists but its durable locator was not supplied.",
            ))
        if not receipt["derived_artifacts"]:
            initial_blockers.append(_format_blocker(
                "ANALYSIS_OUTPUT_ARTIFACTS_MISSING",
                "The AnalysisRun has no registered derived output Artifacts.",
            ))

        input_refs = tuple(ArtifactObjectRef.from_mapping(item, role="input")
                           for item in receipt["consumed_input_artifacts"])
        output_refs = tuple(ArtifactObjectRef.from_mapping(item, role="output")
                            for item in receipt["derived_artifacts"])
        verified_inputs = tuple(_verify_artifact(data_analysis_api, root, item, selected) for item in input_refs)
        verified_outputs = tuple(_verify_artifact(data_analysis_api, root, item, selected) for item in output_refs)
        known_ids = {item.reference.object_id for item in (*verified_inputs, *verified_outputs)}

        capability_descriptors: dict[str, Mapping[str, Any]] = {}
        visual_blockers: list[Any] = []
        if selected.requested_visualizations:
            if visualization_executor is None:
                visual_blockers.append(_format_blocker(
                    "VISUALIZATION_EXECUTOR_UNAVAILABLE",
                    "No registered visualization/export executor is available; no plot was generated.",
                ))
            else:
                list_operations = getattr(visualization_executor, "list_registered_operations", None)
                if not callable(list_operations):
                    visual_blockers.append(_format_blocker(
                        "VISUALIZATION_REGISTRY_UNAVAILABLE",
                        "Visualization executor does not expose the registered operation catalog.",
                    ))
                else:
                    try:
                        operations = list_operations()
                    except Exception as exc:
                        operations = []
                        visual_blockers.append(_format_blocker(
                            "VISUALIZATION_REGISTRY_UNAVAILABLE",
                            f"Could not read the registered visualization catalog: {type(exc).__name__}: {exc}",
                        ))
                    for operation in operations:
                        if isinstance(operation, Mapping) and operation.get("operation_id"):
                            capability_descriptors[str(operation["operation_id"])] = dict(operation)
                    for visual_request in selected.requested_visualizations:
                        descriptor = capability_descriptors.get(visual_request.operation_id)
                        if descriptor is None:
                            visual_blockers.append(_format_blocker(
                                "VISUALIZATION_OPERATION_NOT_REGISTERED",
                                f"Requested operation {visual_request.operation_id!r} is not registered.",
                            ))
                        elif descriptor.get("status") != "implemented":
                            visual_blockers.append(_format_blocker(
                                "VISUALIZATION_OPERATION_NOT_IMPLEMENTED",
                                f"Requested operation {visual_request.operation_id!r} is registered with status {descriptor.get('status')!r}.",
                            ))
                        elif descriptor.get("delivery_kind") not in {"visualization", "export"}:
                            visual_blockers.append(_format_blocker(
                                "VISUALIZATION_CAPABILITY_NOT_DECLARED",
                                f"Registered operation {visual_request.operation_id!r} is not exposed as a visualization/export capability.",
                            ))
                        elif descriptor.get("operation_version") and descriptor.get("operation_version") != visual_request.operation_version:
                            visual_blockers.append(_format_blocker(
                                "VISUALIZATION_OPERATION_VERSION_MISMATCH",
                                f"Requested version {visual_request.operation_version!r} does not match registered version {descriptor.get('operation_version')!r}.",
                            ))
                        for artifact_id in visual_request.input_artifact_ids:
                            if artifact_id not in known_ids:
                                visual_blockers.append(_format_blocker(
                                    "VISUALIZATION_INPUT_NOT_IN_ANALYSIS_RECEIPT",
                                    f"Visualization {visual_request.operation_id!r} references unverified Artifact {artifact_id!r}.",
                                ))

        qc = receipt.get("qc")
        if not isinstance(qc, Mapping):
            initial_blockers.append(_format_blocker(
                "INDEPENDENT_QC_RECEIPT_MISSING",
                "No independent Data_analysis QC receipt was supplied.",
            ))
        else:
            qc_status = str(qc.get("status") or "").lower()
            if qc_status not in {"passed", "passed_with_warnings"}:
                initial_blockers.append(_format_blocker(
                    "INDEPENDENT_QC_NOT_PASSED",
                    f"Independent QC status is {qc_status or 'missing'}, not passed.",
                ))
            if not isinstance(qc.get("checks"), list):
                initial_blockers.append(_format_blocker(
                    "INDEPENDENT_QC_CHECKS_MISSING",
                    "Independent QC receipt must include its checks array.",
                ))
        evidence = receipt.get("evidence_package")
        if not isinstance(evidence, Mapping):
            initial_blockers.append(_format_blocker(
                "EVIDENCE_PACKAGE_MISSING",
                "No Data_analysis Evidence Package receipt was supplied.",
            ))
        else:
            for field_name in ("evidence_package_id", "schema_version", "locator"):
                if not evidence.get(field_name):
                    initial_blockers.append(_format_blocker(
                        "EVIDENCE_PACKAGE_FIELD_MISSING",
                        f"Evidence Package field {field_name!r} is missing.",
                    ))
            if not isinstance(evidence.get("sha256"), str) or not _SHA256_RE.fullmatch(str(evidence.get("sha256"))):
                initial_blockers.append(_format_blocker(
                    "EVIDENCE_PACKAGE_DIGEST_INVALID",
                    "Evidence Package requires a 64-character SHA-256 digest.",
                ))
            else:
                evidence_readback, evidence_error = _verify_evidence_package(root, evidence)
                if evidence_error:
                    initial_blockers.append(_format_blocker(
                        "EVIDENCE_PACKAGE_READBACK_FAILED", evidence_error,
                    ))
                else:
                    evidence["independent_readback"] = evidence_readback

        warnings = list(receipt.get("warnings") or [])
        warnings.extend(selected.diagnostics)
        all_blockers = list(receipt.get("blocking_reasons") or []) + initial_blockers + visual_blockers
        capability_snapshot = {
            item.operation_id: dict(capability_descriptors.get(item.operation_id) or {
                "operation_id": item.operation_id,
                "status": "executor_unavailable" if visualization_executor is None else "not_registered",
            })
            for item in selected.requested_visualizations
        }
        identity = {
            "project_id": selected.project_id,
            "project_run_id": selected.project_run_id,
            "target_id": selected.target_id,
            "workflow_run_id": selected.workflow_run_id,
            "job_record_id": selected.job_record_id,
            "scheduler_job_id": selected.scheduler_job_id,
            "analysis_receipt": receipt,
            "source_artifacts": [item.snapshot() for item in verified_inputs],
            "analysis_output_artifacts": [item.snapshot() for item in verified_outputs],
            "stage_records": [dict(item) for item in selected.stage_records],
            "source_provenance": dict(selected.source_provenance),
            "requested_visualizations": [asdict(item) for item in selected.requested_visualizations],
            "visualization_capabilities": capability_snapshot,
            "unresolved_fields": list(selected.unresolved_fields),
            "diagnostics": list(selected.diagnostics),
            "blockers": all_blockers,
        }
        identity_sha256 = hashlib.sha256(_canonical_json(identity).encode("utf-8")).hexdigest()
        delivery_id = "PRD-" + identity_sha256[:24].upper()

        derived_root = root / "data" / "derived"
        delivery_parent = derived_root / "project_result_delivery"
        bundle_dir = delivery_parent / delivery_id
        _ensure_directory(root, derived_root)
        _ensure_directory(root, delivery_parent)
        if bundle_dir.exists():
            return _try_reuse(
                data_analysis_api, root, bundle_dir, selected, delivery_id, identity_sha256
            )
        _ensure_directory(root, bundle_dir)

        operation_records: list[dict[str, Any]] = []
        visual_artifacts: list[_VerifiedArtifact] = []
        visual_execution_blockers: list[Any] = []
        invalid_codes = {
            "VISUALIZATION_INPUT_NOT_IN_ANALYSIS_RECEIPT",
            "VISUALIZATION_OPERATION_NOT_REGISTERED",
            "VISUALIZATION_OPERATION_NOT_IMPLEMENTED",
            "VISUALIZATION_CAPABILITY_NOT_DECLARED",
            "VISUALIZATION_OPERATION_VERSION_MISMATCH",
        }
        for visual_request in selected.requested_visualizations:
            descriptor = capability_descriptors.get(visual_request.operation_id)
            request_blocked = any(
                isinstance(item, Mapping)
                and item.get("code") in invalid_codes
                and visual_request.operation_id in str(item.get("message", ""))
                for item in visual_blockers
            )
            if (
                visualization_executor is None or descriptor is None
                or descriptor.get("status") != "implemented"
                or descriptor.get("delivery_kind") not in {"visualization", "export"}
                or (descriptor.get("operation_version") and descriptor.get("operation_version") != visual_request.operation_version)
                or request_blocked
            ):
                continue
            output_dir = bundle_dir / "visualizations" / _safe_component(visual_request.operation_id)
            _ensure_directory(root, output_dir)
            input_ids = list(visual_request.input_artifact_ids)
            by_id = {item.reference.object_id: item for item in (*verified_inputs, *verified_outputs)}
            input_paths = [by_id[item].path for item in input_ids]
            try:
                result = visualization_executor.execute(
                    descriptor,
                    input_paths=input_paths,
                    output_dir=output_dir,
                    parameters=dict(visual_request.parameters),
                )
                if not isinstance(result, Mapping):
                    raise ResultDeliveryError("visualization executor returned a non-object result")
                if result.get("operation_id") != visual_request.operation_id:
                    raise ResultDeliveryError("visualization executor returned a different operation_id")
                if result.get("operation_version") != visual_request.operation_version:
                    raise ResultDeliveryError("visualization executor returned a different operation_version")
                declared_sources = result.get("source_artifact_ids")
                if declared_sources is not None and list(declared_sources) != input_ids:
                    raise ResultDeliveryError("visualization executor changed the declared source Artifact IDs")
                result_outputs = result.get("outputs")
                if not isinstance(result_outputs, list) or not result_outputs:
                    raise ResultDeliveryError("registered visualization produced no declared output files")
                registered_for_operation: list[dict[str, Any]] = []
                for output in result_outputs:
                    if not isinstance(output, Mapping):
                        raise ResultDeliveryError("visualization output descriptors must be objects")
                    output_path = Path(output.get("path") or "").expanduser()
                    if not output_path.is_absolute():
                        output_path = output_dir / output_path
                    _check_no_symlink_components(root, output_path)
                    output_path = output_path.resolve(strict=True)
                    output_path.relative_to(bundle_dir.resolve(strict=True))
                    if not output_path.is_file() or output_path.stat().st_size <= 0:
                        raise ResultDeliveryError(f"visualization output is missing or empty: {output_path.name}")
                    format_id = str(output.get("format_id") or "")
                    role = str(output.get("role") or "")
                    if not _FORMAT_ID_RE.fullmatch(format_id) or not role.strip():
                        raise ResultDeliveryError("visualization outputs require explicit format_id and semantic role")
                    verified = _register_derived(
                        data_analysis_api, root, output_path,
                        source_artifact_ids=input_ids,
                        format_id=format_id,
                        role=role,
                        request=selected,
                        operation={
                            "operation_id": visual_request.operation_id,
                            "operation_version": visual_request.operation_version,
                            "parameters": dict(visual_request.parameters),
                        },
                        warnings=result.get("warnings") or (),
                    )
                    visual_artifacts.append(verified)
                    registered_for_operation.append(verified.reference.to_dict())
                operation_records.append({
                    "operation_id": visual_request.operation_id,
                    "operation_version": visual_request.operation_version,
                    "input_artifact_ids": input_ids,
                    "output_artifacts": registered_for_operation,
                    "warnings": list(result.get("warnings") or []),
                })
            except Exception as exc:
                visual_execution_blockers.append(_format_blocker(
                    "VISUALIZATION_EXECUTION_FAILED",
                    f"{visual_request.operation_id}: {type(exc).__name__}: {exc}",
                ))

        all_blockers.extend(visual_execution_blockers)
        table_roles = {"table", "result_table", "normalized_table", "data_table"}
        tables = tuple(
            item for item in verified_outputs
            if item.reference.role.casefold() in table_roles
        )
        figures = tuple(
            item for item in visual_artifacts
            if item.reference.role.casefold() in {"figure", "plot", "chart", "image"}
        )
        manifest_payload = {
            "schema_version": RESULT_DELIVERY_CONTRACT_VERSION,
            "delivery_id": delivery_id,
            "status": "PARTIAL" if all_blockers else "COMPLETED",
            "source_artifact_ids": [item.reference.object_id for item in verified_inputs],
            "analysis_output_artifacts": [item.reference.to_dict() for item in verified_outputs],
            "figures": [item.reference.to_dict() for item in figures],
            "tables": [item.reference.to_dict() for item in tables],
            "visualization_artifacts": [item.reference.to_dict() for item in visual_artifacts],
            "operations": operation_records,
            "blockers": all_blockers,
            "warnings": warnings,
            "provenance": dict(selected.source_provenance),
        }
        manifest_path = bundle_dir / "visualization_manifest.json"
        _write_json(manifest_path, manifest_payload)
        manifest_parents = sorted({
            item.reference.object_id for item in (*verified_inputs, *verified_outputs, *visual_artifacts)
        })
        manifest_artifact = _register_derived(
            data_analysis_api, root, manifest_path,
            source_artifact_ids=manifest_parents,
            format_id="json_records",
            role="visualization_manifest",
            request=selected,
            operation={"operation_id": "project-result-delivery.manifest", "operation_version": RESULT_DELIVERY_CONTRACT_VERSION},
        )

        status_before_report = "PARTIAL" if all_blockers else "COMPLETED"
        report_text = _make_report(
            selected, receipt,
            delivery_id=delivery_id,
            status=status_before_report,
            inputs=verified_inputs,
            outputs=verified_outputs,
            visuals=figures,
            tables=tables,
            blockers=all_blockers,
            warnings=warnings,
            manifest_ref=manifest_artifact.reference.to_dict(),
        )
        report_path = bundle_dir / "report.md"
        _write_new(report_path, report_text.encode("utf-8"))
        report_parents = sorted(set(manifest_parents + [manifest_artifact.reference.object_id]))
        report_artifact = _register_derived(
            data_analysis_api, root, report_path,
            source_artifact_ids=report_parents,
            format_id="markdown",
            role="project_result_report",
            request=selected,
            operation={"operation_id": "project-result-delivery.report", "operation_version": RESULT_DELIVERY_CONTRACT_VERSION},
        )

        bundle_payload = {
            "schema_version": RESULT_DELIVERY_CONTRACT_VERSION,
            "contract_id": RESULT_DELIVERY_CONTRACT_ID,
            "delivery_id": delivery_id,
            "identity_sha256": identity_sha256,
            "status": status_before_report,
            "result_delivery_complete": not bool(all_blockers),
            "project": {
                "project_id": selected.project_id,
                "project_run_id": selected.project_run_id,
                "target_id": selected.target_id,
                "workflow_run_id": selected.workflow_run_id,
                "job_record_id": selected.job_record_id,
                "scheduler_job_id": selected.scheduler_job_id,
            },
            "analysis_receipt": receipt,
            "source_artifacts": [item.snapshot() for item in verified_inputs],
            "analysis_output_artifacts": [item.snapshot() for item in verified_outputs],
            "visualization_manifest_artifact": manifest_artifact.reference.to_dict(),
            "visual_artifacts": [item.reference.to_dict() for item in figures],
            "table_artifacts": [item.reference.to_dict() for item in tables],
            "report_artifact": report_artifact.reference.to_dict(),
            "project_stage_records": [dict(item) for item in selected.stage_records],
            "source_provenance": dict(selected.source_provenance),
            "unresolved_fields": list(selected.unresolved_fields),
            "diagnostics": list(selected.diagnostics),
            "warnings": warnings,
            "blockers": all_blockers,
        }
        bundle_path = bundle_dir / "result_bundle.json"
        _write_json(bundle_path, bundle_payload)
        bundle_parents = sorted(set(report_parents + [report_artifact.reference.object_id]))
        bundle_artifact = _register_derived(
            data_analysis_api, root, bundle_path,
            source_artifact_ids=bundle_parents,
            format_id="json_records",
            role="project_result_bundle",
            request=selected,
            operation={"operation_id": "project-result-delivery.bundle", "operation_version": RESULT_DELIVERY_CONTRACT_VERSION},
        )

        complete = not bool(all_blockers)
        result = ResultDeliveryResult(
            status="COMPLETED" if complete else "PARTIAL",
            result_delivery_complete=complete,
            delivery_id=delivery_id,
            bundle_artifact=bundle_artifact.reference.to_dict(),
            report_artifact=report_artifact.reference.to_dict(),
            visualization_manifest_artifact=manifest_artifact.reference.to_dict(),
            visual_artifacts=tuple(item.reference.to_dict() for item in figures),
            table_artifacts=tuple(item.reference.to_dict() for item in tables),
            blockers=tuple(all_blockers),
            warnings=tuple(warnings),
            bundle_path=str(bundle_dir),
        )
        index_payload = {
            "schema_version": RESULT_DELIVERY_CONTRACT_VERSION,
            "delivery_id": delivery_id,
            "identity_sha256": identity_sha256,
            "registered_artifacts": [
                item.reference.to_dict()
                for item in (*visual_artifacts, manifest_artifact, report_artifact, bundle_artifact)
            ],
            "result": result.to_dict(),
        }
        _write_json(bundle_dir / "delivery-index.json", index_payload)
        return result
    except Exception as exc:
        return ResultDeliveryResult(
            status="BLOCKED",
            result_delivery_complete=False,
            delivery_id=None,
            blockers=(_format_blocker("RESULT_DELIVERY_BLOCKED", f"{type(exc).__name__}: {exc}"),),
        )


__all__ = [
    "ARTIFACT_OBJECT_TYPE", "RESULT_DELIVERY_CONTRACT_ID",
    "RESULT_DELIVERY_CONTRACT_VERSION", "ArtifactObjectRef",
    "DataAnalysisDeliveryAPI", "ProjectResultDeliveryRequest",
    "RegisteredVisualizationExecutor", "ResultDeliveryError",
    "ResultDeliveryResult", "VisualizationRequest", "deliver_project_result",
]
