"""Fail-closed bridge from prepared CalculationInput packages to Data_analysis.

The Data_analysis Artifact Registry remains the only Artifact store. This
bridge registers the exact immutable package files through its public
register_inputs API, then independently reads back every Artifact and SHA.
It does not authorize execution or assess scientific validity.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import Any, Mapping


_MARKER_PREFIX = "pipeline-calculation-input-handoff/1:"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ARTIFACT_ID = re.compile(r"^ART-[A-F0-9]{16}$")


class CalculationInputArtifactBridgeError(RuntimeError):
    """A prepared calculation-input package cannot be registered safely."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


def _sha_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_bytes(value: Mapping[str, Any]) -> bytes:
    try:
        return json.dumps(
            dict(value), ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_INVALID_JSON",
            f"record is not canonical JSON: {type(exc).__name__}",
        ) from exc



def _has_symlink_component(path: str | Path) -> bool:
    absolute = Path(os.path.abspath(Path(path).expanduser()))
    current = Path(absolute.anchor) if absolute.anchor else Path()
    parts = absolute.parts[1:] if absolute.anchor else absolute.parts
    for part in parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _safe_identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_SCOPE_INVALID",
            f"{label} must be a safe non-empty identifier",
        )
    return value


def _safe_package_file(root: Path, relative: Any, label: str) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
            f"{label} must be a POSIX-relative path",
        )
    pure = PurePosixPath(relative)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
            f"{label} contains an unsafe path component",
        )
    current = root
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            raise CalculationInputArtifactBridgeError(
                "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
                f"{label} traverses a symlink",
            )
    try:
        resolved = current.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
            f"{label} is missing or escapes the handoff package",
        ) from exc
    if not resolved.is_file():
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
            f"{label} is not a regular file",
        )
    return resolved


