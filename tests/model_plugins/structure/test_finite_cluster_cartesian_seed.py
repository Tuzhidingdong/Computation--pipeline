from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Mapping

import numpy as np
import pytest
from ase.io import read

from copy import deepcopy
from ase import Atoms
from ase.io import write

from pipeline_contracts.model_plugins.structure.finite_cluster_cartesian_seed import (
    build_source_backed_cartesian_cluster,
)
from pipeline_contracts.model_plugins.structure.adapters import build_finite_metal_cluster
from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
    DEFAULT_LIMITS,
    _build_candidate_record,
    _candidate_set_result,
    _sha256,
)
from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.structure_inventory import (
    create_selection_record,
    validate_selection_record,
)


def _evidence(evidence_id: str, token: str, binding: dict) -> dict:
    return {
        "evidence_id": evidence_id,
        "source_type": "SYNTHETIC_TEST",
        "source_uri": f"synthetic://generic-finite-cluster/{evidence_id}",
        "source_sha256": token * 64,
        "locator": {"kind": "fixture", "value": evidence_id},
        "project_id": binding["project_id"],
        "project_run_id": binding["project_run_id"],
        "target_id": binding["target_id"],
    }


def _request() -> dict:
    binding = {
        "project_id": "SYNTHETIC_GENERIC_PROJECT",
        "project_run_id": "SYNTHETIC_GENERIC_RUN",
        "target_id": "SYNTHETIC_GENERIC_ALLOY_TARGET",
        "manifest_sha256": "1" * 64,
        "structure_inventory_sha256": "2" * 64,
        "structure_selection_sha256": "3" * 64,
    }
    symbols = ["Au", "Au", "Pt", "Pt"]
    positions = [
        [0.0, 0.0, 0.0],
        [2.8, 0.0, 0.0],
        [0.0, 2.8, 0.0],
        [0.0, 0.0, 2.8],
    ]
    refs = [
        _evidence("SYNTHETIC_COORDINATES", "a", binding),
        _evidence("SYNTHETIC_COMPOSITION", "b", binding),
    ]
    from pipeline_contracts.model_plugins.structure.finite_cluster_cartesian_seed import _sha

    return {
        "project_run_binding": binding,
        "elements": symbols,
        "positions": positions,
        "composition": {"Au": 2, "Pt": 2},
        "coordinates_sha256": _sha({"elements": symbols, "positions": positions}),
        "coordinate_evidence_ids": ["SYNTHETIC_COORDINATES"],
        "source_evidence_refs": refs,
        "vacuum_padding_per_side_angstrom": 8.0,
    }


def test_generic_source_backed_cartesian_builder_replays_multielement_coordinates(tmp_path: Path):
    request = _request()
    result = build_source_backed_cartesian_cluster(
        request, output_path=tmp_path / "generic-source-backed.extxyz",
    )
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW"
    path = Path(result["artifact"]["path"])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == result["artifact"]["sha256"]
    atoms = read(path, format="extxyz")
    assert atoms.get_chemical_symbols() == request["elements"]
    assert atoms.pbc.tolist() == [False, False, False]
    assert np.isfinite(atoms.get_positions()).all()
    assert result["validation"]["composition"] == {"Au": 2, "Pt": 2}
    assert result["provenance"]["coordinates_generated"] is False
    assert result["provenance"]["project_run_binding"] == request["project_run_binding"]


def test_generic_source_backed_builder_blocks_coordinate_hash_tampering(tmp_path: Path):
    request = _request()
    request["positions"][0][0] += 0.1
    try:
        build_source_backed_cartesian_cluster(
            request, output_path=tmp_path / "must-not-exist.extxyz",
        )
    except ValueError as exc:
        assert "coordinates_sha256" in str(exc)
    else:
        raise AssertionError("tampered coordinate bytes must fail closed")
    assert not (tmp_path / "must-not-exist.extxyz").exists()

def _ref(evidence_id: str, sha: str, locator: str) -> dict:
    return {
        "evidence_id": evidence_id,
        "source_type": "SYNTHETIC_TEST",
        "source_uri": f"synthetic://issue192/{evidence_id}",
        "source_sha256": sha,
        "locator": {"kind": "fixture", "value": locator},
    }


