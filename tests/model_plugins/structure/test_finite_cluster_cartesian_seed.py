from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from ase.io import read

from pipeline_contracts.model_plugins.structure.finite_cluster_cartesian_seed import (
    build_source_backed_cartesian_cluster,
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
        raise AssertionError("tampered coordinate bytes must fail closed")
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
    atoms = read(path, format="extxyz")
    assert atoms.get_chemical_symbols() == request["elements"]
    assert atoms.pbc.tolist() == [False, False, False]
    assert np.isfinite(atoms.get_positions()).all()
    refs = result["provenance"]["source_evidence_refs"]
    assert refs[0]["locator"]["value"] == unicode_locator
    assert refs == request["source_evidence_refs"]