def _package_inventory(root: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise CalculationInputArtifactBridgeError(
                "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
                f"package contains a symlink: {path.relative_to(root).as_posix()}",
            )
        if path.is_dir():
            continue
        if not path.is_file():
            raise CalculationInputArtifactBridgeError(
                "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
                f"package contains a non-regular file: {path.relative_to(root).as_posix()}",
            )
        relative = path.relative_to(root).as_posix()
        files[relative] = path
    return files


def _read_package(root: Path, handoff: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Path]]:
    if root.is_symlink():
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
            "handoff package root must not be a symlink",
        )
    try:
        resolved_root = root.resolve(strict=True)
    except OSError as exc:
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
            "handoff package root does not exist",
        ) from exc
    if not resolved_root.is_dir():
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
            "handoff package root is not a directory",
        )

    manifest_path = _safe_package_file(
        resolved_root, "handoff_manifest.json", "handoff_manifest.json"
    )
    manifest_bytes = manifest_path.read_bytes()
    expected_manifest_file_sha = handoff.get("handoff_manifest_sha256")
    if not isinstance(expected_manifest_file_sha, str) or not _SHA256.fullmatch(expected_manifest_file_sha):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_MANIFEST_SHA_INVALID",
            "handoff result does not carry a lowercase manifest file SHA-256",
        )
    if _sha_bytes(manifest_bytes) != expected_manifest_file_sha:
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_MANIFEST_SHA_MISMATCH",
            "handoff_manifest.json bytes differ from the writer receipt",
        )
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_MANIFEST_INVALID",
            "handoff_manifest.json is not valid UTF-8 JSON",
        ) from exc
    if not isinstance(manifest, dict) or manifest != handoff.get("manifest"):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_MANIFEST_CONFLICT",
            "the supplied handoff manifest differs from the immutable manifest file",
        )
    supplied_digest = manifest.get("manifest_sha256")
    expected_digest = _sha_bytes(_canonical_bytes({
        key: value for key, value in manifest.items() if key != "manifest_sha256"
    }))
    if supplied_digest != expected_digest:
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_MANIFEST_SHA_MISMATCH",
            "manifest_sha256 does not match the canonical manifest body",
        )
    if manifest.get("schema_version") != "calculation_input_handoff/1.0.0":
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_SCHEMA_UNSUPPORTED",
            "unsupported calculation-input handoff schema version",
        )
    if (
        handoff.get("status") != "PREPARED_NOT_REGISTERED"
        or manifest.get("handoff_status") != "PREPARED_NOT_REGISTERED"
        or manifest.get("artifact_registration_status") != "NOT_PERFORMED"
    ):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_STATE_INVALID",
            "only an unregistered prepared-input package may enter this registration bridge",
        )
    if (
        handoff.get("execution_authorized") is not False
        or handoff.get("scientifically_approved") is not False
        or manifest.get("execution_authorized") is not False
        or manifest.get("scientifically_approved") is not False
        or manifest.get("owner_approval_status") != "NOT_REQUESTED"
    ):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_APPROVAL_GATE",
            "prepared-input registration cannot inherit execution authorization or scientific approval",
        )

    input_record = manifest.get("input")
    if not isinstance(input_record, Mapping):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_INPUT_INVALID",
            "manifest.input must be an object",
        )
    input_path = _safe_package_file(
        resolved_root, input_record.get("path"), "manifest.input.path"
    )
    input_sha = input_record.get("sha256")
    input_size = input_record.get("size_bytes")
    if (
        not isinstance(input_sha, str) or not _SHA256.fullmatch(input_sha)
        or isinstance(input_size, bool) or not isinstance(input_size, int) or input_size < 0
        or _sha_file(input_path) != input_sha or input_path.stat().st_size != input_size
    ):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_INPUT_SHA_MISMATCH",
            "calculation input bytes do not match the manifest SHA/size",
        )

    contract_relative = input_record.get("calculation_input_path")
    contract_path = _safe_package_file(
        resolved_root, contract_relative, "manifest.input.calculation_input_path"
    )
    contract_bytes = contract_path.read_bytes()
    contract_sha = input_record.get("calculation_input_sha256")
    if not isinstance(contract_sha, str) or not _SHA256.fullmatch(contract_sha) or _sha_bytes(contract_bytes) != contract_sha:
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_CONTRACT_SHA_MISMATCH",
            "calculation_input.json bytes do not match the manifest contract SHA",
        )
    try:
        calculation_input = json.loads(contract_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_CONTRACT_INVALID",
            "calculation_input.json is not valid UTF-8 JSON",
        ) from exc
    if not isinstance(calculation_input, dict):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_CONTRACT_INVALID",
            "calculation_input.json must contain an object",
        )
    contract_file = calculation_input.get("file")
    if (
        calculation_input.get("validation_status") != "PASS"
        or not isinstance(contract_file, Mapping)
        or contract_file.get("sha256") != input_sha
        or contract_file.get("size_bytes") != input_size
        or contract_file.get("path") != input_record.get("path")
        or calculation_input.get("run_id") != manifest.get("run_id")
        or calculation_input.get("target_id") != manifest.get("target_id")
        or calculation_input.get("backend_id") != manifest.get("backend_id")
        or calculation_input.get("structure_ref") != manifest.get("structure_ref")
        or calculation_input.get("format_id") != manifest.get("format_id")
    ):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_CONTRACT_MISMATCH",
            "CalculationInput identity does not match its handoff manifest",
        )

    dependencies = manifest.get("dependencies")
    if not isinstance(dependencies, list):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_DEPENDENCIES_INVALID",
            "manifest.dependencies must be a list",
        )
    expected_paths = {
        "handoff_manifest.json",
        str(input_record.get("path")),
        str(contract_relative),
    }
    dependency_roles: set[str] = set()
    for index, dependency in enumerate(dependencies):
        if not isinstance(dependency, Mapping):
            raise CalculationInputArtifactBridgeError(
                "CALCULATION_INPUT_HANDOFF_DEPENDENCIES_INVALID",
                f"manifest.dependencies[{index}] must be an object",
            )
        role = _safe_identifier(dependency.get("role"), f"dependencies[{index}].role")
        if role in dependency_roles:
            raise CalculationInputArtifactBridgeError(
                "CALCULATION_INPUT_HANDOFF_DEPENDENCIES_INVALID",
                f"duplicate dependency role {role!r}",
            )
        dependency_roles.add(role)
        dependency_path = _safe_package_file(
            resolved_root, dependency.get("path"), f"dependencies[{index}].path"
        )
        dependency_sha = dependency.get("sha256")
        dependency_size = dependency.get("size_bytes")
        if (
            not isinstance(dependency_sha, str) or not _SHA256.fullmatch(dependency_sha)
            or isinstance(dependency_size, bool) or not isinstance(dependency_size, int) or dependency_size < 0
            or _sha_file(dependency_path) != dependency_sha
            or dependency_path.stat().st_size != dependency_size
        ):
            raise CalculationInputArtifactBridgeError(
                "CALCULATION_INPUT_HANDOFF_DEPENDENCY_SHA_MISMATCH",
                f"dependency {role!r} bytes do not match their manifest SHA/size",
            )
        expected_paths.add(str(dependency.get("path")))

    inventory = _package_inventory(resolved_root)
    if set(inventory) != expected_paths:
        missing = sorted(expected_paths.difference(inventory))
        unexpected = sorted(set(inventory).difference(expected_paths))
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_INVENTORY_MISMATCH",
            f"package inventory differs from manifest; missing={missing}, unexpected={unexpected}",
        )
    return manifest, calculation_input, inventory


