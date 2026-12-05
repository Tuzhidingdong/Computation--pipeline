from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms
from ase.io import read, write

from pipeline_contracts.model_plugins.structure.adapters import build_finite_metal_cluster
from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
    DEFAULT_LIMITS,
    _build_candidate_record,
    _candidate_set_result,
    _sha256,
)
from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY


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
        "element": "Cu",
        "coordinate_unit": "angstrom",
        "number_of_shells": 2,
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
    return {
        "model_family": "FINITE_CLUSTER",
        "geometry_candidate_set": candidate_set,
        "selected_candidate_id": candidate_id,
        "project_run_binding": binding,
        "construction_parameters": parameters,
        "source_evidence_refs": [formula_ref, shape_ref, center_ref, edge_ref],
    }


def _build(tmp_path: Path) -> tuple[dict, dict, Path]:
    recipe = _recipe()
    output_dir = tmp_path / "builder"
    result = MODEL_PLUGIN_REGISTRY.invoke(
        "build_finite_metal_cluster", recipe, output_dir=output_dir
    )
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert result["validation"] == {
        "status": "PENDING_INDEPENDENT_VALIDATOR",
        "validator_operation_id": "validate_finite_cluster_build_readback",
    }
    return recipe, result, output_dir


def _validate(tmp_path: Path, recipe: dict, built: dict, output_record: dict | None = None) -> dict:
    request = deepcopy(recipe)
    request["output_record"] = deepcopy(output_record or built["output_record"])
    return MODEL_PLUGIN_REGISTRY.invoke(
        "validate_finite_cluster_build_readback",
        request,
        output_dir=tmp_path / "validation-reports",
    )


def test_cu13_cartesian_builder_and_independent_registry_validator_pass(tmp_path: Path):
    recipe, built, _ = _build(tmp_path)
    assert built["provenance"]["seed_status"] == "IDEALIZED_UNRELAXED_NOT_APPROVED"
    assert built["provenance"]["scientific_approval"] is False

    atoms = read(built["output_record"]["path"], format="extxyz")
    assert len(atoms) == 13
    assert atoms.get_chemical_symbols() == ["Cu"] * 13
    assert atoms.pbc.tolist() == [False, False, False]
    assert np.isfinite(atoms.get_positions()).all()
    assert np.asarray(atoms.positions)[0].tolist() == pytest.approx([10.0 + 1.975211, 10.0 + 1.975211, 10.0 + 1.975211], abs=2e-6)

    report = _validate(tmp_path, recipe, built)
    assert report["status"] == "PASS", report
    assert report["candidate_id"] == recipe["selected_candidate_id"]
    assert report["output_sha256s"]["builder_structure"] == built["output_record"]["sha256"]
    assert report["provenance"]["project_run_binding"] == recipe["project_run_binding"]
    assert report["provenance"]["seed_status"] == "IDEALIZED_UNRELAXED_NOT_APPROVED"
    assert report["report_path"]
    assert {row["check_id"] for row in report["checks"]} >= {
        "builder_structure_sha256",
        "exact_cu13_composition",
        "finite_cartesian_coordinates",
        "isolated_nonperiodic_cluster",
        "stable_atom_identity_and_order",
        "cartesian_seed_coordinates",
        "center_shell_distance",
        "icosahedral_shell_edge_network",
        "embedded_run_candidate_evidence_lineage",
    }