def _candidate_set() -> tuple[dict, dict, dict]:
    formula_ref = _ref("SYNTHETIC_TEST-formula", "a" * 64, "formula")
    shape_ref = _ref("SYNTHETIC_TEST-shape", "b" * 64, "shape")
    composition_record = {
        "status": "PARSED",
        "scope": "cluster",
        "raw_formula": "Cu13",
        "normalized_formula": "Cu13",
        "normalized_composition": {"Cu": 13},
        "total_atom_count": 13,
        "element": "Cu",
        "ordered_elements": ["Cu"],
        "is_alloy": False,
        "source_evidence_ref": formula_ref,
        "source_sha256": formula_ref["source_sha256"],
        "source_location": formula_ref["locator"],
        "parser": {
            "name": "pymatgen.core.Composition",
            "element_validator": "pymatgen.core.Element",
            "version": "SYNTHETIC_TEST",
            "strict": True,
        },
    }
    candidate = _build_candidate_record(
        constructor="ase.cluster.Icosahedron",
        ase_version="3.30.0",
        constructor_shape="icosahedron",
        parameters={"number_of_shells": 2},
        geometry_family="icosahedron",
        formula="Cu13",
        composition={"Cu": 13},
        target_atom_count=13,
        actual_atom_count=13,
        source_sha256=formula_ref["source_sha256"],
        evidence_id=formula_ref["evidence_id"],
        count_probe={
            "lattice_constant_angstrom": 1.0,
            "meaning": "NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY",
            "coordinates_exported": False,
            "lattice_reference_evidence_id": None,
            "lattice_reference_source_sha256": None,
        },
    )
    candidate_set = _candidate_set_result(
        status="CANDIDATES_READY_SHAPE_CONSTRAINED",
        composition_record=composition_record,
        ase_version="3.30.0",
        shape="icosahedron",
        shape_evidence=shape_ref,
        limits=DEFAULT_LIMITS,
        candidates=[candidate],
        rejected=[],
        constructor_calls=1,
        truncated=False,
        unresolved=[],
    )
    return candidate_set, formula_ref, shape_ref


def _recipe() -> dict:
    candidate_set, formula_ref, shape_ref = _candidate_set()
    candidate_id = candidate_set["geometry_candidates"][0]["candidate_id"]
    center_ref = _ref("SYNTHETIC_TEST-center-distance", "c" * 64, "Table 3.7 center-shell distance")
    edge_ref = _ref("SYNTHETIC_TEST-shell-distance", "d" * 64, "Table 3.7 shell edge distance")
    run_id = "SYNTHETIC_TEST-run-192"
    target_id = "SYNTHETIC_TEST-target-cu13"
    binding = {
        "project_run_id": run_id,
        "manifest": {
            "manifest_id": "SYNTHETIC_TEST-manifest",
            "sha256": "1" * 64,
            "project_run_id": run_id,
        },
        "inventory": {
            "inventory_id": "SYNTHETIC_TEST-inventory",
            "sha256": "2" * 64,
            "project_run_id": run_id,
            "selected_target_id": target_id,
        },
        "selection": {
            "selection_id": "SYNTHETIC_TEST-selection",
            "sha256": "3" * 64,
            "project_run_id": run_id,
            "selected_target_id": target_id,
            "selected_candidate_id": candidate_id,
        },
    }
    parameters = {
        "schema_version": "finite_cluster_cartesian_seed/1.0.0",
        "geometry": "icosahedron",
        # The generic Builder requires an explicit element-count composition;
        # no composition is inferred from the element alone.
        "shape": "icosahedron",
        "composition": {"Cu": 13},
        "element": "Cu",
        "coordinate_unit": "angstrom",
        "number_of_shells": 2,
        "lattice_constant_angstrom": 3.615,
        "center_shell_distance_angstrom": 2.322,
        "shell_nearest_neighbor_distance_angstrom": 2.441,
        "distance_tolerance_angstrom": 0.001,
        "vacuum_padding_per_side_angstrom": 10.0,
        "seed_status": "IDEALIZED_UNRELAXED_NOT_APPROVED",
        "distance_evidence_refs": {
            "center_shell_distance": center_ref,
            "shell_nearest_neighbor_distance": edge_ref,
        },
    }
    project_id = "SYNTHETIC_TEST_project"
    decision_id = "SYNTHETIC_TEST_owner-construction-mode"
    mode_decision = {
        "decision_id": decision_id,
        "subject": "model_recipe.construction_mode",
        "status": "APPROVED_BY_USER",
        "selected_value": "OWNER_APPROVED_BUILDER_GENERATION",
        "project_id": project_id,
        "project_run_id": run_id,
        "target_id": target_id,
        "owner_identity": "SYNTHETIC_TEST_OWNER",
        "owner_authority": "PROJECT_OWNER",
        "requires_user_approval": False,
        "applicable_scope": target_id,
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "source_evidence_refs": [formula_ref],
        "candidates": [], "excluded_candidates": [],
        "assumptions": [], "uncertainties": [],
        "approval_ref": {
            "object_type": "LifecycleOwnerDecisionRecord",
            "object_id": decision_id,
            "schema_version": "1.0.0",
            "sha256": "a" * 64,
        },
    }
    refs = [formula_ref, shape_ref, center_ref, edge_ref]
    model_recipe = {
        "model_family": "FINITE_CLUSTER",
        "model_type": "FINITE_CLUSTER",
        "project_id": project_id,
        "project_run_id": run_id,
        "target_id": target_id,
        "composition": {"Cu": 13},
        "geometry_candidate_set": candidate_set,
        "selected_candidate_id": candidate_id,
        "project_run_binding": binding,
        "construction_parameters": parameters,
        "decision_records": [mode_decision],
        "source_evidence_refs": refs,
    }
    source_rows = [{
        "parameter_path": name,
        "source_kind": "MANIFEST_EVIDENCE",
        "evidence_ids": [shape_ref["evidence_id"]],
        "value_sha256": canonical_sha256(value),
    } for name, value in parameters.items()]
    return {
        **deepcopy(model_recipe),
        "model_recipe": model_recipe,
        "model_recipe_sha256": canonical_sha256(model_recipe),
        "construction_parameters": parameters,
        "construction_parameters_sha256": canonical_sha256(parameters),
        "construction_parameter_sources": source_rows,
        "construction_parameter_sources_sha256": canonical_sha256(source_rows),
        "owner_construction_decision": {
            "decision_id": decision_id,
            "subject": mode_decision["subject"],
            "selected_value": mode_decision["selected_value"],
            "project_id": project_id,
            "project_run_id": run_id,
            "target_id": target_id,
            "owner_identity": mode_decision["owner_identity"],
            "owner_authority": mode_decision["owner_authority"],
            "requires_user_approval": False,
            "applicable_scope": target_id,
            "decision_sha256": "a" * 64,
            "approval_ref": deepcopy(mode_decision["approval_ref"]),
        },
    }


