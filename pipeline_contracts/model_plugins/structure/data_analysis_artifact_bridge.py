"""Bridge immutable StructureArtifact custody into the existing Data_analysis registry.

The bridge registers the exact original structure bytes through Data_analysis'
public register_inputs API. It does not create a second registry and never
registers the normalized structure mapping in place of the source bytes.
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath
import hashlib
import json
import os
import re
from typing import Any, Mapping, Protocol


STRUCTURE_ARTIFACT_SCHEMA = "structure_artifact/1.0.0"
STRUCTURE_VALIDATION_SCHEMA = "structure_validation_report/1.0.0"
STRUCTURE_BINDING_SCHEMA = "structure_binding/1.0.0"
DATA_ANALYSIS_OBJECT_TYPE = "DataAnalysisArtifact"
_BRIDGE_MARKER = "pipeline-structure-artifact-bridge/1:"
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SUPPORTED_SOURCE_TYPES = {"USER_SUPPLIED", "PIPELINE_GENERATED"}


class StructureArtifactBridgeError(RuntimeError):
    """A StructureArtifact cannot be safely registered or resolved."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


class DataAnalysisArtifactAPI(Protocol):
    """The existing Pipeline facade over the pinned Data_analysis public API."""

    def register_inputs(
        self, project_root: str | Path, input_path: str | Path, **kwargs: Any
    ) -> dict[str, Any]: ...

    def resolve_artifact_path(self, project_root: str | Path, artifact_id: str) -> Path: ...

    def read_artifact_record(self, project_root: str | Path, artifact_id: str) -> dict[str, Any]: ...


def _canonical_bytes(value: Mapping[str, Any]) -> bytes:
    try:
        return json.dumps(
            dict(value), ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_INVALID_RECORD",
            f"record is not canonical JSON: {type(exc).__name__}",
        ) from exc


def _digest(value: Mapping[str, Any], excluded_field: str) -> str:
    return hashlib.sha256(_canonical_bytes({
        key: item for key, item in value.items() if key != excluded_field
    })).hexdigest()


def _win_long_path(path: Path) -> str | Path:
    if os.name == "nt":
        raw = os.path.abspath(str(path))
        if len(raw) >= 240 and not raw.startswith(("\\\\?\\", "\\\\.\\")):
            if raw.startswith("\\\\"):
                return "\\\\?\\UNC\\" + raw[2:]
            return "\\\\?\\" + raw
    return path


def _read_text(path: Path) -> str:
    with open(_win_long_path(path), "r", encoding="utf-8") as stream:
        return stream.read()


def _stat_size(path: Path) -> int:
    return os.stat(_win_long_path(path)).st_size


def _is_file(path: Path) -> bool:
    return os.path.isfile(_win_long_path(path))


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(_win_long_path(path), "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _required_identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_INVALID_SCOPE",
            f"{label} must be a safe non-empty identifier",
        )
    return value


def _custody_file(root: Path, relative: Any, label: str) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_PATH_INVALID",
            f"{label} must be a POSIX-relative path",
        )
    pure = PurePosixPath(relative)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_PATH_INVALID",
            f"{label} contains an unsafe path component",
        )
    current = root
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            raise StructureArtifactBridgeError(
                "STRUCTURE_ARTIFACT_BRIDGE_PATH_INVALID",
                f"{label} traverses a symlink",
            )
    try:
        resolved = Path(os.path.abspath(str(current)))
        if os.name == "nt" and not _is_file(resolved):
            raise FileNotFoundError(str(resolved))
        if os.name != "nt":
            resolved = current.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_PATH_INVALID",
            f"{label} is missing or escapes the Structure custody root",
        ) from exc
    if not _is_file(resolved):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_PATH_INVALID",
            f"{label} is not a regular file",
        )
    return resolved


def _read_custodied_json(root: Path, relative: Any, label: str) -> dict[str, Any]:
    path = _custody_file(root, relative, label)
    try:
        value = json.loads(_read_text(path))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_INVALID_RECORD",
            f"{label} is not readable UTF-8 JSON",
        ) from exc
    if not isinstance(value, dict):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_INVALID_RECORD",
            f"{label} must contain a JSON object",
        )
    return value


