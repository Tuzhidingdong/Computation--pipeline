from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.finite_cluster_planning import (
    build_finite_cluster_planning_context,
)
from pipeline_contracts.scientific_planning.structure_inventory import create_selection_record
from pipeline_contracts.scientific_planning.model_recipe_planner import plan_model_recipe_from_context
from pipeline_contracts.scientific_planning.model_recipe_dag import validate_model_recipe_dag
from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.model_plugins.structure import structure_operation_descriptors


DOCX_SHA = "a" * 64
MANIFEST_SHA = "b" * 64
PROJECT_PROFILE = {
    "project_id": "SYNTHETIC_TEST-project",
    "systems": {},
    "scientific_planning": {
        "intent": {"research_question": "SYNTHETIC_TEST isolated finite-cluster component planning"}
    },
}
PROFILE_SHA = canonical_sha256(PROJECT_PROFILE)
FORMULA_EVIDENCE = {
    "evidence_id": "SYNTHETIC_TEST-cluster-formula",
    "source_type": "document",
    "source_uri": "SYNTHETIC_TEST-intake.toml",
    "source_sha256": DOCX_SHA,
    "locator": {"kind": "line", "value": "systems.Cu-20.cluster.formula:4"},
    "scope": "SYNTHETIC_TEST ONLY",
}


