"""Neutral calculation-input identity and pluggable backend dispatch.

This module deliberately knows nothing about CP2K syntax, basis sets, scientific
methods, execution authorization, Artifact custody, or scheduler submission.
It coordinates parser/validator/generator plugins and records technical evidence
about one immutable input file. A technical PASS is never scientific approval.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable


CALCULATION_INPUT_SCHEMA_VERSION = "1.0.0"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_INPUT_VALIDATION_STATES = {
    "NOT_VALIDATED",
    "PASS",
    "FAIL",
    "BLOCKED",
}


def _has_symlink_component(path: str | Path) -> bool:
    absolute = Path(os.path.abspath(Path(path).expanduser()))
    current = Path(absolute.anchor) if absolute.anchor else Path()
    parts = absolute.parts[1:] if absolute.anchor else absolute.parts
    for part in parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _calculation_input_id(
    run_id: str,
    target_id: str,
    backend_id: str,
    format_id: str,
    sha256: str,
    *,
    identity_scope: Mapping[str, Any] | None = None,
) -> str:
    identity = {
        "run_id": str(run_id),
        "target_id": str(target_id),
        "backend_id": str(backend_id),
        "format_id": str(format_id),
        "sha256": str(sha256).lower(),
    }
    if identity_scope:
        # A content digest identifies bytes, not their provenance context.
        # Retain the Project/Run/target/package/case scope so identical decks
        # imported into different contexts cannot alias one CalculationInput.
        identity["identity_scope"] = dict(identity_scope)
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "calc-input-" + hashlib.sha256(encoded).hexdigest()[:20]


class CalculationInputError(ValueError):
    """A calculation input or backend operation is invalid or unavailable."""

    def __init__(self, message: str, *, code: str = "CALCULATION_INPUT_INVALID"):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class CalculationInput:
    """Neutral identity for one input file; this is not an Artifact-store record.

    `source` describes where the bytes came from. `file` contains the exact
    local/remote locator, size, and SHA-256. `structure_ref` points to the
    source structure. Run/target identifiers bind the input to its intended
    scope. No package custody, user confirmation, science approval, or workflow
    state is stored here; those remain owned by their existing components.
    """

    schema_version: str
    input_id: str
    run_id: str
    target_id: str
    backend_id: str
    format_id: str
    source: Mapping[str, Any]
    file: Mapping[str, Any]
    structure_ref: Mapping[str, Any]
    validation_status: str = "NOT_VALIDATED"

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "CalculationInput":
        if not isinstance(value, Mapping):
            raise CalculationInputError("CalculationInput must be an object")
        return cls(
            schema_version=str(value.get("schema_version", "")),
            input_id=str(value.get("input_id", "")),
            run_id=str(value.get("run_id", "")),
            target_id=str(value.get("target_id", "")),
            backend_id=str(value.get("backend_id", "")),
            format_id=str(value.get("format_id", "")),
            source=dict(value.get("source") or {}),
            file=dict(value.get("file") or {}),
            structure_ref=dict(value.get("structure_ref") or {}),
            validation_status=str(value.get("validation_status", "NOT_VALIDATED")).upper(),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "input_id": self.input_id,
            "run_id": self.run_id,
            "target_id": self.target_id,
            "backend_id": self.backend_id,
            "format_id": self.format_id,
            "source": dict(self.source),
            "file": dict(self.file),
            "structure_ref": dict(self.structure_ref),
            "validation_status": self.validation_status,
        }

    def validate(self) -> list[str]:
        issues: list[str] = []
        if self.schema_version != CALCULATION_INPUT_SCHEMA_VERSION:
            issues.append(
                f"schema_version must be {CALCULATION_INPUT_SCHEMA_VERSION!r}"
            )
        for key, value in (
            ("input_id", self.input_id),
            ("run_id", self.run_id),
            ("target_id", self.target_id),
            ("backend_id", self.backend_id),
            ("format_id", self.format_id),
        ):
            if not value.strip():
                issues.append(f"{key} is required")
        if self.validation_status not in _INPUT_VALIDATION_STATES:
            issues.append(
                "validation_status must be one of "
                + ", ".join(sorted(_INPUT_VALIDATION_STATES))
            )
        if not isinstance(self.source, Mapping) or not self.source:
            issues.append("source must retain a non-empty provenance mapping")
        if not isinstance(self.file, Mapping):
            issues.append("file must be an object")
        else:
            if not (self.file.get("path") or self.file.get("uri") or self.file.get("artifact_id")):
                issues.append("file.path, file.uri or file.artifact_id is required")
            digest = str(self.file.get("sha256") or "").lower()
            if not _SHA256.fullmatch(digest):
                issues.append("file.sha256 must be a 64-character SHA-256")
            size = self.file.get("size_bytes")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                issues.append("file.size_bytes must be a non-negative integer")
        if not isinstance(self.structure_ref, Mapping) or not self.structure_ref:
            issues.append("structure_ref must be a non-empty source-structure reference")
        else:
            if not (self.structure_ref.get("artifact_id") or self.structure_ref.get("uri")):
                issues.append("structure_ref requires artifact_id or uri")
            structure_sha = str(self.structure_ref.get("sha256") or "").lower()
            if not _SHA256.fullmatch(structure_sha):
                issues.append("structure_ref.sha256 must be a 64-character SHA-256")
        return issues

    def require_valid(self) -> None:
        issues = self.validate()
        if issues:
            raise CalculationInputError("; ".join(issues))


def calculation_input_from_user_supplied_handoff(
    handoff: Mapping[str, Any],
    *,
    input_backend_id: str,
    format_id: str,
    validation_status: str = "NOT_VALIDATED",
) -> CalculationInput:
    """Project #245's existing USER_SUPPLIED handoff into a neutral input record.

    This is a read-only projection, not another package/authorization/custody
    record. It deliberately ignores the handoff's `backend_id` (which belongs
    to the execution/HPC adapter) and requires the caller to choose the input
    parser backend and format independently. The package file is re-hashed in
    place; no copy or registration is performed here.
    """
    if not isinstance(handoff, Mapping):
        raise CalculationInputError("USER_SUPPLIED handoff must be an object")
    required = (
        "source_kind", "package_id", "package_digest", "package_path",
        "project_id", "project_run_id", "structure_target_id", "case_id",
        "deck_path", "deck_sha256", "deck_artifact_id",
        "structure_artifact_id", "structure_sha256",
    )
    missing = [key for key in required if not handoff.get(key)]
    if missing:
        raise CalculationInputError(
            "USER_SUPPLIED handoff is missing: " + ", ".join(missing),
            code="USER_SUPPLIED_HANDOFF_INCOMPLETE",
        )
    if str(handoff.get("source_kind")) != "USER_SUPPLIED":
        raise CalculationInputError(
            "handoff source_kind must be USER_SUPPLIED",
            code="USER_SUPPLIED_HANDOFF_INVALID",
        )
    package_digest = str(handoff.get("package_digest") or "").lower()
    deck_digest = str(handoff.get("deck_sha256") or "").lower()
    structure_digest = str(handoff.get("structure_sha256") or "").lower()
    for name, digest in (
        ("package_digest", package_digest),
        ("deck_sha256", deck_digest),
        ("structure_sha256", structure_digest),
    ):
        if not _SHA256.fullmatch(digest):
            raise CalculationInputError(
                f"USER_SUPPLIED handoff {name} is not a SHA-256",
                code="USER_SUPPLIED_HANDOFF_INVALID",
            )
    raw_relative = str(handoff.get("deck_path") or "").replace("\\", "/")
    relative = PurePosixPath(raw_relative)
    if (
        not raw_relative
        or "\x00" in raw_relative
        or relative.is_absolute()
        or re.match(r"^[A-Za-z]:", raw_relative)
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        raise CalculationInputError(
            "USER_SUPPLIED deck_path must be a safe package-relative path",
            code="USER_SUPPLIED_HANDOFF_PATH_UNSAFE",
        )
    raw_package_root = Path(str(handoff["package_path"])).expanduser()
    if _has_symlink_component(raw_package_root):
        raise CalculationInputError(
            "USER_SUPPLIED package root must not be a symlink",
            code="USER_SUPPLIED_HANDOFF_PATH_UNSAFE",
        )
    package_root = raw_package_root.resolve(strict=True)
    candidate = package_root
    for part in relative.parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise CalculationInputError(
                "USER_SUPPLIED deck path traverses a symlink",
                code="USER_SUPPLIED_HANDOFF_PATH_UNSAFE",
            )
    input_path = candidate.resolve(strict=True)
    try:
        input_path.relative_to(package_root)
    except ValueError as exc:
        raise CalculationInputError(
            "USER_SUPPLIED deck resolves outside its package root",
            code="USER_SUPPLIED_HANDOFF_PATH_UNSAFE",
        ) from exc
    if not input_path.is_file():
        raise CalculationInputError(
            "USER_SUPPLIED deck is not a regular file",
            code="USER_SUPPLIED_HANDOFF_FILE_INVALID",
        )
    file_bytes = input_path.read_bytes()
    actual_digest = hashlib.sha256(file_bytes).hexdigest()
    if actual_digest != deck_digest:
        raise CalculationInputError(
            "USER_SUPPLIED deck bytes do not match the handoff SHA-256",
            code="USER_SUPPLIED_HANDOFF_SHA_MISMATCH",
        )

    source = {
        "kind": "USER_SUPPLIED",
        "project_id": str(handoff["project_id"]),
        "project_run_id": str(handoff["project_run_id"]),
        "structure_target_id": str(handoff["structure_target_id"]),
        "case_id": str(handoff["case_id"]),
        "package_id": str(handoff["package_id"]),
        "package_digest": package_digest,
        "deck_artifact_id": str(handoff["deck_artifact_id"]),
    }
    if handoff.get("validation_report_digest"):
        report_digest = str(handoff["validation_report_digest"]).lower()
        if not _SHA256.fullmatch(report_digest):
            raise CalculationInputError(
                "USER_SUPPLIED validation_report_digest is not a SHA-256",
                code="USER_SUPPLIED_HANDOFF_INVALID",
            )
        source["validation_report_digest"] = report_digest

    item = CalculationInput(
        schema_version=CALCULATION_INPUT_SCHEMA_VERSION,
        input_id=_calculation_input_id(
            str(handoff["project_run_id"]),
            str(handoff["structure_target_id"]),
            str(input_backend_id),
            str(format_id),
            actual_digest,
            identity_scope={
                "project_id": str(handoff["project_id"]),
                "project_run_id": str(handoff["project_run_id"]),
                "structure_target_id": str(handoff["structure_target_id"]),
                "case_id": str(handoff["case_id"]),
                "package_id": str(handoff["package_id"]),
                "package_digest": package_digest,
            },
        ),
        run_id=str(handoff["project_run_id"]),
        target_id=str(handoff["structure_target_id"]),
        backend_id=str(input_backend_id),
        format_id=str(format_id),
        source=source,
        file={
            "artifact_id": str(handoff["deck_artifact_id"]),
            "path": str(input_path),
            "sha256": actual_digest,
            "size_bytes": len(file_bytes),
        },
        structure_ref={
            "artifact_id": str(handoff["structure_artifact_id"]),
            "sha256": structure_digest,
        },
        validation_status=str(validation_status).upper(),
    )
    item.require_valid()
    return item


@dataclass(frozen=True)
class BackendCapability:
    """Versioned declaration of an input backend's technical capabilities."""

    backend_id: str
    backend_version: str
    input_formats: tuple[str, ...]
    operations: tuple[str, ...]
    capabilities: tuple[str, ...] = ()
    executable_names: tuple[str, ...] = ()
    version_policy: str = "reported-by-backend"
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.backend_id.strip():
            raise ValueError("backend_id is required")
        if not self.backend_version.strip():
            raise ValueError("backend_version is required")
        if not self.input_formats:
            raise ValueError("a backend must declare at least one input format")
        if len(set(self.input_formats)) != len(self.input_formats):
            raise ValueError("input_formats must be unique")
        if len(set(self.operations)) != len(self.operations):
            raise ValueError("operations must be unique")

    def as_dict(self) -> dict[str, Any]:
        return {
            "backend_id": self.backend_id,
            "backend_version": self.backend_version,
            "input_formats": list(self.input_formats),
            "operations": list(self.operations),
            "capabilities": list(self.capabilities),
            "executable_names": list(self.executable_names),
            "version_policy": self.version_policy,
            "metadata": dict(self.metadata),
        }


