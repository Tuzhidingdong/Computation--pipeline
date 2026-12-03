"""Local-only selection and usage catalogue for SemanticIntent LLM providers.

The catalogue stores model identity and usage metadata only. Provider endpoints and
credentials remain owned by the existing secure provider configuration.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any, Protocol


CATALOG_SCHEMA_VERSION = "1.0.0"
DEFAULT_REQUIRED_CAPABILITIES = ("text", "json_schema")
_CATALOG_KEYS = frozenset({"schema_version", "updated_at", "candidates"})
_CANDIDATE_KEYS = frozenset({
    "candidate_id", "provider_id", "model_id", "display_name", "capabilities",
    "required_capabilities", "credential_profile_ref", "availability_status", "availability_checked_at",
    "availability_reason", "first_seen_at", "last_selected_at", "last_invoked_at",
    "last_success_at", "use_count", "is_default",
})
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")
_CAPABILITY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_SECRET_TEXT_RE = re.compile(
    r"(?i)(https?://|bearer\s+|(?:api[_-]?key|password|access[_-]?token|secret)\s*[:=])"
)


class ModelCandidateCatalogError(RuntimeError):
    """The local model catalogue cannot safely be read or updated."""


class SemanticModelRegistryError(RuntimeError):
    """The configured provider registry could not enumerate or create a provider."""


class SemanticProviderRegistry(Protocol):
    """Injectable adapter over the application's existing secure provider registry."""

    def list_available_candidates(self) -> Sequence[Mapping[str, Any]]:
        """Return configured, credential-resolvable provider/model descriptors."""
        ...

    def create_transport(self, candidate: Mapping[str, Any]):
        """Create the existing secure SemanticIntent transport for this descriptor."""
        ...


class EnvironmentSemanticProviderRegistry:
    """Adapter for the repository's existing PIPELINE_SEMANTIC_LLM_* HTTPS transport.

    This is deliberately a single configured provider adapter, not a host scanner.
    Applications with a broader configured Provider Registry can inject that registry.
    """

    def __init__(
        self,
        *,
        timeout_seconds: float | int | str | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._transports: dict[str, Any] = {}
        self.diagnostics: dict[str, Any] = {}

    def list_available_candidates(self) -> Sequence[Mapping[str, Any]]:
        from .semantic_component_plan import _environment_transport

        if self._timeout_seconds is None:
            transport, missing = _environment_transport()
        else:
            transport, missing = _environment_transport(
                timeout_seconds=self._timeout_seconds,
            )
        self._transports.clear()
        self.diagnostics = {}
        if transport is None:
            self.diagnostics = {
                "code": "SEMANTIC_PROVIDER_UNAVAILABLE",
                "missing_configuration": list(missing),
            }
            return ()

        model_id = os.environ.get("PIPELINE_SEMANTIC_LLM_MODEL", "").strip()
        if not model_id:
            self.diagnostics = {
                "code": "SEMANTIC_PROVIDER_UNAVAILABLE",
                "missing_configuration": ["PIPELINE_SEMANTIC_LLM_MODEL"],
            }
            return ()

        descriptor = {
            "provider_id": "semantic_https_environment",
            "model_id": model_id,
            "display_name": model_id,
            "capabilities": ["text", "json_schema"],
            "credential_profile_ref": "env:PIPELINE_SEMANTIC_LLM_API_KEY",
        }
        candidate_id = _candidate_id(descriptor)
        self._transports[candidate_id] = transport
        return ({**descriptor, "candidate_id": candidate_id},)

    def create_transport(self, candidate: Mapping[str, Any]):
        transport = self._transports.get(str(candidate.get("candidate_id", "")))
        if transport is None:
            raise SemanticModelRegistryError(
                "The configured SemanticIntent provider changed after discovery; refresh model choices."
            )
        return transport


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _valid_timestamp(value: Any, *, nullable: bool = False) -> bool:
    if value is None:
        return nullable
    if not isinstance(value, str) or not value:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _candidate_id(descriptor: Mapping[str, Any]) -> str:
    identity = {
        "provider_id": descriptor["provider_id"],
        "model_id": descriptor["model_id"],
        "credential_profile_ref": descriptor["credential_profile_ref"],
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "model-" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:24]


def _safe_label(value: Any, field: str, *, identifier: bool = False) -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise ValueError(f"{field} must be a non-empty string of at most 256 characters")
    if any(ord(char) < 32 for char in value) or _SECRET_TEXT_RE.search(value):
        raise ValueError(f"{field} contains URL, secret-like or control data")
    if identifier and not _IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"{field} is not a safe identifier")
    return value