def _build(tmp_path: Path) -> tuple[dict, dict, Path]:
    recipe = _recipe()
    output_dir = tmp_path / "builder"
    result = MODEL_PLUGIN_REGISTRY.invoke(
        "build_finite_metal_cluster", recipe, output_dir=output_dir
    )
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    # The generic Builder returns a full validation report; assert the gate
    # contract rather than the exact legacy key set.
    assert result["validation"]["status"] in {"PASS", "PENDING_INDEPENDENT_VALIDATOR"}
    assert isinstance(result["validation"], Mapping)
    return recipe, result, output_dir


def _validate(tmp_path: Path, recipe: dict, built: dict, output_record: dict | None = None) -> dict:
    request = deepcopy(recipe)
    request["output_record"] = deepcopy(output_record or built["output_record"])
    return MODEL_PLUGIN_REGISTRY.invoke(
        "validate_finite_cluster_build_readback",
        request,
        output_dir=tmp_path / "validation-reports",
    )


def test_registry_exposes_verified_typed_scope_and_generic_unary_builder_operations():
    query = MODEL_PLUGIN_REGISTRY.query_operations(
        "FINITE_CLUSTER",
        elements=["Cu"],
        geometry="icosahedron",
        composition={"Cu": 13},
    )
    selected = [row["operation_id"] for row in query["selected"]]
    # The generic planning-only enumerator is registered through the same
    # facade; it is visible for planning and never executable.
    assert {"build_finite_metal_cluster", "enumerate_ase_cluster_candidates"}.issubset(set(selected))

    planning_query = MODEL_PLUGIN_REGISTRY.query_operations("FINITE_CLUSTER")
    planning_builder = next(
        row for row in planning_query["selected"]
        if row["operation_id"] == "build_finite_metal_cluster"
    )
    assert planning_builder["operation_id"] == "build_finite_metal_cluster"
    assert planning_builder["execution_status"] == "AVAILABLE"

    # The generic Builder is intentionally visible for any declared unary
    # composition/geometry family. The typed selected-candidate route remains
    # limited to its independently verified exact scopes.
    for elements, geometry, composition in (
        (["Cu"], "icosahedron", {"Cu": 12}),
        (["Cu"], "decahedron", {"Cu": 13}),
        (["Ni"], "icosahedron", {"Ni": 13}),
    ):
        result = MODEL_PLUGIN_REGISTRY.query_operations(
            "FINITE_CLUSTER", elements=elements, geometry=geometry,
            composition=composition,
        )
        selected_ids = [row["operation_id"] for row in result["selected"]]
        assert "build_finite_metal_cluster" in selected_ids
        assert "build_selected_finite_cluster_candidate" not in selected_ids

    alloy = MODEL_PLUGIN_REGISTRY.query_operations(
        "FINITE_CLUSTER",
        elements=["Cu", "Sn"],
        geometry="icosahedron",
        composition={"Cu": 12, "Sn": 1},
    )
    # The generic Builder admits explicit multi-element compositions when
    # alloy site ordering is supplied; it never infers the ordering itself.
    assert "build_finite_metal_cluster" in [
        row["operation_id"] for row in alloy["selected"]
    ]


