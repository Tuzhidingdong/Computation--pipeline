"""Verified intake of an existing computational result into Data_analysis.

This module owns intake orchestration only. Data_analysis remains the sole
Artifact Registry, format/Reader registry, parser and analysis-operation owner.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import subprocess
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Iterator, Mapping

from .job_records import build_job_artifact_manifest
from .models import AnalysisRequest, ArtifactRef, ContractError, TaskStatus
from .real_adapters import RealDataAnalysisAdapter, load_data_analysis_api
from .runner import PipelineRunner, PipelineTaskManifest

RESULT_INTAKE_CONTRACT_ID = "pipeline-project-result-intake"
RESULT_INTAKE_CONTRACT_VERSION = "1.0.0"
EXPECTED_DATA_ANALYSIS_COMMIT = "f5328cff18fc73aed1ce2d774ddd1aac79ede344"
EXPECTED_DATA_ANALYSIS_TREE = "2a86d5a9b96227f28f8189c2312b170041618968"
COMPUTATIONAL_OUTPUT_SOURCE_CLASS = "computational_output"
READ_OPERATION_ID = "dft.artifact.read"
NORMALIZE_OPERATION_ID = "dft.normalized_result.package"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_FORMAT_ID = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_ARTIFACT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class _IntakeError(ValueError):
    def __init__(self, category: str, code: str, message: str):
        self.category = category
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class IntakeBlocker:
    code: str
    message: str
    action: str


@dataclass(frozen=True)
class ProjectResultIntakeRequest:
    """One existing Artifact ID or one original local result file."""

    project_root: str | Path
    artifact_id: str | None = None
    input_path: str | Path | None = None
    expected_sha256: str | None = None
    format_id: str | None = None
    source_type: str = COMPUTATIONAL_OUTPUT_SOURCE_CLASS
    project_id: str | None = None
    project_run_id: str | None = None
    task_id: str | None = None
    reader_id: str | None = None
    parameters: Mapping[str, Any] = field(default_factory=dict)
    question: str = "Read and preserve the provenance of this existing computational result."
    job_context: Mapping[str, Any] | None = None
    engine_name: str | None = None

    def __post_init__(self) -> None:
        if bool(self.artifact_id) == bool(self.input_path):
            raise ContractError("provide exactly one of artifact_id or input_path")
        if self.artifact_id is not None and not _ARTIFACT_ID.fullmatch(self.artifact_id):
            raise ContractError("artifact_id must be a safe Data_analysis Artifact ID")
        if self.expected_sha256 is not None:
            digest = str(self.expected_sha256).lower()
            if not _SHA256.fullmatch(digest):
                raise ContractError("expected_sha256 must be a 64-character SHA-256")
            object.__setattr__(self, "expected_sha256", digest)
        if self.format_id is not None and not _FORMAT_ID.fullmatch(self.format_id):
            raise ContractError("format_id is malformed")
        if self.source_type != COMPUTATIONAL_OUTPUT_SOURCE_CLASS:
            raise ContractError("result intake requires the declared source type 'computational_output'")
        for name in ("project_id", "project_run_id", "task_id", "reader_id"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ContractError(f"{name} must be a non-empty string when supplied")
        if self.engine_name is not None and not isinstance(self.engine_name, str):
            raise ContractError("engine_name must be a string when supplied")
        if not isinstance(self.parameters, Mapping):
            raise ContractError("parameters must be a mapping")
        if self.job_context is not None and not isinstance(self.job_context, Mapping):
            raise ContractError("job_context must be an object")


def _result_provenance_context(
    request: ProjectResultIntakeRequest,
    *additional_sources: Any,
) -> dict[str, Any]:
    """Carry only explicit project/scientific identity into derived Artifact provenance."""
    sources: list[Mapping[str, Any]] = []
    roots: list[Any] = [request.parameters, request.job_context, *additional_sources]
    for value in roots:
        if isinstance(value, Mapping):
            sources.append(value)
            provenance = value.get("provenance")
            if isinstance(provenance, Mapping):
                sources.append(provenance)
            for key in (
                "input", "structure", "prepared_input_handoff",
                "user_supplied_input_handoff", "calculation_plan",
            ):
                nested = value.get(key)
                if isinstance(nested, Mapping):
                    sources.append(nested)

    context: dict[str, Any] = {}
    if request.project_id:
        context["project_id"] = request.project_id
    if request.project_run_id:
        context["project_run_id"] = request.project_run_id
    if request.task_id:
        context["task_id"] = request.task_id
    if request.engine_name is not None:
        context["engine_name"] = request.engine_name.strip().casefold()
    for key in ("calculation_family", "calculation_family_evidence"):
        for source in sources:
            candidate = source.get(key)
            if candidate is not None:
                context[key] = candidate
                break

    input_sha: Any = None
    for source in sources:
        for key in ("input_structure_sha256", "structure_sha256", "geometry_sha256"):
            candidate = source.get(key)
            if isinstance(candidate, str) and _SHA256.fullmatch(candidate.lower()):
                input_sha = candidate.lower()
                break
        if input_sha is not None:
            break
    if input_sha is None:
        # A generic sha256 is meaningful only inside an explicitly named input
        # or structure object. Never use the result/deck Artifact's own digest.
        for root in roots:
            if not isinstance(root, Mapping):
                continue
            for key in ("input", "structure"):
                nested = root.get(key)
                if isinstance(nested, Mapping):
                    candidate = nested.get("input_structure_sha256") or nested.get("sha256")
                    if isinstance(candidate, str) and _SHA256.fullmatch(candidate.lower()):
                        input_sha = candidate.lower()
                        break
            if input_sha is not None:
                break
    if input_sha is not None:
        context["input_structure_sha256"] = input_sha

    for source in sources:
        method = (
            source.get("method_parameters")
            or source.get("method_summary")
            or source.get("method_fingerprint")
        )
        if not isinstance(method, Mapping):
            method = source.get("method")
        if isinstance(method, Mapping) and method:
            context["method_parameters"] = dict(method)
            break

    for key in (
        "task_id", "operation", "calculation_type", "charge", "multiplicity",
        "qc_passed", "quality_control_passed", "converged",
        "geometry_converged", "workflow_run_id", "subtask_result_id",
        "output_kind",
    ):
        if key == "task_id" and context.get("task_id"):
            continue
        for source in sources:
            if source.get(key) is not None:
                context[key] = source[key]
                break
    if "operation" not in context and context.get("calculation_type") is not None:
        context["operation"] = context["calculation_type"]
    return context


@dataclass(frozen=True)
class ProjectResultIntakeReceipt:
    schema_version: str
    status: str
    source_type: str
    file_format: str | None
    original_sha256: str | None
    original_size_bytes: int | None
    artifact: ArtifactRef | None
    read_back: Mapping[str, Any]
    project_id: str | None
    project_run_id: str | None
    analysis_request_id: str | None
    analysis_response_id: str | None
    analysis_result: Mapping[str, Any]
    blockers: tuple[IntakeBlocker, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "status": self.status,
            "source_type": self.source_type,
            "file_format": self.file_format,
            "original_sha256": self.original_sha256,
            "original_size_bytes": self.original_size_bytes,
            "artifact": asdict(self.artifact) if self.artifact is not None else None,
            "read_back": dict(self.read_back),
            "project_id": self.project_id,
            "project_run_id": self.project_run_id,
            "analysis_request_id": self.analysis_request_id,
            "analysis_response_id": self.analysis_response_id,
            "analysis_result": dict(self.analysis_result),
            "blockers": [asdict(item) for item in self.blockers],
            "warnings": list(self.warnings),
        }


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256_file(path: Path) -> tuple[str, int]:
    before = path.stat()
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    after = path.stat()
    if (
        before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
        or size != after.st_size
    ):
        raise _IntakeError("input", "SOURCE_CHANGED_DURING_READ", "source file changed while its bytes were being hashed")
    return digest.hexdigest(), size


def _safe_local_source(value: str | Path) -> tuple[Path, str, int]:
    lexical = Path(os.path.abspath(Path(value).expanduser()))
    for candidate in (lexical, *lexical.parents):
        if candidate.is_symlink():
            raise _IntakeError("input", "SOURCE_SYMLINK_REJECTED", "source path contains a symlink component")
    try:
        source = lexical.resolve(strict=True)
    except OSError as exc:
        raise _IntakeError("input", "SOURCE_NOT_FOUND", f"source file cannot be resolved: {type(exc).__name__}") from exc
    if not source.is_file():
        raise _IntakeError("input", "SOURCE_NOT_REGULAR_FILE", "source path must identify one regular file")
    digest, size = _sha256_file(source)
    return source, digest, size


def _path_inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _safe_record_locator(root: Path, record: Mapping[str, Any], artifact_id: str) -> tuple[Path, str, Path]:
    storage_mode = record.get("storage_mode")
    if storage_mode == "external_managed_reference":
        reference = record.get("external_reference")
        if not isinstance(reference, Mapping):
            raise _IntakeError("input", "ARTIFACT_LOCATOR_INVALID", f"external Artifact {artifact_id} has no external_reference")
        access_mode = reference.get("access_mode")
        if reference.get("read_only") is not True or access_mode not in {
            "read_only", "read-only", "readonly", "ro", "r", "read",
        }:
            raise _IntakeError("input", "ARTIFACT_EXTERNAL_REFERENCE_NOT_READ_ONLY", f"external Artifact {artifact_id} is not explicitly read-only")
        storage_root_value = reference.get("storage_root")
        relative = reference.get("relative_path")
        if not isinstance(storage_root_value, str) or not storage_root_value.strip():
            raise _IntakeError("input", "ARTIFACT_LOCATOR_INVALID", f"external Artifact {artifact_id} has no storage_root")
        try:
            containment_root = Path(storage_root_value).expanduser().resolve(strict=True)
        except OSError as exc:
            raise _IntakeError("environment", "ARTIFACT_EXTERNAL_STORAGE_UNAVAILABLE", f"external Artifact storage is unavailable: {type(exc).__name__}") from exc
    else:
        relative = record.get("stored_relative_path") or record.get("relative_path")
        containment_root = root
    if not isinstance(relative, str) or not relative.strip() or "\\" in relative or "\x00" in relative:
        raise _IntakeError("input", "ARTIFACT_LOCATOR_INVALID", f"Artifact {artifact_id} has no safe relative locator")
    windows = PureWindowsPath(relative)
    parsed = PurePosixPath(relative)
    if parsed.is_absolute() or windows.is_absolute() or windows.drive or any(
        part in {"", ".", ".."} for part in parsed.parts
    ):
        raise _IntakeError("input", "ARTIFACT_LOCATOR_INVALID", f"Artifact {artifact_id} locator escapes its configured storage root")
    lexical = containment_root.joinpath(*parsed.parts)
    if not _path_inside(lexical, containment_root):
        raise _IntakeError("input", "ARTIFACT_LOCATOR_INVALID", f"Artifact {artifact_id} locator escapes its configured storage root")
    current = containment_root
    for part in parsed.parts:
        current = current / part
        if current.is_symlink():
            raise _IntakeError("input", "ARTIFACT_SYMLINK_REJECTED", f"Artifact {artifact_id} locator contains a symlink")
    return lexical.resolve(strict=True), parsed.as_posix(), containment_root


def _verify_artifact(
    api: Any,
    root: Path,
    artifact_id: str,
    *,
    expected_sha256: str | None = None,
    expected_format_id: str | None = None,
    expected_source_type: str | None = COMPUTATIONAL_OUTPUT_SOURCE_CLASS,
    expected_project_id: str | None = None,
    expected_project_run_id: str | None = None,
    manifest_member: Mapping[str, Any] | None = None,
) -> tuple[ArtifactRef, dict[str, Any], dict[str, Any]]:
    load_record = getattr(api, "load_artifact_record", None)
    resolve = getattr(api, "resolve_artifact_path", None)
    if not callable(load_record) or not callable(resolve):
        raise _IntakeError(
            "capability", "OFFICIAL_ARTIFACT_READBACK_UNAVAILABLE",
            "Data_analysis must expose load_artifact_record() and resolve_artifact_path(); no local registry fallback is allowed",
        )
    try:
        raw_record = load_record(str(root), artifact_id)
    except Exception as exc:
        raise _IntakeError("input", "ARTIFACT_RECORD_UNAVAILABLE", f"official Artifact record lookup failed: {type(exc).__name__}: {exc}") from exc
    if not isinstance(raw_record, Mapping):
        raise _IntakeError("input", "ARTIFACT_RECORD_INVALID", "official Artifact record is not an object")
    record = dict(raw_record)
    if record.get("artifact_id") != artifact_id:
        raise _IntakeError("input", "ARTIFACT_ID_MISMATCH", "official Artifact record ID does not match the requested ID")
    if record.get("schema_version") != "1.0.0":
        raise _IntakeError("input", "ARTIFACT_SCHEMA_UNSUPPORTED", "Artifact record schema is missing or unsupported")

    source_type = record.get("source_class")
    if expected_source_type is not None and source_type != expected_source_type:
        raise _IntakeError(
            "input", "ARTIFACT_SOURCE_TYPE_MISMATCH",
            f"Artifact source_class {source_type!r} does not match declared source type {expected_source_type!r}",
        )
    digest = str(record.get("sha256") or "").lower()
    if not _SHA256.fullmatch(digest):
        raise _IntakeError("input", "ARTIFACT_SHA_INVALID", "official Artifact record has an invalid SHA-256")
    if expected_sha256 is not None and digest != expected_sha256.lower():
        raise _IntakeError("input", "ARTIFACT_SHA_MISMATCH", "official Artifact SHA-256 differs from the expected source SHA-256")
    size = record.get("size_bytes")
    if type(size) is not int or size < 0:
        raise _IntakeError("input", "ARTIFACT_SIZE_INVALID", "official Artifact record has an invalid size_bytes")
    format_id = record.get("format_id")
    if not isinstance(format_id, str) or not _FORMAT_ID.fullmatch(format_id) or format_id.casefold() == "unknown":
        raise _IntakeError("input", "ARTIFACT_FORMAT_UNRECOGNIZED", "official Artifact record does not declare a recognized format_id")
    detection = record.get("format")
    if (
        not isinstance(detection, Mapping)
        or detection.get("format_id") != format_id
        or str(detection.get("confidence") or "").casefold() in {"", "unknown", "ambiguous"}
    ):
        raise _IntakeError("input", "ARTIFACT_FORMAT_UNRECOGNIZED", "Data_analysis has not supplied a recognized, canonical format detection for this Artifact")
    if expected_format_id is not None and format_id != expected_format_id:
        raise _IntakeError("input", "ARTIFACT_FORMAT_MISMATCH", f"registered format {format_id!r} differs from declared format {expected_format_id!r}")

    stored_path, relative_locator, containment_root = _safe_record_locator(root, record, artifact_id)
    try:
        resolved = Path(resolve(str(root), artifact_id)).expanduser().resolve(strict=True)
    except Exception as exc:
        raise _IntakeError("input", "ARTIFACT_RESOLUTION_FAILED", f"official Artifact byte resolution failed: {type(exc).__name__}: {exc}") from exc
    if not _path_inside(resolved, containment_root):
        raise _IntakeError("input", "ARTIFACT_LOCATOR_OUTSIDE_PROJECT", "official resolver returned a path outside the Artifact's configured storage root")
    if resolved != stored_path or not resolved.is_file():
        raise _IntakeError("input", "ARTIFACT_LOCATOR_MISMATCH", "official resolver path differs from the canonical Artifact locator")
    try:
        actual_sha, actual_size = _sha256_file(resolved)
    except _IntakeError:
        raise
    except Exception as exc:
        raise _IntakeError("input", "ARTIFACT_BYTES_UNREADABLE", f"cannot independently read Artifact bytes: {type(exc).__name__}: {exc}") from exc
    if actual_sha != digest or actual_size != size:
        raise _IntakeError("input", "ARTIFACT_BYTES_MISMATCH", "independently read Artifact bytes differ from the canonical SHA-256 or size")
    provenance_scope = record.get("provenance") if isinstance(record.get("provenance"), Mapping) else {}
    for scope_field, expected_scope in (
        ("project_id", expected_project_id),
        ("project_run_id", expected_project_run_id),
    ):
        registered_scope = record.get(scope_field, provenance_scope.get(scope_field))
        if expected_scope is not None and registered_scope is not None and registered_scope != expected_scope:
            raise _IntakeError("input", "CROSS_RUN_ARTIFACT_REFERENCE", f"Artifact {artifact_id} is registered to a different {scope_field}")
    if manifest_member is not None:
        if manifest_member.get("sha256") != digest or manifest_member.get("size_bytes") != size:
            raise _IntakeError("input", "JOB_MANIFEST_ARTIFACT_MISMATCH", f"Artifact {artifact_id} SHA/size differs from its same-Job manifest")
        if manifest_member.get("format_id") != format_id:
            raise _IntakeError("input", "JOB_MANIFEST_FORMAT_MISMATCH", f"Artifact {artifact_id} format differs from its same-Job manifest")
        parents = record.get("parent_artifact_ids") or []
        if not isinstance(parents, list) or any(not isinstance(item, str) or not item.strip() for item in parents):
            raise _IntakeError("input", "ARTIFACT_PARENTAGE_INVALID", f"Artifact {artifact_id} has malformed parentage")
        if sorted(parents) != sorted(manifest_member.get("parent_artifact_ids") or []):
            raise _IntakeError("input", "JOB_MANIFEST_PARENT_MISMATCH", f"Artifact {artifact_id} parentage differs from its same-Job manifest")
        registered_job = record.get("job_reference")
        provenance = record.get("provenance")
        if registered_job is None and isinstance(provenance, Mapping):
            registered_job = provenance.get("job_reference")
        if registered_job is not None and registered_job != manifest_member.get("job_reference"):
            raise _IntakeError("input", "CROSS_JOB_ARTIFACT", f"Artifact {artifact_id} is registered against a different Job")
        role = record.get("semantic_role")
        legacy_role = record.get("role") or record.get("artifact_role")
        if role is not None and role != manifest_member.get("role"):
            raise _IntakeError("input", "JOB_MANIFEST_ROLE_MISMATCH", f"Artifact {artifact_id} semantic role differs from its manifest")
        if role is None and legacy_role in {"input", "output"} and legacy_role != manifest_member.get("direction"):
            raise _IntakeError("input", "JOB_MANIFEST_DIRECTION_MISMATCH", f"Artifact {artifact_id} direction differs from its manifest")
        if record.get("direction") is not None and record.get("direction") != manifest_member.get("direction"):
            raise _IntakeError("input", "JOB_MANIFEST_DIRECTION_MISMATCH", f"Artifact {artifact_id} direction differs from its manifest")

    parent_ids = record.get("parent_artifact_ids") or []
    if not isinstance(parent_ids, list) or any(not isinstance(item, str) or not item.strip() for item in parent_ids):
        raise _IntakeError("input", "ARTIFACT_PARENTAGE_INVALID", "Artifact parent_artifact_ids must be a list of non-empty IDs")
    if len(parent_ids) != len(set(parent_ids)):
        raise _IntakeError("input", "ARTIFACT_PARENTAGE_INVALID", "Artifact parent_artifact_ids contains duplicates")
    artifact = ArtifactRef(
        artifact_id=artifact_id,
        sha256=digest,
        format_id=format_id,
        uri=resolved.as_uri(),
        storage_mode=str(record.get("storage_mode") or "project"),
        source_system="Data_analysis",
        size_bytes=size,
        parent_artifact_ids=tuple(parent_ids),
    )
    verified = {
        "verified": True,
        "artifact_id": artifact_id,
        "sha256": digest,
        "size_bytes": size,
        "format_id": format_id,
        "source_type": source_type,
        "locator": {"storage_mode": record.get("storage_mode"), "stored_relative_path": relative_locator},
        "independent_readback": True,
    }
    return artifact, record, verified


def _provider_checkout_root(api: Any) -> Path:
    function = getattr(api, "register_inputs", None)
    try:
        source = inspect.getsourcefile(function) if callable(function) else None
    except (TypeError, OSError):
        source = None
    if not source:
        raise _IntakeError("environment", "DATA_ANALYSIS_PIN_UNVERIFIABLE", "cannot identify the loaded Data_analysis public API source")
    source_path = Path(source).resolve()
    for candidate in source_path.parents:
        if (candidate / ".git").exists() or (candidate / ".git").is_file():
            root = candidate.resolve()
            try:
                relative_source = source_path.relative_to(root)
            except ValueError as exc:
                raise _IntakeError("environment", "DATA_ANALYSIS_PIN_UNVERIFIABLE", "loaded Data_analysis source escapes its Git checkout") from exc
            if relative_source.parts[:2] != ("src", "data_analysis"):
                raise _IntakeError("environment", "DATA_ANALYSIS_PIN_UNVERIFIABLE", "loaded Data_analysis API source is not inside src/data_analysis")
            return root
    raise _IntakeError("environment", "DATA_ANALYSIS_PIN_UNVERIFIABLE", "loaded Data_analysis source is not inside a Git checkout")


def _verify_provider_pin(api: Any) -> None:
    root = _provider_checkout_root(api)
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _IntakeError("environment", "DATA_ANALYSIS_PIN_UNVERIFIABLE", f"cannot verify the Data_analysis checkout: {type(exc).__name__}") from exc
    actual_commit = result.stdout.strip().lower()
    try:
        tree_result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD^{tree}"],
            capture_output=True, text=True, check=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _IntakeError("environment", "DATA_ANALYSIS_PIN_UNVERIFIABLE", f"cannot verify the Data_analysis checkout tree: {type(exc).__name__}") from exc
    actual_tree = tree_result.stdout.strip().lower()
    if actual_commit == EXPECTED_DATA_ANALYSIS_COMMIT:
        if actual_tree != EXPECTED_DATA_ANALYSIS_TREE:
            raise _IntakeError(
                "environment", "DATA_ANALYSIS_PIN_MISMATCH",
                f"Data_analysis pinned commit has unexpected tree: expected {EXPECTED_DATA_ANALYSIS_TREE}, found {actual_tree!r}",
            )
    elif actual_tree != EXPECTED_DATA_ANALYSIS_TREE:
        raise _IntakeError(
            "environment", "DATA_ANALYSIS_PIN_MISMATCH",
            f"Data_analysis checkout must match commit {EXPECTED_DATA_ANALYSIS_COMMIT} or exact tree {EXPECTED_DATA_ANALYSIS_TREE}; found commit {actual_commit!r} and tree {actual_tree!r}",
        )
    try:
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True, text=True, check=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _IntakeError("environment", "DATA_ANALYSIS_PIN_UNVERIFIABLE", f"cannot verify the Data_analysis checkout cleanliness: {type(exc).__name__}") from exc
    if status.stdout.strip():
        raise _IntakeError("environment", "DATA_ANALYSIS_PIN_DIRTY", "Data_analysis checkout has uncommitted files; restore the verified pinned tree before intake")


@contextmanager
def _intake_lock(root: Path) -> Iterator[None]:
    """Serialize the idempotency lookup/register sequence on Windows and POSIX."""
    lock_path = root / ".pipeline-project-result-intake.lock"
    with lock_path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _idempotency_marker(
    *,
    source_sha256: str,
    source_type: str,
    format_id: str | None,
    project_id: str | None,
    project_run_id: str | None,
) -> str:
    scope = {
        "contract_id": RESULT_INTAKE_CONTRACT_ID,
        "contract_version": RESULT_INTAKE_CONTRACT_VERSION,
        "source_sha256": source_sha256,
        "source_type": source_type,
        "format_id": format_id or "provider-detected",
        "project_id": project_id,
        "project_run_id": project_run_id,
    }
    fingerprint = hashlib.sha256(_canonical_json(scope).encode("utf-8")).hexdigest()
    return f"{RESULT_INTAKE_CONTRACT_ID}/{RESULT_INTAKE_CONTRACT_VERSION};key={fingerprint}"


def _find_idempotent_artifact(api: Any, root: Path, marker: str) -> str | None:
    artifact_dir = root / "registry" / "artifacts"
    if not artifact_dir.exists():
        return None
    if artifact_dir.is_symlink() or not artifact_dir.is_dir():
        raise _IntakeError("input", "ARTIFACT_REGISTRY_PATH_INVALID", "Data_analysis Artifact registry directory is unsafe")
    matches: list[str] = []
    for record_path in sorted(artifact_dir.glob("*.json")):
        artifact_id = record_path.stem
        if not _ARTIFACT_ID.fullmatch(artifact_id):
            raise _IntakeError("input", "ARTIFACT_REGISTRY_ENTRY_INVALID", "Artifact registry contains an unsafe record name")
        try:
            record = api.load_artifact_record(str(root), artifact_id)
        except Exception as exc:
            raise _IntakeError("input", "ARTIFACT_REGISTRY_READ_FAILED", f"official Artifact read-back failed during idempotency lookup: {type(exc).__name__}: {exc}") from exc
        if isinstance(record, Mapping) and record.get("received_from") == marker:
            matches.append(artifact_id)
    if len(matches) > 1:
        raise _IntakeError("input", "IDEMPOTENCY_CONFLICT", "multiple canonical Artifacts match the same result-intake identity")
    return matches[0] if matches else None


def _ensure_capabilities(api: Any, format_id: str, reader_id: str | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    required = (
        "list_dft_readers", "list_dft_operations", "get_dft_operation",
        "read_dft_file", "register_derived_artifact",
        "create_dft_analysis_run_from_project", "run_dft_operation",
        "build_evidence_package",
    )
    missing = [name for name in required if not callable(getattr(api, name, None))]
    if missing:
        raise _IntakeError("capability", "DATA_ANALYSIS_CAPABILITY_API_MISSING", "Data_analysis capability API is unavailable: " + ", ".join(missing))
    operations = api.list_dft_operations()
    if not isinstance(operations, list):
        raise _IntakeError("capability", "DATA_ANALYSIS_OPERATION_REGISTRY_INVALID", "Data_analysis operation registry is not a list")
    by_id = {
        str(item.get("operation_id")): dict(item)
        for item in operations if isinstance(item, Mapping) and item.get("operation_id")
    }
    selected_operations = {}
    for operation_id in (READ_OPERATION_ID, NORMALIZE_OPERATION_ID):
        descriptor = api.get_dft_operation(operation_id)
        if not isinstance(descriptor, Mapping) or descriptor.get("status") != "implemented" or operation_id not in by_id:
            raise _IntakeError("capability", "ANALYSIS_OPERATION_UNAVAILABLE", f"registered Data_analysis operation {operation_id!r} is missing or not implemented")
        if descriptor.get("operation_version") != by_id[operation_id].get("operation_version"):
            raise _IntakeError("capability", "ANALYSIS_OPERATION_REGISTRY_MISMATCH", f"Data_analysis operation {operation_id!r} has inconsistent registry descriptors")
        selected_operations[operation_id] = dict(descriptor)
    reader_catalogue = api.list_dft_readers(format_id)
    if not isinstance(reader_catalogue, list):
        raise _IntakeError("capability", "DATA_ANALYSIS_READER_REGISTRY_INVALID", "Data_analysis reader catalogue is not a list")
    candidates = [
        dict(item) for item in reader_catalogue
        if isinstance(item, Mapping) and item.get("format_id") == format_id
    ]
    if reader_id is not None:
        candidates = [item for item in candidates if item.get("reader_id") == reader_id]
    if not candidates:
        raise _IntakeError("capability", "NO_REGISTERED_READER", f"Data_analysis has no registered Reader for format {format_id!r}" + (f" and reader {reader_id!r}" if reader_id else ""))
    available = [item for item in candidates if item.get("available") is True]
    if not available:
        reasons = "; ".join(str(item.get("availability_reason") or item.get("registered_status") or "unavailable") for item in candidates)
        raise _IntakeError("capability", "READER_UNAVAILABLE", f"input Artifact is valid, but no Reader for {format_id!r} is currently available: {reasons}")
    return candidates, selected_operations




_SUPPORTED_RESULT_ENGINES = {"cp2k", "orca", "lammps"}


def _validate_engine_format(engine_name: str, format_id: Any) -> None:
    if not isinstance(format_id, str) or not format_id.strip():
        raise _IntakeError("input", "ENGINE_FORMAT_REQUIRED", f"{engine_name.upper()} result intake requires a declared, engine-specific format_id")
    if not format_id.casefold().startswith(engine_name + "_"):
        raise _IntakeError("input", "ENGINE_FORMAT_MISMATCH", f"declared engine_name {engine_name!r} does not match result format_id {format_id!r}")


def _declared_engine_name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _IntakeError(
            "input", "ENGINE_NAME_REQUIRED",
            "result intake requires an explicit engine_name: cp2k, orca or lammps; no CP2K fallback is permitted",
        )
    normalized = value.strip().casefold()
    if normalized not in _SUPPORTED_RESULT_ENGINES:
        raise _IntakeError(
            "input", "ENGINE_NAME_UNSUPPORTED",
            f"unsupported engine_name {value!r}; supported engines are cp2k, orca and lammps",
        )
    return normalized


def _report_json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _report_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_report_json_value(item) for item in value]
    return value


def _engine_report_outcome(
    api: Any,
    root: Path,
    request: ProjectResultIntakeRequest,
    artifact: ArtifactRef,
    record: Mapping[str, Any],
    engine_name: str,
    analysis_task_id: str,
) -> tuple[dict[str, Any], str, tuple[IntakeBlocker, ...]]:
    """Parse a verified ORCA/LAMMPS output without routing it through the CP2K DFT reader."""
    if request.job_context is not None:
        raise _IntakeError(
            "capability", "ENGINE_JOB_CONTEXT_ANALYSIS_UNAVAILABLE",
            f"{engine_name.upper()} result reporting requires a dedicated persisted-job dispatcher; "
            "the CP2K job-analysis route is intentionally not used as a fallback",
        )
    try:
        source_path, _, _ = _safe_record_locator(root, record, artifact.artifact_id)
        resolved_path = Path(api.resolve_artifact_path(str(root), artifact.artifact_id)).expanduser().resolve(strict=True)
    except _IntakeError:
        raise
    except Exception as exc:
        raise _IntakeError("input", "ENGINE_OUTPUT_RESOLUTION_FAILED", f"cannot resolve verified engine output: {type(exc).__name__}: {exc}") from exc
    if resolved_path != source_path or not resolved_path.is_file():
        raise _IntakeError("input", "ENGINE_OUTPUT_LOCATOR_MISMATCH", "engine report parser locator differs from the verified Artifact locator")
    try:
        raw_bytes = resolved_path.read_bytes()
        observed = hashlib.sha256(raw_bytes).hexdigest()
        if observed != artifact.sha256 or len(raw_bytes) != artifact.size_bytes:
            raise _IntakeError("input", "ENGINE_OUTPUT_SHA_MISMATCH", "engine output bytes changed after Artifact verification")
        output_text = raw_bytes.decode("utf-8-sig")
    except _IntakeError:
        raise
    except (OSError, UnicodeError) as exc:
        raise _IntakeError("input", "ENGINE_OUTPUT_UNREADABLE", f"engine output is not readable UTF-8 text: {type(exc).__name__}: {exc}") from exc

    parameters = dict(request.parameters)
    input_text = parameters.get("engine_input_text", parameters.get("input_text", ""))
    if not isinstance(input_text, str):
        raise _IntakeError("input", "ENGINE_INPUT_TEXT_INVALID", "engine_input_text/input_text must be a string when supplied")
    operation = parameters.get("operation")
    try:
        if engine_name == "orca":
            from .orca_reporting import parse_orca_report
            report = parse_orca_report(
                output_text,
                input_text,
                operation=operation,
                job_id=(request.job_context or {}).get("scheduler_job_id") if isinstance(request.job_context, Mapping) else None,
                source_log_path=str(resolved_path),
            )
            engine_version = report.physics_core.geometry_health.get("orca_version")
            terminal_states = {
                "COMPLETED_CONVERGED": ("ANALYSIS_COMPLETED", ()),
                "COMPLETED_NOT_CONVERGED": (
                    "ANALYSIS_WARNING",
                    (IntakeBlocker(
                        "ENGINE_RESULT_NOT_CONVERGED",
                        "ORCA terminated normally but its reported convergence criteria were not all satisfied.",
                        "Review the ORCA convergence diagnostics before accepting this result.",
                    ),),
                ),
                "INCOMPLETE": (
                    "ANALYSIS_WARNING",
                    (IntakeBlocker(
                        "ENGINE_REPORT_INCOMPLETE",
                        "ORCA output does not contain a verified normal-termination marker.",
                        "Inspect the original ORCA output and resume or rerun only after diagnosing the incomplete job.",
                    ),),
                ),
                "FAILED": (
                    "ANALYSIS_FAILED",
                    (IntakeBlocker(
                        "ENGINE_REPORT_FAILED",
                        "ORCA runtime diagnostics indicate a terminal calculation failure.",
                        "Inspect the ORCA watchdog and SCF diagnostics before downstream use.",
                    ),),
                ),
            }
        elif engine_name == "lammps":
            from .lammps_reporting import parse_lammps_report
            report = parse_lammps_report(
                output_text,
                input_text,
                source_log_path=str(resolved_path),
            )
            engine_version = report.engine_version
            terminal_states = {
                "COMPLETED": ("ANALYSIS_COMPLETED", ()),
                "INCOMPLETE": (
                    "ANALYSIS_WARNING",
                    (IntakeBlocker(
                        "ENGINE_REPORT_INCOMPLETE",
                        "LAMMPS output does not contain a verified normal-termination footer.",
                        "Inspect the original LAMMPS log and scheduler exit evidence before downstream use.",
                    ),),
                ),
                "FAILED": (
                    "ANALYSIS_FAILED",
                    (IntakeBlocker(
                        "ENGINE_REPORT_FAILED",
                        "LAMMPS output contains a fatal ERROR or lost-atoms diagnostic.",
                        "Inspect the LAMMPS error lines and simulation stability before downstream use.",
                    ),),
                ),
            }
        else:
            raise _IntakeError("input", "ENGINE_DISPATCH_INVALID", f"no reporting adapter is registered for {engine_name!r}")
    except _IntakeError:
        raise
    except Exception as exc:
        raise _IntakeError(
            "input", "ENGINE_REPORT_PARSE_FAILED",
            f"{engine_name.upper()} structured report parsing failed: {type(exc).__name__}: {exc}",
        ) from exc

    report_state = str(getattr(report, "status", "UNKNOWN"))
    if report_state not in terminal_states:
        raise _IntakeError(
            "input", "ENGINE_REPORT_STATUS_UNRECOGNIZED",
            f"{engine_name.upper()} reporting adapter returned unsupported status {report_state!r}",
        )
    intake_status, blockers = terminal_states[report_state]
    report_payload = _report_json_value(asdict(report))
    alert_warnings = [
        str(getattr(alert, "message", "")).strip()
        for alert in (getattr(report, "alerts", None) or [])
        if str(getattr(alert, "message", "")).strip()
    ]
    summary = {
        "status": report_state,
        "engine_name": engine_name,
        "engine_version": engine_version,
        "converged": bool(getattr(report, "converged", False)),
        "completion_marker_seen": bool(getattr(report, "completion_marker_seen", False)),
        "report_parser": (
            "pipeline_contracts.orca_reporting.parse_orca_report"
            if engine_name == "orca"
            else "pipeline_contracts.lammps_reporting.parse_lammps_report"
        ),
        "analysis_request_id": analysis_task_id,
        "analysis_response_id": f"{engine_name}-report-{artifact.sha256[:16]}",
        "structured_report": report_payload,
        "warnings": alert_warnings,
        "analysis_mode": "engine_specific_reporting",
    }
    return summary, intake_status, blockers


def _analysis_summary(result: Any) -> dict[str, Any]:
    outcome = getattr(result, "analysis_outcome", None)
    if outcome is None:
        return {
            "status": getattr(getattr(result, "status", None), "value", str(getattr(result, "status", "unknown"))),
            "error": getattr(result, "error", None),
            "diagnostics": [],
        }
    raw_result = outcome.result if isinstance(getattr(outcome, "result", None), Mapping) else {}
    request_payload = raw_result.get("job_analysis_request") if isinstance(raw_result.get("job_analysis_request"), Mapping) else {}
    response_payload = raw_result.get("job_analysis_response") if isinstance(raw_result.get("job_analysis_response"), Mapping) else {}
    return {
        "status": getattr(outcome.status, "value", str(outcome.status)),
        "analysis_request_id": request_payload.get("request_id") or outcome.task_id,
        "analysis_response_id": response_payload.get("analysis_run_id") or outcome.analysis_run_id,
        "analysis_run_id": outcome.analysis_run_id,
        "output_artifact_ids": [item.artifact_id for item in outcome.output_artifacts],
        "evidence_ids": [item.evidence_id for item in outcome.evidence_refs],
        "qc_status": outcome.qc_status,
        "scientific_qc": (outcome.qc or {}).get("scientific_qc", "not_assessed"),
        "warnings": list(outcome.warnings),
        "error": outcome.error,
        "diagnostics": [
            {"code": item.code, "message": item.message, "severity": item.severity.value}
            for item in outcome.diagnostics
        ],
    }


def _classify_analysis(result: Any) -> tuple[str, tuple[IntakeBlocker, ...]]:
    status = getattr(result, "status", None)
    value = getattr(status, "value", str(status))
    summary = _analysis_summary(result)
    if value == TaskStatus.SUCCEEDED.value:
        return "ANALYSIS_COMPLETED", ()
    if value == TaskStatus.WARNING.value:
        warning = IntakeBlocker(
            "ANALYSIS_PARTIAL",
            "Reader/analysis completed with warnings; inspect the preserved AnalysisRun, QC and Evidence receipt.",
            "Review the analysis_result warnings before accepting downstream result delivery.",
        )
        return "ANALYSIS_WARNING", (warning,)
    diagnostics = summary.get("diagnostics") or []
    codes = {str(item.get("code", "")).upper() for item in diagnostics if isinstance(item, Mapping)}
    message = str(summary.get("error") or getattr(result, "error", None) or "Data_analysis did not complete")
    environment_codes = {
        "DATA_ANALYSIS_UNAVAILABLE",
        "DATA_ANALYSIS_DEPENDENCY_UNAVAILABLE",
        "OPTIONAL_DEPENDENCY_UNAVAILABLE",
        "DEPENDENCY_UNAVAILABLE",
    }
    if any(code in environment_codes or code.endswith("_DEPENDENCY_UNAVAILABLE") for code in codes):
        return "BLOCKED_ENVIRONMENT", (
            IntakeBlocker("DATA_ANALYSIS_ENVIRONMENT_UNAVAILABLE", message, "Restore the pinned Data_analysis runtime and retry."),
        )
    if any("UNAVAILABLE" in code or "CAPABILITY" in code for code in codes):
        return "BLOCKED_CAPABILITY", (
            IntakeBlocker("ANALYSIS_CAPABILITY_UNAVAILABLE", message, "Install or expose the registered Data_analysis Reader/Operation and retry."),
        )
    return "ANALYSIS_FAILED", (
        IntakeBlocker("DATA_ANALYSIS_ANALYSIS_FAILED", message, "Inspect the Data_analysis reader diagnostics; correct the source only when the evidence identifies a source defect."),
    )


class ProjectResultIntakeService:
    """Register/resolve one result and hand it to the existing Data_analysis path."""

    def __init__(
        self,
        *,
        api: Any | None = None,
        workflow_store: Any | None = None,
        allow_unpinned_api_for_tests: bool = False,
    ):
        self._injected_api = api
        self._workflow_store = workflow_store
        self._allow_unpinned_api_for_tests = allow_unpinned_api_for_tests

    def _load_api(self) -> Any:
        if self._injected_api is not None:
            api = self._injected_api
            if not self._allow_unpinned_api_for_tests:
                _verify_provider_pin(api)
        else:
            try:
                api = load_data_analysis_api()
            except Exception as exc:
                raise _IntakeError("environment", "DATA_ANALYSIS_API_UNAVAILABLE", f"{type(exc).__name__}: {exc}") from exc
            _verify_provider_pin(api)
        required = ("register_inputs", "load_artifact_record", "resolve_artifact_path")
        missing = [name for name in required if not callable(getattr(api, name, None))]
        if missing:
            raise _IntakeError("capability", "OFFICIAL_ARTIFACT_API_MISSING", "pinned Data_analysis public API is missing: " + ", ".join(missing))
        return api

    def _resolve_existing(self, api: Any, root: Path, request: ProjectResultIntakeRequest):
        artifact, record, read_back = _verify_artifact(
            api, root, str(request.artifact_id),
            expected_sha256=request.expected_sha256,
            expected_format_id=request.format_id,
            expected_source_type=request.source_type,
            expected_project_id=request.project_id,
            expected_project_run_id=request.project_run_id,
        )
        recorded_marker = record.get("received_from")
        marker_prefix = f"{RESULT_INTAKE_CONTRACT_ID}/{RESULT_INTAKE_CONTRACT_VERSION};key="
        if isinstance(recorded_marker, str) and recorded_marker.startswith(marker_prefix):
            expected_marker = _idempotency_marker(
                source_sha256=str(artifact.sha256),
                source_type=request.source_type,
                format_id=request.format_id,
                project_id=request.project_id,
                project_run_id=request.project_run_id,
            )
            if recorded_marker != expected_marker:
                raise _IntakeError(
                    "input", "ARTIFACT_INTAKE_SCOPE_MISMATCH",
                    "Artifact was previously imported under a different declared format or Project/Run scope",
                )
        return artifact, record, read_back

    def _register_local(self, api: Any, root: Path, request: ProjectResultIntakeRequest):
        source, original_sha, original_size = _safe_local_source(str(request.input_path))
        if request.expected_sha256 is not None and original_sha != request.expected_sha256:
            raise _IntakeError("input", "SOURCE_SHA_MISMATCH", "original source bytes differ from expected_sha256")
        marker = _idempotency_marker(
            source_sha256=original_sha,
            source_type=request.source_type,
            format_id=request.format_id,
            project_id=request.project_id,
            project_run_id=request.project_run_id,
        )
        with _intake_lock(root):
            artifact_id = _find_idempotent_artifact(api, root, marker)
            if artifact_id is None:
                try:
                    registration_provenance = _result_provenance_context(request)
                    manifest = api.register_inputs(
                        str(root), str(source),
                        source_class=request.source_type,
                        received_from=marker,
                        format_id=request.format_id,
                        project_id=request.project_id,
                        project_run_id=request.project_run_id,
                        task_id=request.task_id,
                        calculation_family=registration_provenance.get("calculation_family"),
                        metadata={
                            "project_result_intake": {
                                "contract_id": RESULT_INTAKE_CONTRACT_ID,
                                "contract_version": RESULT_INTAKE_CONTRACT_VERSION,
                                "source_type": request.source_type,
                                "engine_name": request.engine_name.strip().casefold() if request.engine_name else None,
                            }
                        },
                        provenance=registration_provenance,
                    )
                except Exception as exc:
                    raise _IntakeError("input", "ARTIFACT_REGISTRATION_FAILED", f"official Data_analysis input registration failed: {type(exc).__name__}: {exc}") from exc
                if not isinstance(manifest, Mapping):
                    raise _IntakeError("input", "ARTIFACT_REGISTRATION_RESPONSE_INVALID", "Data_analysis register_inputs() returned a non-object")
                ids = manifest.get("artifact_ids")
                if manifest.get("registered_count") != 1 or not isinstance(ids, list) or len(ids) != 1 or manifest.get("failures"):
                    raise _IntakeError("input", "ARTIFACT_REGISTRATION_INCOMPLETE", "Data_analysis did not register exactly one original result file")
                artifact_id = ids[0]
                if not isinstance(artifact_id, str) or not _ARTIFACT_ID.fullmatch(artifact_id):
                    raise _IntakeError("input", "ARTIFACT_REGISTRATION_RESPONSE_INVALID", "Data_analysis returned an invalid Artifact ID")
            after_sha, after_size = _sha256_file(source)
            if after_sha != original_sha or after_size != original_size:
                raise _IntakeError("input", "SOURCE_CHANGED_DURING_REGISTRATION", "original source changed during Data_analysis registration")
            artifact, record, read_back = _verify_artifact(
                api, root, artifact_id,
                expected_sha256=original_sha,
                expected_format_id=request.format_id,
                expected_source_type=request.source_type,
                expected_project_id=request.project_id,
                expected_project_run_id=request.project_run_id,
            )
            if record.get("received_from") != marker:
                raise _IntakeError("input", "ARTIFACT_INTAKE_SCOPE_MISMATCH", "registered Artifact does not retain this exact source/Project/Run idempotency scope")
            return artifact, record, read_back, original_sha, original_size

    def _run_standalone_analysis(
        self,
        api: Any,
        root: Path,
        request: ProjectResultIntakeRequest,
        artifact: ArtifactRef,
        analysis_task_id: str,
        *,
        artifact_record: Mapping[str, Any] | None = None,
    ):
        candidates, operations = _ensure_capabilities(api, str(artifact.format_id), request.reader_id)
        parameters = dict(request.parameters)
        parameters["format_id"] = artifact.format_id
        if request.reader_id:
            parameters["reader_id"] = request.reader_id
        parameters["project_result_intake"] = {
            "contract_id": RESULT_INTAKE_CONTRACT_ID,
            "contract_version": RESULT_INTAKE_CONTRACT_VERSION,
            "project_id": request.project_id,
            "project_run_id": request.project_run_id,
            "source_type": request.source_type,
        }
        structure_metadata = _result_provenance_context(request, artifact_record)
        structure_metadata.setdefault("output_kind", str(artifact.format_id or ""))
        metadata = {
            "question": request.question,
            "project_id": request.project_id,
            "project_run_id": request.project_run_id,
            "source_type": request.source_type,
            "analysis_job_context": "absent",
            **structure_metadata,
        }
        manifest = PipelineTaskManifest(
            task_id=analysis_task_id,
            project_root=root,
            input_artifact_ids=(artifact.artifact_id,),
            operation=READ_OPERATION_ID,
            parameters=parameters,
            input_artifact_hashes={artifact.artifact_id: str(artifact.sha256)},
            input_artifact_formats={artifact.artifact_id: str(artifact.format_id)},
            structure_metadata=structure_metadata,
            metadata=metadata,
        )
        adapter = RealDataAnalysisAdapter(root, api=api)
        result = PipelineRunner(data_analysis_adapter=adapter).run(manifest)
        return result, candidates, operations

    def _run_job_analysis(
        self,
        api: Any,
        root: Path,
        request: ProjectResultIntakeRequest,
        artifact: ArtifactRef,
        analysis_task_id: str,
        *,
        artifact_record: Mapping[str, Any] | None = None,
    ):
        context = dict(request.job_context or {})
        job_record_id = context.get("job_record_id")
        if not isinstance(job_record_id, str) or not job_record_id.strip():
            raise _IntakeError(
                "input", "JOB_RECORD_ID_REQUIRED",
                "job-scoped intake must reference an existing persisted #176 job_record_id",
            )
        store = self._workflow_store
        if store is None or not callable(getattr(store, "get_job_record", None)):
            raise _IntakeError(
                "capability", "JOB_RECORD_STORE_UNAVAILABLE",
                "job-scoped intake requires the existing WorkflowStore.get_job_record() API; a caller-supplied Job manifest is not accepted as proof of a JobRecord",
            )
        try:
            job_record = store.get_job_record(job_record_id)
        except KeyError as exc:
            raise _IntakeError("input", "JOB_RECORD_NOT_FOUND", f"persisted JobRecord {job_record_id!r} does not exist") from exc
        except Exception as exc:
            raise _IntakeError("environment", "JOB_RECORD_LOOKUP_FAILED", f"WorkflowStore JobRecord lookup failed: {type(exc).__name__}: {exc}") from exc
        if not isinstance(job_record, Mapping) or job_record.get("job_record_id") != job_record_id:
            raise _IntakeError("input", "JOB_RECORD_ID_MISMATCH", "WorkflowStore returned a different or malformed JobRecord")
        if (
            job_record.get("manifest_frozen") not in (1, True)
            or job_record.get("manifest_ready") is not True
            or job_record.get("job_record_ready") is not True
        ):
            raise _IntakeError(
                "input", "JOB_RECORD_NOT_READY",
                "the existing JobRecord does not have a frozen complete manifest and complete producer provenance",
            )
        manifest_record = job_record.get("manifest")
        members = job_record.get("job_artifacts")
        provenance = job_record.get("provenance")
        if (
            not isinstance(manifest_record, Mapping)
            or manifest_record.get("schema_version") != "1.0.0"
            or not isinstance(members, list)
            or not isinstance(provenance, Mapping)
        ):
            raise _IntakeError("input", "JOB_RECORD_MANIFEST_INVALID", "persisted JobRecord does not expose its canonical manifest and producer provenance")
        reference = manifest_record.get("job_reference")
        if not isinstance(reference, Mapping):
            raise _IntakeError("input", "JOB_RECORD_REFERENCE_INVALID", "persisted JobRecord manifest has no canonical job_reference")
        record_identity = {
            "job_record_id": job_record.get("job_record_id"),
            "scheduler_job_id": job_record.get("scheduler_job_id"),
            "workflow_run_id": job_record.get("workflow_run_id"),
            "project_run_id": job_record.get("project_run_id"),
            "task_id": job_record.get("task_id"),
            "stage_id": job_record.get("stage_id"),
            "backend_id": job_record.get("backend_id"),
        }
        if dict(reference) != record_identity:
            raise _IntakeError("input", "JOB_RECORD_REFERENCE_MISMATCH", "persisted JobRecord identity differs from its canonical manifest reference")
        if request.project_run_id is None or reference.get("project_run_id") != request.project_run_id:
            raise _IntakeError("input", "CROSS_RUN_ANALYSIS_CONTEXT", "persisted JobRecord belongs to a different or unspecified Project Run")
        if request.task_id is not None and request.task_id != reference.get("task_id"):
            raise _IntakeError("input", "JOB_CONTEXT_TASK_MISMATCH", "requested Task identity differs from the persisted JobRecord")
        if manifest_record.get("artifacts") != members:
            raise _IntakeError("input", "JOB_RECORD_MANIFEST_MEMBERSHIP_MISMATCH", "WorkflowStore JobRecord members differ from its canonical manifest")
        selected_ids = context.get("selected_input_artifact_ids") or [artifact.artifact_id]
        if not isinstance(selected_ids, list) or artifact.artifact_id not in selected_ids:
            raise _IntakeError("input", "JOB_ANALYSIS_SELECTION_INVALID", "the imported result Artifact must be included in selected_input_artifact_ids")
        try:
            manifest, digest = build_job_artifact_manifest(
                reference, members, selected_input_artifact_ids=selected_ids,
            )
        except Exception as exc:
            raise _IntakeError("input", "JOB_ANALYSIS_MANIFEST_INVALID", f"persisted same-Job Artifact Manifest rejected: {type(exc).__name__}: {exc}") from exc
        stored_digest = str(job_record.get("job_artifact_manifest_sha256") or "").lower()
        if stored_digest != digest or str(manifest_record.get("job_artifact_manifest_sha256") or digest).lower() != digest:
            raise _IntakeError("input", "JOB_ANALYSIS_MANIFEST_SHA_MISMATCH", "persisted JobRecord Manifest digest is not canonical")
        refs_by_id: dict[str, ArtifactRef] = {}
        member_records: list[Mapping[str, Any]] = []
        member_by_id = {item["artifact_id"]: item for item in manifest["artifacts"]}
        for member in manifest["artifacts"]:
            ref, member_record, _ = _verify_artifact(
                api, root, member["artifact_id"],
                expected_source_type=(request.source_type if member["artifact_id"] == artifact.artifact_id else None),
                expected_project_id=request.project_id,
                expected_project_run_id=request.project_run_id,
                manifest_member=member,
            )
            refs_by_id[ref.artifact_id] = ref
            member_records.append(member_record)
        if artifact.artifact_id not in member_by_id:
            raise _IntakeError("input", "JOB_ANALYSIS_SELECTION_INVALID", "result Artifact is not a member of the complete same-Job manifest")
        selected_refs = tuple(refs_by_id[item] for item in selected_ids)
        _ensure_capabilities(api, str(artifact.format_id), request.reader_id)
        if not callable(getattr(api, "run_job_analysis", None)):
            raise _IntakeError(
                "capability", "JOB_SCOPED_ANALYSIS_API_UNAVAILABLE",
                "pinned Data_analysis run_job_analysis() API is unavailable",
            )
        operation = api.get_dft_operation(READ_OPERATION_ID)
        operation_version = operation.get("operation_version") if isinstance(operation, Mapping) else None
        if not isinstance(operation_version, str) or not operation_version.strip():
            raise _IntakeError("capability", "ANALYSIS_OPERATION_VERSION_UNAVAILABLE", "Data_analysis has no registered version for dft.artifact.read")
        if context.get("operation_version") is not None and context["operation_version"] != operation_version:
            raise _IntakeError("input", "ANALYSIS_OPERATION_VERSION_MISMATCH", "requested Job Analysis operation version differs from the registered Data_analysis operation")
        parameters = dict(request.parameters)
        parameters["format_id"] = artifact.format_id
        if request.reader_id:
            parameters["reader_id"] = request.reader_id
        parameters["project_result_intake"] = {
            "contract_id": RESULT_INTAKE_CONTRACT_ID,
            "contract_version": RESULT_INTAKE_CONTRACT_VERSION,
            "project_id": request.project_id,
            "project_run_id": request.project_run_id,
            "source_type": request.source_type,
        }
        structure_metadata = _result_provenance_context(
            request, artifact_record, provenance, manifest_record, reference, *member_records,
        )
        structure_metadata.setdefault("output_kind", str(artifact.format_id or ""))
        analysis_request = AnalysisRequest(
            task_id=str(reference["task_id"]),
            operation=READ_OPERATION_ID,
            input_artifacts=selected_refs,
            analysis_task={"operation_id": READ_OPERATION_ID, "question": request.question, "workflow": "dft.postprocess.v1"},
            parameters=parameters,
            structure_metadata=structure_metadata,
            metadata={
                "result_intake_contract": RESULT_INTAKE_CONTRACT_ID,
                **structure_metadata,
            },
            job_record_id=str(reference["job_record_id"]),
            job_artifacts=tuple(manifest["artifacts"]),
            job_artifact_manifest_sha256=digest,
            job_reference=dict(reference),
            producer_provenance=dict(provenance),
            operation_version=operation_version,
            output_policy=dict(context.get("output_policy") or {}),
        )
        outcome = RealDataAnalysisAdapter(root, api=api).analyze(analysis_request)
        return outcome, [], {READ_OPERATION_ID: dict(operation)}


    def intake(self, request: ProjectResultIntakeRequest) -> ProjectResultIntakeReceipt:
        if not isinstance(request, ProjectResultIntakeRequest):
            raise ContractError("intake() requires a ProjectResultIntakeRequest")
        base = {
            "schema_version": RESULT_INTAKE_CONTRACT_VERSION,
            "source_type": request.source_type,
            "project_id": request.project_id,
            "project_run_id": request.project_run_id,
        }
        artifact: ArtifactRef | None = None
        read_back: Mapping[str, Any] = {"verified": False}
        original_sha: str | None = None
        original_size: int | None = None
        format_id: str | None = request.format_id
        try:
            engine_name = _declared_engine_name(request.engine_name)
            if request.format_id is not None:
                _validate_engine_format(engine_name, request.format_id)
            try:
                root = Path(request.project_root).expanduser().resolve(strict=True)
            except OSError as exc:
                raise _IntakeError("environment", "DATA_ANALYSIS_PROJECT_ROOT_UNAVAILABLE", f"Data_analysis project root is unavailable: {type(exc).__name__}") from exc
            if not root.is_dir():
                raise _IntakeError("environment", "DATA_ANALYSIS_PROJECT_ROOT_INVALID", "Data_analysis project root is not a directory")
            api = self._load_api()
            if request.artifact_id is not None:
                artifact, record, read_back = self._resolve_existing(api, root, request)
                original_sha = artifact.sha256
                original_size = artifact.size_bytes
            else:
                artifact, record, read_back, original_sha, original_size = self._register_local(api, root, request)
            format_id = artifact.format_id
            _validate_engine_format(engine_name, format_id)

            if request.project_run_id is None:
                blocker = IntakeBlocker(
                    "PROJECT_RUN_REQUIRED",
                    "Artifact custody and byte read-back are verified, but no Project Run was supplied; analysis was not started and no Run identity was fabricated.",
                    "Provide the intended Project Run ID and resubmit the same Artifact ID.",
                )
                return ProjectResultIntakeReceipt(
                    schema_version=RESULT_INTAKE_CONTRACT_VERSION,
                    status="INTAKE_VERIFIED",
                    source_type=request.source_type,
                    file_format=format_id,
                    original_sha256=original_sha,
                    original_size_bytes=original_size,
                    artifact=artifact,
                    read_back=read_back,
                    project_id=request.project_id,
                    project_run_id=None,
                    analysis_request_id=None,
                    analysis_response_id=None,
                    analysis_result={"status": "NOT_STARTED", "job_context": "present" if request.job_context else "absent"},
                    blockers=(blocker,),
                )

            scope_key = {
                "project_id": request.project_id,
                "project_run_id": request.project_run_id,
                "artifact_id": artifact.artifact_id,
                "sha256": artifact.sha256,
            }
            analysis_task_id = request.task_id or (
                "result-intake-" + hashlib.sha256(_canonical_json(scope_key).encode("utf-8")).hexdigest()[:20]
            )
            if engine_name in {"orca", "lammps"}:
                analysis_summary, status, blockers = _engine_report_outcome(
                    api, root, request, artifact, record, engine_name, analysis_task_id,
                )
                status_text = analysis_summary["status"]
            elif request.job_context is not None:
                analysis_result, _, _ = self._run_job_analysis(
                    api, root, request, artifact, analysis_task_id, artifact_record=record,
                )
                status_text = getattr(analysis_result.status, "value", str(analysis_result.status))
                analysis_summary = _analysis_summary(
                    type("JobOutcomeEnvelope", (), {
                        "analysis_outcome": analysis_result,
                        "status": analysis_result.status,
                        "error": analysis_result.error,
                    })()
                )
                status, blockers = _classify_analysis(analysis_result)
            else:
                analysis_result, _, _ = self._run_standalone_analysis(
                    api, root, request, artifact, analysis_task_id, artifact_record=record,
                )
                analysis_summary = _analysis_summary(analysis_result)
                status_text = getattr(analysis_result.status, "value", str(analysis_result.status))
                status, blockers = _classify_analysis(analysis_result)
            return ProjectResultIntakeReceipt(
                schema_version=RESULT_INTAKE_CONTRACT_VERSION,
                status=status,
                source_type=request.source_type,
                file_format=format_id,
                original_sha256=original_sha,
                original_size_bytes=original_size,
                artifact=artifact,
                read_back=read_back,
                project_id=request.project_id,
                project_run_id=request.project_run_id,
                analysis_request_id=analysis_summary.get("analysis_request_id") or analysis_task_id,
                analysis_response_id=analysis_summary.get("analysis_response_id") or analysis_summary.get("analysis_run_id"),
                analysis_result={
                    **analysis_summary,
                    "task_status": status_text,
                    "engine_name": engine_name,
                    "job_context": "present" if request.job_context is not None else "absent",
                },
                blockers=blockers,
                warnings=tuple(analysis_summary.get("warnings") or []),
            )
        except _IntakeError as exc:
            blocker = IntakeBlocker(exc.code, exc.message, {
                "input": "Correct the identified source, Artifact identity or provenance mismatch and retry.",
                "capability": "Restore the missing official Data_analysis API, Reader or registered Operation; do not substitute Mock.",
                "environment": "Restore the pinned Data_analysis checkout and its configured project workspace.",
            }.get(exc.category, "Inspect the blocker and retry."))
            status = {
                "input": "BLOCKED_INPUT",
                "capability": "BLOCKED_CAPABILITY",
                "environment": "BLOCKED_ENVIRONMENT",
            }.get(exc.category, "BLOCKED_INPUT")
            return ProjectResultIntakeReceipt(
                schema_version=RESULT_INTAKE_CONTRACT_VERSION,
                status=status,
                source_type=request.source_type,
                file_format=format_id,
                original_sha256=original_sha,
                original_size_bytes=original_size,
                artifact=artifact,
                read_back=read_back,
                project_id=request.project_id,
                project_run_id=request.project_run_id,
                analysis_request_id=None,
                analysis_response_id=None,
                analysis_result={"status": "NOT_STARTED"},
                blockers=(blocker,),
            )
        except Exception as exc:
            blocker = IntakeBlocker(
                "RESULT_INTAKE_UNEXPECTED_ERROR",
                f"{type(exc).__name__}: {exc}",
                "Inspect the exact adapter diagnostic; no Mock fallback or fabricated result was used.",
            )
            return ProjectResultIntakeReceipt(
                schema_version=RESULT_INTAKE_CONTRACT_VERSION,
                status="BLOCKED_ENVIRONMENT",
                source_type=request.source_type,
                file_format=format_id,
                original_sha256=original_sha,
                original_size_bytes=original_size,
                artifact=artifact,
                read_back=read_back,
                project_id=request.project_id,
                project_run_id=request.project_run_id,
                analysis_request_id=None,
                analysis_response_id=None,
                analysis_result={"status": "NOT_STARTED"},
                blockers=(blocker,),
            )


__all__ = [
    "EXPECTED_DATA_ANALYSIS_COMMIT",
    "EXPECTED_DATA_ANALYSIS_TREE",
    "RESULT_INTAKE_CONTRACT_ID",
    "RESULT_INTAKE_CONTRACT_VERSION",
    "IntakeBlocker",
    "ProjectResultIntakeRequest",
    "ProjectResultIntakeReceipt",
    "ProjectResultIntakeService",
]