def _owner_decision(subject, selected_value, *, project_id, project_run_id, target_id, suffix):
    """A same-Run, target-bound synthetic Owner DecisionRecord for planner fixtures.

    This is a test-fixture approval for a synthetic project only: it carries the
    exact binding, Owner identity/authority and SHA-256 approval receipt the
    production Owner gate requires. It never changes the scientific status of
    generated geometry or selects a geometry candidate.
    """
    decision_id = f"SYNTHETIC_TEST-owner-decision-{suffix}"
    return {
        "decision_id": decision_id,
        "subject": subject,
        "selection_mode": "A_EVIDENCE_OR_APPROVED_FACT",
        "status": "APPROVED_BY_USER",
        "selected_value": deepcopy(selected_value),
        "source_evidence_refs": [],
        "policy_ref": None,
        "applicable_scope": target_id,
        "candidates": [{
            "candidate_id": f"{suffix}-approved",
            "value": deepcopy(selected_value),
            "compatibility_status": "EVIDENCE_BACKED",
        }],
        "excluded_candidates": [],
        "assumptions": ["SYNTHETIC_TEST fixture approval; not a real scientific approval."],
        "uncertainties": [],
        "requires_user_approval": False,
        "project_id": project_id,
        "project_run_id": project_run_id,
        "target_id": target_id,
        "owner_identity": "SYNTHETIC_TEST owner",
        "owner_authority": "PROJECT_OWNER",
        "approval_ref": {
            "object_type": "LifecycleOwnerDecisionRecord",
            "object_id": decision_id,
            "schema_version": "1.0.0",
            "sha256": sha256(f"{subject}|{suffix}".encode("utf-8")).hexdigest(),
        },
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
            "project_profile_source": "Manifest.profile_overlay.values",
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
        "project_profile": deepcopy(PROJECT_PROFILE),
        "profile_sha256": PROFILE_SHA,
        "profile_source": "Manifest.profile_overlay.values",
        "profile_path": None,
        "scope_status": "VALID",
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
        "source_sha256": DOCX_SHA,
        "locator": {"kind": "record", "value": "line=6;field=systems.Cu-20.cluster.lattice_structure"},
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


def test_owner_intake_cu13_reaches_component_plan_candidate_pool_and_model_recipe_dag():
    pytest.importorskip("pymatgen")
    pytest.importorskip("ase")

    formula_evidence = {
        **deepcopy(FORMULA_EVIDENCE),
        "source_type": "owner_intake",
        "evidence_id": "SYNTHETIC_TEST-owner-intake-cluster-formula",
        "source_uri": "SYNTHETIC_TEST-intake.toml",
        "locator": {"kind": "record", "value": "line=17;field=systems.Cu-20.cluster.formula"},
        "scope": "SYNTHETIC_TEST owner intake formula; not a scientific approval",
    }
    family_evidence = {
        **deepcopy(FORMULA_EVIDENCE),
        "source_type": "owner_intake",
        "evidence_id": "SYNTHETIC_TEST-owner-intake-model-family",
        "source_uri": "SYNTHETIC_TEST-intake.toml",
        "source_sha256": DOCX_SHA,
        "locator": {"kind": "record", "value": "line=28;field=model_recipe.model_type"},
        "scope": "SYNTHETIC_TEST owner-confirmed model family",
    }
    planning_input = {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "SYNTHETIC_TEST-project",
            "project_run_id": "SYNTHETIC_TEST-run",
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": None,
            "source_document_sha256": DOCX_SHA,
            "source_type": "owner_intake",
        },
        "provenance": {
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": None,
            "source_document_sha256": DOCX_SHA,
            "source_type": "owner_intake",
        },
        "scientific_goals": [{
            "record_kind": "field_claim",
            "field_path": "scientific_goals.scientific_role",
            "value": "SYNTHETIC_TEST isolated Cu13 cluster component",
            "claim_status": "USER_CONFIRMED",
            "evidence_ids": [family_evidence["evidence_id"]],
        }],
        "systems": [],
        "task_intents": [],
        "model_requirements": [
            {
                "record_kind": "field_claim",
                "source_manifest_path": "claims[1]",
                "raw_value": "FINITE_CLUSTER",
                "claim_status": "USER_CONFIRMED",
                "evidence_ids": [family_evidence["evidence_id"]],
                "source_field": "model_recipe.model_type",
                "raw_claim": {
                    "claim_id": "SYNTHETIC_TEST-family-claim",
                    "field": "model_recipe.model_type",
                    "value": "FINITE_CLUSTER",
                    "status": "USER_CONFIRMED",
                    "evidence_ids": [family_evidence["evidence_id"]],
                },
            },
            {
                "record_kind": "field_claim",
                "source_manifest_path": "claims[2]",
                "raw_value": "Cu13",
                "claim_status": "requires_confirmation",
                "evidence_ids": [formula_evidence["evidence_id"]],
                "source_field": "systems.Cu-20.cluster.formula",
                "raw_claim": {
                    "claim_id": "SYNTHETIC_TEST-explicit-cluster-formula",
                    "field": "systems.Cu-20.cluster.formula",
                    "value": "Cu13",
                    "status": "requires_confirmation",
                    "evidence_ids": [formula_evidence["evidence_id"]],
                },
            },
        ],
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": [deepcopy(formula_evidence), deepcopy(family_evidence)],
        "unresolved_or_unmapped": [],
    }

    semantic_context = _semantic_context()
    inventory = semantic_context["structure_inventory"]
    target = inventory["targets"][0]
    target["model_family"] = "FINITE_CLUSTER"
    target["name"] = "SYNTHETIC_TEST Cu13 finite-cluster component"
    target["role"] = "isolated finite-cluster component"
    target["composition"] = {"Cu": 13}
    target["source_evidence_ids"] = [
        formula_evidence["evidence_id"],
        family_evidence["evidence_id"],
    ]
    target["source_evidence_refs"] = [
        deepcopy(formula_evidence),
        deepcopy(family_evidence),
    ]
    inventory["provenance"]["source_type"] = "owner_intake"
    inventory["provenance"]["source_document_sha256"] = DOCX_SHA
    inventory["provenance"]["frozen_docx_sha256"] = None
    inventory.pop("inventory_sha256", None)
    inventory["inventory_sha256"] = canonical_sha256(inventory)
    semantic_context["structure_selection"] = create_selection_record(
        inventory,
        mode="ALL",
        selected_by="SYNTHETIC_TEST owner",
        rationale="SYNTHETIC_TEST explicitly selects the isolated cluster component",
        selection_revision=2,
    )

    provider_output = {
        "component_roles": [{
            "role": "SYNTHETIC_TEST cluster component",
            "description": "Source-scoped finite-cluster component; no support or atom topology inferred.",
            "evidence_ids": [formula_evidence["evidence_id"]],
        }],
        "topology_intent": None,
        "topology_evidence_ids": [],
        "allowed_operation_intents": ["build_finite_metal_cluster"],
        "candidate_requests": [],
        "constraints": [],
        "uncertainty_slots": [],
        "decision_record_refs": [],
    }

    target_id = target["target_id"]
    owner_mode_decision = _owner_decision(
        "model_recipe.construction_mode",
        "OWNER_APPROVED_BUILDER_GENERATION",
        project_id=planning_input["project"]["project_id"],
        project_run_id=planning_input["project"]["project_run_id"],
        target_id=target_id,
        suffix="cu13-construction-mode",
    )
    result = plan_model_recipe_from_context(
        planning_input,
        approved_decisions=[owner_mode_decision],
        target_id=target_id,
        semantic_context=semantic_context,
        semantic_transport=lambda request: deepcopy(provider_output),
    )

    diagnostic = {
        "status": result.get("status"),
        "recipe_schema": (result.get("model_recipe") or {}).get("schema_version"),
        "recipe_status": (result.get("model_recipe") or {}).get("status"),
        "construction_steps": (result.get("model_recipe") or {}).get("construction_steps"),
        "component_plan_present": isinstance(result.get("component_plan"), Mapping),
        "component_plan_status": result.get("component_plan_status"),
        "component_plan_blockers": (result.get("component_plan_result") or {}).get("blockers"),
        "candidate_pipeline_status": (result.get("candidate_pipeline_result") or {}).get("status"),
        "candidate_pipeline_blockers": (result.get("candidate_pipeline_result") or {}).get("blockers"),
        "candidate_composition_status": (
            ((result.get("candidate_pipeline_result") or {}).get("composition_record") or {}).get("status")
        ),
        "candidate_set_status": (
            ((result.get("candidate_pipeline_result") or {}).get("candidate_set") or {}).get("status")
        ),
        "evidence_gaps": [
            (item.get("code"), item.get("field_path"), item.get("message"))
            for item in result.get("evidence_gaps", [])
        ],
        "implementation_gaps": result.get("implementation_gaps"),
    }
    assert result["status"] == "PLANNABLE_WITH_UNRESOLVED_CANDIDATES", json.dumps(
        diagnostic, ensure_ascii=False, sort_keys=True, default=str
    )
    assert result["candidate_pipeline_result"]["status"] == "CANDIDATES_READY_SHAPE_UNRESOLVED"
    candidate_set = result["candidate_pipeline_result"]["candidate_set"]
    assert candidate_set["composition"] == {"Cu": 13}
    assert candidate_set["requested_atom_count"] == 13
    assert candidate_set["shape_resolution"]["selected_candidate_ids"] == []
    assert candidate_set["scientific_approval"] is False

    recipe = result["model_recipe"]
    validate_object(recipe, "ModelRecipe")
    assert recipe["schema_version"] == "1.1.0"
    assert recipe["status"] == "DRAFT"
    assert recipe["composition"] == {"Cu": 13}
    assert recipe["topology"] is None
    assert recipe["validation_contract"]["composition_evidence_status"] == "EXPLICIT_SOURCE_LITERAL_UNCONFIRMED"
    assert recipe["validation_contract"]["support_assembly_status"] == "PENDING_SOURCE_BACKED_SUPPORT_FRAGMENT_RECORDS"
    assert recipe["validation_contract"]["candidate_selection_status"] == "NOT_SELECTED"
    assert [step["step_id"] for step in recipe["construction_steps"]] == [
        "enumerate-finite-cluster-candidates",
        "build-finite-cluster",
    ]
    assert all(step["execution_status"] == "PLANNABLE_ONLY" for step in recipe["construction_steps"])
    enum_step, build_step = recipe["construction_steps"]
    assert enum_step["input_bindings"][0]["source_ref"] == formula_evidence["evidence_id"]
    assert build_step["input_bindings"][0]["source_ref"] == (
        "enumerate-finite-cluster-candidates.geometry_candidate_set"
    )
    assert build_step["parameters"]["element"] == "Cu"
    assert build_step["parameters"]["vacuum_padding_per_side_angstrom"] == 15
    default_row = next(
        row for row in build_step["parameter_sources"]
        if row["parameter_path"] == "vacuum_padding_per_side_angstrom"
    )
    assert default_row["source_kind"] == "OPERATION_DEFAULT"
    assert default_row["operation_descriptor_version"] == "1.0.2"
    assert build_step["operation_descriptor_ref"]["descriptor_version"] == "1.0.2"
    assert result["candidate_pipeline_result"]["selected_candidate_ids"] == []
    assert result["candidate_pipeline_result"]["execution_status"] == "NOT_EXECUTED"
    descriptors = structure_operation_descriptors("FINITE_CLUSTER")
    validate_model_recipe_dag(recipe, capability_descriptors=descriptors)
    assert recipe["validation_contract"]["scientific_approval"] is False



