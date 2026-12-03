"""Canonical Data_analysis Artifact record and byte read-back facade.

All registry identity and storage resolution remains owned by Data_analysis.
This module intentionally has no local registry, metadata database, or fallback
that reads private registry files.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import re
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, Callable, Iterator, Mapping

from .models import ContractError


_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_READ_ONLY_MODES = {"read_only", "read-only", "readonly", "ro", "r", "read"}


class DataAnalysisArtifactCapabilityError(ContractError):
    """The configured Provider does not expose the official read-back API."""

    status = "BLOCKED_CAPABILITY"
    code = "DATA_ANALYSIS_ARTIFACT_READBACK_UNAVAILABLE"

    def __init__(self, missing_capabilities: tuple[str, ...]) -> None:
        self.missing_capabilities = tuple(missing_capabilities)
        super().__init__(
            "Pinned Data_analysis Provider is missing required public Artifact "
            "read-back capability/callable(s): " + ", ".join(self.missing_capabilities)
        )


class DataAnalysisArtifactVerificationError(ContractError):
    """A canonical record, resolved locator, or original bytes failed verification."""

    status = "FAILED_VERIFICATION"

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class DataAnalysisArtifactReadBack:
    """Verified canonical record plus the Provider-owned byte/locator boundary.

    record is the canonical Provider record. bytes_sha256 and bytes_size are
    computed from the bytes exposed by the Provider's official read-only
    open_artifact API. resolved_path is returned only for callers that need a
    local path; locator_evidence avoids exposing absolute roots.
    """

    artifact_id: str
    schema_version: str
    sha256: str
    size_bytes: int
    format_id: str
    source_class: str
    parent_artifact_ids: tuple[str, ...]
    record: Mapping[str, Any]
    resolved_path: Path = field(repr=False)
    locator_evidence: Mapping[str, Any]
    bytes_sha256: str
    bytes_size: int
    _project_root: Path = field(repr=False, compare=False)
    _open_artifact: Callable[..., Any] = field(repr=False, compare=False)

    @property
    def canonical_record(self) -> Mapping[str, Any]:
        """Alias emphasizing that record is the Provider-authoritative record."""
        return self.record

    @property
    def verified(self) -> bool:
        return self.sha256 == self.bytes_sha256 and self.size_bytes == self.bytes_size

    @contextmanager
    def open_bytes(self) -> Iterator[Any]:
        """Open the same Artifact through Data_analysis' verified read-only API."""
        with self._open_artifact(str(self._project_root), self.artifact_id) as stream:
            yield stream

    def read_bytes(self, *, max_bytes: int | None = None) -> bytes:
        """Materialize the original bytes on explicit request and re-check identity.

        For large calculation outputs, prefer open_bytes() and stream the data.
        max_bytes can be used to enforce a caller-side memory limit.
        """
        if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 0):
            raise ValueError("max_bytes must be a non-negative integer or None")
        chunks: list[bytes] = []
        digest = hashlib.sha256()
        total = 0
        with self.open_bytes() as stream:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                if not isinstance(chunk, (bytes, bytearray, memoryview)):
                    raise DataAnalysisArtifactVerificationError(
                        "ARTIFACT_BYTE_STREAM_INVALID",
                        "Data_analysis open_artifact() did not return a binary stream",
                    )
                chunk = bytes(chunk)
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise DataAnalysisArtifactVerificationError(
                        "ARTIFACT_READ_SIZE_LIMIT",
                        f"Artifact {self.artifact_id} exceeds the caller's {max_bytes}-byte read limit",
                    )
                digest.update(chunk)
                chunks.append(chunk)
        actual_sha = digest.hexdigest()
        if total != self.size_bytes or actual_sha != self.sha256:
            raise DataAnalysisArtifactVerificationError(
                "ARTIFACT_BYTES_CHANGED",
                f"Artifact {self.artifact_id} bytes changed after canonical read-back",
            )
        return b"".join(chunks)

    def to_receipt(self) -> dict[str, Any]:
        """Return JSON-safe verification evidence without bytes or absolute paths."""
        return {
            "artifact_id": self.artifact_id,
            "schema_version": self.schema_version,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "bytes_sha256": self.bytes_sha256,
            "bytes_size": self.bytes_size,
            "format_id": self.format_id,
            "source_class": self.source_class,
            "parent_artifact_ids": list(self.parent_artifact_ids),
            "locator_evidence": dict(self.locator_evidence),
            "verified": self.verified,
            "resolver_api": "data_analysis.artifact_store.resolve_artifact_path",
            "record_api": "data_analysis.artifact_store.load_artifact_record",
            "byte_api": "data_analysis.artifact_store.open_artifact",
        }


