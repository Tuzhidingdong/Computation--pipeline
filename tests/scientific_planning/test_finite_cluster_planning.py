from __future__ import annotations

from copy import deepcopy
import json

import pytest

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.finite_cluster_planning import (
    build_finite_cluster_planning_context,
)
from pipeline_contracts.scientific_planning.structure_inventory import create_selection_record


DOCX_SHA = "a" * 64
MANIFEST_SHA = "b" * 64
PROFILE_SHA = "c" * 64
FORMULA_EVIDENCE = {
    "evidence_id": "SYNTHETIC_TEST-cluster-formula",
    "source_type": "document",
    "source_uri": "SYNTHETIC_TEST-intake.toml",
    "source_sha256": DOCX_SHA,
    "locator": {"kind": "line", "value": "systems.Cu-20.cluster.formula:4"},
    "scope": "SYNTHETIC_TEST ONLY",
}


def _semantic_context(*, target_evidence=None, target_family="FINITE_CLUSTER"):
    target_evidence = deepcopy(target_evidence or FORMULA_EVIDENCE)
    inventory = {
        "schema_version": "structure-inventory/v1",
        "project_id": "SYNTHETIC_TEST-project",
        "project_run_id": "SYNTHETIC_TEST-run",
        "provenance": {
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": DOCX_SHA,
            "project_profile_sha256": PROFILE_SHA,
            "task1_planning_input_sha256": "d" * 64,
        },
        "target_count": 1,
        "targets": [{
            "target_id": "SYNTHETIC_TEST-cu13-component",
            "name": "Cu-20 cluster component",
            "role": "finite-cluster component",
            "model_family": target_family,
            "composition": {"Cu": 13},
            "atom_count": 13,
            "parameters": {},
            "source_evidence_ids": [target_evidence["evidence_id"]],
            "source_evidence_refs": [target_evidence],
            "source_records": [],
            "conflicts": [],
            "evidence_status": "VERIFIED",
            "status": "MISSING_PARAMETERS",
            "blocking_reasons": [],
        }],
    }
    inventory["inventory_sha256"] = canonical_sha256(inventory)
    selection = create_selection_record(
        inventory,
        mode="ALL",
        selected_by="SYNTHETIC_TEST owner",
        rationale="SYNTHETIC_TEST one selected finite-cluster component",
        selection_revision=1,
    )
    return {
        "structure_inventory": inventory,
        "structure_selection": selection,
        "project_id": inventory["project_id"],
        "project_run_id": inventory["project_run_id"],
    }


def _planning_input(*, evidence=FORMULA_EVIDENCE, field="systems.Cu-20.cluster.formula",
                    value="Cu13", status="user_confirmed"):
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "SYNTHETIC_TEST-project",
            "project_run_id": "SYNTHETIC_TEST-run",
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": DOCX_SHA,
        },
        "systems": [],
        "model_requirements": [{
            "record_kind": "field_claim",
            "source_manifest_path": "claims[4]",
            "raw_value": value,
            "claim_status": status,
            "evidence_ids": [evidence["evidence_id"]],
            "source_field": field,
            "raw_claim": {
                "claim_id": "SYNTHETIC_TEST-explicit-cluster-formula",
                "field": field,
                "value": value,
                "status": status,
                "evidence_ids": [evidence["evidence_id"]],
            },
        }],
        "evidence_refs": [deepcopy(evidence)],
    }


def test_selected_cluster_formula_generates_unselected_ase_candidate_sidecar():
    pytest.importorskip("pymatgen")
    pytest.importorskip("ase")
    result = build_finite_cluster_planning_context(
        _planning_input(),
        _semantic_context(),
    )

    assert result["status"] == "CANDIDATES_READY_SHAPE_UNRESOLVED"
    composition = result["composition_record"]
    assert composition["status"] == "PARSED"
    assert composition["scope"] == "cluster"
    assert composition["normalized_composition"] == {"Cu": 13}
    candidate_set = result["candidate_set"]
    assert candidate_set["schema_version"] == "finite_cluster_candidate_set/1.0.0"
    assert candidate_set["composition"] == {"Cu": 13}
    assert candidate_set["requested_atom_count"] == 13
    assert candidate_set["shape_resolution"]["selected_candidate_ids"] == []
    assert candidate_set["scientific_approval"] is False
    assert all(row["actual_atom_count"] == 13 for row in candidate_set["geometry_candidates"])
    assert result["handoff"]["candidate_space_sidecar_ref"]["semantic_role"] == (
        "FINITE_CLUSTER_GEOMETRY_CANDIDATES"
    )
    assert result["handoff"]["model_recipe_dag_input"]["selected_candidate_ids"] == []
    assert result["lattice_reference_result"]["status"] == "PENDING"
    assert result["lattice_reference_input"] is None
    assert result["scientific_approval"] is False


