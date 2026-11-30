"""Pipeline adapter for the official Data_analysis Artifact custody API.

Only the Data_analysis registry owns Artifact identity. This module stores the
Project Run's source-reference descriptors, not a second Artifact registry.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha1, sha256
from importlib import import_module, metadata as importlib_metadata
import inspect
import json
import os
from pathlib import Path
import re
import tempfile
from typing import TYPE_CHECKING, Any, BinaryIO, Callable, Mapping
from urllib.parse import urlparse
import uuid

if TYPE_CHECKING:
    from .cod import CODEntry
    from .cod_discovery import CODDiscoverySearchResult


DATA_ANALYSIS_REPOSITORY = "Tuzhidingdong/Data_analysis"
DATA_ANALYSIS_COMMIT_SHA = "613fcf6d0e6fad5d78b158d813c8ffa9a0e8d764"
DATA_ANALYSIS_API_CONTRACT_VERSION = "public-artifact-api/1.0.0"
DATA_ANALYSIS_REGISTER_BLOB_SHA = "1fb0c439335934825f66d269a3d675258a671a24"
DATA_ANALYSIS_ARTIFACT_STORE_BLOB_SHA = "925a565290801633bb861b6e9546446529307f49"

SOURCE_REFERENCE_SCHEMA_VERSION = "pipeline_project_run_source_artifact_refs/1.0.0"
DEFAULT_MAX_SOURCE_BYTES = 128 * 1024 * 1024
_HARD_MAX_SOURCE_BYTES = 1024 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,180}$")
_SOURCE_CLASSES = {
    "instrument_raw",
    "instrument_export",
    "author_processed",
    "computational_output",
    "ml_output",
    "published_dataset",
    "literature_document",
    "manuscript_asset",
    "other",
    "unknown",
}
class ArtifactCustodyError(RuntimeError):
    """A custody, provenance or read-back failure with no silent fallback."""


class DataAnalysisAPIUnavailableError(ArtifactCustodyError):
    """The exact pinned Data_analysis public API is not available in this runtime."""


@dataclass(frozen=True)
class ProjectRunContext:
    """The existing Pipeline Project Run and its owning Data_analysis project root."""

    project_id: str
    project_run_id: str
    data_analysis_project_root: Path
    run_root: Path


@dataclass(frozen=True)
class DataAnalysisAPI:
    """Bound public functions; injectable instances are intended for tests only."""

    register_inputs: Callable[..., Mapping[str, Any]]
    open_artifact: Callable[..., AbstractContextManager[BinaryIO]]
    resolve_artifact_path: Callable[..., str | Path]
    load_artifact_record: Callable[..., Mapping[str, Any]]
    metadata: Mapping[str, Any]

    def __post_init__(self) -> None:
        for name in (
            "register_inputs", "open_artifact",
            "resolve_artifact_path", "load_artifact_record",
        ):
            if not callable(getattr(self, name)):
                raise TypeError(f"DataAnalysisAPI.{name} must be callable")


@dataclass(frozen=True)
class VerifiedSourceArtifact:
    """Exact source bytes reopened from Data_analysis by Artifact ID."""

    artifact_id: str
    data: bytes
    sha256: str
    byte_size: int
    format_id: str
    format_metadata: Mapping[str, Any]
    source_class: str
    source_record_id: str | None
    source_uri: str | None
    artifact_record_schema_version: str
    artifact_record: Mapping[str, Any]
    resolved_artifact_path: str
    artifact_ref: Mapping[str, Any]
    source_evidence_ref: Mapping[str, Any] | None
    source_descriptor: Mapping[str, Any] | None
    project_run_id: str | None
    source_descriptor_sha256: str | None
    project_run_sidecar_sha256: str | None
    data_analysis_api: Mapping[str, Any]
    read_back_verification: Mapping[str, Any]

    def as_model_recipe_object_ref(self) -> dict[str, str]:
        """Return the existing strict ObjectRef shape used by ModelRecipe."""
        return {
            "object_type": "DataAnalysisArtifact",
            "object_id": self.artifact_id,
            "schema_version": self.artifact_record_schema_version,
            "sha256": self.sha256,
        }

    @property
    def content_bytes(self) -> bytes:
        """Compatibility alias for downstream source resolvers."""
        return self.data

    @property
    def size_bytes(self) -> int:
        """Compatibility alias matching Data_analysis Artifact records."""
        return self.byte_size

    @property
    def format(self) -> Mapping[str, Any]:
        """The verified Data_analysis format metadata."""
        return self.format_metadata

    @property
    def verified_record_metadata(self) -> Mapping[str, Any]:
        """The actual Data_analysis registry record validated against opened bytes."""
        return self.artifact_record

    @property
    def path(self) -> str:
        """The safe resolved storage path, not the Artifact's identity."""
        return self.resolved_artifact_path

    def as_fragment_source_ref(self) -> dict[str, Any]:
        """Return #97's locally-readable FragmentRecord.source descriptor."""
        return {
            "artifact_id": self.artifact_id,
            "path": self.resolved_artifact_path,
            "sha256": self.sha256,
            "uri": self.source_uri,
            "size_bytes": self.byte_size,
            "format_id": self.format_id,
            "format": dict(self.format_metadata),
            "source_class": self.source_class,
            "source_record_id": self.source_record_id,
        }

    def as_fragment_evidence_ref(self) -> dict[str, Any]:
        """Return the separate FragmentRecord.evidence_ref payload."""
        if self.source_evidence_ref is None:
            raise ArtifactCustodyError("this Artifact has no Project Run EvidenceRef linkage")
        return dict(self.source_evidence_ref)

    def as_structure_candidate_artifact_ref(self) -> dict[str, str]:
        """Return the strict #97 ComponentPlan.source_artifact_refs item."""
        return {"artifact_id": self.artifact_id, "sha256": self.sha256}

    def as_candidate_fragment_source_ref(self) -> dict[str, str]:
        """Return the strict #97 Candidate fragment.source shape."""
        result = {
            "artifact_id": self.artifact_id,
            "sha256": self.sha256,
        }
        if self.source_uri is not None:
            result["uri"] = self.source_uri
        return result


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _json_sha256(value: Any) -> str:
    return sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))