def _verified_artifact(
    api: Any,
    project_root: Path,
    artifact_id: str,
    expected_sha: str,
    expected_size: int,
) -> tuple[dict[str, Any], Path]:
    if not _ARTIFACT_ID.fullmatch(artifact_id):
        raise CalculationInputArtifactBridgeError(
            "DATA_ANALYSIS_ARTIFACT_ID_INVALID",
            "Data_analysis returned an invalid Artifact ID",
        )
    try:
        record = api.read_artifact_record(project_root, artifact_id)
        if not isinstance(record, Mapping) or record.get("artifact_id") != artifact_id:
            raise ValueError("Artifact registry returned a conflicting identity")
        if record.get("sha256") != expected_sha or record.get("size_bytes") != expected_size:
            raise ValueError("Artifact record does not preserve the expected SHA/size")
        resolved_candidate = Path(api.resolve_artifact_path(project_root, artifact_id)).expanduser()
        if _has_symlink_component(resolved_candidate):
            raise ValueError("Artifact resolver returned a path traversing a symlink")
        resolved = resolved_candidate.resolve(strict=True)
        resolved.relative_to(project_root)
        if (
            not resolved.is_file()
            or resolved.is_symlink()
            or resolved.stat().st_size != expected_size
            or _sha_file(resolved) != expected_sha
        ):
            raise ValueError("Artifact resolver read-back is not byte-for-byte identical")
    except Exception as exc:
        raise CalculationInputArtifactBridgeError(
            "DATA_ANALYSIS_ARTIFACT_READBACK_FAILED",
            f"Artifact {artifact_id!r} failed independent read-back: {type(exc).__name__}: {exc}",
        ) from exc
    return dict(record), resolved


def _object_ref(record: Mapping[str, Any], digest: str) -> dict[str, str]:
    return {
        "object_type": "DataAnalysisArtifact",
        "object_id": str(record["artifact_id"]),
        "schema_version": str(record["schema_version"]),
        "sha256": digest,
    }