@runtime_checkable
class CalculationInputBackend(Protocol):
    """Structural interface implemented by calculation-input backend plugins."""

    @property
    def capability(self) -> BackendCapability: ...

    def parse_input(
        self, input_path: Path, *, format_id: str, context: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...

    def validate_input(
        self, input_path: Path, *, format_id: str,
        parsed: Mapping[str, Any], context: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...

    def validate_plan(self, plan: Any) -> list[str]: ...

    # Optional runtime methods are intentionally not part of the required
    # Protocol surface. A plugin may implement them only when it declares the
    # matching "generate_input" / "probe_runtime_version" capability:
    #   generate_input(plan, stage, *, context) -> str | bytes
    #   probe_version(context) -> Mapping[str, Any]


_REGISTRY: dict[str, CalculationInputBackend] = {}
_REGISTRY_LOCK = threading.RLock()
_BUILTIN_LOAD_ATTEMPTED = False


def register_calculation_input_backend(
    backend: CalculationInputBackend, *, replace: bool = False
) -> None:
    # Reserve built-in IDs before accepting third-party plugins.
    _load_builtin_backends()
    capability = getattr(backend, "capability", None)
    if not isinstance(capability, BackendCapability):
        raise CalculationInputError(
            "backend must expose a BackendCapability instance",
            code="BACKEND_CAPABILITY_INVALID",
        )
    required = ("parse_input", "validate_input", "validate_plan")
    missing = [name for name in required if not callable(getattr(backend, name, None))]
    required_capabilities = {"parse_input", "validate_input"}
    undeclared = sorted(required_capabilities - set(capability.capabilities))
    if undeclared:
        raise CalculationInputError(
            "backend capability declaration is missing: " + ", ".join(undeclared),
            code="BACKEND_CAPABILITY_INCOMPLETE",
        )
    if missing:
        raise CalculationInputError(
            "backend is missing required method(s): " + ", ".join(missing),
            code="BACKEND_INTERFACE_INCOMPLETE",
        )
    with _REGISTRY_LOCK:
        if capability.backend_id in _REGISTRY and not replace:
            raise CalculationInputError(
                f"calculation-input backend {capability.backend_id!r} is already registered",
                code="BACKEND_ALREADY_REGISTERED",
            )
        _REGISTRY[capability.backend_id] = backend


def unregister_calculation_input_backend(backend_id: str) -> bool:
    with _REGISTRY_LOCK:
        return _REGISTRY.pop(str(backend_id), None) is not None


def _load_builtin_backends() -> None:
    global _BUILTIN_LOAD_ATTEMPTED
    with _REGISTRY_LOCK:
        if _BUILTIN_LOAD_ATTEMPTED:
            return
        # Keep lazy import under the re-entrant lock so concurrent first-time
        # lookups cannot observe a half-initialized built-in registry.
        from .input_backends import (
            CP2KCalculationInputBackend,
            LAMMPS_DECLARATION,
            ORCA_DECLARATION,
        )

        builtins = {
            "cp2k": CP2KCalculationInputBackend(),
            "orca": ORCA_DECLARATION,
            "lammps": LAMMPS_DECLARATION,
        }
        for backend_id, backend in builtins.items():
            _REGISTRY.setdefault(backend_id, backend)
        _BUILTIN_LOAD_ATTEMPTED = True


def get_calculation_input_backend(backend_id: str) -> CalculationInputBackend:
    _load_builtin_backends()
    with _REGISTRY_LOCK:
        backend = _REGISTRY.get(str(backend_id).strip().casefold())
    if backend is None:
        raise CalculationInputError(
            f"calculation-input backend {backend_id!r} is not registered",
            code="INPUT_BACKEND_UNAVAILABLE",
        )
    return backend


def list_calculation_input_backends() -> list[BackendCapability]:
    _load_builtin_backends()
    with _REGISTRY_LOCK:
        return [item.capability for item in _REGISTRY.values()]


def resolve_plan_backend_id(plan: Any) -> str:
    """Resolve an explicit backend id, or a unique operation owner for legacy plans."""
    execution = getattr(plan, "execution", {})
    explicit = execution.get("input_backend_id") if isinstance(execution, Mapping) else None
    if explicit:
        return str(explicit)
    operations = {
        str(item.get("operation") or "")
        for item in getattr(plan, "calculations", ())
        if isinstance(item, Mapping)
    }
    if not operations:
        raise CalculationInputError(
            "CalculationPlan has no calculation operations to resolve an input backend",
            code="INPUT_BACKEND_ID_REQUIRED",
        )
    capabilities = list_calculation_input_backends()
    owners = [
        capability.backend_id for capability in capabilities
        if operations.issubset(set(capability.operations))
    ]
    if len(owners) != 1:
        if not owners:
            raise CalculationInputError(
                "execution.input_backend_id is required; no registered backend owns all "
                f"declared operations: {', '.join(sorted(operations))}",
                code="INPUT_BACKEND_ID_REQUIRED",
            )
        raise CalculationInputError(
            "execution.input_backend_id is required because multiple registered backends "
            "own the declared operations: " + ", ".join(sorted(owners)),
            code="INPUT_BACKEND_ID_AMBIGUOUS",
        )
    return owners[0]


def _first_generator_stage(plan: Any) -> Mapping[str, Any]:
    stages = list(getattr(plan, "calculations", ()) or ())
    for stage in stages:
        dependencies = stage.get("depends_on", stage.get("dependencies", []))
        if not dependencies:
            return stage
    raise CalculationInputError(
        "CalculationPlan has no initial stage eligible for input generation",
        code="PLAN_HAS_NO_INITIAL_STAGE",
    )


def _target_stage(
    plan: Any, target_id: str, requested_stage_id: str | None = None
) -> Mapping[str, Any]:
    stages = list(getattr(plan, "calculations", ()) or ())
    if requested_stage_id:
        for stage in stages:
            if str(stage.get("id") or "") == str(requested_stage_id):
                return stage
        raise CalculationInputError(
            f"requested stage_id {requested_stage_id!r} is not declared in CalculationPlan",
            code="INPUT_STAGE_NOT_FOUND",
        )
    target_matches = [
        stage for stage in stages
        if str(stage.get("id") or "") == str(target_id)
    ]
    if len(target_matches) == 1:
        return target_matches[0]
    roots = [
        stage for stage in stages
        if not stage.get("depends_on", stage.get("dependencies", []))
    ]
    if len(roots) == 1:
        return roots[0]
    if len(stages) == 1:
        return stages[0]
    raise CalculationInputError(
        "CalculationPlan has multiple candidate stages; pass context.stage_id explicitly",
        code="INPUT_STAGE_AMBIGUOUS",
    )


def _normalized_validation_status(value: Mapping[str, Any], *, default: str) -> str:
    raw = str(value.get("status") or default).strip().upper()
    if raw in {"PASS", "PASSED", "VALID", "VALIDATED", "OK"}:
        return "PASS"
    if raw in {"FAIL", "FAILED", "INVALID", "PARSE_FAILED", "ERROR"}:
        return "FAIL"
    if raw in {"BLOCKED", "UNAVAILABLE", "UNSUPPORTED", "NOT_AVAILABLE"}:
        return "BLOCKED"
    return "BLOCKED"


def _atomic_create(path: Path, payload: bytes) -> None:
    raw_path = Path(path).expanduser()
    parent = Path(os.path.abspath(raw_path.parent))
    ancestors = [parent, *parent.parents]
    for directory in reversed(ancestors):
        if directory.is_symlink():
            raise CalculationInputError(
                f"refusing a symlink input directory: {directory}",
                code="INPUT_PATH_UNSAFE",
            )
        if not directory.exists():
            directory.mkdir()
    target = parent / raw_path.name
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(str(target), flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        try:
            target.unlink(missing_ok=True)
        finally:
            raise


def prepare_calculation_input(
    plan: Any,
    *,
    run_id: str,
    target_id: str,
    structure_ref: Mapping[str, Any],
    existing_input_path: str | Path | None = None,
    output_path: str | Path | None = None,
    format_id: str | None = None,
    source: Mapping[str, Any] | None = None,
    identity_scope: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse/validate an existing deck, or generate only when no deck exists.

    The strategy is intentionally generic: when `existing_input_path` is
    supplied, the generator is never consulted. Generation requires a complete
    CalculationPlan and an explicitly declared backend capability. This helper
    does not register Artifacts, create USER_SUPPLIED packages, authorize
    execution, contact HPC, or claim scientific acceptance.
    """
    if not callable(getattr(plan, "require_valid", None)):
        raise CalculationInputError("plan must expose require_valid()")

    # Preserve the historical CP2K order: validate the plan first, then resolve
    # its backend. Only declared ORCA/LAMMPS routes are pre-resolved so that an
    # unsupported engine is blocked before CP2K-oriented plan validation.
    execution = getattr(plan, "execution", {})
    explicit_backend_id = (
        execution.get("input_backend_id")
        if isinstance(execution, Mapping)
        else None
    )
    operations = [
        str(item.get("operation") or "").strip().casefold()
        for item in (getattr(plan, "calculations", ()) or ())
        if isinstance(item, Mapping)
    ]
    declared_engine_requested = (
        str(explicit_backend_id or "").strip().casefold() in {"orca", "lammps"}
        or any(operation.startswith(("orca.", "lammps.")) for operation in operations)
    )
    if declared_engine_requested:
        try:
            early_backend_id = resolve_plan_backend_id(plan)
        except CalculationInputError as exc:
            if exc.code in {"INPUT_BACKEND_ID_REQUIRED", "INPUT_BACKEND_ID_AMBIGUOUS"}:
                raise CalculationInputError(
                    "declared engine task operations do not form one supported input-backend route",
                    code="UNSUPPORTED_ENGINE_CAPABILITY",
                ) from exc
            raise
        early_backend = get_calculation_input_backend(early_backend_id)
        declared_operations = {
            str(value).strip().casefold()
            for value in early_backend.capability.operations
        }
        unsupported_operations = sorted(set(operations) - declared_operations)
        if unsupported_operations:
            raise CalculationInputError(
                f"input backend {early_backend_id!r} does not declare operation(s): "
                + ", ".join(unsupported_operations),
                code="UNSUPPORTED_ENGINE_CAPABILITY",
            )
        if early_backend.capability.metadata.get("implementation_status") == "DECLARED_ONLY":
            early_backend.validate_plan(plan)

    plan.require_valid(include_backend_plan=existing_input_path is None)
    backend_id = resolve_plan_backend_id(plan)
    backend = get_calculation_input_backend(backend_id)
    capability = backend.capability
    selected_context = dict(context or {})
    # Pass plan-owned chemistry, finite geometry metadata and resources through
    # the neutral dispatch context so engine plugins can validate supplied decks.
    plan_execution = getattr(plan, "execution", {})
    plan_execution = plan_execution if isinstance(plan_execution, Mapping) else {}
    selected_context.setdefault("method", getattr(plan, "method", {}))
    selected_context.setdefault("structure", getattr(plan, "structure", {}))
    selected_context.setdefault("resources", plan_execution.get("resources", {}))
    plan_metadata = getattr(plan, "metadata", {})
    plan_metadata = plan_metadata if isinstance(plan_metadata, Mapping) else {}
    plan_structure = selected_context.get("structure")
    plan_structure = plan_structure if isinstance(plan_structure, Mapping) else {}
    selected_context.setdefault(
        "model_family",
        getattr(plan, "model_family", None)
        or plan_metadata.get("model_family")
        or plan_structure.get("model_family")
        or plan_structure.get("system_type"),
    )
    selected_stage = _target_stage(
        plan, str(target_id), str(selected_context.get("stage_id") or "") or None
    )
    plan_operation = str(selected_stage.get("operation") or "")
    supplied_operation = selected_context.get("operation")
    if supplied_operation is not None and str(supplied_operation) != plan_operation:
        raise CalculationInputError(
            "context.operation cannot override the selected CalculationPlan stage",
            code="INPUT_CONTEXT_PLAN_MISMATCH",
        )
    selected_context["operation"] = plan_operation

    plan_version = str(selected_stage.get("tool_version") or "").strip()
    supplied_version = str(selected_context.get("expected_runtime_version") or "").strip()
    if plan_version and supplied_version and supplied_version != plan_version:
        raise CalculationInputError(
            "context.expected_runtime_version cannot override CalculationPlan tool_version",
            code="INPUT_CONTEXT_PLAN_MISMATCH",
        )
    selected_context["expected_runtime_version"] = plan_version or supplied_version
    # An explicitly selected ORCA dialect may live on the stage rather than in
    # the global method block; preserve it for both generation and round-trip validation.
    if backend_id == "orca":
        orca_method = selected_context.get("method")
        orca_method = orca_method if isinstance(orca_method, Mapping) else {}
        selected_context.setdefault(
            "orca_version_dialect",
            selected_stage.get("orca_version_dialect")
            or selected_stage.get("version_dialect")
            or orca_method.get("orca_version_dialect")
            or orca_method.get("version_dialect"),
        )

    selected_format = format_id or selected_context.get("format_id")
    if not selected_format:
        if len(capability.input_formats) != 1:
            raise CalculationInputError(
                f"backend {backend_id!r} exposes multiple input formats; format_id is required",
                code="INPUT_FORMAT_REQUIRED",
            )
        selected_format = capability.input_formats[0]
    selected_format = str(selected_format)
    if selected_format not in capability.input_formats:
        raise CalculationInputError(
            f"backend {backend_id!r} does not support input format {selected_format!r}; "
            f"registered formats: {', '.join(capability.input_formats)}",
            code="INPUT_FORMAT_UNSUPPORTED",
        )

    generator_called = False
    generation_receipt = None
    generated_artifacts: list[dict[str, Any]] = []
    if existing_input_path is not None:
        raw_path = Path(existing_input_path).expanduser()
        if _has_symlink_component(raw_path):
            raise CalculationInputError(
                f"existing input path must not traverse a symlink: {raw_path}",
                code="INPUT_PATH_UNSAFE",
            )
        input_path = raw_path.resolve(strict=True)
        if not input_path.is_file():
            raise CalculationInputError(
                f"existing calculation input is not a regular file: {input_path}",
                code="INPUT_FILE_INVALID",
            )
    else:
        if output_path is None:
            raise CalculationInputError(
                "no existing input was supplied and output_path is missing",
                code="INPUT_GENERATION_PATH_REQUIRED",
            )
        input_path = Path(output_path).expanduser()
        if input_path.exists() or input_path.is_symlink():
            raise CalculationInputError(
                f"refusing to overwrite an existing generated input: {input_path}",
                code="INPUT_OUTPUT_ALREADY_EXISTS",
            )
        if "generate_input" not in capability.capabilities or not callable(
            getattr(backend, "generate_input", None)
        ):
            raise CalculationInputError(
                f"backend {backend_id!r} does not declare input-generation capability",
                code="INPUT_GENERATOR_UNAVAILABLE",
            )
        # Generator is called only after plan.require_valid() and only for the
        # selected registered backend. It may not choose to overwrite a file.
        # The output path is a neutral placement hint for backends that emit
        # companion inputs (for example LAMMPS .data and potential files).
        selected_context["output_path"] = str(input_path)
        selected_context["calculation_plan"] = plan
        generated = backend.generate_input(plan, selected_stage, context=selected_context)
        generation_receipt = getattr(generated, "cp2k_advisor_receipt", None)
        raw_generated_artifacts = getattr(generated, "generated_artifacts", ())
        if isinstance(raw_generated_artifacts, (list, tuple)):
            generated_artifacts = [dict(item) for item in raw_generated_artifacts if isinstance(item, Mapping)]
        generation_status = str(getattr(generated, "generation_status", "") or "").upper()
        if generation_status == "NEEDS_OWNER_DECISION":
            return {
                "status": "NEEDS_OWNER_DECISION",
                "generation_decision": {
                    "status": generation_status,
                    "owner_options": list((generation_receipt or {}).get("owner_options") or []),
                    "input_written": False,
                    "artifact_registered": False,
                    "execution_authorized": False,
                },
                "cp2k_advisor_receipt": dict(generation_receipt or {}),
                "draft_preview": str(generated),
                "input_path": str(input_path),
                "generator_called": True,
                "preview_status": "PREVIEW_NOT_FOR_EXECUTION",
                "execution_authorized": False,
                "scientifically_approved": False,
            }
        if isinstance(generated, str):
            payload = generated.encode("utf-8")
        elif isinstance(generated, bytes):
            payload = generated
        else:
            raise CalculationInputError(
                f"backend {backend_id!r} generator must return str or bytes",
                code="INPUT_GENERATOR_RESULT_INVALID",
            )
        _atomic_create(input_path, payload)
        input_path = input_path.resolve(strict=True)
        generator_called = True

    try:
        validation_start_bytes = input_path.read_bytes()
    except OSError as exc:
        raise CalculationInputError(
            f"calculation input cannot be read before validation: {exc}",
            code="INPUT_FILE_INVALID",
        ) from exc
    validation_start_sha = hashlib.sha256(validation_start_bytes).hexdigest()

    parsed = backend.parse_input(
        input_path, format_id=selected_format, context=selected_context
    )
    if not isinstance(parsed, Mapping):
        raise CalculationInputError(
            f"backend {backend_id!r} parser returned a non-mapping result",
            code="INPUT_PARSER_RESULT_INVALID",
        )
    parse_status = _normalized_validation_status(parsed, default="BLOCKED")
    if parse_status != "PASS":
        raise CalculationInputError(
            str(parsed.get("reason") or parsed.get("error") or
                f"backend {backend_id!r} could not parse input {input_path}"),
            code="INPUT_PARSE_FAILED" if parse_status == "FAIL" else "INPUT_PARSER_BLOCKED",
        )

    validation = backend.validate_input(
        input_path, format_id=selected_format, parsed=parsed, context=selected_context
    )
    if not isinstance(validation, Mapping):
        raise CalculationInputError(
            f"backend {backend_id!r} validator returned a non-mapping result",
            code="INPUT_VALIDATOR_RESULT_INVALID",
        )
    validation_status = _normalized_validation_status(validation, default="BLOCKED")

    runtime_version_result: Mapping[str, Any] | None = None
    expected_version = str(
        selected_context.get("expected_runtime_version")
        or selected_context.get("required_version")
        or selected_stage.get("tool_version")
        or ""
    ).strip()
    if selected_context.get("probe_runtime") is True:
        probe = getattr(backend, "probe_version", None)
        if "probe_runtime_version" not in capability.capabilities or not callable(probe):
            raise CalculationInputError(
                f"backend {backend_id!r} does not declare and implement requested runtime version probing",
                code="BACKEND_VERSION_PROBE_UNAVAILABLE",
            )
        runtime_version_result = probe(selected_context)
    elif selected_context.get("runtime_version") is not None:
        runtime_version_result = {
            "status": "PASS",
            "version": str(selected_context.get("runtime_version")),
            "source": "caller-supplied-runtime-observation",
        }
    if runtime_version_result is not None:
        if not isinstance(runtime_version_result, Mapping):
            raise CalculationInputError(
                f"backend {backend_id!r} version probe returned a non-mapping result",
                code="BACKEND_VERSION_PROBE_INVALID",
            )
        probe_status = _normalized_validation_status(runtime_version_result, default="BLOCKED")
        if probe_status != "PASS":
            validation_status = "BLOCKED"
        observed_version = str(runtime_version_result.get("version") or "").strip()
        if expected_version and observed_version != expected_version:
            validation_status = "BLOCKED"
            runtime_version_result = {
                **dict(runtime_version_result),
                "status": "BLOCKED",
                "reason": (
                    f"runtime version mismatch: expected {expected_version!r}, "
                    f"observed {observed_version or 'unknown'!r}"
                ),
            }

    try:
        file_bytes = input_path.read_bytes()
    except OSError as exc:
        raise CalculationInputError(
            f"calculation input cannot be read after validation: {exc}",
            code="INPUT_FILE_INVALID",
        ) from exc
    digest = hashlib.sha256(file_bytes).hexdigest()
    if digest != validation_start_sha:
        raise CalculationInputError(
            "calculation input bytes changed while parser/linter validation was running",
            code="INPUT_FILE_CHANGED_DURING_VALIDATION",
        )
    structure = dict(structure_ref or {})
    input_source = dict(source or {
        "kind": "GENERATED" if generator_called else "EXISTING_INPUT",
        "generator_called": generator_called,
    })
    contract = CalculationInput(
        schema_version=CALCULATION_INPUT_SCHEMA_VERSION,
        input_id=_calculation_input_id(
            run_id, target_id, backend_id, selected_format, digest,
            identity_scope=identity_scope,
        ),
        run_id=str(run_id),
        target_id=str(target_id),
        backend_id=backend_id,
        format_id=selected_format,
        source=input_source,
        file={
            "path": str(input_path),
            "sha256": digest,
            "size_bytes": len(file_bytes),
        },
        structure_ref=structure,
        validation_status=validation_status,
    )
    contract.require_valid()
    return {
        "calculation_input": contract.as_dict(),
        "input_path": str(input_path),
        "input_sha256": digest,
        "input_size_bytes": len(file_bytes),
        "backend_capability": capability.as_dict(),
        "parse_result": dict(parsed),
        "validation_result": dict(validation),
        "runtime_version_result": dict(runtime_version_result) if runtime_version_result else None,
        "generator_called": generator_called,
        "generated_artifacts": generated_artifacts,
        "technical_validation_status": validation_status,
        "preview_status": "PREVIEW_NOT_FOR_EXECUTION",
        "execution_authorized": False,
        "scientifically_approved": False,
        **({"cp2k_advisor_receipt": dict(generation_receipt)} if isinstance(generation_receipt, Mapping) else {}),
    }



def write_prepared_calculation_input_handoff(
    preparation_result: Mapping[str, Any],
    output_dir: str | Path,
    *,
    project_id: str,
    plan_id: str,
    plan_sha256: str,
    dependencies: Mapping[str, Mapping[str, Any] | Sequence[Mapping[str, Any]]] | None = None,
    data_classification: str = "UNSPECIFIED",
) -> dict[str, Any]:
    """Write an immutable, SHA-bound prepared-input package without registering an Artifact.

    The function only packages bytes that have already passed the selected
    CalculationInput backend parser/linter. It does not call Data_analysis,
    register artifacts, approve scientific content, authorize submission, or
    contact an execution backend.
    """
    if not isinstance(preparation_result, Mapping):
        raise CalculationInputError("preparation_result must be a Mapping")
    if preparation_result.get("technical_validation_status") != "PASS":
        raise CalculationInputError(
            "only a technically PASS CalculationInput can enter a prepared-input handoff",
            code="INPUT_HANDOFF_VALIDATION_REQUIRED",
        )
    if preparation_result.get("execution_authorized") is not False:
        raise CalculationInputError(
            "prepared-input packaging cannot inherit execution authorization",
            code="INPUT_HANDOFF_AUTHORIZATION_INVALID",
        )
    raw_contract = preparation_result.get("calculation_input")
    contract = CalculationInput.from_mapping(raw_contract) if isinstance(raw_contract, Mapping) else None
    if contract is None:
        raise CalculationInputError("preparation_result.calculation_input is required")
    contract.require_valid()
    if contract.validation_status != "PASS":
        raise CalculationInputError(
            "CalculationInput validation_status must be PASS",
            code="INPUT_HANDOFF_VALIDATION_REQUIRED",
        )
    for name, value in (("project_id", project_id), ("plan_id", plan_id), ("data_classification", data_classification)):
        if not isinstance(value, str) or not value.strip() or value in {".", ".."}:
            raise CalculationInputError(f"{name} must be a non-empty safe identifier")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
            raise CalculationInputError(f"{name} contains unsafe characters")
    if not isinstance(plan_sha256, str) or not _SHA256.fullmatch(plan_sha256.lower()):
        raise CalculationInputError("plan_sha256 must be a 64-character SHA-256")

    supplied_input = Path(str(preparation_result.get("input_path") or contract.file.get("path") or "")).expanduser()
    if not supplied_input or _has_symlink_component(supplied_input):
        raise CalculationInputError(
            "prepared input path is missing or traverses a symlink",
            code="INPUT_HANDOFF_PATH_UNSAFE",
        )
    source_input = supplied_input.resolve(strict=True)
    if not source_input.is_file():
        raise CalculationInputError("prepared input path is not a regular file")
    input_bytes = source_input.read_bytes()
    input_sha = hashlib.sha256(input_bytes).hexdigest()
    if (
        input_sha != contract.file.get("sha256")
        or len(input_bytes) != contract.file.get("size_bytes")
        or input_sha != preparation_result.get("input_sha256")
    ):
        raise CalculationInputError(
            "prepared input bytes no longer match the CalculationInput validation receipt",
            code="INPUT_HANDOFF_STALE_SHA",
        )

    suffix_by_format = {
        "cp2k_input": ".inp",
        "lammps_input": ".in.lammps",
        "xyz": ".xyz",
        "extxyz": ".extxyz",
        "cif": ".cif",
        "poscar": ".poscar",
    }
    suffix = suffix_by_format.get(contract.format_id, ".input")
    input_filename = (
        "in.lammps" if contract.format_id == "lammps_input"
        else "calculation_input" + suffix
    )

    root = Path(output_dir).expanduser()
    if root.exists() or root.is_symlink():
        if root.is_symlink() or not root.is_dir() or any(root.iterdir()):
            raise CalculationInputError(
                f"prepared-input handoff directory is not fresh and empty: {root}",
                code="INPUT_HANDOFF_ALREADY_EXISTS",
            )
    else:
        root.mkdir(parents=True, exist_ok=False)
    root = root.resolve(strict=True)
    input_target = root / input_filename
    _atomic_create(input_target, input_bytes)
    if hashlib.sha256(input_target.read_bytes()).hexdigest() != input_sha:
        raise CalculationInputError("prepared input bytes changed while entering handoff custody")

    normalized_generated_artifacts: list[dict[str, Any]] = []
    raw_generated_artifacts = preparation_result.get("generated_artifacts") or []
    if not isinstance(raw_generated_artifacts, (list, tuple)):
        raise CalculationInputError("generated_artifacts must be an ordered list of source records")
    for index, raw in enumerate(raw_generated_artifacts, start=1):
        if not isinstance(raw, Mapping):
            raise CalculationInputError(f"generated_artifacts item #{index} must be an object")
        evidence_id = raw.get("evidence_id") or f"generated:{contract.input_id}:{index}"
        relative_value = str(raw.get("relative_path") or "").replace("\\", "/")
        relative = PurePosixPath(relative_value)
        expected_sha = str(raw.get("sha256") or "").lower()
        if (
            not relative_value or relative.is_absolute()
            or re.match(r"^[A-Za-z]:", relative_value)
            or any(part in {"", ".", ".."} for part in relative.parts)
            or not _SHA256.fullmatch(expected_sha)
            or not isinstance(evidence_id, str) or not evidence_id.strip()
        ):
            raise CalculationInputError(
                f"generated_artifacts item #{index} has an unsafe path, missing evidence id or invalid SHA-256"
            )
        source_value = Path(str(raw.get("path") or "")).expanduser()
        if _has_symlink_component(source_value):
            raise CalculationInputError(f"generated_artifacts item #{index} traverses a symlink")
        source_path = source_value.resolve(strict=True)
        if not source_path.is_file():
            raise CalculationInputError(f"generated_artifacts item #{index} is not a regular file")
        artifact_bytes = source_path.read_bytes()
        observed_sha = hashlib.sha256(artifact_bytes).hexdigest()
        if observed_sha != expected_sha or len(artifact_bytes) != raw.get("size_bytes"):
            raise CalculationInputError(
                f"generated_artifacts item #{index} bytes do not match their generation receipt",
                code="INPUT_HANDOFF_DEPENDENCY_SHA_MISMATCH",
            )
        destination = root.joinpath(*relative.parts)
        if destination == input_target:
            raise CalculationInputError("generated sidecar path aliases the primary input")
        _atomic_create(destination, artifact_bytes)
        normalized_generated_artifacts.append({
            "role": str(raw.get("role") or "generated_sidecar"),
            "path": relative.as_posix(),
            "size_bytes": len(artifact_bytes),
            "sha256": observed_sha,
            "source_evidence_id": evidence_id,
        })

    normalized_dependencies: list[dict[str, Any]] = []
    dependency_records = dependencies or {}
    if not isinstance(dependency_records, Mapping):
        raise CalculationInputError("dependencies must map dependency roles to source records")
    dependency_dir = root / "dependencies"
    if dependency_records:
        dependency_dir.mkdir(exist_ok=False)
    for role, raw_group in sorted(dependency_records.items()):
        if (
            not isinstance(role, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", role)
        ):
            raise CalculationInputError("dependency role names must be safe identifiers")
        records = list(raw_group) if isinstance(raw_group, (list, tuple)) else [raw_group]
        if not records or any(not isinstance(raw, Mapping) for raw in records):
            raise CalculationInputError(
                f"dependency {role!r} must map to one source record or an ordered list of source records"
            )
        for index, raw in enumerate(records, start=1):
            source_value = Path(str(raw.get("path") or "")).expanduser()
            evidence_id = raw.get("evidence_id")
            expected_sha = str(raw.get("sha256") or "").lower()
            if not isinstance(evidence_id, str) or not evidence_id.strip():
                raise CalculationInputError(f"dependency {role!r} item #{index} requires a source evidence_id")
            if not _SHA256.fullmatch(expected_sha):
                raise CalculationInputError(f"dependency {role!r} item #{index} requires a SHA-256")
            if _has_symlink_component(source_value):
                raise CalculationInputError(f"dependency {role!r} item #{index} path traverses a symlink")
            source_path = source_value.resolve(strict=True)
            if not source_path.is_file():
                raise CalculationInputError(f"dependency {role!r} item #{index} is not a regular file")
            dependency_bytes = source_path.read_bytes()
            observed_sha = hashlib.sha256(dependency_bytes).hexdigest()
            if observed_sha != expected_sha:
                raise CalculationInputError(
                    f"dependency {role!r} item #{index} bytes do not match their source SHA-256",
                    code="INPUT_HANDOFF_DEPENDENCY_SHA_MISMATCH",
                )
            basename = source_path.name
            if not re.fullmatch(r"[A-Za-z0-9_.=-]{1,128}", basename):
                raise CalculationInputError(f"dependency {role!r} item #{index} has an unsafe filename")
            path_role = role if len(records) == 1 else f"{role}_{index}"
            relative_path = Path("dependencies") / f"{path_role}_{basename}"
            destination = root / relative_path
            _atomic_create(destination, dependency_bytes)
            normalized_dependencies.append({
                "role": role,
                "path": relative_path.as_posix(),
                "basename": basename,
                "size_bytes": len(dependency_bytes),
                "sha256": observed_sha,
                "source_evidence_id": evidence_id,
            })

    packaged_contract = contract.as_dict()
    packaged_contract["file"] = {
        **dict(packaged_contract["file"]),
        "path": input_filename,
        "sha256": input_sha,
        "size_bytes": len(input_bytes),
    }
    calculation_input_path = root / "calculation_input.json"
    contract_bytes = (
        json.dumps(packaged_contract, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")
    _atomic_create(calculation_input_path, contract_bytes)
    contract_sha = hashlib.sha256(contract_bytes).hexdigest()

    structure_ref = dict(contract.structure_ref)
    manifest: dict[str, Any] = {
        "schema_version": "calculation_input_handoff/1.0.0",
        "handoff_id": "CIH-" + hashlib.sha256(
            json.dumps({
                "project_id": project_id,
                "input_id": contract.input_id,
                "input_sha256": input_sha,
                "plan_id": plan_id,
                "plan_sha256": plan_sha256,
                "dependencies": normalized_dependencies,
            }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:24],
        "handoff_status": "PREPARED_NOT_REGISTERED",
        "data_classification": data_classification,
        "project_id": project_id,
        "run_id": contract.run_id,
        "target_id": contract.target_id,
        "plan_id": plan_id,
        "plan_sha256": plan_sha256.lower(),
        "backend_id": contract.backend_id,
        "format_id": contract.format_id,
        "input": {
            "path": input_filename,
            "size_bytes": len(input_bytes),
            "sha256": input_sha,
            "calculation_input_path": "calculation_input.json",
            "calculation_input_sha256": contract_sha,
        },
        "structure_ref": structure_ref,
        "dependencies": normalized_dependencies,
        "generated_artifacts": normalized_generated_artifacts,
        "artifact_registration_status": "NOT_PERFORMED",
        "execution_authorized": False,
        "scientifically_approved": False,
        "owner_approval_status": "NOT_REQUESTED",
    }
    manifest["manifest_sha256"] = hashlib.sha256(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    manifest_path = root / "handoff_manifest.json"
    manifest_bytes = (
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")
    _atomic_create(manifest_path, manifest_bytes)
    return {
        "status": "PREPARED_NOT_REGISTERED",
        "handoff_dir": str(root),
        "handoff_manifest_path": str(manifest_path),
        "handoff_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "manifest": manifest,
        "execution_authorized": False,
        "scientifically_approved": False,
        "artifact_registered": False,
    }



def validate_user_supplied_handoff(
    handoff: Mapping[str, Any],
    plan: Any,
    *,
    input_backend_id: str,
    format_id: str,
    context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify and validate an existing #245 USER_SUPPLIED deck without custody or auth writes.

    The handoff adapter verifies the package-relative deck and its SHA-256,
    then the selected backend parses/lints those same bytes. The returned
    CalculationInput retains the already-registered deck Artifact ID. This
    helper never copies/registers the file, creates another package, carries
    authorization IDs/digests forward, or submits work to an execution adapter.
    """
    projected = calculation_input_from_user_supplied_handoff(
        handoff,
        input_backend_id=input_backend_id,
        format_id=format_id,
    )
    selected_backend_id = resolve_plan_backend_id(plan)
    if selected_backend_id != str(input_backend_id):
        raise CalculationInputError(
            "selected CalculationPlan backend differs from the authorized USER_SUPPLIED input backend",
            code="USER_SUPPLIED_BACKEND_PLAN_MISMATCH",
        )
    identity_scope = {
        key: projected.source[key]
        for key in (
            "project_id", "project_run_id", "structure_target_id",
            "case_id", "package_id", "package_digest",
        )
    }
    result = prepare_calculation_input(
        plan,
        run_id=projected.run_id,
        target_id=projected.target_id,
        structure_ref=projected.structure_ref,
        existing_input_path=str(projected.file["path"]),
        format_id=projected.format_id,
        source=projected.source,
        identity_scope=identity_scope,
        context=context,
    )
    record = dict(result["calculation_input"])
    file_record = dict(record["file"])
    file_record["artifact_id"] = projected.file["artifact_id"]
    record["file"] = file_record
    result["calculation_input"] = record
    return result


__all__ = [
    "BackendCapability",
    "CalculationInput",
    "CalculationInputBackend",
    "CalculationInputError",
    "CALCULATION_INPUT_SCHEMA_VERSION",
    "calculation_input_from_user_supplied_handoff",
    "get_calculation_input_backend",
    "list_calculation_input_backends",
    "prepare_calculation_input",
    "write_prepared_calculation_input_handoff",
    "register_calculation_input_backend",
    "resolve_plan_backend_id",
    "unregister_calculation_input_backend",
    "validate_user_supplied_handoff",
]