def test_explicit_lattice_structure_uses_offline_resolver_and_binds_its_source():
    pytest.importorskip("pymatgen")
    pytest.importorskip("ase")
    lattice_evidence = {
        **deepcopy(FORMULA_EVIDENCE),
        "evidence_id": "SYNTHETIC_TEST-lattice-structure",
        "source_sha256": "e" * 64,
        "locator": {"kind": "line", "value": "systems.Cu-20.cluster.lattice_structure:6"},
    }
    semantic_context = _semantic_context()
    target = semantic_context["structure_inventory"]["targets"][0]
    target["source_evidence_ids"].append(lattice_evidence["evidence_id"])
    target["source_evidence_refs"].append(deepcopy(lattice_evidence))
    inventory = semantic_context["structure_inventory"]
    inventory.pop("inventory_sha256", None)
    inventory["inventory_sha256"] = canonical_sha256(inventory)
    semantic_context["structure_selection"] = create_selection_record(
        inventory,
        mode="ALL",
        selected_by="SYNTHETIC_TEST owner",
        rationale="SYNTHETIC_TEST retain formula and lattice context evidence",
        selection_revision=2,
    )

    planning_input = _planning_input()
    planning_input["evidence_refs"].append(deepcopy(lattice_evidence))
    planning_input["model_requirements"].append({
        "record_kind": "field_claim",
        "source_manifest_path": "claims[6]",
        "raw_value": "fcc",
        "claim_status": "user_confirmed",
        "evidence_ids": [lattice_evidence["evidence_id"]],
        "source_field": "systems.Cu-20.cluster.lattice_structure",
        "raw_claim": {
            "claim_id": "SYNTHETIC_TEST-explicit-lattice-structure",
            "field": "systems.Cu-20.cluster.lattice_structure",
            "value": "fcc",
            "status": "user_confirmed",
            "evidence_ids": [lattice_evidence["evidence_id"]],
        },
    })

    result = build_finite_cluster_planning_context(planning_input, semantic_context)

    assert result["lattice_reference_result"]["status"] == "RESOLVED"
    selected = result["lattice_reference_result"]["selected_reference"]
    assert selected["source_type"] == "ASE_REFERENCE_STATE_DEFAULT"
    assert selected["crystal_structure"] == "fcc"
    assert selected["lattice_constant_angstrom"] > 0
    assert result["lattice_reference_input"]["value_angstrom"] == selected["lattice_constant_angstrom"]
    lattice_source = result["lattice_reference_input"]["evidence_ref"]
    assert lattice_source["source_sha256"] == selected["source"]["source_sha256"]
    assert lattice_source["locator"]["value"] == selected["source"]["record_id"]
    assert any(
        item["evidence_id"] == lattice_source["evidence_id"]
        for item in result["candidate_set"]["source_evidence_refs"]
    )
    assert result["candidate_set"]["scientific_approval"] is False


def test_candidate_geometry_sidecar_is_written_immutably_with_engine_sha(tmp_path):
    pytest.importorskip("pymatgen")
    pytest.importorskip("ase")
    from pipeline_contracts.scientific_planning.planning_orchestrator import (
        _persist_finite_cluster_candidate_set,
    )

    planning = build_finite_cluster_planning_context(
        _planning_input(),
        _semantic_context(),
    )
    candidate_set = planning["candidate_set"]
    assert candidate_set is not None

    persisted, sidecar_ref = _persist_finite_cluster_candidate_set(
        tmp_path,
        {
            "status": planning["status"],
            "candidate_set": candidate_set,
            "candidate_selection": "NOT_SELECTED",
            "scientific_approval": False,
        },
    )

    sidecar_path = tmp_path / "candidate_sets" / (
        f"{candidate_set['candidate_set_id']}-{candidate_set['candidate_set_sha256']}.json"
    )
    assert sidecar_path.is_file()
    assert json.loads(sidecar_path.read_text(encoding="utf-8")) == candidate_set
    assert sidecar_ref["semantic_role"] == "FINITE_CLUSTER_GEOMETRY_CANDIDATES"
    assert sidecar_ref["candidate_set_sha256"] == candidate_set["candidate_set_sha256"]
    assert sidecar_ref["artifact_sha256"] == canonical_sha256(candidate_set)
    assert sidecar_ref["selection_status"] == "NOT_SELECTED"
    assert sidecar_ref["scientific_approval"] is False
    assert persisted["candidate_set_sidecar_path"] == str(sidecar_path)

    # Replaying the same content must resolve to the same immutable address.
    replay, replay_ref = _persist_finite_cluster_candidate_set(
        tmp_path,
        {"candidate_set": candidate_set, "candidate_selection": "NOT_SELECTED"},
    )
    assert replay_ref == sidecar_ref
    assert replay["candidate_set_sidecar_path"] == str(sidecar_path)