def _verify_record_digest(record: Mapping[str, Any], field: str, label: str) -> None:
    supplied = record.get(field)
    if not isinstance(supplied, str) or not _SHA256.fullmatch(supplied):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_DIGEST_INVALID",
            f"{label}.{field} is missing or malformed",
        )
    if supplied != _digest(record, field):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_DIGEST_MISMATCH",
            f"{label}.{field} does not match the immutable record",
        )


def _validate_structure_handoff(
    artifact: Mapping[str, Any],
    validation_report: Mapping[str, Any],
    binding: Mapping[str, Any],
    *,
    custody_root: str | Path,
) -> dict[str, Any]:
    """Recheck all source, mapping, report and binding digests before registration."""
    supplied_root = Path(custody_root).expanduser()
    if supplied_root.is_symlink():
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_PATH_INVALID",
            "Structure custody root must not be a symlink",
        )
    try:
        root = supplied_root.resolve(strict=True)
    except OSError as exc:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_PATH_INVALID",
            "Structure custody root does not exist",
        ) from exc
    if not root.is_dir():
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_PATH_INVALID",
            "Structure custody root is not a directory",
        )
    if not all(isinstance(value, Mapping) for value in (artifact, validation_report, binding)):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_INVALID_INPUT",
            "StructureArtifact, validation report and Run/target binding must be mappings",
        )

    source = dict(artifact)
    report = dict(validation_report)
    bound = dict(binding)
    if source.get("schema_version") != STRUCTURE_ARTIFACT_SCHEMA:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_SCHEMA_UNSUPPORTED",
            "unsupported StructureArtifact schema version",
        )
    source_type = source.get("source_type")
    if source_type not in _SUPPORTED_SOURCE_TYPES:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_SOURCE_TYPE_UNSUPPORTED",
            f"unsupported StructureArtifact source_type: {source_type!r}",
        )
    if source.get("scientific_validity_status") != "NOT_ASSESSED":
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_SCIENTIFIC_GATE",
            "technical custody cannot be used to assert scientific validity",
        )
    if source.get("owner_approval_status") != "NOT_REQUESTED":
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_APPROVAL_GATE",
            "the bridge must not create or imply Owner approval",
        )

    scope = {
        "project_id": _required_identifier(source.get("project_id"), "project_id"),
        "project_run_id": _required_identifier(source.get("project_run_id"), "project_run_id"),
        "target_id": _required_identifier(source.get("target_id"), "target_id"),
    }
    artifact_id = source.get("artifact_id")
    if not isinstance(artifact_id, str) or not artifact_id:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_INVALID_IDENTITY",
            "StructureArtifact artifact_id is required",
        )
    source_sha = source.get("sha256")
    if not isinstance(source_sha, str) or not _SHA256.fullmatch(source_sha):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_DIGEST_INVALID",
            "StructureArtifact.sha256 must be a lowercase SHA-256 digest",
        )
    raw_path = _custody_file(root, source.get("custody_path"), "StructureArtifact.custody_path")
    raw_sha = _file_sha256(raw_path)
    if raw_sha != source_sha or _stat_size(raw_path) != source.get("size_bytes"):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_SOURCE_BYTES_MISMATCH",
            "original StructureArtifact bytes or size differ from the immutable SHA-256",
        )
    stored_artifact = _read_custodied_json(
        root, source.get("artifact_record_path"), "StructureArtifact.artifact_record_path"
    )
    if stored_artifact != source:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_IDENTITY_CONFLICT",
            "supplied StructureArtifact differs from its immutable custody record",
        )
    _verify_record_digest(source, "record_sha256", "StructureArtifact")
    if any(stored_artifact.get(key) != value for key, value in scope.items()):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_SCOPE_MISMATCH",
            "StructureArtifact Project/Run/target binding is inconsistent",
        )

    if report.get("schema_version") != STRUCTURE_VALIDATION_SCHEMA or report.get("status") != "PASS":
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_VALIDATION_REQUIRED",
            "a passing structure_validation_report/1.0.0 is required",
        )
    if report.get("scientific_validity_status") != "NOT_ASSESSED" or report.get("owner_approval_status") != "NOT_REQUESTED":
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_SCIENTIFIC_GATE",
            "validation report must remain technical-only and unapproved",
        )
    _verify_record_digest(report, "report_sha256", "validation report")
    if any(report.get(key) != value for key, value in scope.items()):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_SCOPE_MISMATCH",
            "validation report belongs to a different Project/Run/target",
        )
    if report.get("artifact_id") != artifact_id or report.get("artifact_sha256") != source_sha:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_STALE_REPORT",
            "validation report does not identify these exact source bytes",
        )

    mapping_path = _custody_file(
        root, report.get("derived_structure_path"), "validation_report.derived_structure_path"
    )
    mapping_sha = _file_sha256(mapping_path)
    if mapping_sha != report.get("derived_structure_sha256"):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_DERIVED_MAPPING_MISMATCH",
            "derived normalized mapping does not match its reported SHA-256",
        )
    try:
        mapping = json.loads(_read_text(mapping_path))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_DERIVED_MAPPING_INVALID",
            "derived normalized mapping is not valid UTF-8 JSON",
        ) from exc
    if not isinstance(mapping, dict) or mapping != report.get("structure_mapping"):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_DERIVED_MAPPING_MISMATCH",
            "derived mapping bytes differ from the validation report",
        )
    fingerprint = report.get("structure_fingerprint_sha256")
    if not isinstance(fingerprint, str) or not _SHA256.fullmatch(fingerprint):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_DIGEST_INVALID",
            "structure_fingerprint_sha256 is missing or malformed",
        )
    if mapping.get("structure_fingerprint_sha256") != fingerprint:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_DERIVED_MAPPING_MISMATCH",
            "normalized mapping fingerprint differs from the validation report",
        )
    mapping_source = mapping.get("source")
    if not isinstance(mapping_source, Mapping):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_DERIVED_MAPPING_INVALID",
            "normalized mapping has no source identity",
        )
    if mapping_source.get("artifact_id") != artifact_id or mapping_source.get("sha256") != source_sha:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_DERIVED_MAPPING_MISMATCH",
            "normalized mapping does not retain the original StructureArtifact identity",
        )
    if mapping_source.get("source_type") != source_type:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_DERIVED_MAPPING_MISMATCH",
            "normalized mapping source_type differs from StructureArtifact",
        )
    report_path = _read_custodied_json(
        root, report.get("validation_report_path"), "validation_report.validation_report_path"
    )
    if report_path != report:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_STALE_REPORT",
            "supplied validation report differs from its immutable custody record",
        )

    if bound.get("schema_version") != STRUCTURE_BINDING_SCHEMA:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_BINDING_REQUIRED",
            "a versioned exact Run/target structure binding is required",
        )
    if bound.get("binding_status") != "BOUND_TO_EXACT_RUN_TARGET":
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_BINDING_REQUIRED",
            "StructureArtifact has no exact Run/target binding",
        )
    if bound.get("scientific_validity_status") != "NOT_ASSESSED" or bound.get("owner_approval_status") != "NOT_REQUESTED":
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_APPROVAL_GATE",
            "binding must not create or imply scientific approval",
        )
    _verify_record_digest(bound, "binding_sha256", "structure binding")
    if any(bound.get(key) != value for key, value in scope.items()):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_SCOPE_MISMATCH",
            "binding belongs to a different Project/Run/target",
        )
    if (
        bound.get("source_type") != source_type
        or bound.get("artifact_id") != artifact_id
        or bound.get("artifact_sha256") != source_sha
        or bound.get("validation_report_id") != report.get("report_id")
        or bound.get("validation_report_sha256") != report.get("report_sha256")
        or bound.get("structure_fingerprint_sha256") != fingerprint
        or bound.get("derived_structure_sha256") != mapping_sha
    ):
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_BINDING_MISMATCH",
            "binding does not identify this exact source and validation report",
        )
    binding_path = _read_custodied_json(
        root, bound.get("binding_path"), "structure_binding.binding_path"
    )
    if binding_path != bound:
        raise StructureArtifactBridgeError(
            "STRUCTURE_ARTIFACT_BRIDGE_BINDING_MISMATCH",
            "supplied Run/target binding differs from its immutable custody record",
        )

    return {
        "custody_root": root,
        "source_path": raw_path,
        "artifact": source,
        "validation_report": report,
        "binding": bound,
        "scope": scope,
        "source_type": source_type,
        "source_sha256": source_sha,
        "derived_structure_sha256": mapping_sha,
        "structure_fingerprint_sha256": fingerprint,
    }