def _require_text(record: Mapping[str, Any], field_name: str, artifact_id: str) -> str:
    value = record.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_RECORD_FIELD_MISSING",
            f"Artifact {artifact_id} canonical record has no valid {field_name}",
        )
    return value.strip()


def _canonical_record_fields(
    record: Mapping[str, Any], artifact_id: str
) -> tuple[str, str, int, str, str, tuple[str, ...]]:
    if not isinstance(record, Mapping):
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_RECORD_INVALID",
            f"Data_analysis record lookup for {artifact_id} did not return a mapping",
        )
    if record.get("artifact_id") != artifact_id:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_IDENTITY_MISMATCH",
            f"Data_analysis record identity does not match requested Artifact {artifact_id}",
        )
    schema_version = _require_text(record, "schema_version", artifact_id)
    sha256 = _require_text(record, "sha256", artifact_id).lower()
    if not _SHA256.fullmatch(sha256):
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_RECORD_SHA_INVALID",
            f"Artifact {artifact_id} record contains an invalid SHA-256",
        )
    size_bytes = record.get("size_bytes")
    if type(size_bytes) is not int or size_bytes < 0:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_RECORD_SIZE_INVALID",
            f"Artifact {artifact_id} record contains an invalid size_bytes",
        )
    format_id = _require_text(record, "format_id", artifact_id)
    source_class = _require_text(record, "source_class", artifact_id)

    parents = record.get("parent_artifact_ids")
    derived_parents = record.get("derived_from_artifact_ids")
    if parents is None:
        parents = derived_parents if derived_parents is not None else []
    elif derived_parents is not None and list(parents) != list(derived_parents):
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_PARENTAGE_CONFLICT",
            f"Artifact {artifact_id} parent_artifact_ids conflicts with derived_from_artifact_ids",
        )
    if not isinstance(parents, (list, tuple)) or any(
        not isinstance(item, str) or not item.strip() for item in parents
    ):
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_PARENTAGE_INVALID",
            f"Artifact {artifact_id} contains invalid parent Artifact IDs",
        )
    parent_ids = tuple(parents)
    if len(set(parent_ids)) != len(parent_ids):
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_PARENTAGE_INVALID",
            f"Artifact {artifact_id} contains duplicate parent Artifact IDs",
        )
    return schema_version, sha256, size_bytes, format_id, source_class, parent_ids


def _safe_relative(value: Any, *, label: str, artifact_id: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_LOCATOR_INVALID",
            f"Artifact {artifact_id} has an invalid {label}",
        )
    parts = value.split("/")
    if value.startswith("/") or any(part in {"", ".", ".."} for part in parts):
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_LOCATOR_INVALID",
            f"Artifact {artifact_id} has an unsafe {label}",
        )
    return PurePosixPath(value)