def test_support_or_complete_model_formula_cannot_drive_cluster_candidates():
    for field in (
        "systems.Cu-20.support.formula",
        "systems.Cu-20.complete_model.formula",
    ):
        result = build_finite_cluster_planning_context(
            _planning_input(field=field),
            _semantic_context(),
        )
        assert result["status"] == "PENDING_SOURCE_COMPOSITION"
        assert result["candidate_set"] is None
        assert "No explicit" in result["blockers"][0]


def test_profile_or_unconfirmed_formula_claim_cannot_drive_cluster_candidates():
    profile_evidence = {
        **deepcopy(FORMULA_EVIDENCE),
        "source_type": "project_profile",
    }
    result = build_finite_cluster_planning_context(
        _planning_input(evidence=profile_evidence),
        _semantic_context(target_evidence=profile_evidence),
    )
    assert result["status"] == "PENDING_SOURCE_COMPOSITION"
    assert result["candidate_set"] is None

    result = build_finite_cluster_planning_context(
        _planning_input(status="pending"),
        _semantic_context(),
    )
    assert result["status"] == "PENDING_SOURCE_COMPOSITION"
    assert result["candidate_set"] is None


def test_formula_claim_not_attached_to_selected_target_evidence_is_not_used():
    other_evidence = {
        **deepcopy(FORMULA_EVIDENCE),
        "evidence_id": "SYNTHETIC_TEST-other-component-evidence",
        "source_sha256": "e" * 64,
    }
    result = build_finite_cluster_planning_context(
        _planning_input(evidence=other_evidence),
        _semantic_context(target_evidence=FORMULA_EVIDENCE),
    )
    assert result["status"] == "PENDING_SOURCE_COMPOSITION"
    assert result["candidate_set"] is None


def test_multiple_confirmed_component_formula_claims_are_not_silently_resolved():
    planning_input = _planning_input()
    planning_input["model_requirements"].append({
        "record_kind": "field_claim",
        "source_manifest_path": "claims[5]",
        "raw_value": "Cu12Sn",
        "claim_status": "USER_CONFIRMED",
        "evidence_ids": [FORMULA_EVIDENCE["evidence_id"]],
        "source_field": "systems.Cu-20.cluster.formula",
        "raw_claim": {
            "claim_id": "SYNTHETIC_TEST-conflicting-formula",
            "field": "systems.Cu-20.cluster.formula",
            "value": "Cu12Sn",
            "status": "USER_CONFIRMED",
            "evidence_ids": [FORMULA_EVIDENCE["evidence_id"]],
        },
    })
    result = build_finite_cluster_planning_context(
        planning_input,
        _semantic_context(),
    )
    assert result["status"] == "PENDING_SOURCE_COMPOSITION"
    assert result["candidate_set"] is None
    assert any("Multiple confirmed" in item for item in result["blockers"])


def test_missing_pymatgen_or_ase_becomes_a_local_pending_result_not_a_planner_crash(monkeypatch):
    pytest.importorskip("pymatgen")
    from pipeline_contracts.scientific_planning import finite_cluster_planning as adapter

    def unavailable(*args, **kwargs):
        raise ImportError("SYNTHETIC_TEST optional dependency unavailable")

    monkeypatch.setattr(adapter, "enumerate_ase_cluster_candidates", unavailable)
    result = adapter.build_finite_cluster_planning_context(
        _planning_input(),
        _semantic_context(),
    )
    assert result["status"] == "CANDIDATE_ENUMERATION_UNAVAILABLE"
    assert result["candidate_set"] is None
    assert result["scientific_approval"] is False