def test_builder_writes_unicode_provenance_as_utf8_without_locale_override(tmp_path: Path):
    recipe = _recipe()
    center_ref = recipe["construction_parameters"]["distance_evidence_refs"]["center_shell_distance"]
    center_ref["source_uri"] = "synthetic://issue209/lattice-distance/Å-镁"
    output_dir = tmp_path / "builder-utf8"
    built = MODEL_PLUGIN_REGISTRY.invoke(
        "build_finite_metal_cluster", recipe, output_dir=output_dir
    )
    assert built["status"] == "STRUCTURE_BUILT_FOR_REVIEW", built
    structure_path = Path(built["output_record"]["path"])
    payload = structure_path.read_bytes()
    assert "Å".encode("utf-8") in payload
    assert "镁".encode("utf-8") in payload
    with structure_path.open("r", encoding="utf-8", newline="") as stream:
        atoms = read(stream, format="extxyz")
    provenance = json.loads(atoms.info["pipeline_finite_cluster_provenance_json"])
    assert any(
        item["source_uri"] == "synthetic://issue209/lattice-distance/Å-镁"
        for item in provenance["source_evidence_refs"]
    )
    assert built["output_record"]["sha256"] == hashlib.sha256(payload).hexdigest()
    report = _validate(tmp_path, recipe, built)
    assert report["status"] == "PASS", report
    assert report["output_sha256s"]["builder_structure"] == built["output_record"]["sha256"]