@pytest.mark.parametrize(
    ("formula", "shape", "geometry_family"),
    [
        ("Ag13", "icosahedron", "icosahedron"),
        ("Ni13", "cuboctahedron", "cuboctahedron"),
    ],
)
def test_project_neutral_owner_intake_finite_cluster_fixtures_reach_modelrecipe_dag(
    formula, shape, geometry_family
):
    """Exercise distinct elements and geometry families through the real Planner route."""
    pytest.importorskip("pymatgen")
    pytest.importorskip("ase")

    element = "".join(character for character in formula if character.isalpha())
    atom_count = int("".join(character for character in formula if character.isdigit()))
    formula_evidence = {
        **deepcopy(FORMULA_EVIDENCE),
        "source_type": "owner_intake",
        "evidence_id": f"SYNTHETIC_TEST-owner-intake-{element.lower()}-formula",
        "source_uri": "SYNTHETIC_TEST-generic-intake.toml",
        "locator": {"kind": "record", "value": f"cluster.formula:{element}"},
        "scope": "SYNTHETIC_TEST generic cluster formula; not a scientific approval",
    }
    family_evidence = {
        **deepcopy(FORMULA_EVIDENCE),
        "source_type": "owner_intake",
        "evidence_id": f"SYNTHETIC_TEST-owner-intake-{element.lower()}-family",
        "source_uri": "SYNTHETIC_TEST-generic-intake.toml",
        "locator": {"kind": "record", "value": "model_recipe.model_type"},
        "scope": "SYNTHETIC_TEST owner-confirmed model family",
    }
    shape_evidence = {
        **deepcopy(FORMULA_EVIDENCE),
        "source_type": "owner_intake",
        "evidence_id": f"SYNTHETIC_TEST-owner-intake-{element.lower()}-shape",
        "source_uri": "SYNTHETIC_TEST-generic-intake.toml",
        "locator": {"kind": "record", "value": f"cluster.shape:{shape}"},
        "scope": "SYNTHETIC_TEST explicit shape constraint; not candidate selection",
    }
    formula_field = "systems.synthetic_cluster.cluster.formula"
    shape_field = "systems.synthetic_cluster.cluster.shape"

    def claim(field, value, status, evidence, index):
        return {
            "record_kind": "field_claim",
            "source_manifest_path": f"claims[{index}]",
            "raw_value": value,
            "claim_status": status,
            "evidence_ids": [evidence["evidence_id"]],
            "source_field": field,
            "raw_claim": {
                "claim_id": f"SYNTHETIC_TEST-{element}-{field.rsplit('.', 1)[-1]}",
                "field": field,
                "value": value,
                "status": status,
                "evidence_ids": [evidence["evidence_id"]],
            },
        }

    evidence_refs = [
        deepcopy(formula_evidence),
        deepcopy(family_evidence),
        deepcopy(shape_evidence),
    ]
    planning_input = {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "SYNTHETIC_TEST-project",
            "project_run_id": f"SYNTHETIC_TEST-{element.lower()}-run",
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": None,
            "source_document_sha256": DOCX_SHA,
            "source_type": "owner_intake",
        },
        "provenance": {
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": None,
            "source_document_sha256": DOCX_SHA,
            "source_type": "owner_intake",
        },
        "scientific_goals": [{
            "record_kind": "field_claim",
            "field_path": "scientific_goals.scientific_role",
            "value": f"SYNTHETIC_TEST isolated {formula} component",
            "claim_status": "USER_CONFIRMED",
            "evidence_ids": [family_evidence["evidence_id"]],
        }],
        "systems": [],
        "task_intents": [],
        "model_requirements": [
            claim("model_recipe.model_type", "FINITE_CLUSTER", "USER_CONFIRMED", family_evidence, 1),
            claim(formula_field, formula, "requires_confirmation", formula_evidence, 2),
            claim(shape_field, shape, "requires_confirmation", shape_evidence, 3),
        ],
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": evidence_refs,
        "unresolved_or_unmapped": [],
    }

    semantic_context = _semantic_context(target_evidence=formula_evidence)
    inventory = semantic_context["structure_inventory"]
    target = inventory["targets"][0]
    target.update({
        "target_id": f"SYNTHETIC_TEST-{element.lower()}-component",
        "name": f"SYNTHETIC_TEST {element}{atom_count} finite-cluster component",
        "role": "isolated finite-cluster component",
        "model_family": "FINITE_CLUSTER",
        "composition": {element: atom_count},
        "atom_count": atom_count,
        "source_evidence_ids": [item["evidence_id"] for item in evidence_refs],
        "source_evidence_refs": deepcopy(evidence_refs),
    })
    inventory["project_run_id"] = planning_input["project"]["project_run_id"]
    inventory["provenance"]["source_type"] = "owner_intake"
    inventory["provenance"]["source_document_sha256"] = DOCX_SHA
    inventory["provenance"]["frozen_docx_sha256"] = None
    inventory.pop("inventory_sha256", None)
    inventory["inventory_sha256"] = canonical_sha256(inventory)
    semantic_context["project_run_id"] = inventory["project_run_id"]
    semantic_context["structure_selection"] = create_selection_record(
        inventory,
        mode="ALL",
        selected_by="SYNTHETIC_TEST owner",
        rationale=f"SYNTHETIC_TEST explicitly selects the isolated {element} cluster component",
        selection_revision=2,
    )

    provider_output = {
        "component_roles": [{
            "role": "SYNTHETIC_TEST cluster component",
            "description": "Source-scoped finite-cluster component; no support or atom topology inferred.",
            "evidence_ids": [formula_evidence["evidence_id"]],
        }],
        "topology_intent": None,
        "topology_evidence_ids": [],
        "allowed_operation_intents": ["build_finite_metal_cluster"],
        "candidate_requests": [],
        "constraints": [],
        "uncertainty_slots": [],
        "decision_record_refs": [],
    }

    target_id = target["target_id"]
    owner_mode_decision = _owner_decision(
        "model_recipe.construction_mode",
        "OWNER_APPROVED_BUILDER_GENERATION",
        project_id=planning_input["project"]["project_id"],
        project_run_id=planning_input["project"]["project_run_id"],
        target_id=target_id,
        suffix=f"{element.lower()}-construction-mode",
    )
    result = plan_model_recipe_from_context(
        planning_input,
        approved_decisions=[owner_mode_decision],
        target_id=target_id,
        semantic_context=semantic_context,
        semantic_transport=lambda request: deepcopy(provider_output),
    )
    assert result["status"] == "PLANNABLE_WITH_UNRESOLVED_CANDIDATES"
    assert result["candidate_pipeline_result"]["status"] == "CANDIDATES_READY_SHAPE_CONSTRAINED"
    candidate_set = result["candidate_pipeline_result"]["candidate_set"]
    assert candidate_set["formula"] == formula
    assert candidate_set["composition"] == {element: atom_count}
    assert candidate_set["requested_atom_count"] == atom_count
    assert candidate_set["shape_resolution"]["explicit_shape"] == geometry_family
    assert candidate_set["shape_resolution"]["selected_candidate_ids"] == []
    assert candidate_set["scientific_approval"] is False
    assert candidate_set["geometry_candidates"]
    assert {row["geometry_family"] for row in candidate_set["geometry_candidates"]} == {geometry_family}
    assert all(
        row["actual_atom_count"] == atom_count
        and row["composition"] == {element: atom_count}
        for row in candidate_set["geometry_candidates"]
    )
    assert result["candidate_pipeline_result"]["selected_candidate_ids"] == []
    assert result["candidate_pipeline_result"]["execution_status"] == "NOT_EXECUTED"

    recipe = result["model_recipe"]
    validate_object(recipe, "ModelRecipe")
    assert recipe["schema_version"] == "1.1.0"
    assert recipe["status"] == "DRAFT"
    assert recipe["composition"] == {element: atom_count}
    assert recipe["topology"] is None
    assert recipe["validation_contract"]["support_assembly_status"] == (
        "PENDING_SOURCE_BACKED_SUPPORT_FRAGMENT_RECORDS"
    )
    assert recipe["validation_contract"]["candidate_selection_status"] == "NOT_SELECTED"
    assert [step["step_id"] for step in recipe["construction_steps"]] == [
        "enumerate-finite-cluster-candidates",
        "build-finite-cluster",
    ]
    assert all(step["execution_status"] == "PLANNABLE_ONLY" for step in recipe["construction_steps"])
    enum_step, build_step = recipe["construction_steps"]
    assert enum_step["input_bindings"][0]["source_ref"] == formula_evidence["evidence_id"]
    assert build_step["input_bindings"][0]["source_ref"] == (
        "enumerate-finite-cluster-candidates.geometry_candidate_set"
    )
    assert build_step["parameters"]["element"] == element
    assert build_step["parameters"]["vacuum_padding_per_side_angstrom"] == 15
    default_row = next(
        row for row in build_step["parameter_sources"]
        if row["parameter_path"] == "vacuum_padding_per_side_angstrom"
    )
    assert default_row["source_kind"] == "OPERATION_DEFAULT"
    assert default_row["operation_descriptor_version"] == "1.0.2"
    assert build_step["operation_descriptor_ref"]["descriptor_version"] == "1.0.2"
    descriptors = structure_operation_descriptors("FINITE_CLUSTER")
    validate_model_recipe_dag(recipe, capability_descriptors=descriptors)
    assert recipe["validation_contract"]["scientific_approval"] is False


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