def _git_blob_sha1(path: Path) -> str:
    payload = path.read_bytes()
    header = b"blob " + str(len(payload)).encode("ascii") + b"\0"
    return sha1(header + payload).hexdigest()


def _assert_signature(function: Callable[..., Any], expected: tuple[tuple[str, inspect._ParameterKind], ...], label: str) -> None:
    try:
        actual = tuple((item.name, item.kind) for item in inspect.signature(function).parameters.values())
    except (TypeError, ValueError) as exc:
        raise DataAnalysisAPIUnavailableError(
            f"Cannot inspect the pinned Data_analysis {label} signature"
        ) from exc
    if actual != expected:
        raise DataAnalysisAPIUnavailableError(
            f"Data_analysis {label} signature mismatch: expected {expected!r}, found {actual!r}"
        )


def production_data_analysis_api() -> DataAnalysisAPI:
    """Bind only the exact public function bodies verified at the pinned commit.

    The API files are checked using Git blob SHA-1 before their functions are
    returned. This avoids accepting an arbitrary installed package that happens
    to expose similarly named functions.
    """
    try:
        package = import_module("data_analysis")
        register_module = import_module("data_analysis.register")
        artifact_module = import_module("data_analysis.artifact_store")
    except ImportError as exc:
        raise DataAnalysisAPIUnavailableError(
            "The pinned Data_analysis package is not importable; install the "
            "Data_analysis integration branch at the documented commit"
        ) from exc

    register_path = Path(register_module.__file__).resolve(strict=True)
    artifact_store_path = Path(artifact_module.__file__).resolve(strict=True)
    actual_register_sha = _git_blob_sha1(register_path)
    actual_artifact_store_sha = _git_blob_sha1(artifact_store_path)
    if actual_register_sha != DATA_ANALYSIS_REGISTER_BLOB_SHA:
        raise DataAnalysisAPIUnavailableError(
            "data_analysis.register.py does not match the source blob pinned at "
            f"{DATA_ANALYSIS_COMMIT_SHA}: {actual_register_sha}"
        )
    if actual_artifact_store_sha != DATA_ANALYSIS_ARTIFACT_STORE_BLOB_SHA:
        raise DataAnalysisAPIUnavailableError(
            "data_analysis.artifact_store.py does not match the source blob pinned at "
            f"{DATA_ANALYSIS_COMMIT_SHA}: {actual_artifact_store_sha}"
        )

    positional = inspect.Parameter.POSITIONAL_OR_KEYWORD
    keyword_only = inspect.Parameter.KEYWORD_ONLY
    register_inputs = register_module.register_inputs
    open_artifact = artifact_module.open_artifact
    resolve_artifact_path = artifact_module.resolve_artifact_path
    load_artifact_record = artifact_module.load_artifact_record
    _assert_signature(register_inputs, (
        ("project_root", positional), ("input_path", positional),
        ("source_class", keyword_only), ("received_from", keyword_only),
    ), "register_inputs")
    for name, function in (
        ("open_artifact", open_artifact),
        ("resolve_artifact_path", resolve_artifact_path),
        ("load_artifact_record", load_artifact_record),
    ):
        _assert_signature(function, (("project_root", positional), ("artifact_id", positional)), name)

    try:
        distribution_version = importlib_metadata.version("scientific-data-analysis")
    except importlib_metadata.PackageNotFoundError:
        distribution_version = None

    metadata = {
        "repository": DATA_ANALYSIS_REPOSITORY,
        "commit_sha": DATA_ANALYSIS_COMMIT_SHA,
        "api_contract_version": DATA_ANALYSIS_API_CONTRACT_VERSION,
        "register_inputs_blob_sha1": actual_register_sha,
        "artifact_store_blob_sha1": actual_artifact_store_sha,
        "module_version": getattr(package, "__version__", None),
        "distribution_version": distribution_version,
        "verification": "PINNED_SOURCE_BLOBS_AND_PUBLIC_SIGNATURES_VERIFIED",
    }
    return DataAnalysisAPI(
        register_inputs=register_inputs,
        open_artifact=open_artifact,
        resolve_artifact_path=resolve_artifact_path,
        load_artifact_record=load_artifact_record,
        metadata=metadata,
    )


def _validate_project_context(context: ProjectRunContext) -> tuple[Path, Path]:
    if not isinstance(context, ProjectRunContext):
        raise ValueError("a complete ProjectRunContext is required")
    if not isinstance(context.project_id, str) or not context.project_id.strip():
        raise ValueError("Project ID is required")
    if not isinstance(context.project_run_id, str) or not context.project_run_id.strip():
        raise ValueError("Project Run ID is required")

    project_root = Path(context.data_analysis_project_root).expanduser()
    run_root = Path(context.run_root).expanduser()
    if project_root.is_symlink() or run_root.is_symlink():
        raise ValueError("project and Project Run roots must not be symlinks")
    try:
        project_root = project_root.resolve(strict=True)
        run_root = run_root.resolve(strict=True)
    except OSError as exc:
        raise ValueError("Data_analysis project root and existing Project Run root are required") from exc
    if not project_root.is_dir() or not run_root.is_dir():
        raise ValueError("Data_analysis project root and Project Run root must be directories")
    if run_root.name != context.project_run_id:
        raise ValueError("run_root directory name must match Project Run ID")
    manifest = run_root / "manifest.json"
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError("run_root must be an existing Pipeline Project Run containing manifest.json")
    try:
        manifest_payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Project Run manifest must be readable UTF-8 JSON") from exc
    if not isinstance(manifest_payload, Mapping):
        raise ValueError("Project Run manifest must be a JSON object")
    manifest_project = manifest_payload.get("project")
    manifest_project_id = (
        manifest_project.get("project_id") if isinstance(manifest_project, Mapping)
        else manifest_payload.get("project_id")
    )
    if manifest_project_id is not None and str(manifest_project_id) != context.project_id:
        raise ValueError("ProjectRunContext project_id does not match the retained Project Run Manifest")
    return project_root, run_root


