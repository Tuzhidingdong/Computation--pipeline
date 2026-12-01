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
    "build_molecule_conformer_from_smiles": ("smiles", "random_seed"),
    "build_supercell": ("source", "supercell_matrix"),
    "generate_slabs": ("source", "recipe"),
    "build_adsorbate_candidates": ("slab_source", "adsorbate_mapping", "recipe"),
    "build_explicit_solvent_box": ("recipe",),
    "build_neb_initial_path": ("initial_structure", "final_structure", "recipe"),
    "build_finite_metal_cluster": ("shape", "element", "lattice_constant_angstrom", "vacuum_angstrom"),
    "build_explicit_coordination_complex": ("coordination_complex_recipe", "source_evidence_refs"),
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
    operation: str, raw_parameters: Mapping[str, Any]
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

    def take(primary: str, alternate: str) -> Any:
        if primary in values:
            value = values.pop(primary)
            values.pop(alternate, None)
            return value
        return values.pop(alternate, _MISSING)

    if operation == "build_explicit_coordination_complex":
        coordination_recipe = take("coordination_complex_recipe", "coordination_recipe")
        if not isinstance(coordination_recipe, Mapping):
            return None, "coordination_complex_recipe must be a Mapping"
        source_evidence_refs = values.pop("source_evidence_refs", _MISSING)
        decision_records = values.pop("decision_records", [])
        model_electronic_state = values.pop("model_electronic_state", _MISSING)
        model_composition = values.pop("model_composition", _MISSING)
        if values:
            return None, f"unsupported explicit coordination Builder parameters: {sorted(values)}"
        return {
            "coordination_recipe": coordination_recipe,
            "source_evidence_refs": source_evidence_refs,
            "decision_records": decision_records,
            "model_electronic_state": model_electronic_state,
            "model_composition": model_composition,
        }, None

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
    """Validate the explicit ASE constructor contract before creating output directories."""
    shape = arguments.get("shape")
    if not isinstance(shape, str) or shape.strip().lower() not in {
        "icosahedron", "decahedron", "octahedron", "wulff"
    }:
        return "shape must explicitly select icosahedron, decahedron, octahedron, or wulff"
    shape = shape.strip().lower()
    element = arguments.get("element")
    if not isinstance(element, str) or not element.strip():
        return "one explicit element symbol is required; this route does not infer alloy occupancy"
    lattice = arguments.get("lattice_constant_angstrom")
    vacuum = arguments.get("vacuum_angstrom")
    if isinstance(lattice, bool) or not isinstance(lattice, (int, float)) or not math.isfinite(float(lattice)) or float(lattice) <= 0:
        return "lattice_constant_angstrom must be explicit and positive"
    if isinstance(vacuum, bool) or not isinstance(vacuum, (int, float)) or not math.isfinite(float(vacuum)) or float(vacuum) < 0:
        return "vacuum_angstrom must be explicit and non-negative"

    shape_fields = {
        "icosahedron": {"number_of_shells"},
        "decahedron": {"p", "q", "r"},
        "octahedron": {"length", "cutoff"},
        "wulff": {"surfaces", "surface_energies_ev_angstrom2", "target_atom_count", "lattice_structure", "rounding"},
    }
    allowed = {"shape", "element", "lattice_constant_angstrom", "vacuum_angstrom"} | shape_fields[shape]
    unknown = sorted(set(arguments) - allowed - {"expected_composition"})
    if unknown:
        return f"unsupported {shape} parameters: {unknown}"
    missing = sorted(shape_fields[shape] - set(arguments))
    if missing:
        return f"{shape} requires explicit parameters: {missing}"

    def integer_at_least(name: str, minimum: int) -> bool:
        value = arguments.get(name)
        return isinstance(value, int) and not isinstance(value, bool) and value >= minimum

    if shape == "icosahedron" and not integer_at_least("number_of_shells", 1):
        return "number_of_shells must be a positive integer"
    if shape == "decahedron" and not all((
        integer_at_least("p", 1), integer_at_least("q", 1), integer_at_least("r", 0)
    )):
        return "decahedron p/q must be positive integers and r non-negative"
    if shape == "octahedron" and not all((
        integer_at_least("length", 1), integer_at_least("cutoff", 0)
    )):
        return "octahedron length must be positive and cutoff non-negative"
    if shape == "wulff":
        surfaces = arguments.get("surfaces")
        energies = arguments.get("surface_energies_ev_angstrom2")
        if arguments.get("lattice_structure") not in {"fcc", "bcc", "sc"}:
            return "Wulff lattice_structure must be explicitly fcc, bcc, or sc"
        if arguments.get("rounding") not in {"closest", "above", "below"}:
            return "Wulff rounding must be explicitly closest, above, or below"
        if not integer_at_least("target_atom_count", 1):
            return "Wulff target_atom_count must be a positive integer"
        if not isinstance(surfaces, list) or not surfaces or not isinstance(energies, list) or len(energies) != len(surfaces):
            return "Wulff requires matching, explicit non-empty surfaces and surface energies"
        for surface in surfaces:
            if not isinstance(surface, (list, tuple)) or len(surface) != 3 or any(
                not isinstance(x, int) or isinstance(x, bool) for x in surface
            ) or all(x == 0 for x in surface):
                return "Wulff surfaces must be non-zero integer Miller triplets"
        for energy in energies:
            if isinstance(energy, bool) or not isinstance(energy, (int, float)) or not math.isfinite(float(energy)) or float(energy) <= 0:
                return "Wulff surface energies must be positive finite values in eV/angstrom^2"

    expected = _expected_composition(recipe)
    if expected is None and shape != "wulff":
        return "target_definition.expected_composition must explicitly state the unary element/count for this shape"
    if expected is not None:
        if not isinstance(expected, Mapping) or set(expected) != {element}:
            return "ModelRecipe expected_composition must match the explicitly selected unary element; alloy routes are not registered"
        count = expected.get(element)
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            return "ModelRecipe expected_composition must contain a positive integer atom count"
    return None