def _locator_evidence(
    root: Path, record: Mapping[str, Any], resolved_path: Path, artifact_id: str
) -> dict[str, Any]:
    storage_mode = str(record.get("storage_mode") or "local_copy")
    if storage_mode == "external_managed_reference":
        reference = record.get("external_reference")
        if not isinstance(reference, Mapping):
            raise DataAnalysisArtifactVerificationError(
                "ARTIFACT_LOCATOR_INVALID",
                f"External Artifact {artifact_id} has no canonical external_reference",
            )
        if reference.get("read_only") is not True or reference.get("access_mode") not in _READ_ONLY_MODES:
            raise DataAnalysisArtifactVerificationError(
                "ARTIFACT_LOCATOR_NOT_READ_ONLY",
                f"External Artifact {artifact_id} is not explicitly read-only",
            )
        storage_root_value = reference.get("storage_root")
        if not isinstance(storage_root_value, str) or not storage_root_value.strip():
            raise DataAnalysisArtifactVerificationError(
                "ARTIFACT_LOCATOR_INVALID",
                f"External Artifact {artifact_id} has no configured storage_root",
            )
        relative = _safe_relative(
            reference.get("relative_path"), label="external relative_path", artifact_id=artifact_id
        )
        storage_root = Path(storage_root_value).expanduser().resolve(strict=True)
        try:
            actual_relative = resolved_path.relative_to(storage_root)
        except ValueError as exc:
            raise DataAnalysisArtifactVerificationError(
                "ARTIFACT_LOCATOR_ESCAPE",
                f"Resolved external Artifact {artifact_id} escapes its declared storage root",
            ) from exc
        if actual_relative.as_posix() != relative.as_posix():
            raise DataAnalysisArtifactVerificationError(
                "ARTIFACT_LOCATOR_MISMATCH",
                f"Resolved external Artifact {artifact_id} does not match its registered relative locator",
            )
        return {
            "storage_mode": storage_mode,
            "containment": "provider_declared_external_storage_root",
            "relative_path": relative.as_posix(),
            "read_only": True,
            "provider_symlink_checks": True,
        }

    candidate = record.get("stored_relative_path") or record.get("relative_path")
    relative = _safe_relative(
        candidate, label="stored_relative_path", artifact_id=artifact_id
    )
    try:
        actual_relative = resolved_path.relative_to(root)
    except ValueError as exc:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_LOCATOR_ESCAPE",
            f"Resolved Artifact {artifact_id} escapes the Data_analysis project root",
        ) from exc
    if actual_relative.as_posix() != relative.as_posix():
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_LOCATOR_MISMATCH",
            f"Resolved Artifact {artifact_id} does not match its canonical stored locator",
        )
    return {
        "storage_mode": storage_mode,
        "containment": "data_analysis_project_root",
        "relative_path": relative.as_posix(),
        "read_only": True,
        "provider_symlink_checks": True,
    }


def _hash_open_stream(open_artifact: Callable[..., Any], root: Path, artifact_id: str) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    try:
        with open_artifact(str(root), artifact_id) as stream:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                if not isinstance(chunk, (bytes, bytearray, memoryview)):
                    raise DataAnalysisArtifactVerificationError(
                        "ARTIFACT_BYTE_STREAM_INVALID",
                        "Data_analysis open_artifact() did not return a binary stream",
                    )
                digest.update(bytes(chunk))
                total += len(chunk)
    except DataAnalysisArtifactVerificationError:
        raise
    except FileNotFoundError as exc:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_NOT_FOUND", f"Artifact {artifact_id} bytes could not be opened: {exc}"
        ) from exc
    except Exception as exc:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_BYTE_READ_FAILED",
            f"Data_analysis could not verify original bytes for Artifact {artifact_id}: {type(exc).__name__}: {exc}",
        ) from exc
    return digest.hexdigest(), total


