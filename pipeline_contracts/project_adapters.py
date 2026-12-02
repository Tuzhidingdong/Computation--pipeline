"""Versioned, fail-closed registry for project-owned lifecycle capabilities.

The orchestration layer depends on this neutral contract, never on a particular
project package. Project packages register adapters explicitly or declare them
in the repository-owned projects/project_adapters.toml catalog.
"""
from __future__ import annotations

from importlib import import_module
from pathlib import Path
from threading import RLock
from typing import Any, Iterable, Mapping, Protocol, runtime_checkable
import tomllib



@runtime_checkable
class ProjectAdapter(Protocol):
    """Versioned metadata contract; callable methods are declared per capability."""

    adapter_id: str
    version: str
    api_version: str
    capabilities: Mapping[str, str]

PROJECT_ADAPTER_API_VERSION = "1.0.0"
PROJECT_ADAPTER_CAPABILITY_VERSION = "1.0.0"
_DEFAULT_CATALOG = Path(__file__).resolve().parents[1] / "projects" / "project_adapters.toml"

_CAPABILITY_METHODS = {
    "document_compiler": "compile_document",
    "owner_intake_compiler": "compile_owner_intake",
    "manifest_resolution_confirmation": "confirm_manifest_resolutions",
    "resolved_profile_validation": "validate_resolved_profile",
    "model_spec_validation": "validate_model_spec",
    "model_generation_review": "generate_validate_review",
    "review_package_builder": "build_review_package",
    "approval_record_creation": "create_approval_record",
    "legacy_candidate_approval": "approve_candidate",
    "approval_record_integrity": "verify_approval_record_integrity",
    "approved_structure_verification": "verify_approval_record",
}


class ProjectAdapterError(RuntimeError):
    """Base error for missing, incompatible or incomplete ProjectAdapters."""


class ProjectAdapterNotFoundError(ProjectAdapterError):
    pass


class ProjectAdapterCompatibilityError(ProjectAdapterError):
    pass