def _normalize_registry_candidate(raw: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError("provider candidate must be a mapping")
    allowed = {
        "candidate_id", "provider_id", "model_id", "display_name",
        "capabilities", "credential_profile_ref",
    }
    extra = set(raw) - allowed
    missing = {
        "provider_id", "model_id", "display_name",
        "capabilities", "credential_profile_ref",
    } - set(raw)
    if extra or missing:
        raise ValueError(
            f"provider candidate fields are invalid (missing={sorted(missing)}, extra={sorted(extra)})"
        )
    descriptor = {
        "provider_id": _safe_label(raw["provider_id"], "provider_id", identifier=True),
        "model_id": _safe_label(raw["model_id"], "model_id", identifier=True),
        "display_name": _safe_label(raw["display_name"], "display_name"),
        "credential_profile_ref": _safe_label(
            raw["credential_profile_ref"], "credential_profile_ref", identifier=True
        ),
    }
    capabilities = raw["capabilities"]
    if (
        not isinstance(capabilities, (list, tuple, set, frozenset))
        or any(not isinstance(item, str) or not _CAPABILITY_RE.fullmatch(item) for item in capabilities)
    ):
        raise ValueError("provider candidate capabilities must be safe capability identifiers")
    descriptor["capabilities"] = sorted(set(capabilities))
    descriptor["candidate_id"] = _candidate_id(descriptor)
    supplied_id = raw.get("candidate_id")
    if supplied_id is not None and supplied_id != descriptor["candidate_id"]:
        raise ValueError("provider candidate_id does not match its stable provider/model identity")
    return descriptor


def _empty_catalog() -> dict[str, Any]:
    return {
        "schema_version": CATALOG_SCHEMA_VERSION,
        "updated_at": _now(),
        "candidates": [],
    }


def _validate_catalog(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != _CATALOG_KEYS:
        raise ValueError("catalogue must contain exactly schema_version, updated_at and candidates")
    if payload.get("schema_version") != CATALOG_SCHEMA_VERSION:
        raise ValueError(f"unsupported catalogue schema_version {payload.get('schema_version')!r}")
    if not _valid_timestamp(payload.get("updated_at")):
        raise ValueError("catalogue updated_at must be a timezone-aware ISO timestamp")
    rows = payload.get("candidates")
    if not isinstance(rows, list):
        raise ValueError("catalogue candidates must be a list")
    seen: set[str] = set()
    defaults = 0
    schema_path = Path(__file__).resolve().parents[2] / "schemas" / "semantic_model_candidate_catalog.schema.json"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        if schema.get("$id") != f"pipeline.semantic_model_candidate_catalog/{CATALOG_SCHEMA_VERSION}":
            raise ValueError("catalogue JSON Schema ID/version does not match the runtime")
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"catalogue JSON Schema cannot be loaded: {type(exc).__name__}") from exc
    for row in rows:
        if not isinstance(row, dict) or set(row) != _CANDIDATE_KEYS:
            raise ValueError("candidate records must match the strict versioned candidate schema")
        normalized = _normalize_registry_candidate({
            "provider_id": row.get("provider_id"),
            "model_id": row.get("model_id"),
            "display_name": row.get("display_name"),
            "capabilities": row.get("capabilities"),
            "credential_profile_ref": row.get("credential_profile_ref"),
        })
        if (
            not isinstance(row.get("capabilities"), list)
            or len(row["capabilities"]) != len(set(row["capabilities"]))
        ):
            raise ValueError("candidate capabilities must be a unique JSON array")
        if row.get("candidate_id") != normalized["candidate_id"]:
            raise ValueError("candidate_id does not match the candidate provider/model identity")
        if row["candidate_id"] in seen:
            raise ValueError("catalogue contains duplicate candidate_id values")
        seen.add(row["candidate_id"])
        required_caps = row.get("required_capabilities")
        if (
            not isinstance(required_caps, list)
            or not required_caps
            or len(required_caps) != len(set(required_caps))
            or any(not isinstance(item, str) or not _CAPABILITY_RE.fullmatch(item) for item in required_caps)
            or not set(required_caps).issubset(normalized["capabilities"])
        ):
            raise ValueError("candidate required_capabilities must be unique and supported by the candidate")
        if row.get("availability_status") not in {"AVAILABLE", "UNAVAILABLE"}:
            raise ValueError("candidate availability_status is invalid")
        if not _valid_timestamp(row.get("availability_checked_at")):
            raise ValueError("candidate availability_checked_at is invalid")
        reason = row.get("availability_reason")
        if reason is not None:
            _safe_label(reason, "availability_reason")
        for field in ("first_seen_at", "last_selected_at", "last_invoked_at"):
            if not _valid_timestamp(row.get(field), nullable=(field != "first_seen_at")):
                raise ValueError(f"candidate {field} is invalid")
        if not _valid_timestamp(row.get("last_success_at"), nullable=True):
            raise ValueError("candidate last_success_at is invalid")
        count = row.get("use_count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("candidate use_count must be a non-negative integer")
        if not isinstance(row.get("is_default"), bool):
            raise ValueError("candidate is_default must be boolean")
        defaults += int(row["is_default"])
    if defaults > 1:
        raise ValueError("catalogue may contain at most one default candidate")
    try:
        from jsonschema import Draft202012Validator, FormatChecker
    except ImportError:
        # The strict standard-library checks above remain authoritative when the
        # optional jsonschema package is not installed.
        pass
    else:
        errors = sorted(
            Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(payload),
            key=lambda error: list(error.absolute_path),
        )
        if errors:
            raise ValueError(f"catalogue JSON Schema validation failed: {errors[0].message}")
    return deepcopy(payload)


def _catalog_path(catalog_path: str | os.PathLike[str] | None) -> Path:
    override = catalog_path or os.environ.get("PIPELINE_MODEL_CANDIDATES_FILE")
    if override:
        raw_path = Path(override).expanduser()
        if raw_path.is_symlink():
            raise ModelCandidateCatalogError("MODEL_CANDIDATE_CATALOG_INVALID: catalogue path is a symbolic link")
        path = raw_path.resolve()
    elif os.name == "nt":
        root = os.environ.get("LOCALAPPDATA")
        base = Path(root).expanduser() if root else Path.home() / "AppData" / "Local"
        path = (base / "ComputationPipeline" / "model_candidates.json").resolve()
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        xdg_path = Path(xdg).expanduser() if xdg else None
        base = xdg_path if xdg_path is not None and xdg_path.is_absolute() else Path.home() / ".config"
        path = (base / "computation-pipeline" / "model_candidates.json").resolve()

    repository_root = Path(__file__).resolve().parents[2]
    try:
        path.relative_to(repository_root)
    except ValueError:
        pass
    else:
        raise ModelCandidateCatalogError(
            "MODEL_CANDIDATE_CATALOG_INVALID: catalogue path must be outside the repository"
        )
    return path


@contextmanager
def _catalog_lock(path: Path):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_name(path.name + ".lock")
        handle = lock_path.open("a+b")
        try:
            os.chmod(lock_path, 0o600)
        except OSError:
            pass
        if os.name == "nt":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except ModelCandidateCatalogError:
        raise
    except OSError as exc:
        raise ModelCandidateCatalogError(
            f"Cannot lock local model catalogue {path.name}: {type(exc).__name__}"
        ) from exc
    finally:
        try:
            handle.close()
        except (UnboundLocalError, OSError):
            pass


def _read_catalog_locked(path: Path) -> tuple[dict[str, Any], bool]:
    if path.is_symlink():
        raise ModelCandidateCatalogError("MODEL_CANDIDATE_CATALOG_INVALID: catalogue path is a symbolic link")
    if not path.exists():
        return _empty_catalog(), False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return _validate_catalog(payload), True
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
        raise ModelCandidateCatalogError(
            f"MODEL_CANDIDATE_CATALOG_INVALID: {type(exc).__name__}: {exc}"
        ) from exc


def _atomic_write_locked(path: Path, payload: Mapping[str, Any]) -> None:
    validated = _validate_catalog(dict(payload))
    temporary_name = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
        )
        try:
            os.fchmod(descriptor, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(validated, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
        temporary_name = None
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        if hasattr(os, "O_DIRECTORY"):
            try:
                directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                pass
    except OSError as exc:
        raise ModelCandidateCatalogError(
            f"Cannot atomically update local model catalogue: {type(exc).__name__}"
        ) from exc
    finally:
        if temporary_name:
            try:
                os.unlink(temporary_name)
            except OSError:
                pass


def _public_candidate(
    descriptor: Mapping[str, Any],
    *,
    is_default: bool = False,
    availability_status: str = "AVAILABLE",
    availability_reason: str | None = None,
    use_count: int = 0,
    required_capabilities: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        "candidate_id": descriptor["candidate_id"],
        "provider_id": descriptor["provider_id"],
        "model_id": descriptor["model_id"],
        "display_name": descriptor["display_name"],
        "capabilities": list(descriptor["capabilities"]),
        "required_capabilities": list(required_capabilities),
        "credential_profile_ref": descriptor["credential_profile_ref"],
        "availability_status": availability_status,
        "availability_reason": availability_reason,
        "is_default": bool(is_default),
        "use_count": int(use_count),
    }


class _RecordedSemanticTransport:
    def __init__(
        self,
        provider_transport,
        path: Path,
        candidate: Mapping[str, Any],
        *,
        make_default: bool | None,
        required_capabilities: Sequence[str],
    ) -> None:
        self._provider_transport = provider_transport
        self._path = path
        self._candidate = deepcopy(dict(candidate))
        self._make_default = make_default
        self._required_capabilities = list(required_capabilities)
        self._pending_success = False
        self._state_lock = threading.Lock()

    def __call__(self, request: Mapping[str, Any]) -> Any:
        self._pending_success = False
        attempted = False
        try:
            attempted = True
            response = self._provider_transport(request)
            self._pending_success = True
            return response
        finally:
            if attempted:
                self._record_attempt()

    def _record_attempt(self) -> None:
        now = _now()
        with _catalog_lock(self._path):
            catalog, _ = _read_catalog_locked(self._path)
            rows = catalog["candidates"]
            row = next(
                (item for item in rows if item["candidate_id"] == self._candidate["candidate_id"]),
                None,
            )
            if row is None:
                row = {
                    **self._candidate,
                    "required_capabilities": list(self._required_capabilities),
                    "availability_status": "AVAILABLE",
                    "availability_checked_at": now,
                    "availability_reason": None,
                    "first_seen_at": now,
                    "last_selected_at": None,
                    "last_invoked_at": None,
                    "last_success_at": None,
                    "use_count": 0,
                    "is_default": False,
                }
                rows.append(row)
            else:
                for field in (
                    "provider_id", "model_id", "display_name",
                    "capabilities", "credential_profile_ref",
                ):
                    row[field] = deepcopy(self._candidate[field])
                row["required_capabilities"] = list(self._required_capabilities)
                row["availability_status"] = "AVAILABLE"
                row["availability_checked_at"] = now
                row["availability_reason"] = None

            if self._make_default is True or (
                self._make_default is None
                and not any(item["is_default"] for item in rows)
            ):
                for item in rows:
                    item["is_default"] = item["candidate_id"] == self._candidate["candidate_id"]
            row["last_selected_at"] = now
            row["last_invoked_at"] = now
            row["use_count"] += 1
            catalog["updated_at"] = now
            _atomic_write_locked(self._path, catalog)

    def record_success(self) -> None:
        with self._state_lock:
            if not self._pending_success:
                raise SemanticModelRegistryError(
                    "No successful provider response is pending validation for this resolution."
                )
            with _catalog_lock(self._path):
                catalog, exists = _read_catalog_locked(self._path)
                if not exists:
                    raise ModelCandidateCatalogError(
                        "MODEL_CANDIDATE_CATALOG_INVALID: invocation metadata was not persisted"
                    )
                row = next(
                    (item for item in catalog["candidates"]
                     if item["candidate_id"] == self._candidate["candidate_id"]),
                    None,
                )
                if row is None or row["last_invoked_at"] is None:
                    raise ModelCandidateCatalogError(
                        "MODEL_CANDIDATE_CATALOG_INVALID: invoked candidate is missing from the catalogue"
                    )
                row["last_success_at"] = _now()
                catalog["updated_at"] = _now()
                _atomic_write_locked(self._path, catalog)
            self._pending_success = False


def _blocked(
    code: str, message: str, *,
    unavailable_candidates: Sequence[Mapping[str, Any]] = (),
    **details: Any,
) -> dict[str, Any]:
    return {
        "status": "BLOCKED",
        "blocker": {"code": code, "message": message},
        "choices": [],
        "unavailable_candidates": [deepcopy(dict(row)) for row in unavailable_candidates],
        "details": details,
    }


def resolve_semantic_model(
    *,
    provider_registry: SemanticProviderRegistry | None = None,
    required_capabilities: Sequence[str] = DEFAULT_REQUIRED_CAPABILITIES,
    catalog_path: str | os.PathLike[str] | None = None,
    selected_candidate_id: str | None = None,
    make_default: bool | None = None,
    timeout_seconds: float | int | str | None = None,
) -> dict[str, Any]:
    """Resolve a SemanticIntent provider/model without invoking it during selection.

    Missing/empty catalogues always require an explicit selection. Existing catalogues
    use their configured default; ambiguous or stale selections return choices instead
    of switching to another model. The READY transport persists attempted use metadata.
    """
    if (
        not isinstance(required_capabilities, (list, tuple, set, frozenset))
        or any(not isinstance(item, str) or not _CAPABILITY_RE.fullmatch(item)
               for item in required_capabilities)
    ):
        return _blocked(
            "MODEL_SELECTION_REQUIREMENTS_INVALID",
            "required_capabilities must contain safe capability identifiers.",
        )
    required = tuple(sorted(set(required_capabilities)))
    if not required:
        return _blocked(
            "MODEL_SELECTION_REQUIREMENTS_INVALID",
            "required_capabilities must contain safe capability identifiers.",
        )
    if make_default is not None and type(make_default) is not bool:
        return _blocked("MODEL_SELECTION_OPTIONS_INVALID", "make_default must be true, false or null.")

    try:
        path = _catalog_path(catalog_path)
        with _catalog_lock(path):
            catalog, catalog_exists = _read_catalog_locked(path)
    except ModelCandidateCatalogError as exc:
        code = (
            "MODEL_CANDIDATE_CATALOG_INVALID"
            if "MODEL_CANDIDATE_CATALOG_INVALID" in str(exc)
            else "MODEL_CANDIDATE_CATALOG_IO_ERROR"
        )
        return _blocked(code, str(exc))

    registry = (
        provider_registry
        if provider_registry is not None
        else EnvironmentSemanticProviderRegistry(timeout_seconds=timeout_seconds)
    )
    try:
        discovered_raw = registry.list_available_candidates()
        discovered = [_normalize_registry_candidate(item) for item in discovered_raw]
        discovered_ids = [item["candidate_id"] for item in discovered]
        if len(discovered_ids) != len(set(discovered_ids)):
            raise ValueError("provider registry returned duplicate provider/model identities")
    except Exception as exc:
        return _blocked(
            "SEMANTIC_PROVIDER_REGISTRY_UNAVAILABLE",
            f"Configured provider discovery failed: {type(exc).__name__}.",
        )

    current = {item["candidate_id"]: item for item in discovered}
    eligible = {
        candidate_id: descriptor
        for candidate_id, descriptor in current.items()
        if set(required).issubset(descriptor["capabilities"])
    }
    insufficient = [
        _public_candidate(item, availability_status="UNAVAILABLE",
                          availability_reason="INSUFFICIENT_CAPABILITIES", required_capabilities=required)
        for item in discovered if item["candidate_id"] not in eligible
    ]
    unavailable = []
    stored_by_id = {item["candidate_id"]: item for item in catalog["candidates"]}
    for stored in catalog["candidates"]:
        live = current.get(stored["candidate_id"])
        if live is None:
            unavailable.append(_public_candidate(
                stored, is_default=stored["is_default"],
                availability_status="UNAVAILABLE",
                availability_reason="PROVIDER_OR_CREDENTIAL_NOT_AVAILABLE",
                use_count=stored["use_count"],
                required_capabilities=stored["required_capabilities"],
            ))
        elif stored["candidate_id"] not in eligible:
            unavailable.append(_public_candidate(
                live, is_default=stored["is_default"],
                availability_status="UNAVAILABLE",
                availability_reason="INSUFFICIENT_CAPABILITIES",
                use_count=stored["use_count"],
                required_capabilities=required,
            ))

    for item in insufficient:
        if item["candidate_id"] not in {row["candidate_id"] for row in unavailable}:
            unavailable.append(item)

    if not eligible:
        registry_details = getattr(registry, "diagnostics", {})
        return _blocked(
            "MODEL_NO_ELIGIBLE_PROVIDER",
            "No currently configured provider/model supports all required capabilities; no model was invoked.",
            required_capabilities=list(required),
            provider_diagnostics=deepcopy(registry_details) if isinstance(registry_details, Mapping) else {},
            unavailable_candidates=unavailable,
        )

    choices = [
        _public_candidate(
            descriptor,
            is_default=bool(stored_by_id.get(candidate_id, {}).get("is_default", False)),
            use_count=int(stored_by_id.get(candidate_id, {}).get("use_count", 0)),
            required_capabilities=required,
        )
        for candidate_id, descriptor in sorted(eligible.items())
    ]

    def selection_required(reason: str) -> dict[str, Any]:
        return {
            "status": "MODEL_SELECTION_REQUIRED",
            "reason_code": reason,
            "message": "Select one of the currently available models; no LLM has been invoked.",
            "choices": choices,
            "unavailable_candidates": unavailable,
            "details": {"required_capabilities": list(required)},
        }

    stored_rows = catalog["candidates"]
    defaults = [item for item in stored_rows if item["is_default"]]
    selected_descriptor = None

    if selected_candidate_id is not None:
        selected_descriptor = eligible.get(selected_candidate_id)
        if selected_descriptor is None:
            return selection_required("MODEL_SELECTION_STALE_OR_UNKNOWN")
    elif not catalog_exists or not stored_rows:
        return selection_required("MODEL_SELECTION_FIRST_USE")
    elif defaults:
        selected_descriptor = eligible.get(defaults[0]["candidate_id"])
        if selected_descriptor is None:
            return selection_required("MODEL_DEFAULT_UNAVAILABLE")
    else:
        # A sole eligible choice is safe only when no previously stored choice has
        # gone stale. Otherwise require the user to explicitly confirm the switch.
        if unavailable or len(eligible) != 1:
            return selection_required("MODEL_SELECTION_AMBIGUOUS_OR_STALE")
        selected_descriptor = next(iter(eligible.values()))

    try:
        provider_transport = registry.create_transport(selected_descriptor)
        if not callable(provider_transport):
            raise SemanticModelRegistryError("registry returned a non-callable transport")
    except Exception as exc:
        return _blocked(
            "SEMANTIC_PROVIDER_TRANSPORT_UNAVAILABLE",
            f"The selected configured provider cannot create its secure transport: {type(exc).__name__}.",
            candidate=_public_candidate(selected_descriptor),
        )

    transport = _RecordedSemanticTransport(
        provider_transport, path, selected_descriptor, make_default=make_default,
        required_capabilities=required,
    )
    return {
        "status": "READY",
        "candidate": _public_candidate(
            selected_descriptor,
            is_default=bool(stored_by_id.get(selected_descriptor["candidate_id"], {}).get("is_default", False)),
            use_count=int(stored_by_id.get(selected_descriptor["candidate_id"], {}).get("use_count", 0)),
            required_capabilities=required,
        ),
        "transport": transport,
        "choices": choices,
        "unavailable_candidates": unavailable,
        "details": {"required_capabilities": list(required)},
    }


def record_semantic_model_success(resolution: Mapping[str, Any]) -> None:
    """Record validated SemanticIntent success after compile_semantic_intent returns."""
    if not isinstance(resolution, Mapping) or resolution.get("status") != "READY":
        raise SemanticModelRegistryError("A READY semantic model resolution is required.")
    transport = resolution.get("transport")
    if not isinstance(transport, _RecordedSemanticTransport):
        raise SemanticModelRegistryError("Resolution does not contain the selector's recording transport.")
    transport.record_success()


__all__ = [
    "CATALOG_SCHEMA_VERSION",
    "DEFAULT_REQUIRED_CAPABILITIES",
    "EnvironmentSemanticProviderRegistry",
    "ModelCandidateCatalogError",
    "SemanticModelRegistryError",
    "SemanticProviderRegistry",
    "record_semantic_model_success",
    "resolve_semantic_model",
]
