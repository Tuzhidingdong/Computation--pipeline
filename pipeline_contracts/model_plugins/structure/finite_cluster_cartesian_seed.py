"""Strict source-backed Cartesian seed builder for Cu13 icosahedra.

This is a deliberately narrow gas-phase seed route. It does not use ASE bulk
cluster scaling, a lattice constant, relaxation, or scientific approval.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
from typing import Any, Mapping

_SHA256 = set("0123456789abcdef")
_EXPECTED_ASE_VERSION = "3.30.0"
_BUILD_PROVENANCE_KEY = "pipeline_finite_cluster_provenance_json"
_BUILD_STATE_KEY = "pipeline_finite_cluster_state"


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _valid_sha(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in _SHA256 for char in value.lower())
    )


def _finite_positive(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) > 0.0
    )


def _evidence_ref(value: Any, name: str) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(value, Mapping):
        return None, f"{name} must be a complete EvidenceRef object"
    evidence_id = value.get("evidence_id")
    source_type = value.get("source_type")
    source_uri = value.get("source_uri")
    source_sha = value.get("source_sha256")
    locator = value.get("locator")
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        return None, f"{name}.evidence_id is required"
    if not isinstance(source_type, str) or not source_type.strip():
        return None, f"{name}.source_type is required"
    if not isinstance(source_uri, str) or not source_uri.strip():
        return None, f"{name}.source_uri is required"
    if not _valid_sha(source_sha):
        return None, f"{name}.source_sha256 must be a 64-character SHA-256"
    if (
        not isinstance(locator, Mapping)
        or not isinstance(locator.get("kind"), str)
        or not locator.get("kind", "").strip()
        or locator.get("value") in (None, "")
    ):
        return None, f"{name}.locator must contain an explicit kind and value"
    return dict(value), None


def _run_binding(value: Any) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(value, Mapping):
        return None, "project_run_binding is required"
    if set(value) != {"project_run_id", "manifest", "inventory", "selection"}:
        return None, "project_run_binding must contain exactly project_run_id, manifest, inventory and selection"
    run_id = value.get("project_run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        return None, "project_run_binding.project_run_id is required"
    result: dict[str, Any] = {"project_run_id": run_id}
    for name, id_key in (
        ("manifest", "manifest_id"),
        ("inventory", "inventory_id"),
        ("selection", "selection_id"),
    ):
        record = value.get(name)
        if not isinstance(record, Mapping):
            return None, f"project_run_binding.{name} is required"
        object_id = record.get(id_key)
        digest = record.get("sha256")
        record_run = record.get("project_run_id")
        if not isinstance(object_id, str) or not object_id.strip():
            return None, f"project_run_binding.{name}.{id_key} is required"
        if not _valid_sha(digest):
            return None, f"project_run_binding.{name}.sha256 must be a 64-character SHA-256"
        if record_run != run_id:
            return None, f"project_run_binding.{name} is not bound to the same Project Run"
        result[name] = dict(record)
    inventory = result["inventory"]
    selection = result["selection"]
    target_id = selection.get("selected_target_id")
    if not isinstance(target_id, str) or not target_id.strip():
        return None, "project_run_binding.selection.selected_target_id is required"
    if inventory.get("selected_target_id") != target_id:
        return None, "Inventory and Selection target IDs do not match"
    selected_candidate = selection.get("selected_candidate_id")
    if not isinstance(selected_candidate, str) or not selected_candidate.strip():
        return None, "project_run_binding.selection.selected_candidate_id is required"
    return result, None


def _contract(recipe: Mapping[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    errors: list[str] = []
    if recipe.get("model_family") != "FINITE_CLUSTER":
        errors.append("model_family must be explicitly FINITE_CLUSTER")
    candidate_set = recipe.get("geometry_candidate_set")
    if not isinstance(candidate_set, Mapping):
        errors.append("geometry_candidate_set is required")
    else:
        try:
            from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
                validate_finite_cluster_candidate_set,
            )
            validate_finite_cluster_candidate_set(candidate_set)
        except Exception as exc:
            errors.append(f"geometry_candidate_set failed schema or fingerprint validation: {type(exc).__name__}: {exc}")
    selected_id = recipe.get("selected_candidate_id")
    if not isinstance(selected_id, str) or not selected_id.strip():
        errors.append("selected_candidate_id must explicitly select one candidate")
    params = recipe.get("construction_parameters")
    if not isinstance(params, Mapping):
        errors.append("construction_parameters is required")
        params = {}
    allowed_params = {
        "schema_version", "geometry", "element", "coordinate_unit", "number_of_shells",
        "center_shell_distance_angstrom", "shell_nearest_neighbor_distance_angstrom",
        "distance_tolerance_angstrom", "vacuum_padding_per_side_angstrom",
        "seed_status", "distance_evidence_refs",
    }
    unknown = sorted(set(params) - allowed_params)
    if unknown:
        errors.append(f"unsupported construction_parameters fields: {unknown}")
    if params.get("schema_version") != "finite_cluster_cartesian_seed/1.0.0":
        errors.append("construction_parameters.schema_version must be finite_cluster_cartesian_seed/1.0.0")
    else:
        try:
            import json
            from jsonschema import Draft202012Validator
            schema_path = Path(__file__).resolve().parents[3] / "docs" / "architecture" / "schemas" / "finite-cluster-cartesian-seed-parameters.schema.json"
            param_schema = json.loads(schema_path.read_text(encoding="utf-8"))
            param_errors = list(Draft202012Validator(param_schema).iter_errors(dict(params)))
            if param_errors:
                errors.append("construction_parameters schema validation failed: " + "; ".join(
                    item.message for item in param_errors[:10]
                ))
        except Exception as exc:
            errors.append("construction_parameters schema could not be verified: " + type(exc).__name__ + ": " + str(exc))
    if params.get("geometry") != "icosahedron" or params.get("element") != "Cu":
        errors.append("only the explicitly scoped Cu icosahedron route is supported")
    if params.get("coordinate_unit") != "angstrom":
        errors.append("construction_parameters.coordinate_unit must be angstrom")
    if params.get("number_of_shells") != 2:
        errors.append("Cu13 icosahedral seed requires number_of_shells=2")
    if params.get("seed_status") != "IDEALIZED_UNRELAXED_NOT_APPROVED":
        errors.append("seed_status must be IDEALIZED_UNRELAXED_NOT_APPROVED")
    for key in ("center_shell_distance_angstrom", "shell_nearest_neighbor_distance_angstrom",
                "distance_tolerance_angstrom"):
        if not _finite_positive(params.get(key)):
            errors.append(f"construction_parameters.{key} must be explicit, positive and finite")
    tolerance = params.get("distance_tolerance_angstrom")
    if _finite_positive(params.get("center_shell_distance_angstrom")) and not math.isclose(float(params["center_shell_distance_angstrom"]), 2.322, rel_tol=0.0, abs_tol=1e-9):
        errors.append("center_shell_distance_angstrom must use the cited 2.322 Å Cu13 literature value")
    if _finite_positive(params.get("shell_nearest_neighbor_distance_angstrom")) and not math.isclose(float(params["shell_nearest_neighbor_distance_angstrom"]), 2.441, rel_tol=0.0, abs_tol=1e-9):
        errors.append("shell_nearest_neighbor_distance_angstrom must use the cited 2.441 Å Cu13 literature value")
    if _finite_positive(tolerance) and float(tolerance) > 0.001:
        errors.append("distance_tolerance_angstrom must not exceed 0.001 Å")
    vacuum = params.get("vacuum_padding_per_side_angstrom")
    if not isinstance(vacuum, (int, float)) or isinstance(vacuum, bool) or not math.isfinite(float(vacuum)) or float(vacuum) < 0:
        errors.append("vacuum_padding_per_side_angstrom must be explicit, finite and non-negative")
    distance_refs = params.get("distance_evidence_refs")
    if not isinstance(distance_refs, Mapping):
        errors.append("distance_evidence_refs must cite both source-backed distance parameters")
        distance_refs = {}
    validated_distance_refs = {}
    for key in ("center_shell_distance", "shell_nearest_neighbor_distance"):
        ref, error = _evidence_ref(distance_refs.get(key), f"distance_evidence_refs.{key}")
        if error:
            errors.append(error)
        elif ref:
            validated_distance_refs[key] = ref

    source_refs = recipe.get("source_evidence_refs")
    if not isinstance(source_refs, list) or not source_refs:
        errors.append("source_evidence_refs must preserve the complete source lineage")
        source_refs = []
    validated_refs: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(source_refs):
        ref, error = _evidence_ref(item, f"source_evidence_refs[{index}]")
        if error:
            errors.append(error)
            continue
        assert ref is not None
        key = ref["evidence_id"]
        if key in validated_refs and validated_refs[key] != ref:
            errors.append(f"conflicting EvidenceRefs share evidence_id {key!r}")
        validated_refs[key] = ref

    binding, binding_error = _run_binding(recipe.get("project_run_binding"))
    if binding_error:
        errors.append(binding_error)

    selected_candidate = None
    if isinstance(candidate_set, Mapping):
        if candidate_set.get("scope") != "cluster" or candidate_set.get("formula") != "Cu13":
            errors.append("candidate set must be a unary Cu13 cluster")
        if candidate_set.get("composition") != {"Cu": 13} or candidate_set.get("element") != "Cu":
            errors.append("candidate set composition must be exactly Cu13")
        shape = candidate_set.get("shape_resolution")
        if not isinstance(shape, Mapping) or shape.get("explicit_shape") != "icosahedron":
            errors.append("candidate set must carry an explicit icosahedron shape declaration")
        elif shape.get("status") != "EXPLICIT_CONSTRAINT_ONLY_NOT_SELECTED":
            errors.append("candidate set shape declaration has an unexpected selection state")
        elif not isinstance(shape.get("evidence_ref"), Mapping):
            errors.append("icosahedron shape must have a source EvidenceRef")
        rows = candidate_set.get("geometry_candidates")
        matches = [
            row for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, Mapping) and row.get("candidate_id") == selected_id
        ]
        if len(matches) != 1:
            errors.append("selected_candidate_id must match exactly one candidate in the supplied candidate set")
        else:
            selected_candidate = dict(matches[0])
            if selected_candidate.get("geometry_family") != "icosahedron":
                errors.append("selected candidate geometry_family must be icosahedron")
            if selected_candidate.get("constructor_shape") != "icosahedron":
                errors.append("selected candidate constructor_shape must be icosahedron")
            if selected_candidate.get("constructor") != "ase.cluster.Icosahedron":
                errors.append("selected candidate must be the ASE Icosahedron count candidate")
            if selected_candidate.get("parameters") != {"number_of_shells": 2}:
                errors.append("selected candidate parameters must be exactly number_of_shells=2")
            if selected_candidate.get("composition") != {"Cu": 13} or selected_candidate.get("actual_atom_count") != 13:
                errors.append("selected candidate must contain exactly 13 Cu atoms")
            if selected_candidate.get("count_probe", {}).get("coordinates_exported") is not False:
                errors.append("count-only candidate coordinates must not be treated as the physical seed")
        candidate_refs = candidate_set.get("source_evidence_refs")
        if not isinstance(candidate_refs, list) or not candidate_refs:
            errors.append("candidate set must retain a non-empty source_evidence_refs collection")
        else:
            for index, raw_ref in enumerate(candidate_refs):
                candidate_ref, candidate_error = _evidence_ref(raw_ref, f"geometry_candidate_set.source_evidence_refs[{index}]")
                if candidate_error:
                    errors.append(candidate_error)
                elif candidate_ref and validated_refs.get(candidate_ref["evidence_id"]) != candidate_ref:
                    errors.append(f"candidate-set EvidenceRef {candidate_ref['evidence_id']!r} is not preserved unchanged in source_evidence_refs")
        source_composition = candidate_set.get("source_composition")
        if isinstance(source_composition, Mapping):
            formula_ref, formula_error = _evidence_ref(
                source_composition.get("source_evidence_ref"), "source_composition.source_evidence_ref"
            )
            if formula_error:
                errors.append(formula_error)
            elif formula_ref and validated_refs.get(formula_ref["evidence_id"]) != formula_ref:
                errors.append("formula EvidenceRef is not preserved unchanged in source_evidence_refs")
        if isinstance(shape, Mapping):
            shape_ref, shape_error = _evidence_ref(shape.get("evidence_ref"), "shape_resolution.evidence_ref")
            if shape_error:
                errors.append(shape_error)
            elif shape_ref and validated_refs.get(shape_ref["evidence_id"]) != shape_ref:
                errors.append("shape EvidenceRef is not preserved unchanged in source_evidence_refs")
        for key, ref in validated_distance_refs.items():
            if validated_refs.get(ref["evidence_id"]) != ref:
                errors.append(f"{key} EvidenceRef is not preserved unchanged in source_evidence_refs")

    if binding and selected_id and binding["selection"].get("selected_candidate_id") != selected_id:
        errors.append("Project Selection selected_candidate_id does not match the explicit Builder selection")

    if errors:
        return None, errors

    assert isinstance(candidate_set, Mapping)
    assert isinstance(params, Mapping)
    assert binding is not None
    return {
        "candidate_set": dict(candidate_set),
        "selected_candidate": selected_candidate,
        "selected_candidate_id": str(selected_id),
        "project_run_binding": binding,
        "construction_parameters": dict(params),
        "source_evidence_refs": [validated_refs[key] for key in sorted(validated_refs)],
        "ase_version_expected": _EXPECTED_ASE_VERSION,
    }, []


def _ideal_icosahedron(center_shell_distance: float):
    import numpy as np

    phi = (1.0 + math.sqrt(5.0)) / 2.0
    scale = center_shell_distance / math.sqrt(1.0 + phi * phi)
    vertices = [
        (0.0, scale, phi * scale), (0.0, scale, -phi * scale),
        (0.0, -scale, phi * scale), (0.0, -scale, -phi * scale),
        (scale, phi * scale, 0.0), (scale, -phi * scale, 0.0),
        (-scale, phi * scale, 0.0), (-scale, -phi * scale, 0.0),
        (phi * scale, 0.0, scale), (phi * scale, 0.0, -scale),
        (-phi * scale, 0.0, scale), (-phi * scale, 0.0, -scale),
    ]
    return np.asarray([(0.0, 0.0, 0.0), *vertices], dtype=float), scale


def build_source_backed_cu13_icosahedron(
    recipe: Mapping[str, Any], *, output_path: str | Path,
) -> dict[str, Any]:
    """Materialize only the source-bound Cu13 idealized Cartesian seed."""
    from .core import PLUGIN_SCHEMA_VERSION, artifact_record, ase_structure_mapping, decision_result

    plugin = "ase_finite_metal_cluster"
    if not isinstance(recipe, Mapping):
        return decision_result("finite-cluster Builder input must be a Mapping", plugin=plugin)
    contract, errors = _contract(recipe)
    if errors or contract is None:
        return decision_result(*errors, plugin=plugin)
    params = contract["construction_parameters"]
    try:
        ase_version = importlib.metadata.version("ase")
    except importlib.metadata.PackageNotFoundError:
        return decision_result("ASE is required for the source-backed Cartesian seed Builder", plugin=plugin)
    if ase_version != _EXPECTED_ASE_VERSION:
        return decision_result(
            f"this narrowly verified route requires ASE {_EXPECTED_ASE_VERSION}; found {ase_version}",
            plugin=plugin,
        )

    import numpy as np
    from ase import Atoms
    from ase.io import write

    ideal_positions, scale = _ideal_icosahedron(float(params["center_shell_distance_angstrom"]))
    shell_distances = sorted(
        float(np.linalg.norm(ideal_positions[left] - ideal_positions[right]))
        for left in range(1, 13) for right in range(left + 1, 13)
    )
    target_edge = float(params["shell_nearest_neighbor_distance_angstrom"])
    tolerance = float(params["distance_tolerance_angstrom"])
    if sum(abs(distance - target_edge) <= tolerance for distance in shell_distances) != 30:
        return decision_result(
            "the supplied center-shell and shell-edge distances do not define the ideal Cu13 icosahedral geometry within the declared tolerance",
            plugin=plugin,
        )

    vacuum = float(params["vacuum_padding_per_side_angstrom"])
    shift = vacuum - ideal_positions.min(axis=0)
    positions = ideal_positions + shift
    cell_lengths = ideal_positions.max(axis=0) - ideal_positions.min(axis=0) + (2.0 * vacuum)
    atoms = Atoms(
        symbols=["Cu"] * 13,
        positions=positions,
        cell=np.diag(cell_lengths),
        pbc=False,
    )
    atom_ids = ["Cu13:center"] + [f"Cu13:shell:{index:02d}" for index in range(1, 13)]
    atoms.set_array("atom_id", np.asarray(atom_ids, dtype=str))

    provenance = {
        "schema_version": "finite_cluster_build_provenance/1.0.0",
        "builder_operation_id": "build_finite_metal_cluster",
        "validator_operation_id": "validate_finite_cluster_build_readback",
        "model_family": "FINITE_CLUSTER",
        "candidate_set_id": contract["candidate_set"].get("candidate_set_id"),
        "candidate_set_sha256": contract["candidate_set"].get("candidate_set_sha256"),
        "selected_candidate_id": contract["selected_candidate_id"],
        "composition": {"Cu": 13},
        "geometry": "icosahedron",
        "project_run_binding": contract["project_run_binding"],
        "source_evidence_refs": contract["source_evidence_refs"],
        "construction_parameters": contract["construction_parameters"],
        "ase_version": ase_version,
        "coordinate_generation": "idealized_cartesian_icosahedron_from_source_backed_distance_scale",
        "atom_ids": atom_ids,
        "seed_status": "IDEALIZED_UNRELAXED_NOT_APPROVED",
        "scientific_approval": False,
    }
    atoms.info[_BUILD_PROVENANCE_KEY] = _canonical_json(provenance)
    atoms.info[_BUILD_STATE_KEY] = "IDEALIZED_UNRELAXED_NOT_APPROVED"

    target = Path(output_path).expanduser().resolve()
    temporary = target.with_name(f".{target.name}.cu13-building")
    if target.exists() or temporary.exists():
        return decision_result("Builder output path already exists; existing files are never overwritten", plugin=plugin)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        write(str(temporary), atoms, format="extxyz")
        temporary.replace(target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        artifact = artifact_record(target, target.parent)
        artifact.update({"format_id": "extxyz", "media_type": "chemical/x-extxyz", "role": "builder_structure"})
        structure = ase_structure_mapping(
            atoms,
            structure_type="finite_metal_cluster",
            metadata={
                "geometry": "icosahedron",
                "idealized": True,
                "unrelaxed": True,
                "scientific_approval": False,
                "seed_status": "IDEALIZED_UNRELAXED_NOT_APPROVED",
                "distance_scale_angstrom": {
                    "center_shell_distance": float(params["center_shell_distance_angstrom"]),
                    "shell_nearest_neighbor_distance": target_edge,
                    "tolerance": tolerance,
                },
                "provenance_schema": provenance["schema_version"],
            },
        )
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": plugin,
            "status": "STRUCTURE_BUILT_FOR_REVIEW",
            "structure": structure,
            "artifacts": [artifact],
            "output_record": {
                "path": target.as_posix(),
                "sha256": digest,
                "size_bytes": target.stat().st_size,
                "format_id": "extxyz",
                "media_type": "chemical/x-extxyz",
                "role": "builder_structure",
            },
            "provenance": {
                "builder_operation_id": "build_finite_metal_cluster",
                "candidate_set_sha256": provenance["candidate_set_sha256"],
                "selected_candidate_id": provenance["selected_candidate_id"],
                "project_run_id": provenance["project_run_binding"]["project_run_id"],
                "ase_version": ase_version,
                "seed_status": "IDEALIZED_UNRELAXED_NOT_APPROVED",
                "output_sha256": digest,
                "scientific_approval": False,
            },
            "validation": {
                "status": "PENDING_INDEPENDENT_VALIDATOR",
                "validator_operation_id": "validate_finite_cluster_build_readback",
            },
        }
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": plugin,
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
            "artifacts": [],
            "provenance": {"ase_version": ase_version},
        }


__all__ = ["build_source_backed_cu13_icosahedron"]
}: {item.message}"
                    for item in param_errors[:10]
                ))
        except Exception as exc:
            errors.append(f"construction_parameters schema could not be verified: {type(exc).__name__}: {exc}")
    if params.get("geometry") != "icosahedron" or params.get("element") != "Cu":
        errors.append("only the explicitly scoped Cu icosahedron route is supported")
    if params.get("coordinate_unit") != "angstrom":
        errors.append("construction_parameters.coordinate_unit must be angstrom")
    if params.get("number_of_shells") != 2:
        errors.append("Cu13 icosahedral seed requires number_of_shells=2")
    if params.get("seed_status") != "IDEALIZED_UNRELAXED_NOT_APPROVED":
        errors.append("seed_status must be IDEALIZED_UNRELAXED_NOT_APPROVED")
    for key in ("center_shell_distance_angstrom", "shell_nearest_neighbor_distance_angstrom",
                "distance_tolerance_angstrom"):
        if not _finite_positive(params.get(key)):
            errors.append(f"construction_parameters.{key} must be explicit, positive and finite")
    tolerance = params.get("distance_tolerance_angstrom")
    if _finite_positive(params.get("center_shell_distance_angstrom")) and not math.isclose(float(params["center_shell_distance_angstrom"]), 2.322, rel_tol=0.0, abs_tol=1e-9):
        errors.append("center_shell_distance_angstrom must use the cited 2.322 Å Cu13 literature value")
    if _finite_positive(params.get("shell_nearest_neighbor_distance_angstrom")) and not math.isclose(float(params["shell_nearest_neighbor_distance_angstrom"]), 2.441, rel_tol=0.0, abs_tol=1e-9):
        errors.append("shell_nearest_neighbor_distance_angstrom must use the cited 2.441 Å Cu13 literature value")
    if _finite_positive(tolerance) and float(tolerance) > 0.001:
        errors.append("distance_tolerance_angstrom must not exceed 0.001 Å")
    vacuum = params.get("vacuum_padding_per_side_angstrom")
    if not isinstance(vacuum, (int, float)) or isinstance(vacuum, bool) or not math.isfinite(float(vacuum)) or float(vacuum) < 0:
        errors.append("vacuum_padding_per_side_angstrom must be explicit, finite and non-negative")
    distance_refs = params.get("distance_evidence_refs")
    if not isinstance(distance_refs, Mapping):
        errors.append("distance_evidence_refs must cite both source-backed distance parameters")
        distance_refs = {}
    validated_distance_refs = {}
    for key in ("center_shell_distance", "shell_nearest_neighbor_distance"):
        ref, error = _evidence_ref(distance_refs.get(key), f"distance_evidence_refs.{key}")
        if error:
            errors.append(error)
        elif ref:
            validated_distance_refs[key] = ref

    source_refs = recipe.get("source_evidence_refs")
    if not isinstance(source_refs, list) or not source_refs:
        errors.append("source_evidence_refs must preserve the complete source lineage")
        source_refs = []
    validated_refs: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(source_refs):
        ref, error = _evidence_ref(item, f"source_evidence_refs[{index}]")
        if error:
            errors.append(error)
            continue
        assert ref is not None
        key = ref["evidence_id"]
        if key in validated_refs and validated_refs[key] != ref:
            errors.append(f"conflicting EvidenceRefs share evidence_id {key!r}")
        validated_refs[key] = ref

    binding, binding_error = _run_binding(recipe.get("project_run_binding"))
    if binding_error:
        errors.append(binding_error)

    selected_candidate = None
    if isinstance(candidate_set, Mapping):
        if candidate_set.get("scope") != "cluster" or candidate_set.get("formula") != "Cu13":
            errors.append("candidate set must be a unary Cu13 cluster")
        if candidate_set.get("composition") != {"Cu": 13} or candidate_set.get("element") != "Cu":
            errors.append("candidate set composition must be exactly Cu13")
        shape = candidate_set.get("shape_resolution")
        if not isinstance(shape, Mapping) or shape.get("explicit_shape") != "icosahedron":
            errors.append("candidate set must carry an explicit icosahedron shape declaration")
        elif shape.get("status") != "EXPLICIT_CONSTRAINT_ONLY_NOT_SELECTED":
            errors.append("candidate set shape declaration has an unexpected selection state")
        elif not isinstance(shape.get("evidence_ref"), Mapping):
            errors.append("icosahedron shape must have a source EvidenceRef")
        rows = candidate_set.get("geometry_candidates")
        matches = [
            row for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, Mapping) and row.get("candidate_id") == selected_id
        ]
        if len(matches) != 1:
            errors.append("selected_candidate_id must match exactly one candidate in the supplied candidate set")
        else:
            selected_candidate = dict(matches[0])
            if selected_candidate.get("geometry_family") != "icosahedron":
                errors.append("selected candidate geometry_family must be icosahedron")
            if selected_candidate.get("constructor_shape") != "icosahedron":
                errors.append("selected candidate constructor_shape must be icosahedron")
            if selected_candidate.get("constructor") != "ase.cluster.Icosahedron":
                errors.append("selected candidate must be the ASE Icosahedron count candidate")
            if selected_candidate.get("parameters") != {"number_of_shells": 2}:
                errors.append("selected candidate parameters must be exactly number_of_shells=2")
            if selected_candidate.get("composition") != {"Cu": 13} or selected_candidate.get("actual_atom_count") != 13:
                errors.append("selected candidate must contain exactly 13 Cu atoms")
            if selected_candidate.get("count_probe", {}).get("coordinates_exported") is not False:
                errors.append("count-only candidate coordinates must not be treated as the physical seed")
        source_composition = candidate_set.get("source_composition")
        if isinstance(source_composition, Mapping):
            formula_ref, formula_error = _evidence_ref(
                source_composition.get("source_evidence_ref"), "source_composition.source_evidence_ref"
            )
            if formula_error:
                errors.append(formula_error)
            elif formula_ref and validated_refs.get(formula_ref["evidence_id"]) != formula_ref:
                errors.append("formula EvidenceRef is not preserved unchanged in source_evidence_refs")
        if isinstance(shape, Mapping):
            shape_ref, shape_error = _evidence_ref(shape.get("evidence_ref"), "shape_resolution.evidence_ref")
            if shape_error:
                errors.append(shape_error)
            elif shape_ref and validated_refs.get(shape_ref["evidence_id"]) != shape_ref:
                errors.append("shape EvidenceRef is not preserved unchanged in source_evidence_refs")
        for key, ref in validated_distance_refs.items():
            if validated_refs.get(ref["evidence_id"]) != ref:
                errors.append(f"{key} EvidenceRef is not preserved unchanged in source_evidence_refs")

    if binding and selected_id and binding["selection"].get("selected_candidate_id") != selected_id:
        errors.append("Project Selection selected_candidate_id does not match the explicit Builder selection")

    if errors:
        return None, errors

    assert isinstance(candidate_set, Mapping)
    assert isinstance(params, Mapping)
    assert binding is not None
    return {
        "candidate_set": dict(candidate_set),
        "selected_candidate": selected_candidate,
        "selected_candidate_id": str(selected_id),
        "project_run_binding": binding,
        "construction_parameters": dict(params),
        "source_evidence_refs": [validated_refs[key] for key in sorted(validated_refs)],
        "ase_version_expected": _EXPECTED_ASE_VERSION,
    }, []


def _ideal_icosahedron(center_shell_distance: float):
    import numpy as np

    phi = (1.0 + math.sqrt(5.0)) / 2.0
    scale = center_shell_distance / math.sqrt(1.0 + phi * phi)
    vertices = [
        (0.0, scale, phi * scale), (0.0, scale, -phi * scale),
        (0.0, -scale, phi * scale), (0.0, -scale, -phi * scale),
        (scale, phi * scale, 0.0), (scale, -phi * scale, 0.0),
        (-scale, phi * scale, 0.0), (-scale, -phi * scale, 0.0),
        (phi * scale, 0.0, scale), (phi * scale, 0.0, -scale),
        (-phi * scale, 0.0, scale), (-phi * scale, 0.0, -scale),
    ]
    return np.asarray([(0.0, 0.0, 0.0), *vertices], dtype=float), scale


def build_source_backed_cu13_icosahedron(
    recipe: Mapping[str, Any], *, output_path: str | Path,
) -> dict[str, Any]:
    """Materialize only the source-bound Cu13 idealized Cartesian seed."""
    from .core import PLUGIN_SCHEMA_VERSION, artifact_record, ase_structure_mapping, decision_result

    plugin = "ase_finite_metal_cluster"
    if not isinstance(recipe, Mapping):
        return decision_result("finite-cluster Builder input must be a Mapping", plugin=plugin)
    contract, errors = _contract(recipe)
    if errors or contract is None:
        return decision_result(*errors, plugin=plugin)
    params = contract["construction_parameters"]
    try:
        ase_version = importlib.metadata.version("ase")
    except importlib.metadata.PackageNotFoundError:
        return decision_result("ASE is required for the source-backed Cartesian seed Builder", plugin=plugin)
    if ase_version != _EXPECTED_ASE_VERSION:
        return decision_result(
            f"this narrowly verified route requires ASE {_EXPECTED_ASE_VERSION}; found {ase_version}",
            plugin=plugin,
        )

    import numpy as np
    from ase import Atoms
    from ase.io import write

    ideal_positions, scale = _ideal_icosahedron(float(params["center_shell_distance_angstrom"]))
    shell_distances = sorted(
        float(np.linalg.norm(ideal_positions[left] - ideal_positions[right]))
        for left in range(1, 13) for right in range(left + 1, 13)
    )
    target_edge = float(params["shell_nearest_neighbor_distance_angstrom"])
    tolerance = float(params["distance_tolerance_angstrom"])
    if sum(abs(distance - target_edge) <= tolerance for distance in shell_distances) != 30:
        return decision_result(
            "the supplied center-shell and shell-edge distances do not define the ideal Cu13 icosahedral geometry within the declared tolerance",
            plugin=plugin,
        )

    vacuum = float(params["vacuum_padding_per_side_angstrom"])
    shift = vacuum - ideal_positions.min(axis=0)
    positions = ideal_positions + shift
    cell_lengths = ideal_positions.max(axis=0) - ideal_positions.min(axis=0) + (2.0 * vacuum)
    atoms = Atoms(
        symbols=["Cu"] * 13,
        positions=positions,
        cell=np.diag(cell_lengths),
        pbc=False,
    )
    atom_ids = ["Cu13:center"] + [f"Cu13:shell:{index:02d}" for index in range(1, 13)]
    atoms.set_array("atom_id", np.asarray(atom_ids, dtype=str))

    provenance = {
        "schema_version": "finite_cluster_build_provenance/1.0.0",
        "builder_operation_id": "build_finite_metal_cluster",
        "validator_operation_id": "validate_finite_cluster_build_readback",
        "model_family": "FINITE_CLUSTER",
        "candidate_set_id": contract["candidate_set"].get("candidate_set_id"),
        "candidate_set_sha256": contract["candidate_set"].get("candidate_set_sha256"),
        "selected_candidate_id": contract["selected_candidate_id"],
        "composition": {"Cu": 13},
        "geometry": "icosahedron",
        "project_run_binding": contract["project_run_binding"],
        "source_evidence_refs": contract["source_evidence_refs"],
        "construction_parameters": contract["construction_parameters"],
        "ase_version": ase_version,
        "coordinate_generation": "idealized_cartesian_icosahedron_from_source_backed_distance_scale",
        "atom_ids": atom_ids,
        "seed_status": "IDEALIZED_UNRELAXED_NOT_APPROVED",
        "scientific_approval": False,
    }
    atoms.info[_BUILD_PROVENANCE_KEY] = _canonical_json(provenance)
    atoms.info[_BUILD_STATE_KEY] = "IDEALIZED_UNRELAXED_NOT_APPROVED"

    target = Path(output_path).expanduser().resolve()
    temporary = target.with_name(f".{target.name}.cu13-building")
    if target.exists() or temporary.exists():
        return decision_result("Builder output path already exists; existing files are never overwritten", plugin=plugin)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        write(str(temporary), atoms, format="extxyz")
        temporary.replace(target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        artifact = artifact_record(target, target.parent)
        artifact.update({"format_id": "extxyz", "media_type": "chemical/x-extxyz", "role": "builder_structure"})
        structure = ase_structure_mapping(
            atoms,
            structure_type="finite_metal_cluster",
            metadata={
                "geometry": "icosahedron",
                "idealized": True,
                "unrelaxed": True,
                "scientific_approval": False,
                "seed_status": "IDEALIZED_UNRELAXED_NOT_APPROVED",
                "distance_scale_angstrom": {
                    "center_shell_distance": float(params["center_shell_distance_angstrom"]),
                    "shell_nearest_neighbor_distance": target_edge,
                    "tolerance": tolerance,
                },
                "provenance_schema": provenance["schema_version"],
            },
        )
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": plugin,
            "status": "STRUCTURE_BUILT_FOR_REVIEW",
            "structure": structure,
            "artifacts": [artifact],
            "output_record": {
                "path": target.as_posix(),
                "sha256": digest,
                "size_bytes": target.stat().st_size,
                "format_id": "extxyz",
                "media_type": "chemical/x-extxyz",
                "role": "builder_structure",
            },
            "provenance": {
                "builder_operation_id": "build_finite_metal_cluster",
                "candidate_set_sha256": provenance["candidate_set_sha256"],
                "selected_candidate_id": provenance["selected_candidate_id"],
                "project_run_id": provenance["project_run_binding"]["project_run_id"],
                "ase_version": ase_version,
                "seed_status": "IDEALIZED_UNRELAXED_NOT_APPROVED",
                "output_sha256": digest,
                "scientific_approval": False,
            },
            "validation": {
                "status": "PENDING_INDEPENDENT_VALIDATOR",
                "validator_operation_id": "validate_finite_cluster_build_readback",
            },
        }
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        return {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": plugin,
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
            "artifacts": [],
            "provenance": {"ase_version": ase_version},
        }


__all__ = ["build_source_backed_cu13_icosahedron"]