def _normalise_query_context(query_context: Any) -> dict[str, Any]:
    if query_context is None:
        raise ValueError("query context with query_id and filter hash is required")
    if isinstance(query_context, Mapping):
        raw = dict(query_context)
    else:
        query = getattr(query_context, "query", None)
        query_as_dict = getattr(query, "as_dict", None)
        if not callable(query_as_dict):
            raise TypeError("query_context must be a mapping or CODDiscoverySearchResult")
        raw = {
            "query_id": getattr(query, "query_id", None),
            "filters": query_as_dict(),
            "query_url": getattr(query_context, "query_url", None),
            "requested_at_utc": getattr(query_context, "requested_at_utc", None),
            "completed_at_utc": getattr(query_context, "completed_at_utc", None),
        }

    query_id = raw.get("query_id")
    if not isinstance(query_id, str) or not query_id.strip():
        query = raw.get("query")
        query_id = query.get("query_id") if isinstance(query, Mapping) else None
    if not isinstance(query_id, str) or not query_id.strip():
        raise ValueError("query_context.query_id must be a non-empty string")

    filters = raw.get("filters")
    if filters is None and isinstance(raw.get("query"), Mapping):
        filters = dict(raw["query"])
    supplied_hash = raw.get("filter_hash")
    if filters is not None:
        _canonical_json(filters)
        computed_hash = _json_sha256(filters)
        if supplied_hash is not None and (
            not _is_sha256(supplied_hash) or supplied_hash.lower() != computed_hash
        ):
            raise ValueError("query_context.filter_hash does not match the supplied filters")
        filter_hash = computed_hash
    else:
        if not _is_sha256(supplied_hash):
            raise ValueError("query_context requires filters or a valid filter_hash")
        filter_hash = supplied_hash.lower()

    result = {
        "query_id": query_id.strip(),
        "filter_hash": filter_hash,
    }
    if filters is not None:
        result["filters"] = filters
    for field in ("query_url", "requested_at_utc", "completed_at_utc"):
        value = raw.get(field)
        if value is not None:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"query_context.{field} must be a non-empty string when supplied")
            result[field] = value.strip()
    _canonical_json(result)
    return result