class ProjectAdapterRegistry:
    """Resolve ProjectAdapters by declared ID, API version and capability set."""

    def __init__(self, catalog_path: str | Path | None = None):
        self.catalog_path = Path(catalog_path) if catalog_path is not None else _DEFAULT_CATALOG
        self._adapters: dict[str, Any] = {}
        self._lock = RLock()

    def register(self, adapter: Any, *, replace: bool = False) -> Any:
        adapter_id = str(getattr(adapter, "adapter_id", "") or "").strip()
        if not adapter_id:
            raise ProjectAdapterCompatibilityError("ProjectAdapter.adapter_id is required")
        with self._lock:
            if adapter_id in self._adapters and not replace:
                if self._adapters[adapter_id] is adapter:
                    return adapter
                raise ProjectAdapterCompatibilityError(
                    f"ProjectAdapter {adapter_id!r} is already registered; replacement must be explicit"
                )
            self._validate_adapter(adapter, adapter_id=adapter_id)
            self._adapters[adapter_id] = adapter
        return adapter

    def unregister(self, adapter_id: str) -> None:
        with self._lock:
            self._adapters.pop(str(adapter_id), None)

    def resolve(
        self,
        adapter_id: str,
        *,
        required_capabilities: Iterable[str] = (),
        expected_version: str | None = None,
    ) -> Any:
        adapter_id = str(adapter_id or "").strip()
        if not adapter_id:
            raise ProjectAdapterNotFoundError(
                "Project Run does not declare a ProjectAdapter ID; project-specific stages are blocked"
            )
        with self._lock:
            adapter = self._adapters.get(adapter_id)
            descriptor = None
            if adapter is None:
                descriptor = self._catalog_descriptor(adapter_id)
                module_name, separator, attribute = str(descriptor.get("entry_point") or "").partition(":")
                if not separator or not module_name.strip() or not attribute.strip():
                    raise ProjectAdapterCompatibilityError(
                        f"ProjectAdapter {adapter_id!r} has an invalid catalog entry_point"
                    )
                try:
                    module = import_module(module_name)
                    factory = getattr(module, attribute)
                    adapter = factory()
                except Exception as exc:
                    raise ProjectAdapterNotFoundError(
                        f"ProjectAdapter {adapter_id!r} could not be loaded from its registered entry point: {exc}"
                    ) from exc
                self._validate_adapter(adapter, adapter_id=adapter_id)
                if str(getattr(adapter, "version", "")) != str(descriptor.get("version") or ""):
                    raise ProjectAdapterCompatibilityError(
                        f"ProjectAdapter {adapter_id!r} version differs from its trusted catalog declaration"
                    )
                if str(getattr(adapter, "api_version", "")) != str(descriptor.get("api_version") or ""):
                    raise ProjectAdapterCompatibilityError(
                        f"ProjectAdapter {adapter_id!r} API version differs from its trusted catalog declaration"
                    )
                self._adapters[adapter_id] = adapter

            self._validate_adapter(adapter, adapter_id=adapter_id)
            actual_version = str(getattr(adapter, "version", "") or "")
            if expected_version and actual_version != str(expected_version):
                raise ProjectAdapterCompatibilityError(
                    f"ProjectAdapter {adapter_id!r} version mismatch: Run expects {expected_version}, "
                    f"registered adapter is {actual_version or 'unversioned'}"
                )
            capabilities = getattr(adapter, "capabilities", {})
            for capability in required_capabilities:
                capability_version = capabilities.get(capability) if isinstance(capabilities, Mapping) else None
                method_name = _CAPABILITY_METHODS.get(capability)
                if capability_version != PROJECT_ADAPTER_CAPABILITY_VERSION:
                    raise ProjectAdapterCompatibilityError(
                        f"ProjectAdapter {adapter_id!r} lacks compatible capability {capability!r}; "
                        f"required {PROJECT_ADAPTER_CAPABILITY_VERSION}, got {capability_version!r}"
                    )
                if not method_name or not callable(getattr(adapter, method_name, None)):
                    raise ProjectAdapterCompatibilityError(
                        f"ProjectAdapter {adapter_id!r} declares {capability!r} but does not implement "
                        f"{method_name or 'the required method'}"
                    )
            return adapter

    def _validate_adapter(self, adapter: Any, *, adapter_id: str) -> None:
        if str(getattr(adapter, "adapter_id", "") or "") != adapter_id:
            raise ProjectAdapterCompatibilityError(
                f"ProjectAdapter identity mismatch: requested {adapter_id!r}, "
                f"loaded {getattr(adapter, 'adapter_id', None)!r}"
            )
        api_version = str(getattr(adapter, "api_version", "") or "")
        if api_version != PROJECT_ADAPTER_API_VERSION:
            raise ProjectAdapterCompatibilityError(
                f"ProjectAdapter {adapter_id!r} API version {api_version or 'missing'} "
                f"is incompatible with core API {PROJECT_ADAPTER_API_VERSION}"
            )
        version = str(getattr(adapter, "version", "") or "")
        if not version:
            raise ProjectAdapterCompatibilityError(f"ProjectAdapter {adapter_id!r} has no version")

    def _catalog_descriptor(self, adapter_id: str) -> Mapping[str, Any]:
        if not self.catalog_path.is_file():
            raise ProjectAdapterNotFoundError(
                f"ProjectAdapter {adapter_id!r} is not registered and no trusted adapter catalog exists"
            )
        try:
            catalog = tomllib.loads(self.catalog_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ProjectAdapterCompatibilityError(f"ProjectAdapter catalog is invalid: {exc}") from exc
        entries = catalog.get("project_adapters", {})
        descriptor = entries.get(adapter_id) if isinstance(entries, Mapping) else None
        if not isinstance(descriptor, Mapping):
            raise ProjectAdapterNotFoundError(
                f"ProjectAdapter {adapter_id!r} is not registered; no implicit project fallback is permitted"
            )
        if descriptor.get("api_version") != PROJECT_ADAPTER_API_VERSION:
            raise ProjectAdapterCompatibilityError(
                f"ProjectAdapter {adapter_id!r} catalog API version {descriptor.get('api_version')!r} "
                f"is incompatible with core API {PROJECT_ADAPTER_API_VERSION}"
            )
        if not descriptor.get("version"):
            raise ProjectAdapterCompatibilityError(
                f"ProjectAdapter {adapter_id!r} catalog entry is missing a version"
            )
        return descriptor


DEFAULT_PROJECT_ADAPTER_REGISTRY = ProjectAdapterRegistry()


def register_project_adapter(adapter: Any, *, replace: bool = False) -> Any:
    """Register an adapter supplied by a project package or application bootstrap."""
    return DEFAULT_PROJECT_ADAPTER_REGISTRY.register(adapter, replace=replace)


def get_project_adapter(
    adapter_id: str,
    *,
    required_capabilities: Iterable[str] = (),
    expected_version: str | None = None,
) -> Any:
    """Resolve an adapter without a project-specific fallback."""
    return DEFAULT_PROJECT_ADAPTER_REGISTRY.resolve(
        adapter_id,
        required_capabilities=required_capabilities,
        expected_version=expected_version,
    )