def _marker_payload(verified: Mapping[str, Any]) -> dict[str, str]:
    return {
        **dict(verified["scope"]),
        "source_type": str(verified["source_type"]),
        "source_sha256": str(verified["source_sha256"]),
        "derived_structure_sha256": str(verified["derived_structure_sha256"]),
        "structure_fingerprint_sha256": str(verified["structure_fingerprint_sha256"]),
    }


def _marker(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        dict(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return _BRIDGE_MARKER + encoded


class StructureDataAnalysisArtifactRegistrar:
    """Callable #255 registrar: StructureArtifact + report + binding -> canonical ObjectRef."""

    def __init__(
        self,
        *,
        custody_root: str | Path,
        data_analysis_api: DataAnalysisArtifactAPI,
        data_analysis_project_root: str | Path,
    ) -> None:
        required_methods = ("register_inputs", "resolve_artifact_path", "read_artifact_record")
        missing = [name for name in required_methods if not callable(getattr(data_analysis_api, name, None))]
        if missing:
            from pipeline_contracts.integrations.data_analysis import DataAnalysisIntegrationUnavailable
            raise DataAnalysisIntegrationUnavailable(
                "pinned Data_analysis Artifact API is unavailable or incomplete; "
                f"missing public methods: {', '.join(missing)}"
            )
        self.custody_root = Path(custody_root).expanduser()
        self.data_analysis_api = data_analysis_api
        project_root = Path(data_analysis_project_root).expanduser()
        if project_root.is_symlink():
            raise StructureArtifactBridgeError(
                "DATA_ANALYSIS_PROJECT_ROOT_INVALID",
                "Data_analysis project root must not be a symlink",
            )
        try:
            self.data_analysis_project_root = project_root.resolve(strict=True)
        except OSError as exc:
            from pipeline_contracts.integrations.data_analysis import DataAnalysisIntegrationUnavailable
            raise DataAnalysisIntegrationUnavailable(
                "the existing Data_analysis project workspace is unavailable"
            ) from exc
        if not self.data_analysis_project_root.is_dir():
            raise StructureArtifactBridgeError(
                "DATA_ANALYSIS_PROJECT_ROOT_INVALID",
                "Data_analysis project root must be an existing directory",
            )

    def _resolve_and_verify(self, artifact_id: str, source_sha: str, size_bytes: int) -> tuple[dict[str, Any], Path]:
        record = self.data_analysis_api.read_artifact_record(
            self.data_analysis_project_root, artifact_id
        )
        if not isinstance(record, Mapping) or record.get("artifact_id") != artifact_id:
            raise StructureArtifactBridgeError(
                "DATA_ANALYSIS_ARTIFACT_READBACK_FAILED",
                "Data_analysis registry returned a conflicting Artifact record identity",
            )
        if record.get("sha256") != source_sha or record.get("size_bytes") != size_bytes:
            raise StructureArtifactBridgeError(
                "DATA_ANALYSIS_ARTIFACT_READBACK_FAILED",
                "Data_analysis registry record does not preserve the original source SHA/size",
            )
        path = Path(self.data_analysis_api.resolve_artifact_path(
            self.data_analysis_project_root, artifact_id
        )).expanduser().resolve(strict=True)
        try:
            path.relative_to(self.data_analysis_project_root)
        except ValueError as exc:
            raise StructureArtifactBridgeError(
                "DATA_ANALYSIS_ARTIFACT_READBACK_FAILED",
                "Data_analysis resolver returned a path outside its project workspace",
            ) from exc
        if not _is_file(path) or _stat_size(path) != size_bytes or _file_sha256(path) != source_sha:
            raise StructureArtifactBridgeError(
                "DATA_ANALYSIS_ARTIFACT_READBACK_FAILED",
                "independent Data_analysis read-back is not byte-for-byte identical to the source",
            )
        return dict(record), path

    def _find_existing(self, marker_payload: Mapping[str, Any], expected_marker: str,
                       source_sha: str, size_bytes: int) -> tuple[dict[str, Any], Path] | None:
        root = self.data_analysis_project_root
        registry_root = root / "registry"
        artifact_dir = registry_root / "artifacts"
        if registry_root.is_symlink() or artifact_dir.is_symlink():
            raise StructureArtifactBridgeError(
                "DATA_ANALYSIS_REGISTRY_INVALID",
                "the existing Data_analysis Artifact registry must not contain symlink roots",
            )
        if not artifact_dir.exists():
            return None
        if not artifact_dir.is_dir():
            raise StructureArtifactBridgeError(
                "DATA_ANALYSIS_REGISTRY_INVALID",
                "the existing Data_analysis Artifact registry path is not a directory",
            )
        scope = {key: marker_payload[key] for key in ("project_id", "project_run_id", "target_id")}
        for record_path in sorted(artifact_dir.glob("*.json")):
            if record_path.is_symlink() or not record_path.is_file():
                raise StructureArtifactBridgeError(
                    "DATA_ANALYSIS_REGISTRY_INVALID",
                    "the existing Data_analysis Artifact registry contains a non-regular record",
                )
            artifact_id = record_path.stem
            record = self.data_analysis_api.read_artifact_record(root, artifact_id)
            received_from = record.get("received_from")
            if not isinstance(received_from, str) or not received_from.startswith(_BRIDGE_MARKER):
                continue
            try:
                existing_payload = json.loads(received_from[len(_BRIDGE_MARKER):])
            except json.JSONDecodeError as exc:
                raise StructureArtifactBridgeError(
                    "DATA_ANALYSIS_REGISTRY_INVALID",
                    f"malformed Structure bridge provenance in {artifact_id}",
                ) from exc
            if not isinstance(existing_payload, dict):
                raise StructureArtifactBridgeError(
                    "DATA_ANALYSIS_REGISTRY_INVALID",
                    f"malformed Structure bridge provenance in {artifact_id}",
                )
            if any(existing_payload.get(key) != value for key, value in scope.items()):
                continue
            if existing_payload.get("source_sha256") != source_sha:
                continue
            if existing_payload != dict(marker_payload) or received_from != expected_marker:
                raise StructureArtifactBridgeError(
                    "DATA_ANALYSIS_ARTIFACT_CONFLICT",
                    "the same original bytes and Project/Run/target already have conflicting bridge metadata; "
                    "the existing Artifact will not be overwritten",
                )
            if record.get("source_class") != (
                "other" if marker_payload["source_type"] == "USER_SUPPLIED" else "computational_output"
            ):
                raise StructureArtifactBridgeError(
                    "DATA_ANALYSIS_ARTIFACT_CONFLICT",
                    "an existing same-scope Artifact has a conflicting source classification",
                )
            return self._resolve_and_verify(artifact_id, source_sha, size_bytes)
        return None

    def register_with_provenance(
        self,
        structure_artifact: Mapping[str, Any],
        validation_report: Mapping[str, Any],
        run_target_binding: Mapping[str, Any],
    ) -> dict[str, Any]:
        verified = _validate_structure_handoff(
            structure_artifact, validation_report, run_target_binding,
            custody_root=self.custody_root,
        )
        source_path = Path(verified["source_path"])
        size_bytes = _stat_size(source_path)
        source_sha = str(verified["source_sha256"])
        if _file_sha256(source_path) != source_sha:
            raise StructureArtifactBridgeError(
                "STRUCTURE_ARTIFACT_BRIDGE_SOURCE_BYTES_MISMATCH",
                "source bytes changed immediately before Data_analysis registration",
            )

        marker_payload = _marker_payload(verified)
        received_from = _marker(marker_payload)
        existing = self._find_existing(marker_payload, received_from, source_sha, size_bytes)
        registration_status = "REUSED"
        if existing is None:
            source_class = (
                "other" if verified["source_type"] == "USER_SUPPLIED" else "computational_output"
            )
            manifest = self.data_analysis_api.register_inputs(
                self.data_analysis_project_root,
                source_path,
                source_class=source_class,
                received_from=received_from,
            )
            if not isinstance(manifest, Mapping):
                raise StructureArtifactBridgeError(
                    "DATA_ANALYSIS_REGISTRATION_FAILED",
                    "Data_analysis register_inputs did not return a registration manifest",
                )
            artifact_ids = manifest.get("artifact_ids")
            if (
                manifest.get("registered_count") != 1
                or not isinstance(artifact_ids, list)
                or len(artifact_ids) != 1
                or manifest.get("failures")
            ):
                raise StructureArtifactBridgeError(
                    "DATA_ANALYSIS_REGISTRATION_FAILED",
                    "Data_analysis register_inputs did not register exactly one source Artifact",
                )
            artifact_id = artifact_ids[0]
            if not isinstance(artifact_id, str) or not artifact_id:
                raise StructureArtifactBridgeError(
                    "DATA_ANALYSIS_REGISTRATION_FAILED",
                    "Data_analysis returned an invalid Artifact ID",
                )
            record, resolved = self._resolve_and_verify(artifact_id, source_sha, size_bytes)
            if record.get("received_from") != received_from or record.get("source_class") != source_class:
                raise StructureArtifactBridgeError(
                    "DATA_ANALYSIS_REGISTRATION_FAILED",
                    "registered Artifact provenance or source classification differs from the request",
                )
            existing = (record, resolved)
            registration_status = "REGISTERED"
        record, resolved = existing
        artifact_id = str(record["artifact_id"])
        object_ref = {
            "object_type": DATA_ANALYSIS_OBJECT_TYPE,
            "object_id": artifact_id,
            "schema_version": str(record["schema_version"]),
            "sha256": source_sha,
        }
        relative_path = resolved.relative_to(self.data_analysis_project_root).as_posix()
        record_path = self.data_analysis_project_root / "registry" / "artifacts" / f"{artifact_id}.json"
        return {
            "registration_status": registration_status,
            "object_ref": object_ref,
            "locator": {
                "source_system": "Data_analysis",
                "data_analysis_project_root": str(self.data_analysis_project_root),
                "stored_relative_path": relative_path,
                "resolved_path": str(resolved),
                "uri": resolved.as_uri(),
                "record_path": str(record_path),
                "format_id": record.get("format_id"),
                "structure_format": verified["artifact"].get("format"),
            },
            "provenance": {
                **dict(verified["scope"]),
                "source_type": verified["source_type"],
                "structure_artifact_id": verified["artifact"]["artifact_id"],
                "source_sha256": source_sha,
                "validation_report_id": verified["validation_report"]["report_id"],
                "validation_report_sha256": verified["validation_report"]["report_sha256"],
                "binding_id": verified["binding"]["binding_id"],
                "binding_sha256": verified["binding"]["binding_sha256"],
                "derived_structure_sha256": verified["derived_structure_sha256"],
                "structure_fingerprint_sha256": verified["structure_fingerprint_sha256"],
            },
        }

    def __call__(
        self,
        structure_artifact: Mapping[str, Any],
        validation_report: Mapping[str, Any],
        run_target_binding: Mapping[str, Any],
    ) -> dict[str, str]:
        """Return exactly the canonical four-field ObjectRef expected by ModelRecipe."""
        return self.register_with_provenance(
            structure_artifact, validation_report, run_target_binding
        )["object_ref"]


def make_structure_artifact_registrar(
    *,
    custody_root: str | Path,
    data_analysis_api: DataAnalysisArtifactAPI,
    data_analysis_project_root: str | Path,
) -> StructureDataAnalysisArtifactRegistrar:
    """Create the callable registrar callback consumed by the Planner/Builder executor."""
    return StructureDataAnalysisArtifactRegistrar(
        custody_root=custody_root,
        data_analysis_api=data_analysis_api,
        data_analysis_project_root=data_analysis_project_root,
    )


__all__ = [
    "DATA_ANALYSIS_OBJECT_TYPE",
    "StructureArtifactBridgeError",
    "StructureDataAnalysisArtifactRegistrar",
    "make_structure_artifact_registrar",
]