def _preflight(recipe: Mapping[str, Any]) -> tuple[list[dict[str, Any]], str | None, list[dict[str, str]]]:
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

    try:
        registered_operations = _registered_operation_capabilities()
    except Exception as exc:
        return [], IMPLEMENTATION_GAP, [{
            "code": "BUILDER_REGISTRY_UNAVAILABLE",
            "message": f"Could not read the existing Builder registry: {type(exc).__name__}: {exc}",
        }]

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
        args, mapping_error = _map_builder_arguments(operation, raw_parameters)
        if mapping_error or not isinstance(args, Mapping):
            diagnostics.append({"code": "BUILDER_ARGUMENTS_INVALID", "message": f"{step_id}: {mapping_error or 'Builder arguments could not be mapped'}."})
            continue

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
        # Preserve the legacy v4.1 explicit-atom-graph route as a separately
        # gated backend; the new high-level finite-cluster route is not a substitute.
        if operation != _V41_OPERATION and expected_model_capability and expected_model_capability != capability:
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
        if operation == "build_explicit_coordination_complex":
            args = dict(args)
            electronic_state = recipe.get("electronic_state") if isinstance(recipe.get("electronic_state"), Mapping) else {}
            args["model_electronic_state"] = {
                "charge": electronic_state.get("charge"),
                "multiplicity": electronic_state.get("multiplicity"),
            }
            args["model_composition"] = recipe.get("composition")
            try:
                from pipeline_contracts.model_plugins.structure.coordination_complex import validate_coordination_complex_recipe
                validate_coordination_complex_recipe(
                    args.get("coordination_recipe"),
                    source_evidence_refs=args.get("source_evidence_refs"),
                    decision_records=args.get("decision_records", []),
                    model_electronic_state=args.get("model_electronic_state"),
                    model_composition=args.get("model_composition"),
                )
            except Exception as exc:
                diagnostics.append({
                    "code": "COORDINATION_COMPLEX_INPUT_INVALID",
                    "message": f"{step_id}: {type(exc).__name__}: {exc}",
                })
                continue
        if operation == "build_finite_metal_cluster":
            expected_composition = _expected_composition(recipe)
            if isinstance(expected_composition, Mapping):
                args = dict(args)
                args["expected_composition"] = dict(expected_composition)
            issue = _finite_cluster_preflight_error(args, recipe)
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
            route = MODEL_PLUGIN_REGISTRY.route(capability)
        except Exception as exc:
            return [], IMPLEMENTATION_GAP, [{
                "code": "BUILDER_ROUTE_LOOKUP_FAILED",
                "message": f"{step_id}: {type(exc).__name__}: {exc}",
            }]
        route_entrypoints = {
            part.strip() for part in str(route.get("entrypoint") or "").split("/")
        }
        if operation not in route_entrypoints or plugin_capability_status(route) != "READY":
            return [], TOOL_UNAVAILABLE, [{
                "code": "BUILDER_UNAVAILABLE",
                "message": f"{step_id}: {route.get('reason') or route.get('provider') or 'selected Builder route is unavailable or does not register this operation'}.",
            }]
        planned.append({
            "step_id": step_id, "operation": operation, "operation_id": operation,
            "capability": capability, "builder_id": raw_step.get("builder_id") or operation,
            "arguments": dict(args), "inputs": list(raw_step.get("inputs") or []),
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
                record = {"artifact_id": artifact_id, "artifact_sha256": digest.lower()}
                object_type = value.get("object_type")
                if isinstance(object_type, str) and object_type:
                    record["object_type"] = object_type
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
    ids = atoms.arrays.get("atom_id")
    if ids is None:
        import numpy as np
        ids = np.asarray([f"{candidate_id}:atom:{i + 1:06d}" for i in range(len(atoms))], dtype=str)
        atoms.new_array("atom_id", ids)
    values = [x.decode("utf-8") if isinstance(x, bytes) else str(x) for x in ids]
    if len(values) != len(atoms) or any(not x for x in values) or len(set(values)) != len(values):
        raise ValueError("Builder output has missing or duplicate atom IDs.")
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
    retry_failed_steps: Sequence[str] = (),
) -> dict:
    """Execute the v1.1 typed DAG through the existing ModelPluginRegistry facade."""
    descriptor_reader = getattr(MODEL_PLUGIN_REGISTRY, "operation_descriptors", None)
    if not callable(descriptor_reader):
        return {
            "status": IMPLEMENTATION_GAP,
            "candidate_structures": [],
            "provenance": {"recipe_id": model_recipe.get("recipe_id"), "step_execution": "NOT_STARTED"},
            "diagnostics": [{
                "code": "MODEL_RECIPE_DAG_EXECUTOR_NOT_INTEGRATED",
                "message": "The existing ModelPluginRegistry has no operation_descriptors() API; refusing to execute v1.1 construction_steps through the legacy sequential Builder path.",
            }],
        }
    try:
        descriptors = descriptor_reader(model_recipe.get("model_type"))
    except Exception as exc:
        return {
            "status": IMPLEMENTATION_GAP,
            "candidate_structures": [],
            "provenance": {"recipe_id": model_recipe.get("recipe_id"), "step_execution": "NOT_STARTED"},
            "diagnostics": [{
                "code": "OPERATION_CATALOG_UNAVAILABLE",
                "message": f"{type(exc).__name__}: {exc}",
            }],
        }

    def invoke_operation(step, resolved_inputs, step_dir):
        arguments = dict(step.get("parameters") or {})
        for input_name, record in resolved_inputs.items():
            if input_name in arguments and arguments[input_name] != record:
                raise ValueError(f"input binding {input_name!r} conflicts with an explicit step parameter")
            arguments[input_name] = dict(record)
        # Downstream source/validator adapters may read only the validated recipe
        # context; provider code cannot mutate the original ModelRecipe.
        arguments["_model_recipe"] = dict(model_recipe)
        if "calculator_assessment" not in arguments and isinstance(model_recipe.get("calculator_assessment"), Mapping):
            arguments["calculator_assessment"] = dict(model_recipe["calculator_assessment"])
        if "electronic_state" not in arguments and isinstance(model_recipe.get("electronic_state"), Mapping):
            arguments["electronic_state"] = dict(model_recipe["electronic_state"])
        if "composition" not in arguments and isinstance(model_recipe.get("composition"), Mapping):
            arguments["composition"] = dict(model_recipe["composition"])
        return MODEL_PLUGIN_REGISTRY.invoke(
            str(step["operation_id"]), arguments, output_dir=step_dir
        )

    def invoke_validator(output_binding, output_record, step_dir):
        validator_id = output_binding.get("validator_operation_id")
        if not isinstance(validator_id, str) or not validator_id:
            raise ValueError("output binding has no independent validator_operation_id")
        return MODEL_PLUGIN_REGISTRY.invoke(
            validator_id, {"output": dict(output_record)}, output_dir=step_dir
        )

    import sys
    from .construction_step_orchestrator import orchestrate_model_recipe_dag

    return orchestrate_model_recipe_dag(
        model_recipe,
        output_dir=output_dir,
        operation_descriptors=descriptors,
        operation_runner=invoke_operation,
        validator_runner=invoke_validator,
        external_inputs=external_inputs,
        platform=sys.platform,
        retry_failed_steps=retry_failed_steps,
    )


def execute_model_recipe(
    model_recipe: Mapping[str, Any],
    *,
    output_dir: str | Path,
    external_inputs: Mapping[str, Mapping[str, Any]] | None = None,
    retry_failed_steps: Sequence[str] = (),
) -> dict:
    """Execute each explicit ModelRecipe construction step using registered builders.

    Standard ModelRecipe steps select a registered route by operation_id and
    supply Builder parameters through the schema's parameters Mapping. Legacy
    custom recipes remain accepted through operation/builder_id and arguments.
    The v4.1 ASE Builder remains a separately gated legacy/custom route.
    """
    if not isinstance(model_recipe, Mapping):
        return {"status": FAILED_VALIDATION, "candidate_structures": [], "provenance": {},
                "diagnostics": [{"code": "INVALID_MODEL_RECIPE", "message": "model_recipe must be a Mapping."}]}

    # A typed v1.1 DAG must never fall through to the v1.0 sequential Builder
    # loop, which cannot resolve STEP_OUTPUT fan-out/fan-in bindings or receipts.
    if model_recipe.get("schema_version") == "1.1.0":
        return _execute_model_recipe_dag(
            model_recipe,
            output_dir=output_dir,
            external_inputs=external_inputs,
            retry_failed_steps=retry_failed_steps,
        )

    recipe_sha256 = _recipe_sha(model_recipe)
    plan, blocked_status, diagnostics = _preflight(model_recipe)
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
            plugin_result = MODEL_PLUGIN_REGISTRY.invoke(operation, step["arguments"], output_dir=step_dir)
            if not isinstance(plugin_result, Mapping):
                raise TypeError("registered Builder returned a non-Mapping result")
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
                validation_payload = validation or plugin_result.get("validation") or plugin_result.get("geometry_validation")
                record, valid = _make_candidate(
                    candidate_id, source_path, candidate_path, model_recipe, step,
                    actual_builder, version, step["arguments"], source_records,
                    validation_payload,
                )
                if operation == "build_explicit_coordination_complex" and isinstance(validation_payload, Mapping):
                    record["validation"]["artifact_registration"] = validation_payload.get("artifact_registration", "NOT_PERFORMED")
                    record["validation"]["scientific_approval"] = validation_payload.get("scientific_approval", False)
                    record["derived_structure_sha256"] = record["sha256"]
                    record["builder_provenance"] = _jsonable(plugin_result.get("provenance", {}))
                    record["builder_artifacts"] = _jsonable(plugin_result.get("artifacts", []))
                    record["input_recipe_sha256"] = validation_payload.get("input_recipe_sha256")
                    record["atom_provenance"] = _jsonable(validation_payload.get("atom_provenance", []))
                    record["coordination_graph"] = _jsonable(validation_payload.get("coordination_graph", {}))
                    record["source_evidence_bindings"] = _jsonable(validation_payload.get("source_evidence_bindings", {}))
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
            "artifact_registration": "NOT_PERFORMED; Data_analysis registration belongs to the downstream handoff task",
            "scientific_boundary": "Builder coordinates and structures are derived data, not DOCX Evidence, scientific decisions, or approval.",
        },
        "diagnostics": failures,
    }
    receipt = root / "structure_generation_receipt.json"
    receipt.write_text(json.dumps(_jsonable(result), ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    result["provenance"]["receipt_path"] = str(receipt)
    result["provenance"]["receipt_sha256"] = hashlib.sha256(receipt.read_bytes()).hexdigest()
    return result