def read_data_analysis_artifact(
    artifact_id: str,
    *,
    project_root: str | Path,
    api: Any | None = None,
    expected_sha256: str | None = None,
    expected_size_bytes: int | None = None,
    expected_format_id: str | None = None,
    expected_source_class: str | None = None,
    expected_parent_artifact_ids: tuple[str, ...] | list[str] | None = None,
) -> DataAnalysisArtifactReadBack:
    """Resolve and verify one Artifact using only Data_analysis public APIs.

    Required Provider callables:
      - load_artifact_record(project_root, artifact_id)
      - resolve_artifact_path(project_root, artifact_id)
      - open_artifact(project_root, artifact_id) -> read-only binary context manager

    No private registry file, database, or caller-provided path is read as a fallback.
    """
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        raise ContractError("artifact_id must be a non-empty string")

    if api is None:
        from .real_adapters import load_data_analysis_api
        api = load_data_analysis_api()

    read_record = getattr(api, "read_artifact_record", None)
    if not callable(read_record):
        read_record = getattr(api, "load_artifact_record", None)
    resolve_path = getattr(api, "resolve_artifact_path", None)
    open_artifact = getattr(api, "open_artifact", None)
    missing = tuple(
        name for name, function in (
            ("load_artifact_record/read_artifact_record", read_record),
            ("resolve_artifact_path", resolve_path),
            ("open_artifact", open_artifact),
        )
        if not callable(function)
    )
    if missing:
        raise DataAnalysisArtifactCapabilityError(missing)

    try:
        root = Path(project_root).expanduser().resolve(strict=True)
    except Exception as exc:
        raise DataAnalysisArtifactVerificationError(
            "DATA_ANALYSIS_PROJECT_ROOT_INVALID",
            f"Data_analysis project_root cannot be resolved: {exc}",
        ) from exc
    if not root.is_dir():
        raise DataAnalysisArtifactVerificationError(
            "DATA_ANALYSIS_PROJECT_ROOT_INVALID",
            "Data_analysis project_root must be an existing directory",
        )

    try:
        record_value = read_record(str(root), artifact_id)
    except FileNotFoundError as exc:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_NOT_FOUND", f"Unknown Data_analysis Artifact ID: {artifact_id}"
        ) from exc
    except Exception as exc:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_RECORD_READ_FAILED",
            f"Data_analysis canonical record lookup failed for {artifact_id}: {type(exc).__name__}: {exc}",
        ) from exc
    if not isinstance(record_value, Mapping):
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_RECORD_INVALID",
            f"Data_analysis record lookup for {artifact_id} did not return a mapping",
        )
    record = dict(record_value)
    schema_version, sha256, size_bytes, format_id, source_class, parent_ids = (
        _canonical_record_fields(record, artifact_id)
    )

    if expected_sha256 is not None and (
        not isinstance(expected_sha256, str)
        or not _SHA256.fullmatch(expected_sha256)
        or expected_sha256.lower() != sha256
    ):
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_EXPECTED_SHA_MISMATCH",
            f"Artifact {artifact_id} SHA-256 does not match the consumer's expected value",
        )
    if expected_size_bytes is not None and (
        type(expected_size_bytes) is not int or expected_size_bytes != size_bytes
    ):
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_EXPECTED_SIZE_MISMATCH",
            f"Artifact {artifact_id} size_bytes does not match the consumer's expected value",
        )
    if expected_format_id is not None and expected_format_id != format_id:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_EXPECTED_FORMAT_MISMATCH",
            f"Artifact {artifact_id} format_id does not match the consumer's expected value",
        )
    if expected_source_class is not None and expected_source_class != source_class:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_EXPECTED_SOURCE_CLASS_MISMATCH",
            f"Artifact {artifact_id} source_class does not match the consumer's expected value",
        )
    if expected_parent_artifact_ids is not None and tuple(expected_parent_artifact_ids) != parent_ids:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_EXPECTED_PARENTAGE_MISMATCH",
            f"Artifact {artifact_id} parent Artifact IDs do not match the consumer's expected lineage",
        )

    bytes_sha256, bytes_size = _hash_open_stream(open_artifact, root, artifact_id)
    if bytes_sha256 != sha256 or bytes_size != size_bytes:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_BYTES_CORRUPTED",
            f"Artifact {artifact_id} original bytes do not match canonical Registry SHA-256/size",
        )

    try:
        resolved_path = Path(resolve_path(str(root), artifact_id)).expanduser().resolve(strict=True)
    except FileNotFoundError as exc:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_NOT_FOUND", f"Artifact {artifact_id} resolved locator does not exist"
        ) from exc
    except Exception as exc:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_LOCATOR_INVALID",
            f"Data_analysis could not safely resolve Artifact {artifact_id}: {type(exc).__name__}: {exc}",
        ) from exc
    if not resolved_path.is_file():
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_LOCATOR_INVALID",
            f"Resolved Artifact {artifact_id} is not a regular file",
        )
    if resolved_path.stat().st_size != size_bytes:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_BYTES_CORRUPTED",
            f"Resolved Artifact {artifact_id} size differs from the canonical record",
        )
    locator = _locator_evidence(root, record, resolved_path, artifact_id)

    # Detect a record replacement during the independent bytes/locator read-back.
    try:
        record_after = read_record(str(root), artifact_id)
    except Exception as exc:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_RECORD_RECHECK_FAILED",
            f"Artifact {artifact_id} canonical record could not be re-read after byte verification: {exc}",
        ) from exc
    if not isinstance(record_after, Mapping) or dict(record_after) != record:
        raise DataAnalysisArtifactVerificationError(
            "ARTIFACT_RECORD_CHANGED",
            f"Artifact {artifact_id} canonical record changed during read-back",
        )

    return DataAnalysisArtifactReadBack(
        artifact_id=artifact_id,
        schema_version=schema_version,
        sha256=sha256,
        size_bytes=size_bytes,
        format_id=format_id,
        source_class=source_class,
        parent_artifact_ids=parent_ids,
        record=MappingProxyType(record),
        resolved_path=resolved_path,
        locator_evidence=MappingProxyType(locator),
        bytes_sha256=bytes_sha256,
        bytes_size=bytes_size,
        _project_root=root,
        _open_artifact=open_artifact,
    )