def register_prepared_calculation_input_handoff(
    handoff: Mapping[str, Any],
    *,
    project_id: str,
    project_run_id: str,
    target_id: str,
    data_analysis_api: Any,
    data_analysis_project_root: str | Path,
) -> dict[str, Any]:
    """Register and read back an immutable prepared-input package in Data_analysis.

    Only the existing public Data_analysis API is used. Every package member is
    registered as an Artifact, then independently reopened and SHA-checked.
    The registration receipt is a projection outside the immutable package;
    the package itself keeps its original PREPARED_NOT_REGISTERED manifest.
    """
    project = _safe_identifier(project_id, "project_id")
    run = _safe_identifier(project_run_id, "project_run_id")
    target = _safe_identifier(target_id, "target_id")
    for method in ("register_inputs", "read_artifact_record", "resolve_artifact_path"):
        if not callable(getattr(data_analysis_api, method, None)):
            raise CalculationInputArtifactBridgeError(
                "DATA_ANALYSIS_API_UNAVAILABLE",
                f"existing Data_analysis public API is missing {method}()",
            )

    root_arg = Path(data_analysis_project_root).expanduser()
    if root_arg.is_symlink():
        raise CalculationInputArtifactBridgeError(
            "DATA_ANALYSIS_PROJECT_ROOT_INVALID",
            "Data_analysis project root must not be a symlink",
        )
    try:
        data_root = root_arg.resolve(strict=True)
    except OSError as exc:
        raise CalculationInputArtifactBridgeError(
            "DATA_ANALYSIS_PROJECT_ROOT_INVALID",
            "Data_analysis project root does not exist",
        ) from exc
    if not data_root.is_dir():
        raise CalculationInputArtifactBridgeError(
            "DATA_ANALYSIS_PROJECT_ROOT_INVALID",
            "Data_analysis project root must be a directory",
        )

    raw_handoff_dir = handoff.get("handoff_dir") if isinstance(handoff, Mapping) else None
    if not isinstance(raw_handoff_dir, str) or not raw_handoff_dir.strip():
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_INVALID",
            "handoff_dir is required",
        )
    raw_root = Path(raw_handoff_dir).expanduser()
    if raw_root.is_symlink():
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
            "handoff package root must not be a symlink",
        )
    try:
        package_root = raw_root.resolve(strict=True)
    except OSError as exc:
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_PATH_INVALID",
            "handoff package directory does not exist",
        ) from exc

    manifest, contract, inventory = _read_package(package_root, handoff)
    if (
        manifest.get("project_id") != project
        or manifest.get("run_id") != run
        or manifest.get("target_id") != target
    ):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_SCOPE_MISMATCH",
            "Project/Run/target identifiers do not match the immutable handoff manifest",
        )
    structure_ref = manifest.get("structure_ref")
    if not isinstance(structure_ref, Mapping):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_STRUCTURE_REF_INVALID",
            "a source structure Artifact reference is required",
        )
    structure_id = structure_ref.get("artifact_id")
    structure_sha = structure_ref.get("sha256")
    if (
        not isinstance(structure_id, str)
        or not _ARTIFACT_ID.fullmatch(structure_id)
        or not isinstance(structure_sha, str)
        or not _SHA256.fullmatch(structure_sha)
    ):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_STRUCTURE_REF_INVALID",
            "structure_ref must contain a canonical Data_analysis Artifact ID and SHA-256",
        )
    structure_seed = data_analysis_api.read_artifact_record(data_root, structure_id)
    if not isinstance(structure_seed, Mapping):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_STRUCTURE_REF_INVALID",
            "Data_analysis did not return the referenced source Structure Artifact record",
        )
    structure_size = structure_seed.get("size_bytes")
    if isinstance(structure_size, bool) or not isinstance(structure_size, int) or structure_size < 0:
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_STRUCTURE_REF_INVALID",
            "source Structure Artifact record has an invalid size_bytes",
        )
    structure_record, structure_path = _verified_artifact(
        data_analysis_api, data_root, structure_id, structure_sha, structure_size
    )

    dependency_sha_rows = [
        {
            "role": item["role"],
            "path": item["path"],
            "sha256": item["sha256"],
            "size_bytes": item["size_bytes"],
            "source_evidence_id": item["source_evidence_id"],
        }
        for item in manifest.get("dependencies", [])
    ]
    if not isinstance(manifest.get("plan_sha256"), str) or not _SHA256.fullmatch(manifest["plan_sha256"]):
        raise CalculationInputArtifactBridgeError(
            "CALCULATION_INPUT_HANDOFF_PLAN_SHA_INVALID",
            "manifest.plan_sha256 must be a lowercase SHA-256 digest",
        )
    marker_payload = {
        "schema_version": "calculation_input_artifact_registration/1.0.0",
        "project_id": project,
        "project_run_id": run,
        "target_id": target,
        "handoff_id": manifest["handoff_id"],
        "manifest_sha256": handoff["handoff_manifest_sha256"],
        "plan_id": manifest["plan_id"],
        "plan_sha256": manifest["plan_sha256"],
        "input_sha256": manifest["input"]["sha256"],
        "structure_artifact_id": structure_id,
        "structure_sha256": structure_sha,
        "dependencies": dependency_sha_rows,
    }
    marker = _MARKER_PREFIX + _canonical_bytes(marker_payload).decode("utf-8")
    expected_by_path: dict[str, tuple[str, int]] = {
        relative: (_sha_file(path), path.stat().st_size)
        for relative, path in inventory.items()
    }

    registry_dir = data_root / "registry" / "artifacts"
    if registry_dir.is_symlink():
        raise CalculationInputArtifactBridgeError(
            "DATA_ANALYSIS_REGISTRY_INVALID",
            "Data_analysis artifact registry path must not be a symlink",
        )
    existing_by_path: dict[str, dict[str, Any]] = {}
    existing_status: str | None = None
    if registry_dir.exists():
        if not registry_dir.is_dir():
            raise CalculationInputArtifactBridgeError(
                "DATA_ANALYSIS_REGISTRY_INVALID",
                "Data_analysis artifact registry path is not a directory",
            )
        for record_file in sorted(registry_dir.glob("*.json")):
            if record_file.is_symlink() or not record_file.is_file():
                raise CalculationInputArtifactBridgeError(
                    "DATA_ANALYSIS_REGISTRY_INVALID",
                    "Data_analysis artifact registry contains a non-regular record",
                )
            artifact_id = record_file.stem
            if not _ARTIFACT_ID.fullmatch(artifact_id):
                continue
            record = data_analysis_api.read_artifact_record(data_root, artifact_id)
            received_from = record.get("received_from")
            if received_from != marker:
                continue
            relative = record.get("received_relative_path")
            if not isinstance(relative, str) or relative not in expected_by_path or relative in existing_by_path:
                raise CalculationInputArtifactBridgeError(
                    "DATA_ANALYSIS_ARTIFACT_CONFLICT",
                    "an existing package registration has conflicting file inventory metadata",
                )
            digest, size = expected_by_path[relative]
            verified_record, resolved = _verified_artifact(
                data_analysis_api, data_root, artifact_id, digest, size
            )
            if (
                verified_record.get("source_class") != "other"
                or verified_record.get("project_id") != project
                or verified_record.get("project_run_id") != run
                or verified_record.get("task_id") != manifest["plan_id"]
            ):
                raise CalculationInputArtifactBridgeError(
                    "DATA_ANALYSIS_ARTIFACT_CONFLICT",
                    "reused Artifact has conflicting Project/Run/plan lineage",
                )
            existing_by_path[relative] = {
                "record": verified_record,
                "path": resolved,
            }
        if existing_by_path:
            if set(existing_by_path) != set(expected_by_path):
                raise CalculationInputArtifactBridgeError(
                    "DATA_ANALYSIS_ARTIFACT_CONFLICT",
                    "an existing registration for this handoff is incomplete; it will not be overwritten",
                )
            existing_status = "REUSED"

    registration_status = existing_status or "REGISTERED"
    if existing_status is None:
        result = data_analysis_api.register_inputs(
            data_root,
            package_root,
            source_class="other",
            received_from=marker,
            project_id=project,
            project_run_id=run,
            task_id=manifest["plan_id"],
            calculation_family=str(manifest["backend_id"]).upper(),
            metadata={
                "artifact_role": "prepared_calculation_input_package",
                "handoff_id": manifest["handoff_id"],
                "data_classification": manifest["data_classification"],
            },
            provenance={
                "plan_id": manifest["plan_id"],
                "plan_sha256": manifest["plan_sha256"],
                "handoff_manifest_sha256": handoff["handoff_manifest_sha256"],
                "input_sha256": manifest["input"]["sha256"],
                "structure_artifact_id": structure_id,
                "structure_sha256": structure_sha,
            },
        )
        if (
            not isinstance(result, Mapping)
            or result.get("registered_count") != len(expected_by_path)
            or result.get("failures")
            or not isinstance(result.get("artifact_ids"), list)
            or len(result["artifact_ids"]) != len(expected_by_path)
        ):
            raise CalculationInputArtifactBridgeError(
                "DATA_ANALYSIS_REGISTRATION_FAILED",
                "register_inputs did not register every package member exactly once",
            )
        for artifact_id in result["artifact_ids"]:
            if not isinstance(artifact_id, str) or not _ARTIFACT_ID.fullmatch(artifact_id):
                raise CalculationInputArtifactBridgeError(
                    "DATA_ANALYSIS_REGISTRATION_FAILED",
                    "register_inputs returned an invalid Artifact ID",
                )
            record = data_analysis_api.read_artifact_record(data_root, artifact_id)
            relative = record.get("received_relative_path")
            if not isinstance(relative, str) or relative not in expected_by_path or relative in existing_by_path:
                raise CalculationInputArtifactBridgeError(
                    "DATA_ANALYSIS_REGISTRATION_FAILED",
                    "register_inputs returned duplicate or unexpected package paths",
                )
            digest, size = expected_by_path[relative]
            verified_record, resolved = _verified_artifact(
                data_analysis_api, data_root, artifact_id, digest, size
            )
            if (
                verified_record.get("received_from") != marker
                or verified_record.get("source_class") != "other"
                or verified_record.get("project_id") != project
                or verified_record.get("project_run_id") != run
                or verified_record.get("task_id") != manifest["plan_id"]
            ):
                raise CalculationInputArtifactBridgeError(
                    "DATA_ANALYSIS_REGISTRATION_FAILED",
                    "registered Artifact lost the prepared-input source marker or classification",
                )
            existing_by_path[relative] = {
                "record": verified_record,
                "path": resolved,
            }
        if set(existing_by_path) != set(expected_by_path):
            raise CalculationInputArtifactBridgeError(
                "DATA_ANALYSIS_REGISTRATION_FAILED",
                "registered Artifact set does not cover the exact package inventory",
            )

    refs: dict[str, Any] = {}
    artifacts: dict[str, dict[str, Any]] = {}
    for relative, pair in sorted(existing_by_path.items()):
        record = pair["record"]
        digest, size = expected_by_path[relative]
        ref = _object_ref(record, digest)
        artifacts[relative] = {
            "object_ref": ref,
            "path": str(pair["path"]),
            "sha256": digest,
            "size_bytes": size,
        }
    refs["input"] = artifacts[manifest["input"]["path"]]["object_ref"]
    refs["calculation_input"] = artifacts[manifest["input"]["calculation_input_path"]]["object_ref"]
    refs["manifest"] = artifacts["handoff_manifest.json"]["object_ref"]
    refs["dependencies"] = {
        item["role"]: artifacts[item["path"]]["object_ref"]
        for item in manifest.get("dependencies", [])
    }

    registered_contract = dict(contract)
    registered_contract["file"] = {
        **dict(contract["file"]),
        "artifact_id": refs["input"]["object_id"],
        "path": artifacts[manifest["input"]["path"]]["path"],
        "sha256": manifest["input"]["sha256"],
        "size_bytes": manifest["input"]["size_bytes"],
    }
    registered_contract["structure_ref"] = dict(structure_ref)
    return {
        "status": registration_status,
        "artifact_registration_status": registration_status,
        "project_id": project,
        "project_run_id": run,
        "target_id": target,
        "handoff_id": manifest["handoff_id"],
        "handoff_manifest_sha256": handoff["handoff_manifest_sha256"],
        "calculation_input": registered_contract,
        "object_refs": refs,
        "artifacts": artifacts,
        "structure": {
            "object_ref": _object_ref(structure_record, structure_sha),
            "path": str(structure_path),
        },
        "execution_authorized": False,
        "scientifically_approved": False,
        "owner_approval_status": "NOT_REQUESTED",
    }


__all__ = [
    "CalculationInputArtifactBridgeError",
    "register_prepared_calculation_input_handoff",
]