def test_generic_unary_builder_is_advertised_and_keeps_direct_invocation_compatible(tmp_path: Path):
    query = MODEL_PLUGIN_REGISTRY.query_operations(
        "FINITE_CLUSTER", elements=["Ni"], geometry="decahedron", composition={"Ni": 13}
    )
    row = next(
        row for row in query["selected"]
        if row["operation_id"] == "build_finite_metal_cluster"
    )
    assert row["operation_id"] == "build_finite_metal_cluster"
    assert row["execution_status"] == "AVAILABLE"

    mismatched_element = MODEL_PLUGIN_REGISTRY.query_operations(
        "FINITE_CLUSTER",
        elements=["Cu"],
        geometry="decahedron",
        composition={"Ni": 13},
    )
    assert "build_finite_metal_cluster" not in [
        item["operation_id"] for item in mismatched_element["selected"]
    ]

    params = {
        "shape": "decahedron", "element": "Ni", "composition": {"Ni": 13},
        "p": 2, "q": 2, "r": 0,
        "lattice_constant_angstrom": 3.52,
        "vacuum_padding_per_side_angstrom": 10.0,
    }
    mode = {
        "decision_id": "direct-invoke-mode", "subject": "model_recipe.construction_mode",
        "selected_value": "OWNER_APPROVED_BUILDER_GENERATION", "project_id": "p",
        "project_run_id": "r", "target_id": "t", "owner_identity": "owner",
        "owner_authority": "PROJECT_OWNER", "requires_user_approval": False,
        "applicable_scope": "t", "decision_sha256": "a" * 64,
        "approval_ref": {"object_type": "LifecycleOwnerDecisionRecord",
                         "object_id": "direct-invoke-mode", "schema_version": "1.0.0",
                         "sha256": "a" * 64},
    }
    ref = _ref("direct-invoke-scale", "e" * 64, "decahedron")
    recipe = {
        "model_type": "FINITE_CLUSTER", "project_id": "p", "project_run_id": "r",
        "target_id": "t", "composition": {"Ni": 7},
        "construction_parameters": params, "decision_records": [mode],
        "source_evidence_refs": [ref],
    }
    sources = [{
        "parameter_path": name, "source_kind": "MANIFEST_EVIDENCE",
        "evidence_ids": [ref["evidence_id"]], "value_sha256": canonical_sha256(value),
    } for name, value in params.items()]
    request = {
        **params,
        "project_id": "p", "project_run_id": "r", "target_id": "t",
        "owner_construction_decision": mode,
        "model_recipe": recipe, "model_recipe_sha256": canonical_sha256(recipe),
        "construction_parameters": params,
        "construction_parameters_sha256": canonical_sha256(params),
        "construction_parameter_sources": sources,
        "construction_parameter_sources_sha256": canonical_sha256(sources),
    }
    result = MODEL_PLUGIN_REGISTRY.invoke("build_finite_metal_cluster", request, output_dir=tmp_path)
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert (tmp_path / "ase_finite_metal_cluster.extxyz").is_file()
    assert result["artifacts"]