def test_owner_intake_cu13_partial_component_plan_without_semantic_provider(monkeypatch):
    pytest.importorskip("pymatgen")
    for key in (
        "PIPELINE_SEMANTIC_LLM_ENDPOINT",
        "PIPELINE_SEMANTIC_LLM_MODEL",
        "PIPELINE_SEMANTIC_LLM_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    def owner_ref(evidence_id, locator):
        return {
            **deepcopy(FORMULA_EVIDENCE),
            "evidence_id": evidence_id,
            "source_type": "owner_intake",
            "source_uri": "SYNTHETIC_TEST-owner-intake.toml",
            "locator": {"kind": "record", "value": locator},
            "scope": "SYNTHETIC_TEST exact Owner Intake field; no scientific approval",
        }

    formula_ref = owner_ref(
        "SYNTHETIC_TEST-owner-cu13-formula-e1",
        "line=17;field=systems.Cu-20.cluster.formula",
    )
    model_family_ref = owner_ref(
        "SYNTHETIC_TEST-owner-model-family",
        "line=5;field=systems.Cu-20.model_type",
    )
    formula_refs = [formula_ref] + [
        owner_ref(
            f"SYNTHETIC_TEST-owner-cu13-formula-e{index}",
            f"line={17 + index};field=systems.Cu-20.cluster.formula",
        )
        for index in (2, 3, 4)
    ]
    shape_ref = owner_ref(
        "SYNTHETIC_TEST-owner-cu13-shape",
        "line=18;field=systems.Cu-20.cluster.shape",
    )

    def claim(field, value, status, evidence):
        return {
            "record_kind": "field_claim",
            "source_manifest_path": "claims[synthetic]",
            "raw_value": value,
            "claim_status": status,
            "evidence_ids": [evidence["evidence_id"]],
            "source_field": field,
            "raw_claim": {
                "claim_id": "SYNTHETIC_TEST-" + field.replace(".", "-"),
                "field": field,
                "value": value,
                "status": status,
                "evidence_ids": [evidence["evidence_id"]],
            },
        }

    planning_input = {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "SYNTHETIC_TEST-project",
            "project_run_id": "SYNTHETIC_TEST-run",
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": None,
            "source_document_sha256": DOCX_SHA,
            "source_type": "owner_intake",
        },
        "provenance": {
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": None,
            "source_document_sha256": DOCX_SHA,
            "source_type": "owner_intake",
        },
        "scientific_goals": [claim(
            "scientific_goals.scientific_role",
            "SYNTHETIC_TEST isolated Cu13 cluster component",
            "USER_CONFIRMED",
            model_family_ref,
        )],
        "systems": [],
        "task_intents": [],
        "model_requirements": [
            claim("model_recipe.model_type", "FINITE_CLUSTER", "USER_CONFIRMED", model_family_ref),
            claim("systems.Cu-20.cluster.formula", "Cu13", "REQUIRES_CONFIRMATION", formula_refs[0])
            | {
                "evidence_ids": [item["evidence_id"] for item in formula_refs],
                "raw_claim": {
                    "claim_id": "SYNTHETIC_TEST-Cu-20-cluster-formula",
                    "field": "systems.Cu-20.cluster.formula",
                    "value": "Cu13",
                    "status": "REQUIRES_CONFIRMATION",
                    "evidence_ids": [item["evidence_id"] for item in formula_refs],
                },
            },
            claim("systems.Cu-20.cluster.shape", "icosahedral", "REQUIRES_CONFIRMATION", shape_ref),
        ],
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": [
            *deepcopy(formula_refs), deepcopy(model_family_ref), deepcopy(shape_ref),
        ],
        "unresolved_or_unmapped": [],
    }

    context = _semantic_context()
    inventory = context["structure_inventory"]
    target = inventory["targets"][0]
    target.update({
        "target_id": "SYNTHETIC_TEST-owner-cu13-target",
        "name": "SYNTHETIC_TEST owner-intake Cu13 component",
        "role": "isolated finite-cluster component",
        "model_family": "FINITE_CLUSTER",
        "composition": {"Cu": 13},
        "source_evidence_ids": [
            *[item["evidence_id"] for item in formula_refs],
            model_family_ref["evidence_id"],
            shape_ref["evidence_id"],
        ],
        "source_evidence_refs": [
            *deepcopy(formula_refs), deepcopy(model_family_ref), deepcopy(shape_ref),
        ],
    })
    inventory["provenance"].update({
        "source_type": "owner_intake",
        "source_document_sha256": DOCX_SHA,
        "frozen_docx_sha256": None,
    })
    inventory.pop("inventory_sha256", None)
    inventory["inventory_sha256"] = canonical_sha256(inventory)
    context["structure_selection"] = create_selection_record(
        inventory,
        mode="ALL",
        selected_by="SYNTHETIC_TEST owner",
        rationale="SYNTHETIC_TEST explicit selection of the Cu13 cluster component",
        selection_revision=2,
    )

    result = plan_model_recipe_from_context(
        planning_input,
        capability_routes={
            "FINITE_CLUSTER": {
                "status": "SUPPORTED",
                "plugin_id": "ase_finite_metal_cluster",
                "provider": "ASE native finite-cluster constructors",
                "entrypoint": "build_finite_metal_cluster",
            }
        },
        semantic_context=context,
    )

    assert result["component_plan"] is not None, result
    component_plan = result["component_plan"]
    assert component_plan["status"] == "BLOCKED"
    assert component_plan["composition"] == {"Cu": 13}
    assert component_plan["target"]["target_id"] == "SYNTHETIC_TEST-owner-cu13-target"
    formula_fact = next(
        item for item in component_plan["source_facts"]
        if item["field_path"] == "composition"
    )
    assert formula_fact["value"] == {"Cu": 13}
    assert formula_fact["evidence_ids"] == sorted(item["evidence_id"] for item in formula_refs)
    assert any(
        item["field_path"] == "element"
        and item["value"] == "Cu"
        and item["evidence_ids"] == sorted(ref["evidence_id"] for ref in formula_refs)
        for item in component_plan["source_facts"]
    )
    assert any(
        item["field_path"] == "source_confirmation.systems.Cu-20.cluster.formula"
        and item["status"] == "PENDING"
        and item["evidence_ids"] == sorted(ref["evidence_id"] for ref in formula_refs)
        for item in component_plan["uncertainty_slots"]
    )
    assert any(
        item["field_path"] == "systems.Cu-20.cluster.formula"
        and item["value"] == "Cu13"
        and item["evidence_ids"] == sorted(ref["evidence_id"] for ref in formula_refs)
        for item in component_plan["source_facts"]
    )
    assert component_plan["provenance"]["source_type"] == "owner_intake"
    assert component_plan["provenance"]["source_document_sha256"] == DOCX_SHA
    assert component_plan["provenance"]["frozen_docx_sha256"] is None
    assert result["semantic_provider"]["status"] == "UNAVAILABLE"
    assert any(
        item["code"] == "SEMANTIC_PROVIDER_UNAVAILABLE"
        for item in result["component_plan_result"]["blockers"]
    )
    assert "SHAPE" not in str(result["decision_records"]).upper()

    # No LLM means no deterministic candidate enumeration, no default injection,
    # no Builder DAG and no scientific approval.
    candidate = result["candidate_pipeline_result"]
    assert candidate["status"] == "NOT_RUN_SEMANTIC_PROVIDER_UNAVAILABLE"
    assert candidate["candidate_set"] is None
    assert candidate["execution_status"] == "NOT_EXECUTED"
    assert candidate["geometry_status"] == "NOT_GENERATED"
    assert candidate["scientific_approval"] is False
    recipe = result["model_recipe"]
    validate_object(recipe, "ModelRecipe")
    assert recipe["composition"] == {"Cu": 13}
    assert {
        item["evidence_id"] for item in recipe["source_evidence_refs"]
    }.issuperset({item["evidence_id"] for item in formula_refs})
    assert len([
        item for item in recipe["validation_contract"]["builder_parameter_evidence_refs"]["element"]
        if item["evidence_id"] in {ref["evidence_id"] for ref in formula_refs}
    ]) == len(formula_refs)
    assert recipe["topology"] is None
    assert recipe["construction_steps"] == []
    assert recipe["validation_contract"]["composition_evidence_status"] == (
        "EXPLICIT_SOURCE_LITERAL_UNCONFIRMED"
    )
    assert result["status"] == "IMPLEMENTATION_GAP"


    # A Cu-20 formula from this Run is not a source for a different SnCu-20
    # selected target. Without that target's own source record, composition stays
    # unresolved even though the unrelated Cu-20 EvidenceRef remains in Manifest.
    no_sncu_source_input = deepcopy(planning_input)
    no_sncu_source_context = deepcopy(context)
    sncu_target = no_sncu_source_context["structure_inventory"]["targets"][0]
    sncu_target.update({
        "target_id": "SYNTHETIC_TEST-sncu20-without-own-formula",
        "name": "SYNTHETIC_TEST SnCu-20 component",
        "role": "finite-cluster alloy component",
        "composition": None,
        "source_evidence_ids": [model_family_ref["evidence_id"]],
        "source_evidence_refs": [deepcopy(model_family_ref)],
    })
    sncu_inventory = no_sncu_source_context["structure_inventory"]
    sncu_inventory.pop("inventory_sha256", None)
    sncu_inventory["inventory_sha256"] = canonical_sha256(sncu_inventory)
    no_sncu_source_context["structure_selection"] = create_selection_record(
        sncu_inventory,
        mode="ALL",
        selected_by="SYNTHETIC_TEST owner",
        rationale="SYNTHETIC_TEST selects SnCu-20 without attaching Cu-20 formula evidence",
        selection_revision=3,
    )
    no_sncu_source = plan_model_recipe_from_context(
        no_sncu_source_input,
        capability_routes={
            "FINITE_CLUSTER": {
                "status": "SUPPORTED",
                "plugin_id": "ase_finite_metal_cluster",
                "provider": "ASE native finite-cluster constructors",
                "entrypoint": "build_finite_metal_cluster",
            }
        },
        semantic_context=no_sncu_source_context,
    )
    assert no_sncu_source["component_plan"] is not None
    assert no_sncu_source["component_plan"]["composition"] is None
    assert not any(
        item["field_path"] == "composition"
        for item in no_sncu_source["component_plan"]["source_facts"]
    )
    assert any(
        item["field_path"] == "target.composition" and item["status"] == "MISSING"
        for item in no_sncu_source["component_plan"]["uncertainty_slots"]
    )
    assert no_sncu_source["candidate_pipeline_result"]["candidate_set"] is None
    assert no_sncu_source["decision_records"] == []

    # A separate Frozen DOCX can supply SnCu-20 only when its own exact SHA,
    # locator and EvidenceRef are present in this same Run and selected target.
    secondary_docx_sha = "e" * 64
    sncu_formula_ref = {
        **deepcopy(formula_ref),
        "evidence_id": "SYNTHETIC_TEST-sncu20-secondary-docx-formula",
        "source_type": "document",
        "source_uri": "SYNTHETIC_TEST-sncu20-plan.docx",
        "source_sha256": secondary_docx_sha,
        "locator": {"kind": "paragraph", "value": "word/document.xml#paragraph=24"},
        "scope": "SYNTHETIC_TEST separate Frozen Plan DOCX formula; no approval",
    }
    secondary_input = deepcopy(planning_input)
    secondary_input["evidence_refs"].append(deepcopy(sncu_formula_ref))
    secondary_input["model_requirements"] = [
        row for row in secondary_input["model_requirements"]
        if not str(row.get("source_field") or "").endswith(".cluster.formula")
    ]
    secondary_input["model_requirements"].append(claim(
        "systems.SnCu-20.cluster.formula",
        "Cu13",
        "REQUIRES_CONFIRMATION",
        sncu_formula_ref,
    ))
    secondary_input["model_requirements"].append(claim(
        "systems.SnCu-20.cluster.shape",
        "icosahedral",
        "REQUIRES_CONFIRMATION",
        sncu_formula_ref,
    ))
    secondary_context = deepcopy(context)
    secondary_target = secondary_context["structure_inventory"]["targets"][0]
    secondary_target.update({
        "target_id": "SYNTHETIC_TEST-sncu20-with-own-docx-formula",
        "name": "SYNTHETIC_TEST SnCu-20 component",
        "role": "finite-cluster alloy component",
        "composition": {"Cu": 13},
        "source_evidence_ids": [
            model_family_ref["evidence_id"], sncu_formula_ref["evidence_id"],
        ],
        "source_evidence_refs": [
            deepcopy(model_family_ref), deepcopy(sncu_formula_ref),
        ],
    })
    secondary_inventory = secondary_context["structure_inventory"]
    secondary_inventory.pop("inventory_sha256", None)
    secondary_inventory["inventory_sha256"] = canonical_sha256(secondary_inventory)
    secondary_context["structure_selection"] = create_selection_record(
        secondary_inventory,
        mode="ALL",
        selected_by="SYNTHETIC_TEST owner",
        rationale="SYNTHETIC_TEST selects SnCu-20 with its own secondary DOCX EvidenceRef",
        selection_revision=4,
    )
    secondary_source = plan_model_recipe_from_context(
        secondary_input,
        capability_routes={
            "FINITE_CLUSTER": {
                "status": "SUPPORTED",
                "plugin_id": "ase_finite_metal_cluster",
                "provider": "ASE native finite-cluster constructors",
                "entrypoint": "build_finite_metal_cluster",
            }
        },
        semantic_context=secondary_context,
    )
    assert secondary_source["component_plan"] is not None
    assert secondary_source["component_plan"]["composition"] == {"Cu": 13}
    secondary_formula = next(
        item for item in secondary_source["component_plan"]["source_evidence_refs"]
        if item["evidence_id"] == sncu_formula_ref["evidence_id"]
    )
    assert secondary_formula["source_type"] == "document"
    assert secondary_formula["source_sha256"] == secondary_docx_sha
    assert secondary_formula["locator"] == sncu_formula_ref["locator"]
    assert any(
        item["field_path"] == "systems.SnCu-20.cluster.shape"
        and item["value"] == "icosahedral"
        and item["evidence_ids"] == [sncu_formula_ref["evidence_id"]]
        for item in secondary_source["component_plan"]["source_facts"]
    )
    assert any(
        item["field_path"] == "source_confirmation.systems.SnCu-20.cluster.shape"
        and item["status"] == "PENDING"
        and item["evidence_ids"] == [sncu_formula_ref["evidence_id"]]
        for item in secondary_source["component_plan"]["uncertainty_slots"]
    )
    assert secondary_source["candidate_pipeline_result"]["candidate_set"] is None
    assert secondary_source["decision_records"] == []