def _validate_retrieved_at(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("retrieved_at_utc must be a timestamp with an explicit timezone")
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("retrieved_at_utc must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("retrieved_at_utc must include a timezone")
    return text


def _normalise_source_uri(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("source_uri must be a non-empty absolute URI")
    uri = value.strip()
    parsed = urlparse(uri)
    if not parsed.scheme or (parsed.scheme in {"http", "https"} and not parsed.netloc):
        raise ValueError("source_uri must be an absolute URI")
    return uri


def _safe_filename(value: Any) -> str:
    if (
        not isinstance(value, str) or not _SAFE_FILENAME_RE.fullmatch(value)
        or value in {".", ".."} or Path(value).name != value
    ):
        raise ValueError("source_filename must be a safe basename without path components")
    return value


def _normalise_license(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("license_metadata must be an object")
    name = value.get("name")
    uri = value.get("url")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("license_metadata.name is required")
    if not isinstance(uri, str) or not uri.strip():
        raise ValueError("license_metadata.url is required")
    result = dict(value)
    result["name"] = name.strip()
    result["url"] = _normalise_source_uri(uri)
    _canonical_json(result)
    return result


def _normalise_evidence_ref_candidate(
    value: Mapping[str, Any] | None,
    *,
    source_record_id: str,
    source_uri: str,
    source_sha256: str,
) -> dict[str, Any]:
    """Preserve and validate the upstream evidence candidate before Artifact ID assignment."""
    if value is None:
        candidate: dict[str, Any] = {
            "evidence_id": f"SOURCE-{_json_sha256([source_record_id, source_sha256])[:24]}",
            "source_locator": source_uri,
        }
    else:
        candidate = dict(value)

    evidence_id = candidate.get("evidence_id")
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise ValueError("EvidenceRef candidate.evidence_id is required")
    supplied_locator = candidate.get("source_locator", candidate.get("source_uri", source_uri))
    if not isinstance(supplied_locator, str) or _normalise_source_uri(supplied_locator) != source_uri:
        raise ValueError("EvidenceRef candidate source_locator does not match the registered source URI")

    supplied_sha = candidate.get("source_sha256")
    if supplied_sha is not None and (
        not _is_sha256(supplied_sha) or supplied_sha.lower() != source_sha256
    ):
        raise ValueError("EvidenceRef candidate source_sha256 must equal the original source-byte SHA-256")
    source_hashes = candidate.get("source_hashes")
    if source_hashes is not None:
        if not isinstance(source_hashes, Mapping) or not source_hashes:
            raise ValueError("EvidenceRef candidate.source_hashes must be a non-empty mapping")
        for source_id, digest in source_hashes.items():
            if not isinstance(source_id, str) or not source_id.strip():
                raise ValueError("EvidenceRef candidate source_hashes keys must be non-empty IDs")
            if not _is_sha256(digest) or digest.lower() != source_sha256:
                raise ValueError("EvidenceRef candidate source_hashes must retain the original source-byte SHA-256")

    source_artifact_ids = candidate.get("source_artifact_ids")
    if source_artifact_ids is not None:
        if (
            not isinstance(source_artifact_ids, (list, tuple))
            or not source_artifact_ids
            or any(not isinstance(item, str) or not item.strip() for item in source_artifact_ids)
            or len(source_artifact_ids) != len(set(source_artifact_ids))
        ):
            raise ValueError("EvidenceRef candidate.source_artifact_ids must be unique non-empty IDs")
        if source_hashes is not None and set(source_artifact_ids) != set(source_hashes):
            raise ValueError("EvidenceRef candidate source_artifact_ids and source_hashes keys must match")

    contract_id = candidate.get("contract_id")
    contract_version = candidate.get("contract_version")
    if contract_id is not None and contract_id != "pipeline_contracts.models.EvidenceRef":
        raise ValueError("EvidenceRef candidate declares an unsupported contract_id")
    if contract_version is not None and contract_version != "1.0.0":
        raise ValueError("EvidenceRef candidate declares an unsupported contract_version")

    candidate["evidence_id"] = evidence_id.strip()
    candidate["source_locator"] = source_uri
    _canonical_json(candidate)
    return candidate


def _pipeline_evidence_ref(
    candidate: Mapping[str, Any],
    *,
    artifact_id: str,
    source_sha256: str,
    source_uri: str,
) -> dict[str, Any]:
    """Bind the evidence candidate to the actual registered Data_analysis Artifact."""
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        raise ValueError("Data_analysis Artifact ID is required to construct an EvidenceRef")
    return {
        "evidence_id": str(candidate["evidence_id"]),
        "source_artifact_ids": [artifact_id],
        "source_hashes": {artifact_id: source_sha256},
        "source_locator": source_uri,
        "contract_id": "pipeline_contracts.models.EvidenceRef",
        "contract_version": "1.0.0",
    }



def _validate_sidecar(payload: Any, context: ProjectRunContext) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ArtifactCustodyError("Project Run source-reference sidecar must be a JSON object")
    if payload.get("schema_version") != SOURCE_REFERENCE_SCHEMA_VERSION:
        raise ArtifactCustodyError("unsupported Project Run source-reference sidecar schema")
    if payload.get("project_id") != context.project_id or payload.get("project_run_id") != context.project_run_id:
        raise ArtifactCustodyError("source-reference sidecar belongs to a different Project Run")
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise ArtifactCustodyError("source-reference sidecar entries must be a list")
    recorded_sha = payload.get("sidecar_sha256")
    body = {key: value for key, value in payload.items() if key != "sidecar_sha256"}
    if not _is_sha256(recorded_sha) or _json_sha256(body) != recorded_sha.lower():
        raise ArtifactCustodyError("Project Run source-reference sidecar SHA-256 mismatch")
    seen = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ArtifactCustodyError("source-reference sidecar contains a malformed entry")
        key = entry.get("source_reference_key")
        artifact_id = entry.get("artifact_id")
        if not isinstance(key, str) or not _is_sha256(key) or not isinstance(artifact_id, str) or not artifact_id:
            raise ArtifactCustodyError("source-reference sidecar entry lacks its stable source key or Artifact ID")
        if key in seen:
            raise ArtifactCustodyError("source-reference sidecar contains a duplicate source key")
        descriptor = entry.get("source_descriptor")
        descriptor_sha = entry.get("source_descriptor_sha256")
        if (
            not isinstance(descriptor, Mapping)
            or not _is_sha256(descriptor_sha)
            or _json_sha256(descriptor) != descriptor_sha.lower()
        ):
            raise ArtifactCustodyError("source descriptor SHA-256 mismatch in Project Run sidecar")
        if (
            descriptor.get("source_sha256") != entry.get("source_sha256")
            or key != _source_key(str(descriptor.get("source_record_id") or ""), str(entry.get("source_sha256") or ""))
        ):
            raise ArtifactCustodyError("source descriptor and sidecar source identity differ")
        artifact_ref = entry.get("artifact_ref")
        if (
            not isinstance(artifact_ref, Mapping)
            or artifact_ref.get("object_type") != "DataAnalysisArtifact"
            or artifact_ref.get("object_id") != artifact_id
            or artifact_ref.get("sha256") != entry.get("source_sha256")
        ):
            raise ArtifactCustodyError("Project Run sidecar ArtifactRef does not match its Artifact ID and SHA-256")
        evidence = entry.get("source_evidence_ref")
        evidence_candidate = entry.get("source_evidence_ref_candidate")
        if (
            not isinstance(evidence, Mapping)
            or not isinstance(evidence_candidate, Mapping)
            or evidence.get("evidence_id") != evidence_candidate.get("evidence_id")
            or evidence.get("source_artifact_ids") != [artifact_id]
            or evidence.get("source_hashes") != {artifact_id: entry.get("source_sha256")}
            or evidence.get("source_locator") != descriptor.get("source_uri")
            or evidence.get("contract_id") != "pipeline_contracts.models.EvidenceRef"
            or evidence.get("contract_version") != "1.0.0"
        ):
            raise ArtifactCustodyError("source EvidenceRef does not match the registered Data_analysis Artifact ID and SHA-256")
        if (
            evidence_candidate.get("evidence_id") != evidence.get("evidence_id")
            or evidence_candidate.get("source_locator") != evidence.get("source_locator")
        ):
            raise ArtifactCustodyError("source EvidenceRef candidate does not match the bound EvidenceRef")
        observations = entry.get("observations", [])
        if not isinstance(observations, list):
            raise ArtifactCustodyError("source-reference observations must be a list")
        for observation in observations:
            if not isinstance(observation, Mapping):
                raise ArtifactCustodyError("source-reference observation is malformed")
            observation_sha = observation.get("observation_sha256")
            observation_body = {
                name: value for name, value in observation.items()
                if name != "observation_sha256"
            }
            if not _is_sha256(observation_sha) or _json_sha256(observation_body) != observation_sha.lower():
                raise ArtifactCustodyError("source-reference observation SHA-256 mismatch")
        seen.add(key)
    return payload


def _load_sidecar(context: ProjectRunContext, run_root: Path) -> dict[str, Any]:
    path = run_root / "source_artifact_refs.json"
    if path.is_symlink():
        raise ArtifactCustodyError("Project Run source-reference sidecar must not be a symlink")
    if not path.exists():
        return {
            "schema_version": SOURCE_REFERENCE_SCHEMA_VERSION,
            "project_id": context.project_id,
            "project_run_id": context.project_run_id,
            "entries": [],
        }
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ArtifactCustodyError(f"cannot read Project Run source-reference sidecar: {exc}") from exc
    return _validate_sidecar(payload, context)


def _write_sidecar(context: ProjectRunContext, run_root: Path, body: Mapping[str, Any]) -> str:
    path = run_root / "source_artifact_refs.json"
    if path.is_symlink():
        raise ArtifactCustodyError("refusing to replace a symlinked source-reference sidecar")
    normalized_body = {
        key: value for key, value in body.items()
        if key != "sidecar_sha256"
    }
    normalized_body["entries"] = sorted(
        list(normalized_body.get("entries") or []),
        key=lambda item: str(item.get("source_reference_key") or ""),
    )
    digest = _json_sha256(normalized_body)
    payload = dict(normalized_body)
    payload["sidecar_sha256"] = digest
    temporary = run_root / f".source_artifact_refs.{uuid.uuid4().hex}.tmp"
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return digest


def _source_key(source_record_id: str, source_sha256: str) -> str:
    return _json_sha256({"source_record_id": source_record_id, "source_sha256": source_sha256})


def _write_staged_file(directory: Path, filename: str, payload: bytes) -> Path:
    path = directory / filename
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path


def _read_stream(stream: BinaryIO, *, maximum_bytes: int) -> bytes:
    payload = stream.read(maximum_bytes + 1)
    if not isinstance(payload, bytes):
        raise ArtifactCustodyError("Data_analysis open_artifact did not return a binary stream")
    if len(payload) > maximum_bytes:
        raise ArtifactCustodyError(f"registered source exceeds the configured {maximum_bytes}-byte read limit")
    return payload


def read_verified_source_artifact(
    project_root: str | Path,
    artifact_id: str,
    expected_sha256: str | None = None,
    *,
    project_run_context: ProjectRunContext | None = None,
    api: DataAnalysisAPI | None = None,
    max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES,
) -> VerifiedSourceArtifact:
    """Resolve and reopen an Artifact only through the Data_analysis Artifact ID API."""
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        raise ValueError("Artifact ID must be a non-empty string")
    if expected_sha256 is not None and not _is_sha256(expected_sha256):
        raise ValueError("expected_sha256 must be a 64-character SHA-256")
    if (
        isinstance(max_source_bytes, bool) or not isinstance(max_source_bytes, int)
        or not 1 <= max_source_bytes <= _HARD_MAX_SOURCE_BYTES
    ):
        raise ValueError(f"max_source_bytes must be between 1 and {_HARD_MAX_SOURCE_BYTES}")

    root = Path(project_root).expanduser()
    if root.is_symlink():
        raise ValueError("Data_analysis project root must not be a symlink")
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(root)
    binding = api or production_data_analysis_api()

    record = binding.load_artifact_record(str(root), artifact_id)
    if not isinstance(record, Mapping) or record.get("artifact_id") != artifact_id:
        raise ArtifactCustodyError("Data_analysis returned a record with a mismatched Artifact ID")
    record_sha = record.get("sha256")
    record_size = record.get("size_bytes")
    if not _is_sha256(record_sha):
        raise ArtifactCustodyError("Data_analysis Artifact record has an invalid SHA-256")
    if isinstance(record_size, bool) or not isinstance(record_size, int) or record_size < 0:
        raise ArtifactCustodyError("Data_analysis Artifact record has an invalid size_bytes")
    if record_size > max_source_bytes:
        raise ArtifactCustodyError("registered source exceeds the configured read limit")
    if expected_sha256 is not None and record_sha.lower() != expected_sha256.lower():
        raise ArtifactCustodyError(
            f"Artifact SHA-256 does not match expected source: expected {expected_sha256}, found {record_sha}"
        )

    # Resolve by Artifact ID first. The path comes only from Data_analysis'
    # own registry resolver, never from the caller. The API must keep it inside
    # the owning project root; bytes are independently reopened via open_artifact.
    api_path = Path(binding.resolve_artifact_path(str(root), artifact_id))
    if api_path.is_symlink():
        raise ArtifactCustodyError("Data_analysis resolver returned a symlinked Artifact path")
    try:
        resolved_path = api_path.resolve(strict=True)
        resolved_path.relative_to(root)
    except (OSError, ValueError) as exc:
        raise ArtifactCustodyError("Data_analysis resolver returned an unsafe or out-of-project Artifact path") from exc
    if not resolved_path.is_file():
        raise ArtifactCustodyError("Data_analysis resolver did not return a regular Artifact file")
    with binding.open_artifact(str(root), artifact_id) as stream:
        payload = _read_stream(stream, maximum_bytes=max_source_bytes)
    actual_sha = sha256(payload).hexdigest()
    if len(payload) != record_size:
        raise ArtifactCustodyError(
            f"Artifact size mismatch after read-back: expected {record_size}, found {len(payload)}"
        )
    if actual_sha.lower() != record_sha.lower():
        raise ArtifactCustodyError(
            f"Artifact SHA-256 mismatch after read-back: expected {record_sha}, found {actual_sha}"
        )

    format_metadata = record.get("format")
    if not isinstance(format_metadata, Mapping):
        format_metadata = {}
    format_id = record.get("format_id") or format_metadata.get("format_id") or "unknown"
    artifact_schema_version = record.get("schema_version") or "1.0.0"
    record_source_class = record.get("source_class") or "unknown"
    if record_source_class not in _SOURCE_CLASSES:
        raise ArtifactCustodyError("Data_analysis Artifact record has an unsupported source_class")

    source_entry = None
    sidecar_sha = None
    if project_run_context is not None:
        context_root, run_root = _validate_project_context(project_run_context)
        if context_root != root:
            raise ValueError("ProjectRunContext Data_analysis project root does not match project_root")
        sidecar = _load_sidecar(project_run_context, run_root)
        sidecar_sha = sidecar.get("sidecar_sha256")
        source_entry = next(
            (item for item in sidecar["entries"] if item.get("artifact_id") == artifact_id),
            None,
        )

    descriptor = source_entry.get("source_descriptor") if source_entry else None
    evidence_ref = source_entry.get("source_evidence_ref") if source_entry else None
    descriptor_sha = source_entry.get("source_descriptor_sha256") if source_entry else None
    stored_api = source_entry.get("data_analysis_api") if source_entry else None
    api_metadata = dict(stored_api or binding.metadata)
    return VerifiedSourceArtifact(
        artifact_id=artifact_id,
        data=payload,
        sha256=actual_sha,
        byte_size=len(payload),
        format_id=str(format_id),
        format_metadata=dict(format_metadata),
        source_class=str(record_source_class),
        source_record_id=(
            str(source_entry.get("source_record_id")) if source_entry else None
        ),
        source_uri=(
            str(descriptor.get("source_uri")) if isinstance(descriptor, Mapping) else None
        ),
        artifact_record_schema_version=str(artifact_schema_version),
        artifact_record=dict(record),
        resolved_artifact_path=str(resolved_path),
        artifact_ref={
            "object_type": "DataAnalysisArtifact",
            "object_id": artifact_id,
            "schema_version": str(artifact_schema_version),
            "sha256": actual_sha,
        },
        source_evidence_ref=dict(evidence_ref) if isinstance(evidence_ref, Mapping) else None,
        source_descriptor=dict(descriptor) if isinstance(descriptor, Mapping) else None,
        project_run_id=project_run_context.project_run_id if project_run_context else None,
        source_descriptor_sha256=str(descriptor_sha) if descriptor_sha else None,
        project_run_sidecar_sha256=str(sidecar_sha) if sidecar_sha else None,
        data_analysis_api=api_metadata,
        read_back_verification={
            "verified": True,
            "artifact_id_resolved": True,
            "opened_through": "data_analysis.artifact_store.open_artifact",
            "record_identity_verified": True,
            "sha256_verified": True,
            "size_verified": True,
            "sha256": actual_sha,
            "byte_size": len(payload),
        },
    )


def register_source_bytes(
    source_bytes: bytes,
    *,
    source_filename: str,
    source_format: str,
    source_record_id: str,
    source_uri: str,
    query_context: Any,
    retrieved_at_utc: str,
    license_metadata: Mapping[str, Any],
    project_context: ProjectRunContext,
    evidence_ref: Mapping[str, Any] | None = None,
    source_metadata: Mapping[str, Any] | None = None,
    source_record_type: str = "EXTERNAL_SOURCE",
    source_class: str = "published_dataset",
    api: DataAnalysisAPI | None = None,
    max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES,
) -> VerifiedSourceArtifact:
    """Register exact source bytes once, then resolve/open/read back their Artifact ID.

    Re-entry in the same Project Run reuses its verified source-reference sidecar
    entry for an identical source_record_id + raw-byte SHA-256 pair.
    """
    if not isinstance(source_bytes, bytes) or not source_bytes:
        raise ValueError("source_bytes must be non-empty raw bytes")
    if (
        isinstance(max_source_bytes, bool) or not isinstance(max_source_bytes, int)
        or not 1 <= max_source_bytes <= _HARD_MAX_SOURCE_BYTES
    ):
        raise ValueError(f"max_source_bytes must be between 1 and {_HARD_MAX_SOURCE_BYTES}")
    if len(source_bytes) > max_source_bytes:
        raise ValueError("source_bytes exceeds the configured staging limit")
    if source_class not in _SOURCE_CLASSES:
        raise ValueError(f"unsupported Data_analysis source_class: {source_class!r}")
    filename = _safe_filename(source_filename)
    if not isinstance(source_format, str) or not re.fullmatch(r"[A-Za-z0-9_.+-]{1,64}", source_format):
        raise ValueError("source_format must be a stable format identifier")
    if not isinstance(source_record_id, str) or not source_record_id.strip():
        raise ValueError("source_record_id must be a non-empty database/source record ID")
    record_id = source_record_id.strip()
    uri = _normalise_source_uri(source_uri)
    retrieved_at = _validate_retrieved_at(retrieved_at_utc)
    license_record = _normalise_license(license_metadata)
    query_record = _normalise_query_context(query_context)
    metadata_record = dict(source_metadata or {})
    _canonical_json(metadata_record)
    if not isinstance(source_record_type, str) or not source_record_type.strip():
        raise ValueError("source_record_type must be a non-empty string")

    project_root, run_root = _validate_project_context(project_context)
    source_sha = sha256(source_bytes).hexdigest()
    evidence_candidate = _normalise_evidence_ref_candidate(
        evidence_ref,
        source_record_id=record_id,
        source_uri=uri,
        source_sha256=source_sha,
    )
    binding = api or production_data_analysis_api()
    key = _source_key(record_id, source_sha)
    descriptor = {
        "schema_version": "pipeline_source_descriptor/1.0.0",
        "source_record_type": source_record_type.strip(),
        "source_record_id": record_id,
        "source_uri": uri,
        "source_filename": filename,
        "source_format": source_format.lower().lstrip("."),
        "query_context": query_record,
        "retrieved_at_utc": retrieved_at,
        "license": license_record,
        "source_metadata": metadata_record,
        "source_sha256": source_sha,
        "byte_size": len(source_bytes),
        "source_class": source_class,
        "source_evidence_ref_candidate": evidence_candidate,
    }
    _canonical_json(descriptor)

    sidecar = _load_sidecar(project_context, run_root)
    existing = next(
        (item for item in sidecar["entries"] if item.get("source_reference_key") == key),
        None,
    )
    if existing is not None:
        previous = existing.get("source_descriptor")
        if not isinstance(previous, Mapping):
            raise ArtifactCustodyError("existing Project Run source descriptor is malformed")
        immutable_fields = (
            "source_record_type", "source_record_id", "source_uri",
            "source_filename", "source_format", "license", "source_sha256",
            "byte_size", "source_class",
        )
        conflicts = [
            name for name in immutable_fields
            if previous.get(name) != descriptor.get(name)
        ]
        previous_evidence = existing.get("source_evidence_ref")
        previous_candidate = existing.get("source_evidence_ref_candidate")
        if (
            not isinstance(previous_evidence, Mapping)
            or previous_evidence.get("source_artifact_ids") != [str(existing.get("artifact_id"))]
            or previous_evidence.get("source_hashes") != {str(existing.get("artifact_id")): source_sha}
            or previous_evidence.get("source_locator") != uri
            or not isinstance(previous_candidate, Mapping)
            or previous_candidate.get("evidence_id") != evidence_candidate.get("evidence_id")
        ):
            conflicts.append("source_evidence_ref")
        if conflicts:
            raise ArtifactCustodyError(
                "same source record ID + byte SHA has conflicting immutable source metadata: "
                + ", ".join(sorted(set(conflicts)))
            )

        # Re-open and verify before reusing the existing Artifact ID. Preserve the
        # first descriptor as the canonical source record and append distinct
        # query/retrieval observations without registering a second Artifact.
        verified = read_verified_source_artifact(
            project_root,
            str(existing["artifact_id"]),
            expected_sha256=source_sha,
            project_run_context=project_context,
            api=binding,
            max_source_bytes=max_source_bytes,
        )
        observation_body = {
            "query_context": query_record,
            "retrieved_at_utc": retrieved_at,
            "source_metadata": metadata_record,
            "source_evidence_ref_candidate": evidence_candidate,
        }
        observation = dict(observation_body)
        observation["observation_sha256"] = _json_sha256(observation_body)
        observations = list(existing.get("observations") or [])
        if observation not in observations:
            updated_existing = dict(existing)
            updated_existing["observations"] = observations + [observation]
            updated_entries = [
                updated_existing if item.get("source_reference_key") == key else item
                for item in sidecar["entries"]
            ]
            updated_sidecar = dict(sidecar)
            updated_sidecar["entries"] = updated_entries
            _write_sidecar(project_context, run_root, updated_sidecar)
        return read_verified_source_artifact(
            project_root,
            str(existing["artifact_id"]),
            expected_sha256=source_sha,
            project_run_context=project_context,
            api=binding,
            max_source_bytes=max_source_bytes,
        )

    # Data_analysis receives a bounded temporary file only. The original CODEntry
    # bytes are never reserialized, normalized or modified by this adapter.
    with tempfile.TemporaryDirectory(prefix="pipeline-source-custody-") as temporary_directory:
        staging_dir = Path(temporary_directory)
        if staging_dir.is_symlink() or not staging_dir.is_dir():
            raise ArtifactCustodyError("temporary source staging directory is unsafe")
        if staging_dir.resolve().is_relative_to(project_root):
            raise ArtifactCustodyError("temporary staging must be outside the Data_analysis project root")
        staged_path = _write_staged_file(staging_dir, filename, source_bytes)
        if staged_path.read_bytes() != source_bytes:
            raise ArtifactCustodyError("staged source bytes are not byte-for-byte identical to the input")
        manifest = binding.register_inputs(
            str(project_root),
            str(staged_path),
            source_class=source_class,
            received_from=uri,
        )

    if not isinstance(manifest, Mapping):
        raise ArtifactCustodyError("Data_analysis register_inputs returned a malformed registration manifest")
    failures = manifest.get("failures") or []
    artifact_ids = manifest.get("artifact_ids")
    if failures:
        raise ArtifactCustodyError(f"Data_analysis registration reported failures: {failures!r}")
    if not isinstance(artifact_ids, list) or len(artifact_ids) != 1 or not artifact_ids[0]:
        raise ArtifactCustodyError("single-file registration did not return exactly one Artifact ID")
    artifact_id = str(artifact_ids[0])
    verified = read_verified_source_artifact(
        project_root,
        artifact_id,
        expected_sha256=source_sha,
        api=binding,
        max_source_bytes=max_source_bytes,
    )
    if verified.byte_size != len(source_bytes) or verified.data != source_bytes:
        raise ArtifactCustodyError("Data_analysis read-back bytes differ from the original source bytes")
    if verified.format_id not in {source_format.lower().lstrip("."), "unknown"}:
        raise ArtifactCustodyError(
            f"Data_analysis detected format {verified.format_id!r}, expected {source_format!r}"
        )

    initial_observation_body = {
        "query_context": query_record,
        "retrieved_at_utc": retrieved_at,
        "source_metadata": metadata_record,
        "source_evidence_ref_candidate": evidence_candidate,
    }
    initial_observation = dict(initial_observation_body)
    initial_observation["observation_sha256"] = _json_sha256(initial_observation_body)

    entry = {
        "source_reference_key": key,
        "source_record_id": record_id,
        "source_sha256": source_sha,
        "artifact_id": artifact_id,
        "artifact_ref": verified.as_model_recipe_object_ref(),
        "byte_size": verified.byte_size,
        "format_id": verified.format_id,
        "format_metadata": dict(verified.format_metadata),
        "source_class": verified.source_class,
        "source_descriptor": descriptor,
        "source_descriptor_sha256": _json_sha256(descriptor),
        "source_evidence_ref_candidate": evidence_candidate,
        "source_evidence_ref": _pipeline_evidence_ref(
            evidence_candidate,
            artifact_id=artifact_id,
            source_sha256=source_sha,
            source_uri=uri,
        ),
        "observations": [initial_observation],
        "data_analysis_api": dict(binding.metadata),
        "registration_manifest": {
            "batch_id": manifest.get("batch_id"),
            "registered_count": manifest.get("registered_count"),
        },
        "registered_at_utc": datetime.now().astimezone().isoformat(),
    }
    updated_sidecar = dict(sidecar)
    updated_sidecar["entries"] = list(sidecar["entries"]) + [entry]
    try:
        _write_sidecar(project_context, run_root, updated_sidecar)
    except Exception as exc:
        raise ArtifactCustodyError(
            "Data_analysis registered and verified Artifact "
            f"{artifact_id}, but the Project Run source-reference sidecar could not be committed: {exc}"
        ) from exc

    return read_verified_source_artifact(
        project_root,
        artifact_id,
        expected_sha256=source_sha,
        project_run_context=project_context,
        api=binding,
        max_source_bytes=max_source_bytes,
    )


def register_cod_entry(
    entry: CODEntry,
    *,
    query_context: CODDiscoverySearchResult | Mapping[str, Any],
    project_context: ProjectRunContext,
    api: DataAnalysisAPI | None = None,
    max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES,
) -> VerifiedSourceArtifact:
    """Register a CODEntry's original cif_bytes, preserving COD retrieval evidence."""
    record = getattr(entry, "record", None)
    cif_bytes = getattr(entry, "cif_bytes", None)
    if not isinstance(record, Mapping) or not isinstance(cif_bytes, bytes):
        raise TypeError("entry must expose CODEntry-compatible record and cif_bytes fields")
    if record.get("record_type") != "COD_EXPERIMENTAL_STRUCTURE_SOURCE":
        raise ValueError("entry.record is not a COD experimental-structure source record")
    source = record.get("source")
    raw_artifact = record.get("raw_cif_artifact")
    evidence_candidate = record.get("evidence_ref_candidate")
    if not isinstance(source, Mapping) or not isinstance(raw_artifact, Mapping):
        raise ValueError("CODEntry is missing its source or raw_cif_artifact descriptor")
    cod_id = str(source.get("cod_id") or "").strip()
    if not re.fullmatch(r"[0-9]{1,8}", cod_id):
        raise ValueError("COD source record has an invalid COD record ID")
    uri = _normalise_source_uri(source.get("canonical_uri"))
    raw_uri = raw_artifact.get("uri")
    if raw_uri is not None and _normalise_source_uri(raw_uri) != uri:
        raise ValueError("COD raw_cif_artifact URI does not match its canonical source URI")
    if raw_artifact.get("format_id") not in (None, "cif"):
        raise ValueError("COD raw_cif_artifact must identify the original CIF format")
    source_sha = sha256(cif_bytes).hexdigest()
    if raw_artifact.get("sha256") != source_sha:
        raise ArtifactCustodyError("CODEntry raw_cif_artifact SHA does not match original cif_bytes")
    if raw_artifact.get("byte_count") != len(cif_bytes):
        raise ArtifactCustodyError("CODEntry raw_cif_artifact byte_count does not match original cif_bytes")
    receipt = source.get("cif_retrieval_receipt")
    if not isinstance(receipt, Mapping):
        raise ValueError("COD source record is missing its CIF retrieval receipt")
    retrieved_at = receipt.get("completed_at_utc") or source.get("retrieved_at_utc")
    license_metadata = {
        "name": source.get("license"),
        "url": source.get("license_url"),
        "spdx_id": "CC0-1.0",
    }
    source_metadata = {
        "database": source.get("database") or "Crystallography Open Database",
        "cod_id": cod_id,
        "official_api_documentation": source.get("official_api_documentation"),
        "source_metadata": dict(source.get("source_metadata") or {}),
        "bibliography": dict(source.get("bibliography") or {}),
        "cif_retrieval_receipt": dict(receipt),
    }
    return register_source_bytes(
        cif_bytes,
        source_filename=f"{cod_id}.cif",
        source_format="cif",
        source_record_id=cod_id,
        source_record_type="COD_EXPERIMENTAL_STRUCTURE_SOURCE",
        source_uri=uri,
        query_context=query_context,
        retrieved_at_utc=str(retrieved_at),
        license_metadata=license_metadata,
        project_context=project_context,
        evidence_ref=evidence_candidate if isinstance(evidence_candidate, Mapping) else None,
        source_metadata=source_metadata,
        source_class="published_dataset",
        api=api,
        max_source_bytes=max_source_bytes,
    )


__all__ = [
    "ArtifactCustodyError",
    "DataAnalysisAPI",
    "DataAnalysisAPIUnavailableError",
    "ProjectRunContext",
    "VerifiedSourceArtifact",
    "production_data_analysis_api",
    "read_verified_source_artifact",
    "register_source_bytes",
    "register_cod_entry",
]