def test_generic_builder_and_validator_descriptors_share_registered_receipt_contract():
    descriptors = MODEL_PLUGIN_REGISTRY.operation_descriptors("FINITE_CLUSTER")
    builder = next(
        row for row in descriptors if row.get("operation_id") == "build_finite_metal_cluster"
    )
    receipt = builder["validation_receipt_contract"]
    validator = next(
        row for row in descriptors
        if row.get("operation_id") == receipt["operation_id"]
    )
    validation_output = validator["output_contract"][0]
    assert builder["output_contract"][0]["validator_operation_id"] in {
        "validate_finite_metal_cluster_readback", "validate_finite_cluster_build_readback",
    }
    assert builder["output_contract"][0]["validator_status"] == "VERIFIED"
    builder_inputs = {
        item["input_name"]: item for item in builder["input_contract"]
    }
    assert {"model_recipe", "owner_decision_records", "project_run_binding"}.issubset(builder_inputs)
    assert builder["supported_elements"]["status"] == "VERIFIED"
    assert len(builder["supported_elements"]["elements"]) > 1
    assert all(receipt.get(key) == value for key, value in {
        "operation_id": validator["operation_id"],
        "data_type": validation_output["data_type"],
        "format_id": validation_output["format_id"],
        "schema_version": validation_output["schema_version"],
    }.items()), receipt
    assert validator["integration_status"] == "VERIFIED_FOR_SCOPE"
    assert validator["execution_status"] == "AVAILABLE"


@pytest.mark.parametrize("corruption", ["sha", "12_atoms", "14_atoms", "non_cu", "periodic"])
def test_independent_validator_rejects_corrupted_builder_output(
    tmp_path: Path, corruption: str
):
    recipe, built, _ = _build(tmp_path)
    record = deepcopy(built["output_record"])
    if corruption == "sha":
        record["sha256"] = "0" * 64
    else:
        path = Path(record["path"])
        atoms = read(path, format="extxyz")
        if corruption == "12_atoms":
            del atoms[0]
        elif corruption == "14_atoms":
            atoms.extend(Atoms("Cu", positions=[[0.0, 0.0, 0.0]]))
        elif corruption == "non_cu":
            atoms[0].symbol = "Ni"
        elif corruption == "periodic":
            atoms.pbc = True
        write(path, atoms, format="extxyz")
        record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        record["size_bytes"] = path.stat().st_size
    report = _validate(tmp_path, recipe, built, record)
    assert report["status"] == "FAIL", report
    assert not (tmp_path / "must-not-exist.extxyz").exists()


def test_generic_source_backed_builder_requires_coordinate_evidence_and_exact_run_binding(tmp_path: Path):
    request = _request()
    request["coordinate_evidence_ids"] = ["SYNTHETIC_UNRECORDED"]
    try:
        build_source_backed_cartesian_cluster(
            request, output_path=tmp_path / "missing-evidence.extxyz",
        )
    except ValueError as exc:
        assert "coordinate_evidence_ids" in str(exc)
    else:
        raise AssertionError("missing source coordinate evidence must fail closed")
    assert not (tmp_path / "missing-evidence.extxyz").exists()

    request = _request()
    request["project_run_binding"]["target_id"] = "OTHER_TARGET"
    request["source_evidence_refs"][0]["target_id"] = "ORIGINAL_TARGET"
    try:
        build_source_backed_cartesian_cluster(
            request, output_path=tmp_path / "foreign-target.extxyz",
        )
    except ValueError as exc:
        assert "different target" in str(exc)
    else:
        raise AssertionError("cross-target EvidenceRefs must fail closed")
    assert not (tmp_path / "foreign-target.extxyz").exists()


def test_unicode_provenance_survives_extxyz_round_trip(tmp_path: Path):
    """Unicode locator and output path must survive exact-byte read-back."""
    request = _request()
    unicode_locator = "铜团簇最近邻距离证据：原始资料第13段"
    request["source_evidence_refs"][0]["locator"]["value"] = unicode_locator
    output = tmp_path / "团簇-坐标重放.extxyz"
    result = build_source_backed_cartesian_cluster(request, output_path=output)
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW"
    path = Path(result["artifact"]["path"])
    assert path == output.resolve()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == result["artifact"]["sha256"]
    with path.open("r", encoding="utf-8") as stream:
        atoms = read(stream, format="extxyz")
    assert atoms.get_chemical_symbols() == request["elements"]
    assert atoms.pbc.tolist() == [False, False, False]
    assert np.isfinite(atoms.get_positions()).all()
    refs = result["provenance"]["source_evidence_refs"]
    assert refs[0]["locator"]["value"] == unicode_locator
    assert refs == request["source_evidence_refs"]