def test_official_selection_binds_one_candidate_and_rejects_mismatched_identity():
    from pipeline_contracts.scientific_planning.structure_inventory import (
        canonical_sha256, create_selection_record, validate_selection_record,
    )

    candidate_set, formula_ref, shape_ref = _candidate_set()
    candidate = candidate_set["geometry_candidates"][0]
    inventory = {
        "schema_version": "structure-inventory/v1",
        "project_id": "SYNTHETIC_TEST-project",
        "project_run_id": "project-0123456789abcdef",
        "provenance": {
            "manifest_sha256": "1" * 64,
            "project_profile_sha256": "2" * 64,
            "task1_planning_input_sha256": "3" * 64,
            "source_type": "owner_intake",
            "source_document_sha256": "4" * 64,
            "frozen_docx_sha256": None,
        },
        "selection_policy": {},
        "target_count": 1,
        "targets": [{
            "target_id": "SYNTHETIC_TEST-cu13-target",
            "composition": {"Cu": 13},
            "atom_count": 13,
            "source_evidence_refs": [formula_ref, shape_ref],
        }],
    }
    inventory["inventory_sha256"] = canonical_sha256(inventory)
    selection = create_selection_record(
        inventory, mode="ALL", selected_by="SYNTHETIC_TEST",
        rationale="Bind one exact Cu13 candidate for the next Builder handoff.",
        selection_revision=1, candidate_set=candidate_set,
        selected_target_id=inventory["targets"][0]["target_id"],
        selected_candidate_id=candidate["candidate_id"],
        expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
        candidate_set_path=f"structure_candidate_sets/{candidate_set['candidate_set_id']}.json",
    )
    validate_selection_record(
        selection, inventory,
        current_manifest_sha256=inventory["provenance"]["manifest_sha256"],
    )
    assert selection["candidate_selection_status"] == "SELECTED"
    assert selection["selected_target_id"] == inventory["targets"][0]["target_id"]
    assert selection["candidate_set_id"] == candidate_set["candidate_set_id"]
    assert selection["candidate_set_sha256"] == candidate_set["candidate_set_sha256"]
    assert selection["selected_candidate_id"] == candidate["candidate_id"]
    assert selection["selected_candidate_sha256"] == candidate["candidate_sha256"]
    assert selection["project_run_id"] == inventory["project_run_id"]
    assert selection["manifest_sha256"] == inventory["provenance"]["manifest_sha256"]
    assert selection["inventory_sha256"] == inventory["inventory_sha256"]
    assert selection["scientific_approval"] == "NOT_GRANTED_BY_SCOPE_SELECTION"

    with pytest.raises(ValueError, match="CandidateSet SHA"):
        create_selection_record(
            inventory, mode="ALL", selected_by="SYNTHETIC_TEST",
            rationale="Reject a wrong CandidateSet digest.", selection_revision=2,
            candidate_set=candidate_set, selected_candidate_id=candidate["candidate_id"],
            expected_candidate_set_sha256="f" * 64,
            candidate_set_path=f"structure_candidate_sets/{candidate_set['candidate_set_id']}.json",
        )
    with pytest.raises(ValueError, match="exactly one candidate"):
        create_selection_record(
            inventory, mode="ALL", selected_by="SYNTHETIC_TEST",
            rationale="Reject an unknown candidate.", selection_revision=2,
            candidate_set=candidate_set, selected_candidate_id="finite-cluster-" + "0" * 20,
            expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
            candidate_set_path=f"structure_candidate_sets/{candidate_set['candidate_set_id']}.json",
        )
    with pytest.raises(ValueError, match="selected Inventory target"):
        create_selection_record(
            inventory, mode="ALL", selected_by="SYNTHETIC_TEST",
            rationale="Reject a target outside the selected scope.", selection_revision=2,
            candidate_set=candidate_set, selected_target_id="wrong-target",
            selected_candidate_id=candidate["candidate_id"],
            expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
            candidate_set_path=f"structure_candidate_sets/{candidate_set['candidate_set_id']}.json",
        )

    foreign_inventory = deepcopy(inventory)
    foreign_inventory["project_run_id"] = "project-fedcba9876543210"
    foreign_inventory["inventory_sha256"] = canonical_sha256({
        key: value for key, value in foreign_inventory.items() if key != "inventory_sha256"
    })
    with pytest.raises(ValueError, match="Project/Run identity"):
        validate_selection_record(
            selection, foreign_inventory,
            current_manifest_sha256=foreign_inventory["provenance"]["manifest_sha256"],
        )

    duplicate_set = deepcopy(candidate_set)
    duplicate_set["geometry_candidates"].append(deepcopy(duplicate_set["geometry_candidates"][0]))
    duplicate_set["generation"]["candidate_count"] = 2
    duplicate_body = {
        key: value for key, value in duplicate_set.items()
        if key not in {"candidate_set_id", "candidate_set_sha256"}
    }
    duplicate_sha = _sha256(duplicate_body)
    duplicate_set["candidate_set_sha256"] = duplicate_sha
    duplicate_set["candidate_set_id"] = f"finite-cluster-set-{duplicate_sha[:20]}"
    with pytest.raises(ValueError, match="duplicate candidate IDs"):
        create_selection_record(
            inventory, mode="ALL", selected_by="SYNTHETIC_TEST",
            rationale="Reject duplicate candidate identity.", selection_revision=2,
            candidate_set=duplicate_set, selected_candidate_id=candidate["candidate_id"],
            expected_candidate_set_sha256=duplicate_sha,
            candidate_set_path=f"structure_candidate_sets/{duplicate_set['candidate_set_id']}.json",
        )

    corrupt_set = deepcopy(candidate_set)
    corrupt_set["geometry_candidates"][0]["candidate_sha256"] = "f" * 64
    corrupt_body = {
        key: value for key, value in corrupt_set.items()
        if key not in {"candidate_set_id", "candidate_set_sha256"}
    }
    corrupt_sha = _sha256(corrupt_body)
    corrupt_set["candidate_set_sha256"] = corrupt_sha
    corrupt_set["candidate_set_id"] = f"finite-cluster-set-{corrupt_sha[:20]}"
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        create_selection_record(
            inventory, mode="ALL", selected_by="SYNTHETIC_TEST",
            rationale="Reject a tampered candidate fingerprint.", selection_revision=2,
            candidate_set=corrupt_set, selected_candidate_id=candidate["candidate_id"],
            expected_candidate_set_sha256=corrupt_sha,
            candidate_set_path=f"structure_candidate_sets/{corrupt_set['candidate_set_id']}.json",
        )

    not_selected = create_selection_record(
        inventory, mode="ALL", selected_by="SYNTHETIC_TEST",
        rationale="Record scope without choosing a geometry candidate.", selection_revision=2,
    )
    assert not_selected["candidate_selection_status"] == "NOT_SELECTED"
    historical = deepcopy(not_selected)
    historical.pop("candidate_selection_status")
    historical.pop("selected_target_id")
    historical["selection_sha256"] = canonical_sha256({
        key: value for key, value in historical.items() if key != "selection_sha256"
    })
    validate_selection_record(
        historical, inventory,
        current_manifest_sha256=inventory["provenance"]["manifest_sha256"],
    )
    assert "selected_candidate_id" not in historical
    assert "candidate_set_id" not in historical
    contradictory_legacy = deepcopy(historical)
    contradictory_legacy["selected_candidate_id"] = candidate["candidate_id"]
    contradictory_legacy["selection_sha256"] = canonical_sha256({
        key: value for key, value in contradictory_legacy.items()
        if key != "selection_sha256"
    })
    with pytest.raises(ValueError, match="candidate identity fields require candidate_selection_status"):
        validate_selection_record(
            contradictory_legacy, inventory,
            current_manifest_sha256=inventory["provenance"]["manifest_sha256"],
        )


