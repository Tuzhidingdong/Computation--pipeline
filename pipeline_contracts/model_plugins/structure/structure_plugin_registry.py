"""Versioned registry separating model-neutral importers from scoped Builders."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import platform as platform_module
from typing import Any, Mapping, Sequence


_SCHEMA = Path(__file__).with_name("structure_plugin_capability.schema.json")
_DESCRIPTORS = Path(__file__).with_name("plugin_capabilities")


def _validate(row: Mapping[str, Any]) -> dict[str, Any]:
    try:
        import jsonschema
    except ImportError as exc:
        raise RuntimeError("jsonschema is required for Structure plugin capability validation") from exc
    schema = json.loads(_SCHEMA.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator.check_schema(row.get("parameter_schema", {}))
    errors = sorted(jsonschema.Draft202012Validator(schema).iter_errors(dict(row)),
                    key=lambda error: (list(error.absolute_path), error.message))
    if errors:
        details = "; ".join(
            f"{'/'.join(map(str, error.absolute_path)) or '<root>'}: {error.message}"
            for error in errors[:6]
        )
        raise ValueError(f"invalid Structure plugin capability: {details}")
    return copy.deepcopy(dict(row))


def _host_platform() -> str:
    value = platform_module.system().casefold()
    return {"windows": "win32", "linux": "linux", "darwin": "darwin"}.get(value, value)


class StructurePluginRegistry:
    """Read versioned plugin declarations; never substitutes an unverified Builder."""

    def __init__(self, descriptor_dir: str | Path | None = None) -> None:
        self.descriptor_dir = Path(descriptor_dir) if descriptor_dir else _DESCRIPTORS

    def descriptors(
        self, plugin_type: str | None = None, *, include_model_neutral: bool = False,
    ) -> list[dict[str, Any]]:
        """List registered capabilities.

        For backwards compatibility, a BUILDER-only listing includes only
        model-scoped Builders by default. Model-neutral transforms remain fully
        registered and can be listed with include_model_neutral=True.
        Calling without plugin_type returns the complete registry.
        """
        rows = []
        if not self.descriptor_dir.is_dir():
            return rows
        for path in sorted(self.descriptor_dir.glob("*.json")):
            row = _validate(json.loads(path.read_text(encoding="utf-8")))
            if plugin_type is not None and row["plugin_type"] != plugin_type:
                continue
            if (
                plugin_type == "BUILDER"
                and row["model_type_scope"] == "MODEL_NEUTRAL"
                and not include_model_neutral
            ):
                continue
            rows.append(row)
        return rows

    def importer_for(self, structure_format: str, *, platform: str | None = None) -> dict[str, Any]:
        fmt = str(structure_format or "").strip().casefold()
        host = platform or _host_platform()
        rows = [row for row in self.descriptors("IMPORTER")
                if fmt in row["supported_formats"] and host in row["platforms"]
                and row["execution_status"] == "AVAILABLE"]
        if len(rows) != 1:
            raise LookupError(f"no unique available Structure importer for {fmt!r} on {host!r}")
        return rows[0]

    def query_builders(
        self, model_type: str, *, elements: Sequence[str], composition: Mapping[str, int],
        geometry: str, parameters: Mapping[str, Any], platform: str | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        if not isinstance(model_type, str) or not model_type.strip():
            raise ValueError("model_type must be explicit")
        if not isinstance(elements, Sequence) or isinstance(elements, (str, bytes)) or not elements:
            raise ValueError("elements must be a non-empty sequence")
        if not isinstance(composition, Mapping) or not composition:
            raise ValueError("composition must be explicit")
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in composition.values()):
            raise ValueError("composition counts must be positive integers")
        if not isinstance(parameters, Mapping):
            raise TypeError("Builder parameters must be a mapping")
        try:
            import jsonschema
        except ImportError as exc:
            raise RuntimeError("jsonschema is required for Builder resolution") from exc
        host = platform or _host_platform()
        wanted_elements = set(elements)
        wanted_composition = dict(composition)
        selected, rejected = [], []
        for row in self.descriptors("BUILDER"):
            reasons = []
            if row["model_type_scope"] != "MODEL_SCOPED":
                # Preserve the legacy model/composition query semantics. Model-neutral
                # transforms are resolved through query_geometry_builders() or
                # resolve_capability(), not injected into every model-specific result.
                continue
            if model_type not in row["model_types"]:
                reasons.append("model type outside declared Builder scope")
            element_scope = str(row.get("element_scope") or "ENUMERATED").upper()
            if element_scope == "ASE_PERIODIC_TABLE":
                try:
                    from ase.data import atomic_numbers
                    valid_elements = set(atomic_numbers)
                except Exception:
                    valid_elements = set()
                if not wanted_elements.issubset(valid_elements):
                    reasons.append("elements are not valid ASE chemical symbols")
            elif "*" not in set(row["supported_elements"]) and not wanted_elements.issubset(set(row["supported_elements"])):
                reasons.append("elements outside declared Builder scope")
            composition_scope = str(row.get("composition_scope") or "ENUMERATED").upper()
            composition_policy = str(row.get("composition_scope_policy") or "EXACT_DECLARED")
            if (
                composition_scope != "ANY_VALID_COMPOSITION"
                and composition_policy != "ANY_VALID_COMPOSITION"
                and wanted_composition not in row["supported_compositions"]
            ):
                reasons.append("composition outside declared supported set")
            if composition_policy == "UNARY_RUNTIME_COMPOSITION":
                if len(wanted_composition) != 1 or "*" not in set(row["supported_elements"]):
                    reasons.append("generic finite-cluster route requires one explicit unary composition")
                else:
                    element = next(iter(wanted_composition))
                    try:
                        from ase.data import atomic_numbers
                    except ImportError:
                        reasons.append("ASE is unavailable for generic element-symbol validation")
                    else:
                        if element not in atomic_numbers or atomic_numbers[element] <= 0:
                            reasons.append("element is not a valid ASE chemical symbol")
            elif composition_scope != "ANY_VALID_COMPOSITION" and composition_policy != "ANY_VALID_COMPOSITION":
                if "*" not in set(row["supported_elements"]) and not wanted_elements.issubset(set(row["supported_elements"])):
                    reasons.append("elements outside declared Builder scope")
                if wanted_composition not in row["supported_compositions"]:
                    reasons.append("composition outside declared supported set")
            if geometry not in row["geometry_types"]:
                reasons.append("geometry outside declared Builder scope")
            if host not in row["platforms"]:
                reasons.append(f"platform {host!r} not declared")
            errors = list(jsonschema.Draft202012Validator(row["parameter_schema"]).iter_errors(dict(parameters)))
            if errors:
                reasons.append("parameters do not satisfy plugin schema")
            if row["applicability_status"] != "VERIFIED_FOR_SCOPE":
                reasons.append("Builder applicability not verified")
            if row["execution_status"] != "AVAILABLE":
                reasons.append("Builder not available")
            if reasons:
                rejected.append({"plugin_id": row["plugin_id"], "reason": "; ".join(reasons)})
            else:
                selected.append(row)
        return {"selected": selected, "rejected": rejected}

    def resolve_builder(self, model_type: str, **kwargs: Any) -> dict[str, Any]:
        result = self.query_builders(model_type, **kwargs)
        if len(result["selected"]) != 1:
            raise LookupError("no unique applicable Structure Builder: " + "; ".join(
                row["reason"] for row in result["rejected"]
            ))
        return result["selected"][0]

    def query_geometry_builders(
        self, geometry: str, *, parameters: Mapping[str, Any],
        platform: str | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Query model-neutral geometry transforms without chemical scope assumptions."""
        if not isinstance(geometry, str) or not geometry.strip():
            raise ValueError("geometry must be explicit")
        if not isinstance(parameters, Mapping):
            raise TypeError("Builder parameters must be a mapping")
        try:
            import jsonschema
        except ImportError as exc:
            raise RuntimeError("jsonschema is required for Builder resolution") from exc
        host = platform or _host_platform()
        selected, rejected = [], []
        for row in self.descriptors("BUILDER", include_model_neutral=True):
            if row["model_type_scope"] != "MODEL_NEUTRAL":
                continue
            reasons = []
            if geometry not in row["geometry_types"]:
                reasons.append("geometry outside declared Builder scope")
            if host not in row["platforms"]:
                reasons.append(f"platform {host!r} not declared")
            errors = list(jsonschema.Draft202012Validator(row["parameter_schema"]).iter_errors(dict(parameters)))
            if errors:
                reasons.append("parameters do not satisfy plugin schema")
            if row["applicability_status"] != "VERIFIED_FOR_SCOPE":
                reasons.append("Builder applicability not verified")
            if row["execution_status"] != "AVAILABLE":
                reasons.append("Builder not available")
            if reasons:
                rejected.append({"plugin_id": row["plugin_id"], "reason": "; ".join(reasons)})
            else:
                selected.append(row)
        return {"selected": selected, "rejected": rejected}

    def resolve_geometry_builder(self, geometry: str, **kwargs: Any) -> dict[str, Any]:
        result = self.query_geometry_builders(geometry, **kwargs)
        if len(result["selected"]) != 1:
            reasons = "; ".join(row["reason"] for row in result["rejected"])
            raise LookupError("no unique model-neutral Structure Builder: " + reasons)
        return result["selected"][0]

    def resolve_capability(
        self, capability_id: str, *, parameters: Mapping[str, Any] | None = None,
        platform: str | None = None,
    ) -> dict[str, Any]:
        """Resolve one registered capability by plugin_id or capability_id.

        This direct path is intended for model-neutral structure transforms,
        where callers provide their own role-tagged geometry and no chemical
        composition or project-specific model type is inferred by the registry.
        """
        if not isinstance(capability_id, str) or not capability_id.strip():
            raise ValueError("capability_id must be explicit")
        matches = [
            row for row in self.descriptors()
            if capability_id in {row["plugin_id"], row["capability_id"]}
        ]
        if len(matches) != 1:
            raise LookupError(f"no unique Structure capability registered for {capability_id!r}")
        row = matches[0]
        host = platform or _host_platform()
        if host not in row["platforms"]:
            raise LookupError(f"capability {capability_id!r} is not available on {host!r}")
        if row["execution_status"] != "AVAILABLE":
            raise LookupError(f"capability {capability_id!r} is not executable")
        if row["applicability_status"] != "VERIFIED_FOR_SCOPE":
            raise LookupError(f"capability {capability_id!r} is not verified for its declared scope")
        if parameters is not None:
            if not isinstance(parameters, Mapping):
                raise TypeError("capability parameters must be a mapping")
            try:
                import jsonschema
            except ImportError as exc:
                raise RuntimeError("jsonschema is required for capability parameter validation") from exc
            errors = list(jsonschema.Draft202012Validator(row["parameter_schema"]).iter_errors(dict(parameters)))
            if errors:
                details = "; ".join(item.message for item in errors[:6])
                raise ValueError(f"invalid parameters for {capability_id!r}: {details}")
        return row


    def supports_operation(self, operation_id: str, *, capability_ref: Mapping[str, Any] | None = None) -> bool:
        """Return whether one registered, available capability owns this callable."""
        if not isinstance(operation_id, str) or not operation_id.strip():
            return False
        rows = [
            row for row in self.descriptors("BUILDER", include_model_neutral=True)
            if str(row.get("entrypoint") or "").rsplit(":", 1)[-1] == operation_id
        ]
        if isinstance(capability_ref, Mapping):
            if capability_ref.get("operation_id") not in (None, operation_id):
                return False
            wanted_id = capability_ref.get("capability_id")
            wanted_version = capability_ref.get("capability_version")
            if wanted_id:
                rows = [row for row in rows if row.get("capability_id") == wanted_id]
            if wanted_version:
                rows = [row for row in rows if row.get("capability_version") == wanted_version]
        return len(rows) == 1

    def invoke_operation(
        self,
        operation_id: str,
        arguments: Mapping[str, Any],
        *,
        output_dir: str | Path | None = None,
        platform: str | None = None,
        capability_ref: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Invoke a registered Structure capability through the canonical model-plugin dispatcher.

        The capability declaration owns platform, version, applicability and
        JSON-Schema gates. The existing ModelPluginRegistry remains the single
        callable dispatcher, so Structure does not create a second provider
        registry or import arbitrary entrypoints at runtime.
        """
        if not isinstance(arguments, Mapping):
            raise TypeError("Structure operation arguments must be a mapping")
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("operation_id must be explicit")
        rows = [
            row for row in self.descriptors("BUILDER", include_model_neutral=True)
            if str(row.get("entrypoint") or "").rsplit(":", 1)[-1] == operation_id
        ]
        if isinstance(capability_ref, Mapping):
            if capability_ref.get("operation_id") not in (None, operation_id):
                raise LookupError("pinned Structure operation_id does not match the requested operation")
            wanted_id = capability_ref.get("capability_id")
            wanted_version = capability_ref.get("capability_version")
            if not wanted_id or not wanted_version:
                raise LookupError("Structure capability pins require exact capability_id and capability_version")
            rows = [
                row for row in rows
                if row.get("capability_id") == wanted_id
                and row.get("capability_version") == wanted_version
            ]
        if len(rows) != 1:
            raise LookupError(
                f"no unique Structure capability for operation {operation_id!r} "
                "and the supplied capability reference"
            )
        descriptor = rows[0]
        schema = descriptor.get("parameter_schema")
        properties = schema.get("properties", {}) if isinstance(schema, Mapping) else {}
        parameters = {
            name: arguments[name]
            for name in properties
            if name in arguments
        }
        self.resolve_capability(
            str(descriptor["capability_id"]),
            parameters=parameters,
            platform=platform,
        )
        if isinstance(capability_ref, Mapping):
            pinned_version = capability_ref.get("capability_version")
            if pinned_version and pinned_version != descriptor.get("capability_version"):
                raise LookupError("pinned Structure capability version no longer resolves")
        from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
        return MODEL_PLUGIN_REGISTRY.invoke(
            operation_id, arguments, output_dir=output_dir,
        )


STRUCTURE_PLUGIN_REGISTRY = StructurePluginRegistry()
__all__ = ["StructurePluginRegistry", "STRUCTURE_PLUGIN_REGISTRY"]
