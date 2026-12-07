"""Execute ModelRecipe construction steps through existing structure builders.

This layer performs tool routing and result normalization only. It does not decide
chemistry, infer missing geometry/topology, register Data_analysis Artifacts,
or execute electronic-structure/HPC jobs.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import importlib.metadata
import importlib.util
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from pipeline_contracts.scientific_planning.plugin_registry import (
    MODEL_PLUGIN_REGISTRY,
    plugin_capability_status,
)

STRUCTURES_BUILT = "STRUCTURES_BUILT"
TOOL_UNAVAILABLE = "TOOL_UNAVAILABLE"
IMPLEMENTATION_GAP = "IMPLEMENTATION_GAP"
FAILED_VALIDATION = "FAILED_VALIDATION"

_MODEL_TYPE_CAPABILITY = {
    "FINITE_CLUSTER": "finite metal cluster",
    "FINITE_METAL_CLUSTER": "finite metal cluster",
    "CLUSTER": "finite metal cluster",
    "MOLECULE": "molecule/conformer",
    "CONFORMER": "molecule/conformer",
    "CRYSTAL": "crystal/supercell",
    "SURFACE": "slab/surface",
    "SLAB": "slab/surface",
    "ADSORPTION": "adsorption",
    "EXPLICIT_SOLVENT": "explicit solvation",
    "TRANSITION_STATE_PATH": "transition-state initial path",
}
_V41_OPERATION = "build_v41_explicit_atom_graph"
_BUILDER_ALIASES = {
    "ase_finite_metal_cluster": "build_finite_metal_cluster",
    "rdkit_conformer": "build_molecule_conformer_from_smiles",
    "pymatgen_supercell": "build_supercell",
    "pymatgen_slab_generator": "generate_slabs",
    "pymatgen_adsorbate_builder": "build_adsorbate_candidates",
    "packmol_explicit_solvation": "build_explicit_solvent_box",
    "ase_neb_idpp": "build_neb_initial_path",
}
_V41_IDS = {"ase_v41_explicit_atom_graph", "ase.v41.explicit_atom_graph"}
_V41_CAPABILITIES = {"finite_cluster.explicit_atom_graph", "finite cluster explicit atom graph"}
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
_V41_BASELINE = "6a500eef7558b862d61198da505a44800ab828bb"
_REQUIRED_ARGUMENTS = {
    "load_structure_model": ("source",),
    "build_molecule_conformer_from_smiles": ("smiles", "random_seed"),
    "build_supercell": ("source", "supercell_matrix"),
    "generate_slabs": ("source", "recipe"),
    "build_adsorbate_candidates": ("slab_source", "adsorbate_mapping", "recipe"),
    "build_explicit_solvent_box": ("recipe",),
    "build_neb_initial_path": ("initial_structure", "final_structure", "recipe"),
    # The geometry selector must be explicit in the construction step. The
    # remaining finite-cluster inputs are resolved from the exact ModelRecipe
    # (composition) and the pinned operation descriptor/provenance (vacuum),
    # and are validated by _finite_cluster_preflight_error so that every
    # missing input is reported with a typed diagnostic.
    "build_finite_metal_cluster": ("shape",),
}
_VALID_PLUGIN_STATUSES = {
    "STRUCTURE_BUILT_FOR_REVIEW",
    "CANDIDATES_READY_FOR_REVIEW",
    "INITIAL_PATH_READY_FOR_REVIEW",
    "VALIDATED_INITIAL_STRUCTURE",
}
_MISSING = object()


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value if not isinstance(value, float) or math.isfinite(value) else str(value)
    if hasattr(value, "tolist"):
        return _jsonable(value.tolist())
    return str(value)


def _recipe_sha(recipe: Mapping[str, Any]) -> str:
    payload = json.dumps(_jsonable(recipe), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _safe_id(value: Any) -> bool:
    return isinstance(value, str) and value not in {".", ".."} and bool(_SAFE_ID.fullmatch(value))


def _get_model_type(recipe: Mapping[str, Any]) -> str:
    target = recipe.get("target_definition") or recipe.get("target")
    if isinstance(target, Mapping):
        value = target.get("structure_type") or target.get("model_type")
        if isinstance(value, str):
            return value.strip().lower()
    value = recipe.get("structure_type") or recipe.get("model_type")
    return value.strip().lower() if isinstance(value, str) else ""


def _capability_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
        elif isinstance(item, Mapping):
            name = item.get("capability") or item.get("capability_id") or item.get("name")
            if isinstance(name, str) and name.strip():
                result.append(name.strip())
    return list(dict.fromkeys(result))


def _registered_operation_capabilities() -> dict[str, str]:
    """Read operation routes from the existing structure-plugin registry."""
    from pipeline_contracts.model_plugins.structure import plugin_routes

    result: dict[str, str] = {}
    for capability, route in plugin_routes().items():
        entrypoint = route.get("entrypoint")
        if not isinstance(entrypoint, str):
            continue
        for operation in (part.strip() for part in entrypoint.split("/")):
            if not operation:
                continue
            previous = result.get(operation)
            if previous is not None and previous != capability:
                # An ambiguous registry must fail closed, not pick by iteration order.
                result.pop(operation, None)
                continue
            result[operation] = capability
    # The importer is shared by model families; resolve its actual model route
    # from ModelRecipe.model_type rather than binding it to the first family.
    result["load_structure_model"] = "structure_import"
    return result


def _select_operation(
    step: Mapping[str, Any], registered_operations: Mapping[str, str]
) -> tuple[str | None, str | None]:
    operation_id = step.get("operation_id")
    legacy_operation = step.get("operation")
    builder_id = step.get("builder_id")
    if operation_id is not None and not isinstance(operation_id, str):
        return None, "operation_id must be a string"
    if legacy_operation is not None and not isinstance(legacy_operation, str):
        return None, "operation must be a string"
    if builder_id is not None and not isinstance(builder_id, str):
        return None, "builder_id must be a string"
    if operation_id and legacy_operation and operation_id != legacy_operation:
        return None, "operation_id conflicts with legacy operation"
    operation = operation_id or legacy_operation

    if builder_id in _V41_IDS:
        if operation not in (None, _V41_OPERATION):
            return None, "v4.1 Builder ID conflicts with operation_id"
        return _V41_OPERATION, None
    if builder_id:
        alias = _BUILDER_ALIASES.get(builder_id)
        if alias is None and operation != _V41_OPERATION:
            return None, f"builder_id is not a registered legacy Builder alias: {builder_id!r}"
        if operation and alias and alias != operation:
            return None, "builder_id and operation_id select different Builders"
        operation = operation or alias
    if operation == _V41_OPERATION:
        return operation, None
    if not operation or operation not in registered_operations:
        return None, f"operation_id is not a registered structure Builder operation: {operation!r}"
    return operation, None


def _capability_declarations(
    recipe: Mapping[str, Any], step: Mapping[str, Any], parameters: Mapping[str, Any]
) -> list[Any]:
    declarations: list[Any] = []
    validation_contract = recipe.get("validation_contract")
    if isinstance(validation_contract, Mapping):
        raw = validation_contract.get("required_capabilities")
        if isinstance(raw, list):
            declarations.extend(raw)
        elif isinstance(raw, (str, Mapping)):
            declarations.append(raw)
    # The following two locations are retained only for legacy/custom recipes.
    raw = recipe.get("required_capabilities")
    if isinstance(raw, list):
        declarations.extend(raw)
    elif isinstance(raw, (str, Mapping)):
        declarations.append(raw)
    for raw in (
        step.get("capability"),
        step.get("required_capability"),
        parameters.get("capability"),
        parameters.get("required_capability"),
    ):
        if isinstance(raw, (str, Mapping)):
            declarations.append(raw)
        elif isinstance(raw, list):
            declarations.extend(raw)
    return declarations


def _declared_capability_matches(
    declaration: Any, capability: str, operation: str, model_type: str
) -> bool:
    if isinstance(declaration, Mapping):
        entrypoint = declaration.get("entrypoint") or declaration.get("operation_id")
        declared_model = declaration.get("model_type")
        if isinstance(entrypoint, str) and operation in {
            part.strip() for part in entrypoint.split("/")
        }:
            return not declared_model or str(declared_model).upper() == model_type.upper()
        value = (
            declaration.get("capability")
            or declaration.get("capability_id")
            or declaration.get("name")
        )
    else:
        value = declaration
    if not isinstance(value, str):
        return False
    value = value.strip()
    return value == capability or value == f"structure_builder.{model_type.casefold()}"


def _map_builder_arguments(
    operation: str,
    raw_parameters: Mapping[str, Any],
    operation_descriptor_ref: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    values = dict(raw_parameters)
    nested = values.pop("arguments", _MISSING)
    reserved = {"capability", "required_capability"}
    if nested is not _MISSING:
        if not isinstance(nested, Mapping):
            return None, "parameters.arguments must be a Mapping"
        if any(key not in reserved for key in values):
            return None, "parameters.arguments cannot be combined with other Builder parameters"
        values = dict(nested)
    for key in reserved:
        values.pop(key, None)

    # Recipe parameter names are stable/canonical. Builder keyword names are
    # adapter contracts and are resolved only from the exact pinned descriptor.
    if operation == "build_finite_metal_cluster":
        if isinstance(operation_descriptor_ref, Mapping):
            from pipeline_contracts.model_plugins.structure.operation_policy import (
                load_operation_descriptor,
                operation_descriptor_ref as make_descriptor_ref,
            )
            version = operation_descriptor_ref.get("descriptor_version")
            if not isinstance(version, str) or not version:
                return None, "finite-cluster operation_descriptor_ref requires descriptor_version"
            try:
                descriptor = load_operation_descriptor(operation, version)
            except (LookupError, TypeError, ValueError) as exc:
                return None, f"could not load pinned finite-cluster operation descriptor: {exc}"
            if make_descriptor_ref(descriptor) != dict(operation_descriptor_ref):
                return None, "finite-cluster operation_descriptor_ref does not match the registered descriptor"
            contract = descriptor.get("parameter_contract")
            if not isinstance(contract, Mapping):
                return None, "pinned finite-cluster descriptor has no parameter_contract"
            for recipe_parameter, parameter_contract in contract.items():
                if not isinstance(parameter_contract, Mapping):
                    return None, f"descriptor parameter contract for {recipe_parameter!r} is invalid"
                builder_parameter = parameter_contract.get("builder_parameter")
                if not isinstance(builder_parameter, str) or not builder_parameter:
                    return None, f"descriptor parameter contract for {recipe_parameter!r} has no Builder keyword"
                if recipe_parameter not in values:
                    continue
                recipe_value = values.pop(recipe_parameter)
                if builder_parameter in values and values[builder_parameter] != recipe_value:
                    return None, (
                        f"canonical Recipe parameter {recipe_parameter!r} conflicts with "
                        f"Builder keyword {builder_parameter!r}"
                    )
                values[builder_parameter] = recipe_value
        else:
            if "vacuum_angstrom" in values:
                legacy_value = values.pop("vacuum_angstrom")
                if (
                    "vacuum_padding_per_side_angstrom" in values
                    and values["vacuum_padding_per_side_angstrom"] != legacy_value
                ):
                    return None, "legacy vacuum_angstrom conflicts with canonical vacuum_padding_per_side_angstrom"
                values["vacuum_padding_per_side_angstrom"] = legacy_value
            elif "vacuum_padding_per_side_angstrom" in values:
                return None, (
                    "canonical vacuum_padding_per_side_angstrom requires a pinned "
                    "operation_descriptor_ref to resolve its Builder keyword"
                )

    def take(primary: str, alternate: str) -> Any:
        if primary in values:
            value = values.pop(primary)
            values.pop(alternate, None)
            return value
        return values.pop(alternate, _MISSING)

    if operation == "build_supercell":
        source = take("source", "source_artifact_ref")
        matrix = values.pop("supercell_matrix", _MISSING)
        if values:
            return None, f"unsupported build_supercell parameters: {sorted(values)}"
        return {"source": source, "supercell_matrix": matrix}, None

    if operation == "generate_slabs":
        source = take("source", "source_artifact_ref")
        recipe = values.pop("recipe", None)
        if recipe is not None and not isinstance(recipe, Mapping):
            return None, "generate_slabs recipe parameter must be a Mapping"
        if recipe is not None and values:
            return None, "generate_slabs parameters must be flat recipe fields or one recipe Mapping"
        return {"source": source, "recipe": dict(recipe) if recipe is not None else values}, None

    if operation == "build_adsorbate_candidates":
        slab_source = take("slab_source", "slab_artifact_ref")
        adsorbate = take("adsorbate_mapping", "adsorbate")
        recipe = values.pop("recipe", None)
        if recipe is not None and not isinstance(recipe, Mapping):
            return None, "build_adsorbate_candidates recipe parameter must be a Mapping"
        if recipe is not None and values:
            return None, "adsorbate parameters must be flat recipe fields or one recipe Mapping"
        return {
            "slab_source": slab_source,
            "adsorbate_mapping": adsorbate,
            "recipe": dict(recipe) if recipe is not None else values,
        }, None

    if operation == "build_explicit_solvent_box":
        recipe = values.pop("recipe", None)
        if recipe is not None and not isinstance(recipe, Mapping):
            return None, "build_explicit_solvent_box recipe parameter must be a Mapping"
        if recipe is not None and values:
            return None, "solvent parameters must be flat recipe fields or one recipe Mapping"
        return {"recipe": dict(recipe) if recipe is not None else values}, None

    if operation == "build_neb_initial_path":
        initial = take("initial_structure", "initial_artifact_ref")
        final = take("final_structure", "final_artifact_ref")
        recipe = values.pop("recipe", None)
        if recipe is not None and not isinstance(recipe, Mapping):
            return None, "build_neb_initial_path recipe parameter must be a Mapping"
        if recipe is not None and values:
            return None, "NEB parameters must be flat recipe fields or one recipe Mapping"
        return {
            "initial_structure": initial,
            "final_structure": final,
            "recipe": dict(recipe) if recipe is not None else values,
        }, None

    return values, None


def _is_resolved_source(value: Any) -> bool:
    return (
        isinstance(value, Mapping)
        and isinstance(value.get("path"), str)
        and bool(value.get("path").strip())
        and isinstance(value.get("sha256"), str)
        and bool(re.fullmatch(r"[0-9a-fA-F]{64}", value.get("sha256")))
    )



def _finite_cluster_preflight_error(arguments: Mapping[str, Any], recipe: Mapping[str, Any]) -> str | None:
    """Validate generic ASE constructor inputs and exact Owner authorization lineage."""
    mode_rows = [
        item for item in (recipe.get("decision_records") or [])
        if isinstance(item, Mapping) and item.get("subject") == "model_recipe.construction_mode"
    ]
    if len(mode_rows) != 1:
        return "one exact Owner construction-mode DecisionRecord is required before finite-cluster generation"
    mode = mode_rows[0]
    approval = mode.get("approval_ref")
    digest = str(approval.get("sha256") or "").lower() if isinstance(approval, Mapping) else ""
    object_id = str(approval.get("object_id") or "").strip() if isinstance(approval, Mapping) else ""
    recorded_object_id = mode.get("decision_record_id")
    if not (
        mode.get("status") == "APPROVED_BY_USER"
        and mode.get("selected_value") == "OWNER_APPROVED_BUILDER_GENERATION"
        and mode.get("project_id") == recipe.get("project_id")
        and mode.get("project_run_id") == recipe.get("project_run_id")
        and mode.get("target_id") == recipe.get("target_id")
        and str(mode.get("decision_id") or "").strip()
        and str(mode.get("owner_identity") or "").strip()
        and mode.get("owner_authority") in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
        and isinstance(approval, Mapping)
        and approval.get("object_type") == "LifecycleOwnerDecisionRecord"
        and isinstance(approval.get("object_id"), str)
        and object_id
        and (
            recorded_object_id is None
            or str(recorded_object_id).strip() == object_id
        )
        and len(digest) == 64
        and all(char in "0123456789abcdef" for char in digest)
    ):
        return "finite-cluster construction approval must be an exact Project/Run/target-bound Owner DecisionRecord with SHA-256 receipt"

    shape = arguments.get("shape")
    if not isinstance(shape, str) or shape.strip().lower() not in {
        "icosahedron", "decahedron", "octahedron", "cuboctahedron", "wulff"
    }:
        return "shape must explicitly select a registered ASE finite-cluster constructor"
    shape = shape.strip().lower()

    # Composition is read only from the exact construction step or the exact
    # ModelRecipe identity fields; it is never inferred from geometry/element.
    recipe_composition = _expected_composition(recipe)
    composition = arguments.get("composition", arguments.get("expected_composition"))
    if composition is None:
        composition = recipe_composition
    if not isinstance(composition, Mapping) or not composition:
        return "composition must be an explicit element-symbol to positive-integer count mapping"
    if any(
        not isinstance(symbol, str) or not symbol.strip()
        or isinstance(count, bool) or not isinstance(count, int) or count < 1
        for symbol, count in composition.items()
    ):
        return "composition must contain valid element symbols and positive integer counts"
    if not isinstance(recipe_composition, Mapping) or dict(recipe_composition) != dict(composition):
        return "Builder composition must exactly match ModelRecipe.composition"

    lattice = arguments.get("lattice_constant_angstrom")
    nearest = arguments.get("nearest_neighbor_distance_angstrom")
    lattice_structure = arguments.get("lattice_structure")
    if lattice is not None and nearest is not None:
        return "provide either lattice_constant_angstrom or nearest_neighbor_distance_angstrom, not both"
    if nearest is not None:
        if isinstance(nearest, bool) or not isinstance(nearest, (int, float)) or not math.isfinite(float(nearest)) or float(nearest) <= 0:
            return "nearest_neighbor_distance_angstrom must be positive and finite"
        if lattice_structure not in {"fcc", "bcc", "sc"}:
            return "nearest-neighbor conversion requires explicit lattice_structure=fcc, bcc or sc"
    elif isinstance(lattice, bool) or not isinstance(lattice, (int, float)) or not math.isfinite(float(lattice)) or float(lattice) <= 0:
        return "a positive lattice_constant_angstrom or explicit convertible nearest-neighbor distance is required"

    legacy_vacuum = arguments.get("vacuum_angstrom")
    vacuum = arguments.get("vacuum_padding_per_side_angstrom", legacy_vacuum)
    if legacy_vacuum is not None and arguments.get("vacuum_padding_per_side_angstrom") is not None and legacy_vacuum != arguments.get("vacuum_padding_per_side_angstrom"):
        return "vacuum_angstrom conflicts with vacuum_padding_per_side_angstrom"
    if isinstance(vacuum, bool) or not isinstance(vacuum, (int, float)) or not math.isfinite(float(vacuum)) or float(vacuum) < 0:
        return "vacuum_padding_per_side_angstrom must be explicit, finite and non-negative"

    shell_values = [
        arguments[key] for key in ("number_of_shells", "noshells", "layers")
        if arguments.get(key) is not None
    ]
    if shell_values and any(value != shell_values[0] for value in shell_values):
        return "number_of_shells, noshells and layers aliases conflict"
    if shape == "icosahedron" and (
        not shell_values or isinstance(shell_values[0], bool)
        or not isinstance(shell_values[0], int) or shell_values[0] < 1
    ):
        return "icosahedron requires one explicit positive shell/layer count"
    if shape == "decahedron" and not all(
        isinstance(arguments.get(key), int) and not isinstance(arguments.get(key), bool)
        and arguments[key] >= minimum
        for key, minimum in (("p", 1), ("q", 1), ("r", 0))
    ):
        return "decahedron requires positive integer p/q and non-negative integer r"
    if shape in {"octahedron", "cuboctahedron"} and not all(
        isinstance(arguments.get(key), int) and not isinstance(arguments.get(key), bool)
        and arguments[key] >= minimum
        for key, minimum in (("length", 1), ("cutoff", 0))
    ):
        return f"{shape} requires positive length and non-negative cutoff"
    if shape == "cuboctahedron" and arguments.get("cutoff") != arguments.get("length") - 2:
        return "cuboctahedron requires the explicit ASE Octahedron relation cutoff=length-2"
    if shape == "wulff":
        surfaces = arguments.get("surfaces")
        energies = arguments.get("surface_energies_ev_angstrom2")
        if (
            not isinstance(surfaces, list) or not surfaces
            or not isinstance(energies, list) or len(energies) != len(surfaces)
            or arguments.get("lattice_structure") not in {"fcc", "bcc", "sc"}
            or arguments.get("rounding") not in {"closest", "above", "below"}
            or isinstance(arguments.get("target_atom_count"), bool)
            or not isinstance(arguments.get("target_atom_count"), int)
            or arguments["target_atom_count"] < 1
        ):
            return "Wulff requires explicit surfaces, matching positive energies, target atom count, lattice and rounding"
        if any(
            not isinstance(surface, (list, tuple)) or len(surface) != 3
            or any(isinstance(value, bool) or not isinstance(value, int) for value in surface)
            or all(value == 0 for value in surface)
            for surface in surfaces
        ):
            return "Wulff surfaces must be non-zero integer Miller triplets"
        if any(
            isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(float(value)) or float(value) <= 0
            for value in energies
        ):
            return "Wulff surface energies must be positive finite values"

    if len(composition) > 1:
        ordering = arguments.get("alloy_site_ordering")
        method = arguments.get("alloy_ordering_method")
        seed = arguments.get("random_seed")
        if ordering is not None:
            if (
                not isinstance(ordering, list)
                or len(ordering) != sum(composition.values())
                or any(not isinstance(symbol, str) or symbol not in composition for symbol in ordering)
                or {symbol: ordering.count(symbol) for symbol in set(ordering)} != dict(composition)
            ):
                return "alloy_site_ordering must exactly match the explicit composition and atom count"
        elif method == "RANDOM_SEEDED":
            if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
                return "RANDOM_SEEDED alloy occupancy requires an explicit non-negative integer random_seed"
        else:
            return "multi-element composition requires explicit alloy_site_ordering or RANDOM_SEEDED ordering"

    return None


def _finite_cluster_provenance_error(
    arguments: Mapping[str, Any],
    step: Mapping[str, Any],
    recipe: Mapping[str, Any],
) -> str | None:
    """Bind every generic-generation parameter to exact same-Run provenance.

    The Builder repeats this check, but the adapter must reject absent or
    mismatched parameter_sources *before* an output directory is created and
    classify it as FINITE_CLUSTER_INPUTS_INVALID. Operation-default vacuum
    values are accepted only when they match the pinned descriptor and its
    audited value SHA-256. Source-coordinate replay of an already Owner-selected
    candidate is a distinct registered route and never bypasses the Owner
    construction-mode receipt required by _finite_cluster_preflight_error.
    """
    rows = step.get("parameter_sources")
    if not isinstance(rows, list):
        return "construction-step parameter_sources must be an explicit list"
    try:
        from .structure_builder_runtime import _validate_construction_parameter_sources

        _validate_construction_parameter_sources(
            recipe,
            dict(arguments),
            rows,
            step.get("operation_descriptor_ref"),
        )
    except Exception as exc:
        return f"finite-cluster parameter provenance is incomplete: {type(exc).__name__}: {exc}"
    return None


def _preflight(
    recipe: Mapping[str, Any],
    external_inputs: Mapping[str, Mapping[str, Any]] | None = None,
    structure_plugin_registry: Any = None,
) -> tuple[list[dict[str, Any]], str | None, list[dict[str, str]]]:
    try:
        from pipeline_contracts.model_plugins.structure.operation_policy import validate_operation_descriptor_provenance
        validate_operation_descriptor_provenance(recipe)
    except (TypeError, ValueError, LookupError) as exc:
        return [], IMPLEMENTATION_GAP, [{
            "code": "OPERATION_DESCRIPTOR_PROVENANCE_INVALID",
            "message": f"{type(exc).__name__}: {exc}",
        }]

    recipe_status = recipe.get("status")
    if isinstance(recipe_status, str) and recipe_status.upper() in {
        "BLOCKED", "DECISION_REQUIRED", "IMPLEMENTATION_GAP", "TOOL_UNAVAILABLE", "DRAFT"
    }:
        return [], IMPLEMENTATION_GAP, [{
            "code": "RECIPE_NOT_EXECUTABLE",
            "message": f"ModelRecipe status {recipe_status!r} is not executable.",
        }]

    steps = recipe.get("construction_steps")
    if not isinstance(steps, list) or not steps:
        return [], IMPLEMENTATION_GAP, [{
            "code": "CONSTRUCTION_STEPS_MISSING",
            "message": "ModelRecipe.construction_steps must contain explicit construction steps.",
        }]
    if len(steps) > 32:
        return [], FAILED_VALIDATION, [{
            "code": "CONSTRUCTION_STEP_LIMIT",
            "message": "At most 32 construction steps are accepted.",
        }]

    has_legacy_steps = any(
        isinstance(step, Mapping) and not isinstance(step.get("builder_capability_ref"), Mapping)
        for step in steps
    )
    if has_legacy_steps:
        try:
            registered_operations = _registered_operation_capabilities()
        except Exception as exc:
            return [], IMPLEMENTATION_GAP, [{
                "code": "BUILDER_REGISTRY_UNAVAILABLE",
                "message": f"Could not read the legacy operation registry: {type(exc).__name__}: {exc}",
            }]
    else:
        registered_operations = {}

    model_type = _get_model_type(recipe)
    planned: list[dict[str, Any]] = []
    diagnostics: list[dict[str, str]] = []
    step_ids: set[str] = set()

    for index, raw_step in enumerate(steps, start=1):
        if not isinstance(raw_step, Mapping):
            diagnostics.append({"code": "INVALID_STEP", "message": f"construction_steps[{index - 1}] must be an object."})
            continue
        step_id = raw_step.get("step_id") or raw_step.get("id") or f"step-{index:03d}"
        if not _safe_id(step_id) or step_id in step_ids:
            diagnostics.append({"code": "INVALID_STEP_ID", "message": f"construction_steps[{index - 1}] has an unsafe or duplicate step_id."})
            continue
        step_ids.add(step_id)

        builder_capability_ref = raw_step.get("builder_capability_ref")
        if isinstance(builder_capability_ref, Mapping):
            operation, error = "invoke_registered_structure_builder", None
        else:
            operation, error = _select_operation(raw_step, registered_operations)
        if error:
            diagnostics.append({"code": "BUILDER_NOT_REGISTERED", "message": error})
            continue

        raw_parameters = raw_step.get("arguments")
        parameters = raw_step.get("parameters")
        if raw_parameters is not None and parameters is not None:
            diagnostics.append({"code": "AMBIGUOUS_PARAMETERS", "message": f"{step_id}: use either arguments or parameters, not both."})
            continue
        raw_parameters = raw_parameters if raw_parameters is not None else parameters
        if not isinstance(raw_parameters, Mapping):
            diagnostics.append({"code": "BUILDER_ARGUMENTS_MISSING", "message": f"{step_id}: parameters/arguments must be a Mapping."})
            continue

        if isinstance(builder_capability_ref, Mapping):
            try:
                from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
                from .structure_builder_runtime import select_structure_builder
                registry = structure_plugin_registry or STRUCTURE_PLUGIN_REGISTRY
                expected_composition = _expected_composition(recipe)
                geometry = raw_parameters.get("geometry_type", raw_parameters.get("geometry", raw_parameters.get("shape")))
                descriptor, verified_ref = select_structure_builder(
                    registry,
                    model_type=model_type,
                    composition=expected_composition,
                    geometry=geometry,
                    parameters=raw_parameters,
                    pinned_ref=builder_capability_ref,
                )
                planned.append({
                    "step_id": step_id,
                    "operation": operation,
                    "operation_id": operation,
                    "capability": str(descriptor["capability_id"]),
                    "builder_id": str(descriptor["plugin_id"]),
                    "arguments": dict(raw_parameters),
                    "parameter_sources": _jsonable(raw_step.get("parameter_sources") or []),
                    **(
                        {"operation_descriptor_ref": _jsonable(raw_step.get("operation_descriptor_ref"))}
                        if isinstance(raw_step.get("operation_descriptor_ref"), Mapping) else {}
                    ),
                    "builder_capability_ref": verified_ref,
                    "descriptor": descriptor,
                    "inputs": list(raw_step.get("inputs") or []),
                    "expected_artifacts": list(raw_step.get("expected_artifacts") or []),
                    "route": {
                        "provider": str(descriptor["plugin_id"]),
                        "entrypoint": "trusted-StructurePluginRegistry",
                        "status": "SUPPORTED",
                    },
                })
            except Exception as exc:
                diagnostics.append({
                    "code": "STRUCTURE_BUILDER_CAPABILITY_REF_INVALID",
                    "message": f"{step_id}: {type(exc).__name__}: {exc}",
                })
            continue

        args, mapping_error = _map_builder_arguments(
            operation, raw_parameters, raw_step.get("operation_descriptor_ref")
        )
        if mapping_error or not isinstance(args, Mapping):
            diagnostics.append({"code": "BUILDER_ARGUMENTS_INVALID", "message": f"{step_id}: {mapping_error or 'Builder arguments could not be mapped'}."})
            continue

        if operation == "load_structure_model":
            artifact_id = raw_parameters.get("artifact_id")
            if not isinstance(artifact_id, str) or not artifact_id.strip():
                diagnostics.append({"code": "STRUCTURE_ARTIFACT_REFERENCE_MISSING", "message": f"{step_id}: parameters.artifact_id must identify the supplied DataAnalysisArtifact."})
                continue
            recipe_artifacts = [
                item for key in ("input_artifact_refs", "source_artifact_refs")
                for item in (recipe.get(key) or [])
                if isinstance(item, Mapping) and item.get("object_id") == artifact_id
                and item.get("object_type") == "DataAnalysisArtifact"
            ]
            unique_artifacts = {str(item.get("sha256") or "").lower(): item for item in recipe_artifacts}
            if len(unique_artifacts) != 1:
                diagnostics.append({"code": "STRUCTURE_ARTIFACT_REFERENCE_INVALID", "message": f"{step_id}: artifact_id does not resolve to exactly one SHA-pinned DataAnalysisArtifact ObjectRef in the Recipe."})
                continue
            artifact_ref = next(iter(unique_artifacts.values()))
            expected_sha = str(artifact_ref.get("sha256") or "").lower()
            resolved = (external_inputs or {}).get(artifact_id)
            if not isinstance(resolved, Mapping):
                diagnostics.append({"code": "STRUCTURE_ARTIFACT_BYTES_UNRESOLVED", "message": f"{step_id}: external_inputs must provide path and sha256 keyed by Artifact object_id {artifact_id!r}."})
                continue
            source_path = resolved.get("path")
            source_sha = resolved.get("sha256")
            if not isinstance(source_path, str) or not source_path.strip() or not isinstance(source_sha, str):
                diagnostics.append({"code": "STRUCTURE_ARTIFACT_BYTES_INVALID", "message": f"{step_id}: resolved Artifact input requires non-empty path and sha256."})
                continue
            if source_sha.lower() != expected_sha or not re.fullmatch(r"[0-9a-f]{64}", source_sha.lower()):
                diagnostics.append({"code": "STRUCTURE_ARTIFACT_SHA_MISMATCH", "message": f"{step_id}: resolved file SHA-256 does not match the Recipe Artifact ObjectRef."})
                continue
            if not Path(source_path).expanduser().is_file():
                diagnostics.append({"code": "STRUCTURE_ARTIFACT_FILE_MISSING", "message": f"{step_id}: resolved Artifact path is not an existing file."})
                continue
            args = {
                "source": {
                    "path": str(Path(source_path).expanduser().resolve()),
                    "sha256": source_sha.lower(),
                    "artifact_id": artifact_id,
                    "artifact_sha256": expected_sha,
                    "object_type": "DataAnalysisArtifact",
                },
                "structure_type": str(raw_parameters.get("structure_type") or model_type),
            }

        declarations = _capability_declarations(recipe, raw_step, raw_parameters)
        if operation == _V41_OPERATION:
            capability = next((
                str(item.get("capability") or item.get("capability_id") or item.get("name"))
                if isinstance(item, Mapping) else str(item)
                for item in declarations
                if (
                    isinstance(item, Mapping)
                    and (item.get("capability") or item.get("capability_id") or item.get("name"))
                ) or (isinstance(item, str) and item.strip())
            ), None)
            if not capability or capability not in _V41_CAPABILITIES:
                diagnostics.append({"code": "STEP_CAPABILITY_MISSING", "message": f"{step_id}: the v4.1 custom Builder requires an explicit supported capability."})
                continue
        else:
            capability = registered_operations.get(operation)
            if not capability:
                diagnostics.append({"code": "STEP_CAPABILITY_MISSING", "message": f"{step_id}: no registered capability route resolves operation {operation!r}."})
                continue
            if declarations and not any(
                _declared_capability_matches(item, capability, operation, model_type)
                for item in declarations
            ):
                diagnostics.append({"code": "CAPABILITY_ROUTE_MISMATCH", "message": f"{step_id}: declared capability does not match registered route {capability!r} for {operation!r}."})
                continue

        expected_model_capability = _MODEL_TYPE_CAPABILITY.get(model_type.upper())
        # The shared structure importer is selected by the recipe's model family,
        # but is not itself a model-family Builder capability.
        if operation != _V41_OPERATION and operation != "load_structure_model" and expected_model_capability and expected_model_capability != capability:
            diagnostics.append({"code": "STRUCTURE_ROUTE_MISMATCH", "message": f"{step_id}: model_type {model_type!r} is incompatible with Builder capability {capability!r}."})
            continue
        if operation == "generate_slabs" and model_type in {"finite_cluster", "finite cluster", "molecule/cluster"}:
            diagnostics.append({"code": "STRUCTURE_ROUTE_MISMATCH", "message": "SlabGenerator cannot build a finite-cluster target."})
            continue
        if operation == "find_adsorption_sites":
            diagnostics.append({"code": "NOT_A_STRUCTURE_BUILDER", "message": "find_adsorption_sites returns site coordinates, not a candidate structure file; use an explicit adsorbate construction step."})
            continue

        if operation == _V41_OPERATION:
            if capability not in _V41_CAPABILITIES or model_type not in {"finite_cluster", "finite cluster", "molecule/cluster"}:
                diagnostics.append({"code": "V41_ROUTE_MISMATCH", "message": "The v4.1 ASE Builder is restricted to explicit finite-cluster atom graphs."})
                continue
            if not importlib.util.find_spec("ase"):
                return [], TOOL_UNAVAILABLE, [{"code": "ASE_UNAVAILABLE", "message": "ASE is not installed for the selected v4.1 Builder."}]
            try:
                from projects.corr_dft_v4_1.model_plugin.spec import ModelSpec
                spec_raw = args.get("model_spec")
                if not isinstance(spec_raw, Mapping):
                    raise ValueError("parameters.model_spec must be a complete explicit ModelSpec mapping")
                spec = ModelSpec.from_mapping(spec_raw)
                valence = args.get("pseudopotential_valence")
                if not isinstance(valence, Mapping) or not valence:
                    raise ValueError("pseudopotential_valence must explicitly cover every element")
                if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in valence.values()):
                    raise ValueError("pseudopotential_valence entries must be positive integers")
                planned.append({
                    "step_id": step_id, "operation": operation, "capability": capability,
                    "builder_id": "v41_ase_explicit_atom_graph", "arguments": dict(args),
                    "model_spec": spec, "inputs": list(raw_step.get("inputs") or []),
                    "expected_artifacts": list(raw_step.get("expected_artifacts") or []),
                })
            except Exception as exc:
                diagnostics.append({"code": "V41_MODEL_SPEC_INVALID", "message": f"{step_id}: {type(exc).__name__}: {exc}"})
            continue

        missing = [key for key in _REQUIRED_ARGUMENTS.get(operation, ()) if key not in args or args[key] is _MISSING]
        if missing:
            diagnostics.append({"code": "BUILDER_INPUTS_INCOMPLETE", "message": f"{step_id}: missing explicit inputs {missing!r}."})
            continue
        if operation == "build_finite_metal_cluster":
            issue = _finite_cluster_preflight_error(args, recipe)
            if not issue:
                issue = _finite_cluster_provenance_error(args, raw_step, recipe)
            if issue:
                diagnostics.append({"code": "FINITE_CLUSTER_INPUTS_INVALID", "message": f"{step_id}: {issue}."})
                continue
        unresolved = []
        if operation in {"build_supercell", "generate_slabs"} and not _is_resolved_source(args.get("source")):
            unresolved.append("source_artifact_ref")
        elif operation == "build_adsorbate_candidates" and not _is_resolved_source(args.get("slab_source")):
            unresolved.append("slab_artifact_ref")
        elif operation == "build_neb_initial_path":
            if not _is_resolved_source(args.get("initial_structure")):
                unresolved.append("initial_artifact_ref")
            if not _is_resolved_source(args.get("final_structure")):
                unresolved.append("final_artifact_ref")
        if unresolved:
            diagnostics.append({"code": "ARTIFACT_PATH_RESOLUTION_REQUIRED", "message": f"{step_id}: Task 4 must provide resolved, SHA-pinned paths for {unresolved}; this adapter does not resolve Data_analysis Artifacts."})
            continue

        try:
            route = MODEL_PLUGIN_REGISTRY.route(model_type if operation == "load_structure_model" else capability)
        except Exception as exc:
            return [], IMPLEMENTATION_GAP, [{
                "code": "BUILDER_ROUTE_LOOKUP_FAILED",
                "message": f"{step_id}: {type(exc).__name__}: {exc}",
            }]
        route_entrypoints = {
            part.strip() for part in str(route.get("entrypoint") or "").split("/")
        }
        if operation == "load_structure_model":
            import_route = route.get("structure_import")
            import_status = str(import_route.get("status") or "").upper() if isinstance(import_route, Mapping) else "UNAVAILABLE"
            if (
                not isinstance(import_route, Mapping)
                or import_route.get("operation_id") != operation
                or import_status not in {"AVAILABLE", "SUPPORTED", "READY", "INTEGRATED"}
                or not importlib.util.find_spec("ase")
            ):
                return [], TOOL_UNAVAILABLE, [{
                    "code": "STRUCTURE_IMPORT_UNAVAILABLE",
                    "message": f"{step_id}: the selected model route has no available ASE SHA-pinned structure importer.",
                }]
            route["entrypoint"] = operation
            route["provider"] = str(import_route.get("provider_id") or "ase_structure_loader")
            route["status"] = "SUPPORTED"
            route["dependencies"] = ["ase"]
        elif operation not in route_entrypoints or plugin_capability_status(route) != "READY":
            return [], TOOL_UNAVAILABLE, [{
                "code": "BUILDER_UNAVAILABLE",
                "message": f"{step_id}: {route.get('reason') or route.get('provider') or 'selected Builder route is unavailable or does not register this operation'}.",
            }]
        planned.append({
            "step_id": step_id, "operation": operation, "operation_id": operation,
            "capability": capability,
            "builder_id": (
                str(route.get("provider") or "ase_structure_loader")
                if operation == "load_structure_model"
                else raw_step.get("builder_id") or operation
            ),
            "arguments": dict(args), "inputs": list(raw_step.get("inputs") or []),
            "parameter_sources": _jsonable(raw_step.get("parameter_sources") or []),
            **(
                {"operation_descriptor_ref": _jsonable(raw_step.get("operation_descriptor_ref"))}
                if isinstance(raw_step.get("operation_descriptor_ref"), Mapping) else {}
            ),
            "expected_artifacts": list(raw_step.get("expected_artifacts") or []),
            "route": {
                "provider": route.get("provider"), "entrypoint": route.get("entrypoint"),
                "dependencies": route.get("dependencies"), "status": route.get("status"),
            },
        })

    if diagnostics:
        if any(item["code"] in {"BUILDER_NOT_REGISTERED", "STRUCTURE_ROUTE_MISMATCH"} for item in diagnostics):
            return [], TOOL_UNAVAILABLE, diagnostics
        return [], IMPLEMENTATION_GAP, diagnostics
    return planned, None, []


def _source_artifacts(*values: Any) -> list[dict[str, str]]:
    found: dict[tuple[str, str], dict[str, str]] = {}

    def visit(value: Any) -> None:
        if isinstance(value, Mapping):
            has_identity = "artifact_id" in value or "object_id" in value or "artifact_sha256" in value
            if has_identity:
                artifact_id = value.get("artifact_id") or value.get("object_id")
                digest = value.get("artifact_sha256") or value.get("sha256")
                if not isinstance(artifact_id, str) or not artifact_id.strip():
                    raise ValueError("source Artifact reference requires a non-empty artifact_id/object_id")
                if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                    raise ValueError(f"source Artifact {artifact_id!r} requires a 64-character SHA-256")
                key = (artifact_id, digest.lower())
                previous = found.get(key, {})
                record = {"artifact_id": artifact_id, "artifact_sha256": digest.lower()}
                object_type = value.get("object_type")
                previous_type = previous.get("object_type")
                if isinstance(object_type, str) and object_type:
                    if previous_type and previous_type != object_type:
                        raise ValueError(
                            f"source Artifact {artifact_id!r} has conflicting object_type declarations"
                        )
                    record["object_type"] = object_type
                elif isinstance(previous_type, str) and previous_type:
                    # A later, weaker path/Builder reference may repeat the
                    # same Artifact identity without its ObjectRef type. Keep
                    # the stronger type already established by the Recipe.
                    record["object_type"] = previous_type
                found[key] = record
            for child in value.values():
                visit(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                visit(child)

    for value in values:
        visit(value)
    return list(found.values())


def _find_seed(value: Any) -> Any:
    if isinstance(value, Mapping):
        if "random_seed" in value:
            return value["random_seed"]
        for child in value.values():
            found = _find_seed(child)
            if found is not _MISSING:
                return found
    elif isinstance(value, (list, tuple)):
        for child in value:
            found = _find_seed(child)
            if found is not _MISSING:
                return found
    return _MISSING


def _data_classification(recipe: Mapping[str, Any]) -> str:
    value = recipe.get("data_classification")
    if not isinstance(value, str):
        contract = recipe.get("validation_contract")
        value = contract.get("data_classification") if isinstance(contract, Mapping) else None
    return value if isinstance(value, str) and value.strip() else "UNSPECIFIED"


def _builder_version(operation: str, result: Mapping[str, Any]) -> str:
    versions = []
    provenance = result.get("provenance")
    if isinstance(provenance, Mapping):
        versions.extend(f"{key}={value}" for key, value in provenance.items() if str(key).endswith("_version") and value is not None)
    interpolation = result.get("interpolation")
    if isinstance(interpolation, Mapping) and interpolation.get("ase_version"):
        versions.append(f"ase_version={interpolation['ase_version']}")
    packmol = result.get("packmol")
    if isinstance(packmol, Mapping) and packmol.get("version"):
        versions.append(f"packmol_version={packmol['version']}")
    if not versions:
        distribution = "rdkit" if operation == "build_molecule_conformer_from_smiles" else (
            "pymatgen" if operation in {"build_supercell", "generate_slabs", "build_adsorbate_candidates"} else "ase"
        )
        try:
            versions.append(f"{distribution}_version={importlib.metadata.version(distribution)}")
        except importlib.metadata.PackageNotFoundError:
            versions.append(f"{distribution}_version=unknown")
    return "; ".join(dict.fromkeys(versions))


def _ensure_atom_ids(atoms: Any, candidate_id: str) -> list[str]:
    import numpy as np
    canonical = [f"{candidate_id}:atom:{i + 1:06d}" for i in range(len(atoms))]
    ids = atoms.arrays.get("atom_id")
    if ids is None:
        atoms.new_array("atom_id", np.asarray(canonical, dtype=str))
        return canonical
    values = [x.decode("utf-8") if isinstance(x, bytes) else str(x) for x in ids]
    if len(values) != len(atoms) or any(not x for x in values) or len(set(values)) != len(values):
        raise ValueError("Builder output has missing or duplicate atom IDs.")
    if all(re.fullmatch(r"atom:\d{6}", value) for value in values):
        # The generic cluster Builder emits deterministic builder-local IDs.
        # Rebind those to this candidate's canonical stable namespace; other
        # source-backed explicit IDs are preserved exactly as supplied.
        atoms.arrays.pop("atom_id", None)
        atoms.new_array("atom_id", np.asarray(canonical, dtype=str))
        return canonical
    return values


def _normalise_file(source: Path, destination: Path, candidate_id: str) -> dict[str, Any]:
    from ase.io import read, write
    frames = read(str(source), index=":")
    if not isinstance(frames, list):
        frames = [frames]
    if not frames or any(len(frame) == 0 for frame in frames):
        raise ValueError("Builder output contains no atoms.")
    for frame in frames:
        if not all(math.isfinite(float(x)) for x in frame.positions.flatten()):
            raise ValueError("Builder output has non-finite coordinates.")
        _ensure_atom_ids(frame, candidate_id)
    destination.parent.mkdir(parents=True, exist_ok=True)
    write(str(destination), frames, format="extxyz")
    readback = read(str(destination), index=":")
    if not isinstance(readback, list):
        readback = [readback]
    if len(readback) != len(frames):
        raise ValueError("ASE read-back frame count differs from the Builder output.")
    for before, after in zip(frames, readback):
        if before.get_chemical_symbols() != after.get_chemical_symbols():
            raise ValueError("ASE read-back changed element identity/order.")
        if before.pbc.tolist() != after.pbc.tolist():
            raise ValueError("ASE read-back changed periodic boundary conditions.")
        if not (abs(before.positions - after.positions) <= 1e-10).all():
            raise ValueError("ASE read-back changed Cartesian coordinates.")
        if _ensure_atom_ids(before, candidate_id) != _ensure_atom_ids(after, candidate_id):
            raise ValueError("ASE read-back changed atom IDs/order.")
    first = readback[0]
    return {
        "path": str(destination.resolve()),
        "format_id": "extxyz",
        "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        "atom_count": len(first),
        "composition": dict(sorted(Counter(first.get_chemical_symbols()).items())),
        "atom_ids": _ensure_atom_ids(first, candidate_id),
        "frame_count": len(readback),
        "cell_angstrom": first.cell.array.tolist(),
        "pbc": first.pbc.tolist(),
    }


def _expected_composition(recipe: Mapping[str, Any]) -> Mapping[str, Any] | None:
    target = recipe.get("target_definition") or recipe.get("target")
    if isinstance(target, Mapping) and isinstance(target.get("expected_composition"), Mapping):
        return target["expected_composition"]
    value = recipe.get("expected_composition")
    if isinstance(value, Mapping):
        return value
    # ModelRecipe's standard field is top-level composition. Interpret it as
    # exact counts only when it is already a normalized element -> positive-int map.
    # Descriptive formula text or a non-normalized declaration is never guessed.
    composition = recipe.get("composition")
    if isinstance(composition, Mapping) and composition and all(
        isinstance(symbol, str)
        and isinstance(count, int) and not isinstance(count, bool) and count > 0
        for symbol, count in composition.items()
    ):
        return composition
    return None


def _make_candidate(
    candidate_id: str, source_path: Path, destination: Path, recipe: Mapping[str, Any],
    step: Mapping[str, Any], builder_id: str, version: str, parameters: Mapping[str, Any],
    sources: list[dict[str, str]], validation: Any = None, topology_path: Path | None = None,
) -> tuple[dict[str, Any], bool]:
    info = _normalise_file(source_path, destination, candidate_id)
    expected = _expected_composition(recipe)
    composition_ok = True
    if expected is not None:
        try:
            composition_ok = {str(k): int(v) for k, v in expected.items()} == info["composition"]
        except (TypeError, ValueError, OverflowError):
            composition_ok = False
    validation_status = None
    if isinstance(validation, Mapping):
        validation_status = str(validation.get("status") or "").upper()
    validation_ok = composition_ok and validation_status not in {"FAIL", "FAILED", "ERROR"}
    if isinstance(validation, list):
        # IDPP emits one passed geometry record for each successfully validated image.
        validation_ok = validation_ok and bool(validation)
    record = {
        "candidate_id": candidate_id,
        "step_id": step.get("step_id"),
        "inputs": _jsonable(step.get("inputs", [])),
        "expected_artifacts": _jsonable(step.get("expected_artifacts", [])),
        "recipe_sha256": step.get("recipe_sha256"),
        "path": info["path"],
        "format_id": info["format_id"],
        "sha256": info["sha256"],
        "atom_count": info["atom_count"],
        "composition": info["composition"],
        "atom_ids": info["atom_ids"],
        "builder_id": builder_id,
        "builder_version": version,
        "parameters": _jsonable(parameters),
        "random_seed": _find_seed(parameters) if _find_seed(parameters) is not _MISSING else None,
        "source_artifacts": sources,
        "validation": {
            "status": "PASS" if validation_ok else "FAIL",
            "readback": "PASS",
            "expected_composition_match": composition_ok,
            "builder_validation": _jsonable(validation),
            "frame_count": info["frame_count"],
            "cell_angstrom": info["cell_angstrom"],
            "pbc": info["pbc"],
            "topology_path": str(topology_path.resolve()) if topology_path else None,
            "scientific_approval": False,
        },
        "structure_type": step.get("structure_type") or recipe.get("structure_type") or recipe.get("model_type"),
        "data_classification": _data_classification(recipe),
    }
    return record, validation_ok


def _plugin_output_sources(operation: str, result: Mapping[str, Any], step_dir: Path):
    outputs: list[tuple[str | None, Path | None, Mapping[str, Any] | None, Any]] = []
    if isinstance(result.get("structure"), Mapping):
        outputs.append((None, None, result["structure"], result.get("validation")))
    candidates = result.get("candidates")
    if isinstance(candidates, list):
        for candidate in candidates:
            if not isinstance(candidate, Mapping):
                continue
            mapping = candidate.get("structure")
            if not isinstance(mapping, Mapping) and "species" in candidate and "positions_angstrom" in candidate:
                mapping = candidate
            outputs.append((
                str(candidate["candidate_id"]) if candidate.get("candidate_id") is not None else None,
                None, mapping if isinstance(mapping, Mapping) else None, candidate.get("validation"),
            ))
    if operation == "build_neb_initial_path":
        path = step_dir / "initial_path.extxyz"
        if path.is_file():
            outputs.append((None, path, None, result.get("geometry_validation")))
    if operation == "build_explicit_solvent_box":
        choices = []
        for artifact in result.get("artifacts", []):
            if not isinstance(artifact, Mapping) or not isinstance(artifact.get("path"), str):
                continue
            relative = artifact["path"].replace("\\", "/")
            path = step_dir / artifact["path"]
            if path.is_file() and path.suffix.lower() in {".xyz", ".extxyz", ".pdb"} and not relative.startswith("inputs/"):
                choices.append(path)
        if choices:
            outputs.append((None, choices[-1], None, result.get("validation")))
    return outputs


def _execute_v41(step: Mapping[str, Any], root: Path, recipe: Mapping[str, Any]):
    from projects.corr_dft_v4_1.model_plugin.builder import build_candidates
    from projects.corr_dft_v4_1.model_plugin.validation import validate_candidate
    from pipeline_contracts.model_plugins.structure.core import dependency_version

    spec, args = step["model_spec"], step["arguments"]
    step_dir = root / step["step_id"]
    built = build_candidates(spec, step_dir)
    records, failures = [], []
    for candidate in built:
        report = validate_candidate(
            candidate.structure_path, candidate.topology_path, spec.expected,
            pseudopotential_valence=args["pseudopotential_valence"],
            minimum_distance_angstrom=float(args.get("minimum_distance_angstrom", 0.65)),
        )
        sources = _source_artifacts(args, candidate.metadata, spec.evidence)
        record, readback_ok = _make_candidate(
            candidate.candidate_id, candidate.structure_path,
            step_dir / "candidate-records" / f"{candidate.candidate_id}.extxyz",
            recipe, {"step_id": step["step_id"], "structure_type": "finite_cluster"},
            "v41_ase_explicit_atom_graph",
            f"pipeline-v4.1-builder@{_V41_BASELINE}; ase={dependency_version('ase', 'ase')}",
            {"model_spec": args["model_spec"], "pseudopotential_valence": args["pseudopotential_valence"],
             "minimum_distance_angstrom": float(args.get("minimum_distance_angstrom", 0.65))},
            sources, report, candidate.topology_path,
        )
        if report.get("status") != "PASS" or not readback_ok:
            failures.append({"code": "V41_CANDIDATE_VALIDATION_FAILED", "message": f"{candidate.candidate_id}: {report.get('diagnostics')}"})
        records.append(record)
    return records, failures


def _execute_model_recipe_dag(
    model_recipe: Mapping[str, Any],
    *,
    output_dir: str | Path,
    external_inputs: Mapping[str, Mapping[str, Any]] | None = None,
    calculator_bindings: Mapping[str, Mapping[str, Any]] | None = None,
    retry_failed_steps: Sequence[str] = (),
    structure_plugin_registry: Any = None,
    structure_artifact_registrar: Any = None,
) -> dict:
    """Route v1.1 through the one public typed DAG dispatcher and Validator API."""
    from .model_recipe_dag_dispatch import execute_model_recipe_v11_dag

    return execute_model_recipe_v11_dag(
        model_recipe,
        output_dir=output_dir,
        external_inputs=external_inputs,
        calculator_bindings=calculator_bindings,
        retry_failed_steps=retry_failed_steps,
        structure_plugin_registry=structure_plugin_registry,
        structure_artifact_registrar=structure_artifact_registrar,
    )

def execute_model_recipe(
    model_recipe: Mapping[str, Any],
    *,
    output_dir: str | Path,
    external_inputs: Mapping[str, Mapping[str, Any]] | None = None,
    calculator_bindings: Mapping[str, Mapping[str, Any]] | None = None,
    retry_failed_steps: Sequence[str] = (),
    structure_plugin_registry: Any = None,
    structure_artifact_registrar: Any = None,
) -> dict:
    """Execute each explicit ModelRecipe construction step using registered builders.

    Standard ModelRecipe steps select a registered route by operation_id and
    supply Builder parameters through the schema's parameters Mapping. For a
    supplied structure, external_inputs is keyed by DataAnalysisArtifact object_id
    and provides {"path": ..., "sha256": ...}; the file SHA must equal the Recipe
    ObjectRef SHA. The local path is resolved only at execution and is never
    written into the ModelRecipe. Legacy custom recipes remain accepted through
    operation/builder_id and arguments. The v4.1 ASE Builder remains separately gated.
    """
    if not isinstance(model_recipe, Mapping):
        return {"status": FAILED_VALIDATION, "candidate_structures": [], "provenance": {},
                "diagnostics": [{"code": "INVALID_MODEL_RECIPE", "message": "model_recipe must be a Mapping."}]}
    if structure_plugin_registry is None:
        try:
            from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
            structure_plugin_registry = STRUCTURE_PLUGIN_REGISTRY
        except Exception as exc:
            if any(
                isinstance(step, Mapping) and isinstance(step.get("builder_capability_ref"), Mapping)
                for step in model_recipe.get("construction_steps", [])
            ):
                return {"status": IMPLEMENTATION_GAP, "candidate_structures": [], "provenance": {},
                        "diagnostics": [{"code": "STRUCTURE_PLUGIN_REGISTRY_UNAVAILABLE", "message": f"{type(exc).__name__}: {exc}"}]}

    # A typed v1.1 DAG must never fall through to the v1.0 sequential Builder
    # loop, which cannot resolve STEP_OUTPUT fan-out/fan-in bindings or receipts.
    if model_recipe.get("schema_version") == "1.1.0":
        return _execute_model_recipe_dag(
            model_recipe,
            output_dir=output_dir,
            external_inputs=external_inputs,
            calculator_bindings=calculator_bindings,
            retry_failed_steps=retry_failed_steps,
            structure_plugin_registry=structure_plugin_registry,
            structure_artifact_registrar=structure_artifact_registrar,
        )

    recipe_sha256 = _recipe_sha(model_recipe)
    plan, blocked_status, diagnostics = _preflight(
        model_recipe,
        external_inputs=external_inputs,
        structure_plugin_registry=structure_plugin_registry,
    )
    if blocked_status:
        return {"status": blocked_status, "candidate_structures": [],
                "provenance": {
                    "recipe_id": model_recipe.get("recipe_id"),
                    "recipe_sha256": recipe_sha256,
                    "source_artifacts": _source_artifacts(
                        model_recipe.get("input_artifact_refs", []),
                        model_recipe.get("source_artifact_refs", []),
                    ),
                },
                "diagnostics": diagnostics}

    root = Path(output_dir).expanduser().resolve()
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        return {"status": FAILED_VALIDATION, "candidate_structures": [],
                "provenance": {"recipe_id": model_recipe.get("recipe_id")},
                "diagnostics": [{"code": "OUTPUT_DIRECTORY_NOT_EMPTY", "message": "output_dir must be absent or empty; existing files are never overwritten."}]}

    root.mkdir(parents=True, exist_ok=True)
    records, executions, failures = [], [], []
    overall_gap = False
    for step in plan:
        step["recipe_sha256"] = recipe_sha256
        step_dir = root / step["step_id"]
        step_dir.mkdir(parents=True, exist_ok=True)
        operation = step["operation"]
        if operation == "invoke_registered_structure_builder":
            try:
                from .structure_builder_runtime import (
                    invoke_registered_structure_builder,
                    register_structure_artifact,
                )
                selected_custody_root = (
                    getattr(structure_artifact_registrar, "custody_root", None)
                    if structure_artifact_registrar is not None else None
                ) or (root / "structure-custody")
                outcome = invoke_registered_structure_builder(
                    model_recipe,
                    {
                        "step_id": step["step_id"],
                        "parameters": step["arguments"],
                        "parameter_sources": step.get("parameter_sources") or [],
                        "operation_descriptor_ref": step.get("operation_descriptor_ref"),
                        "builder_capability_ref": step["builder_capability_ref"],
                    },
                    output_dir=step_dir,
                    registry=structure_plugin_registry,
                    custody_root=selected_custody_root,
                )
                artifact = outcome["artifact"]
                validation_report = outcome["validation_report"]
                run_target_binding = outcome["binding"]
                descriptor = outcome["descriptor"]
                source_records = _source_artifacts(
                    model_recipe.get("input_artifact_refs", []),
                    model_recipe.get("source_artifact_refs", []),
                    step["arguments"],
                )
                data_analysis_ref = None
                if structure_artifact_registrar is not None:
                    data_analysis_ref = register_structure_artifact(
                        structure_artifact_registrar,
                        artifact,
                        validation_report,
                        run_target_binding,
                        custody_root=outcome["custody_root"],
                    )
                builder_provenance = validation_report["builder_provenance"]
                candidate = {
                    "candidate_id": f"{step['step_id']}-candidate-001",
                    "step_id": step["step_id"],
                    "inputs": _jsonable(step.get("inputs", [])),
                    "expected_artifacts": _jsonable(step.get("expected_artifacts", [])),
                    "recipe_sha256": recipe_sha256,
                    "path": outcome["builder_output_path"],
                    "format_id": artifact["format"],
                    "sha256": artifact["sha256"],
                    "size_bytes": artifact["size_bytes"],
                    "atom_count": validation_report["atom_count"],
                    "composition": validation_report["composition"],
                    "builder_id": descriptor["plugin_id"],
                    "builder_version": descriptor["capability_version"],
                    "implementation_sha256": builder_provenance["implementation_sha256"],
                    "builder_capability_ref": _jsonable(outcome["builder_capability_ref"]),
                    "structure_artifact_id": artifact["artifact_id"],
                    "structure_validation_report_id": validation_report["report_id"],
                    "structure_binding_id": run_target_binding["binding_id"],
                    "derived_structure_sha256": validation_report["derived_structure_sha256"],
                    "structure_fingerprint_sha256": validation_report["structure_fingerprint_sha256"],
                    "parameters": _jsonable(step["arguments"]),
                    "parameter_sources": _jsonable(step.get("parameter_sources") or []),
                    "source_evidence_refs": _jsonable(model_recipe.get("source_evidence_refs") or []),
                    "source_artifacts": source_records,
                    "validation": {
                        "status": "PASS",
                        "readback": "PASS",
                        "pbc": _jsonable(validation_report.get("periodic_boundary_conditions")),
                        "cell_angstrom": _jsonable(validation_report.get("cell_angstrom")),
                        "independent_report": _jsonable(validation_report),
                        "scientific_approval": False,
                    },
                    "data_analysis_artifact_ref": _jsonable(data_analysis_ref),
                    "data_classification": _data_classification(model_recipe),
                }
                records.append(candidate)
                executions.append({
                    "step_id": step["step_id"],
                    "operation": operation,
                    "operation_id": operation,
                    "capability": descriptor["capability_id"],
                    "builder_id": descriptor["plugin_id"],
                    "builder_version": descriptor["capability_version"],
                    "implementation_sha256": builder_provenance["implementation_sha256"],
                    "parameter_schema_sha256": outcome["builder_capability_ref"]["parameter_schema_sha256"],
                    "candidate_count": 1,
                    "parameters": _jsonable(step["arguments"]),
                    "parameter_sources": _jsonable(step.get("parameter_sources") or []),
                    "source_evidence_refs": _jsonable(model_recipe.get("source_evidence_refs") or []),
                    "source_artifacts": source_records,
                    "validation": _jsonable(validation_report),
                    "structure_artifact_id": artifact["artifact_id"],
                    "structure_binding_id": run_target_binding["binding_id"],
                    "artifact_registration": "REGISTERED_BY_ISSUE_256_CALLBACK" if data_analysis_ref else "DEFERRED_TO_ISSUE_256",
                    "data_analysis_artifact_ref": _jsonable(data_analysis_ref),
                    "status": "PASS",
                })
            except Exception as exc:
                failures.append({
                    "code": "STRUCTURE_BUILDER_DISPATCH_FAILED",
                    "message": f"{step['step_id']}: {type(exc).__name__}: {exc}",
                })
                executions.append({
                    "step_id": step["step_id"],
                    "operation": operation,
                    "status": FAILED_VALIDATION,
                    "candidate_count": 0,
                })
                break
            continue

        if operation == _V41_OPERATION:
            step_records, step_failures = _execute_v41(step, root, model_recipe)
            records.extend(step_records)
            failures.extend(step_failures)
            executions.append({
                "step_id": step["step_id"], "operation": operation,
                "builder_id": "v41_ase_explicit_atom_graph",
                "builder_version": step_records[0]["builder_version"] if step_records else "unknown",
                "candidate_count": len(step_records),
                "parameters": _jsonable(step["arguments"]),
                "status": "PASS" if not step_failures else FAILED_VALIDATION,
            })
            continue
        try:
            plugin_arguments = dict(step["arguments"])
            if operation == "build_finite_metal_cluster":
                # The Builder receives the exact construction inputs plus the
                # audit envelope. Missing owner approval is still rejected by
                # both preflight and the Builder itself.
                mode_records = [
                    row for row in (model_recipe.get("decision_records") or [])
                    if isinstance(row, Mapping)
                    and row.get("subject") == "model_recipe.construction_mode"
                ]
                if len(mode_records) != 1:
                    raise ValueError("exactly one Owner construction-mode DecisionRecord is required")
                mode_record = dict(mode_records[0])
                approval_ref = mode_record.get("approval_ref")
                approval_sha = str(approval_ref.get("sha256") or "").lower() if isinstance(approval_ref, Mapping) else ""
                from pipeline_contracts.scientific_planning.bundle import canonical_sha256
                plugin_arguments.update({
                    "project_id": model_recipe.get("project_id"),
                    "project_run_id": model_recipe.get("project_run_id"),
                    "target_id": model_recipe.get("target_id"),
                    "composition": plugin_arguments.get("composition") or _expected_composition(model_recipe),
                    "model_recipe": dict(model_recipe),
                    "model_recipe_sha256": canonical_sha256(dict(model_recipe)),
                    "construction_parameters": dict(step["arguments"]),
                    "construction_parameters_sha256": canonical_sha256(dict(step["arguments"])),
                    "construction_parameter_sources": list(step.get("parameter_sources") or []),
                    "construction_parameter_sources_sha256": canonical_sha256(list(step.get("parameter_sources") or [])),
                    "operation_descriptor_ref": step.get("operation_descriptor_ref"),
                    "construction_step_id": step["step_id"],
                    "owner_construction_decision": {
                        "decision_id": mode_record.get("decision_id"),
                        "subject": mode_record.get("subject"),
                        "selected_value": mode_record.get("selected_value"),
                        "project_id": mode_record.get("project_id"),
                        "project_run_id": mode_record.get("project_run_id"),
                        "target_id": mode_record.get("target_id"),
                        "owner_identity": mode_record.get("owner_identity"),
                        "owner_authority": mode_record.get("owner_authority"),
                        "requires_user_approval": mode_record.get("requires_user_approval"),
                        "decision_sha256": approval_sha,
                        "approval_ref": dict(approval_ref) if isinstance(approval_ref, Mapping) else None,
                    },
                })
            plugin_result = MODEL_PLUGIN_REGISTRY.invoke(operation, plugin_arguments, output_dir=step_dir)
            if not isinstance(plugin_result, Mapping):
                raise TypeError("registered Builder returned a non-Mapping result")
            if operation == "load_structure_model" and "status" not in plugin_result:
                loaded_structure = dict(plugin_result)
                source_record = loaded_structure.get("source") if isinstance(loaded_structure.get("source"), Mapping) else {}
                plugin_result = {
                    "status": "VALIDATED_INITIAL_STRUCTURE",
                    "plugin": "ase_structure_loader",
                    "structure": loaded_structure,
                    "provenance": {
                        "source_artifact_id": source_record.get("artifact_id"),
                        "source_artifact_sha256": source_record.get("artifact_sha256"),
                        "source_sha256": source_record.get("sha256"),
                    },
                }
            plugin_status = str(plugin_result.get("status") or "").upper()
            if plugin_status == "NEEDS_DECISION":
                overall_gap = True
                failures.append({"code": "BUILDER_INPUT_GAP", "message": f"{step['step_id']}: {plugin_result.get('decision_required')}"})
                executions.append({"step_id": step["step_id"], "operation": operation, "status": IMPLEMENTATION_GAP, "candidate_count": 0})
                break
            if plugin_status not in _VALID_PLUGIN_STATUSES:
                failures.append({"code": "BUILDER_EXECUTION_FAILED", "message": f"{step['step_id']}: {plugin_status or 'UNKNOWN'}; {plugin_result.get('errors') or plugin_result.get('reason')}"})
                executions.append({"step_id": step["step_id"], "operation": operation, "status": FAILED_VALIDATION, "candidate_count": 0})
                break

            source_records = _source_artifacts(
                model_recipe.get("input_artifact_refs", []),
                model_recipe.get("source_artifact_refs", []),
                step["arguments"], plugin_result,
            )
            outputs = _plugin_output_sources(operation, plugin_result, step_dir)
            if not outputs:
                raise ValueError("Builder did not return a readable atomic structure file or structure Mapping.")
            step_records = []
            version = _builder_version(operation, plugin_result)
            actual_builder = str(plugin_result.get("plugin") or step["builder_id"])
            # Content-address the exact invocation identity before attaching it to
            # candidate records. This is not Builder-reported data: it is derived
            # from the immutable Recipe, target scope, registered operation,
            # parameters, and source Artifact identities used for this call.
            builder_request_identity = {
                "schema_version": "BuilderRequestIdentity/1.0.0",
                "project_id": model_recipe.get("project_id"),
                "project_run_id": model_recipe.get("project_run_id"),
                "target_id": model_recipe.get("target_id"),
                "model_recipe_id": model_recipe.get("recipe_id"),
                "model_recipe_sha256": recipe_sha256,
                "step_id": step.get("step_id"),
                "operation_id": operation,
                "builder_id": actual_builder,
                "builder_version": version,
                "parameters": _jsonable(step["arguments"]),
                "source_artifacts": _jsonable(source_records),
                "source_evidence_refs": _jsonable(model_recipe.get("source_evidence_refs") or []),
                "parameter_sources": _jsonable(step.get("parameter_sources") or []),
            }
            builder_request_id = hashlib.sha256(
                json.dumps(builder_request_identity, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
            ).hexdigest()
            builder_request = {
                "request_id": builder_request_id,
                "request_identity": builder_request_identity,
            }
            for index, (returned_id, source_path, mapping, validation) in enumerate(outputs, start=1):
                candidate_id = returned_id or f"{step['step_id']}-candidate-{index:03d}"
                if not _safe_id(candidate_id):
                    raise ValueError(f"Builder returned unsafe candidate_id {candidate_id!r}")
                candidate_path = step_dir / "candidate-records" / f"{candidate_id}.extxyz"
                if mapping is not None:
                    from pipeline_contracts.model_plugins.structure.core import atoms_from_mapping
                    from ase.io import write
                    atoms = atoms_from_mapping(mapping)
                    _ensure_atom_ids(atoms, candidate_id)
                    temporary = step_dir / "candidate-records" / f".{candidate_id}.builder-output.extxyz"
                    temporary.parent.mkdir(parents=True, exist_ok=True)
                    write(str(temporary), atoms, format="extxyz")
                    source_path = temporary
                if source_path is None or not source_path.is_file():
                    raise ValueError(f"Builder candidate {candidate_id} has no structure file.")
                record, valid = _make_candidate(
                    candidate_id, source_path, candidate_path, model_recipe, step,
                    actual_builder, version, step["arguments"], source_records,
                    validation or plugin_result.get("validation") or plugin_result.get("geometry_validation"),
                )
                record["builder_request"] = _jsonable(builder_request)
                if valid and structure_artifact_registrar is not None and not record.get("data_analysis_artifact_ref"):
                    from .structure_builder_handoff import (
                        StructureBuilderHandoffError,
                        write_pipeline_generated_structure_handoff,
                    )
                    from .structure_builder_runtime import register_structure_artifact
                    selected_custody_root = getattr(structure_artifact_registrar, "custody_root", None) or (root / "structure-custody")
                    handoff_project_id = str(model_recipe.get("project_id") or getattr(structure_artifact_registrar, "project_id", "") or "")
                    handoff_run_id = str(model_recipe.get("project_run_id") or getattr(structure_artifact_registrar, "project_run_id", "") or "")
                    handoff_target_id = str(model_recipe.get("target_id") or getattr(structure_artifact_registrar, "target_id", "") or "")
                    if handoff_project_id and handoff_run_id and handoff_target_id:
                        try:
                            handoff = write_pipeline_generated_structure_handoff(
                                record["path"],
                                custody_root=selected_custody_root,
                                project_id=handoff_project_id,
                                project_run_id=handoff_run_id,
                                target_id=handoff_target_id,
                                format_id=str(record.get("format_id") or "extxyz"),
                                expected_composition=record["composition"],
                                builder_provenance={
                                    "plugin_id": actual_builder,
                                    "capability_id": str(step.get("capability") or operation),
                                    "capability_version": str(version),
                                    "implementation_sha256": recipe_sha256,
                                    "parameter_schema_sha256": recipe_sha256,
                                },
                                recipe_id=str(model_recipe.get("recipe_id") or ""),
                                step_id=step["step_id"],
                            )
                            record["data_analysis_artifact_ref"] = _jsonable(register_structure_artifact(
                                structure_artifact_registrar,
                                handoff["artifact"],
                                handoff["validation_report"],
                                handoff["binding"],
                                custody_root=selected_custody_root,
                            ))
                        except StructureBuilderHandoffError as exc:
                            if (
                                operation == "build_neb_initial_path"
                                and "exactly one structure frame" in str(exc)
                                and hasattr(structure_artifact_registrar, "data_analysis_api")
                                and hasattr(structure_artifact_registrar, "data_analysis_project_root")
                            ):
                                intake = structure_artifact_registrar.data_analysis_api.register_inputs(
                                    str(structure_artifact_registrar.data_analysis_project_root),
                                    str(record["path"]),
                                    source_class="computational_output",
                                    received_from=f"Project Run {handoff_run_id} {actual_builder}",
                                )
                                ids = list(intake.get("artifact_ids") or []) if isinstance(intake, Mapping) else []
                                if len(ids) != 1:
                                    raise
                                record["data_analysis_artifact_ref"] = {
                                    "object_type": "DataAnalysisArtifact",
                                    "object_id": str(ids[0]),
                                    "schema_version": "1.0.0",
                                    "sha256": str(record["sha256"]),
                                }
                            else:
                                raise
                records.append(record)
                step_records.append(record)
                if not valid:
                    failures.append({"code": "CANDIDATE_VALIDATION_FAILED", "message": f"{candidate_id}: composition or Builder validation failed."})
            executions.append({
                "step_id": step["step_id"], "operation": operation,
                "operation_id": step.get("operation_id", operation),
                "capability": step["capability"], "builder_id": actual_builder,
                "builder_version": version, "candidate_count": len(step_records),
                "parameters": _jsonable(step["arguments"]),
                "inputs": _jsonable(step.get("inputs", [])),
                "expected_artifacts": _jsonable(step.get("expected_artifacts", [])),
                "recipe_sha256": recipe_sha256,
                "random_seed": _find_seed(step["arguments"]) if _find_seed(step["arguments"]) is not _MISSING else None,
                "source_artifacts": source_records,
                "route": _jsonable(step.get("route", {})),
                "plugin_provenance": _jsonable(plugin_result.get("provenance", {})),
                "status": "PASS" if step_records and all(x["validation"]["status"] == "PASS" for x in step_records) else FAILED_VALIDATION,
            })
        except Exception as exc:
            failures.append({"code": "BUILDER_ADAPTER_FAILED", "message": f"{step['step_id']}: {type(exc).__name__}: {exc}"})
            executions.append({"step_id": step["step_id"], "operation": operation, "status": FAILED_VALIDATION, "candidate_count": 0})
            break

    if overall_gap:
        status = IMPLEMENTATION_GAP
    elif failures or not records:
        status = FAILED_VALIDATION
    else:
        status = STRUCTURES_BUILT

    result = {
        "status": status,
        "candidate_structures": records,
        "provenance": {
            "recipe_id": model_recipe.get("recipe_id"),
            "recipe_sha256": recipe_sha256,
            "recipe_schema_version": model_recipe.get("schema_version"),
            "data_classification": _data_classification(model_recipe),
            "source_artifacts": _source_artifacts(
                model_recipe.get("input_artifact_refs", []),
                model_recipe.get("source_artifact_refs", []),
            ),
            "builder_executions": executions,
            "artifact_registration": (
                "DEFERRED_TO_ISSUE_256; no DataAnalysisArtifact ObjectRef is fabricated"
                if structure_artifact_registrar is None
                else "ISSUE_256_REGISTRAR_CALLBACK_USED_WHEN_A_PINNED_BUILDER_OUTPUT_PASSED_READBACK"
            ),
            "scientific_boundary": "Builder coordinates and structures are derived data, not DOCX Evidence, scientific decisions, or approval.",
        },
        "diagnostics": failures,
    }
    receipt = root / "structure_generation_receipt.json"
    receipt.write_text(json.dumps(_jsonable(result), ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    result["provenance"]["receipt_path"] = str(receipt)
    result["provenance"]["receipt_sha256"] = hashlib.sha256(receipt.read_bytes()).hexdigest()
    return result