def test_registry_exposes_verified_typed_scope_and_generic_unary_builder_operations():
    query = MODEL_PLUGIN_REGISTRY.query_operations(
        "FINITE_CLUSTER",
        elements=["Cu"],
        geometry="icosahedron",
        composition={"Cu": 13},
    )
    selected = [row["operation_id"] for row in query["selected"]]
    assert set(selected) == {
        "build_finite_metal_cluster",
        "build_selected_finite_cluster_candidate",
        "validate_selected_finite_cluster_candidate_readback",
    }

    planning_query = MODEL_PLUGIN_REGISTRY.query_operations("FINITE_CLUSTER")
    planning_builder = next(
        row for row in planning_query["selected"]
        if row["operation_id"] == "build_finite_metal_cluster"
    )
    assert planning_builder["query_scope_status"] == "COMPOSITION_UNRESOLVED_PLANNING_ONLY"
    assert planning_builder["query_execution_eligible"] is False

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
    assert "build_finite_metal_cluster" not in [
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
    assert row["query_scope_status"] == "COMPOSITION_MATCHED"
    assert row["query_execution_eligible"] is True

    mismatched_element = MODEL_PLUGIN_REGISTRY.query_operations(
        "FINITE_CLUSTER",
        elements=["Cu"],
        geometry="decahedron",
        composition={"Ni": 13},
    )
    assert "build_finite_metal_cluster" not in [
        item["operation_id"] for item in mismatched_element["selected"]
    ]

    result = MODEL_PLUGIN_REGISTRY.invoke(
        "build_finite_metal_cluster",
        {"shape": "decahedron", "element": "Ni", "p": 2, "q": 2, "r": 0,
         "lattice_constant_angstrom": 3.52,
         "vacuum_padding_per_side_angstrom": 10.0},
        output_dir=tmp_path,
    )
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert (tmp_path / "ase_finite_metal_cluster.extxyz").is_file()
    assert result["artifacts"]


def test_generic_builder_and_validator_descriptors_share_registered_receipt_contract():
    descriptors = MODEL_PLUGIN_REGISTRY.operation_descriptors("FINITE_CLUSTER")
    builder = next(
        row for row in descriptors if row.get("operation_id") == "build_finite_metal_cluster"
    )
    validator = next(
        row for row in descriptors
        if row.get("operation_id") == "validate_finite_metal_cluster_readback"
    )
    receipt = builder["validation_receipt_contract"]
    validation_output = validator["output_contract"][0]
    assert builder["output_contract"][0]["validator_operation_id"] == validator["operation_id"]
    assert builder["output_contract"][0]["validator_status"] == "VERIFIED"
    builder_inputs = {
        item["input_name"]: item for item in builder["input_contract"]
    }
    assert builder_inputs["geometry_candidate_set"]["required"] is False
    assert {
        "shape", "element", "lattice_constant_angstrom",
        "vacuum_padding_per_side_angstrom",
    }.issubset(builder_inputs)
    assert builder["composition_scope_policy"] == "UNARY_RUNTIME_COMPOSITION"
    assert builder["supported_elements"] == {"status": "VERIFIED", "elements": ["*"]}
    assert validator["composition_scope_policy"] == "UNARY_RUNTIME_COMPOSITION"
    assert receipt == {
        "operation_id": validator["operation_id"],
        "data_type": validation_output["data_type"],
        "format_id": validation_output["format_id"],
        "schema_version": validation_output["schema_version"],
    }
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
        original = read(record["path"], format="extxyz")
        symbols = original.get_chemical_symbols()
        positions = original.get_positions().copy()
        atom_ids = [str(value) for value in original.arrays["atom_id"].tolist()]
        pbc = [False, False, False]
        if corruption == "12_atoms":
            symbols, positions, atom_ids = symbols[:12], positions[:12], atom_ids[:12]
        elif corruption == "14_atoms":
            symbols.append("Cu")
            positions = np.vstack([positions, positions[1] + np.asarray([0.2, 0.0, 0.0])])
            atom_ids.append("Cu13:shell:13")
        elif corruption == "non_cu":
            symbols[5] = "Ni"
        elif corruption == "periodic":
            pbc = [True, True, True]
        modified = Atoms(symbols=symbols, positions=positions, cell=original.cell.array, pbc=pbc)
        modified.set_array("atom_id", np.asarray(atom_ids, dtype=str))
        modified.info.update(original.info)
        write(record["path"], modified, format="extxyz")
        payload = Path(record["path"]).read_bytes()
        record["sha256"] = hashlib.sha256(payload).hexdigest()
        record["size_bytes"] = len(payload)

    report = _validate(tmp_path, recipe, built, record)
    assert report["status"] == "FAIL", report
    if corruption == "sha":
        assert any(row["check_id"] == "builder_structure_sha256" and row["status"] == "FAIL" for row in report["checks"])
    elif corruption == "periodic":
        assert any(row["check_id"] == "isolated_nonperiodic_cluster" and row["status"] == "FAIL" for row in report["checks"])
    else:
        assert any(row["check_id"] == "exact_cu13_composition" and row["status"] == "FAIL" for row in report["checks"])


@pytest.mark.parametrize(
    "mutation",
    ["missing_distance_ref", "unsupported_shape", "missing_run", "missing_selection", "run_mismatch", "wrong_candidate"],
)
def test_builder_fails_closed_on_incomplete_or_out_of_scope_inputs(
    tmp_path: Path, mutation: str
):
    recipe = _recipe()
    if mutation == "missing_distance_ref":
        recipe["source_evidence_refs"] = recipe["source_evidence_refs"][:-1]
    elif mutation == "unsupported_shape":
        recipe["construction_parameters"]["geometry"] = "decahedron"
    elif mutation == "missing_run":
        recipe.pop("project_run_binding")
    elif mutation == "missing_selection":
        recipe["project_run_binding"].pop("selection")
    elif mutation == "run_mismatch":
        recipe["project_run_binding"]["inventory"]["project_run_id"] = "SYNTHETIC_TEST-other-run"
    elif mutation == "wrong_candidate":
        recipe["selected_candidate_id"] = "finite-cluster-" + "f" * 20

    result = build_finite_metal_cluster(
        recipe, output_path=tmp_path / "blocked.extxyz"
    )
    assert result["status"] == "NEEDS_DECISION"
    assert not (tmp_path / "blocked.extxyz").exists()


def test_independent_validator_blocks_missing_distance_evidence(tmp_path: Path):
    recipe, built, _ = _build(tmp_path)
    request = deepcopy(recipe)
    request["source_evidence_refs"] = request["source_evidence_refs"][:-1]
    request["output_record"] = built["output_record"]
    report = MODEL_PLUGIN_REGISTRY.invoke(
        "validate_finite_cluster_build_readback",
        request,
        output_dir=tmp_path / "blocked-report",
    )
    assert report["status"] == "BLOCKED"
    assert any("EvidenceRef" in row["message"] for row in report["blockers"])
