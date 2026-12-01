from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import json

import pytest

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.finite_cluster_planning import (
    _claims_for_target,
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
    "locator": {"kind": "paragraph", "value": "word/document.xml#paragraph=4"},
    "scope": "SYNTHETIC_TEST ONLY",
}



def _primary_source_summary(evidence):
    return {
        "source_id": "manifest-primary",
        "source_type": evidence["source_type"],
        "source_sha256": evidence["source_sha256"],
        "source_uri": evidence["source_uri"],
        "custody": "project_run_primary_source",
    }


def _secondary_docx_source_summary(
    *, artifact_id="SYNTHETIC_TEST-frozen-plan-artifact",
    source_sha256="c" * 64,
):
    return {
        "source_id": "SYNTHETIC_TEST-frozen-plan-source",
        "source_type": "document",
        "source_sha256": source_sha256,
        "source_uri": f"data-analysis://artifact/{artifact_id}",
        "artifact_id": artifact_id,
        "file_name": "SYNTHETIC_TEST_Frozen_Plan.docx",
        "size_bytes": 4096,
        "custody_class": "original_as_received",
        "source_class": "literature_document",
        "artifact_schema_version": "1.0.0",
        "artifact_parse_status": "parsed",
        "artifact_quality_status": "not_assessed",
        "artifact_analysis_eligibility": "not_assessed",
        "artifact_use_status": "undecided",
        "custody": "data_analysis_artifact_registry_record",
    }


def _semantic_context(*, target_evidence=None, target_family="FINITE_CLUSTER"):
    target_evidence = deepcopy(target_evidence or FORMULA_EVIDENCE)
    primary_source_type = target_evidence.get("source_type", "document")
    if primary_source_type not in {"document", "owner_intake"}:
        primary_source_type = "document"
    primary_source_sha = (
        target_evidence["source_sha256"]
        if target_evidence.get("source_type", "document") in {"document", "owner_intake"}
        else DOCX_SHA
    )
    inventory = {
        "schema_version": "structure-inventory/v1",
        "project_id": "SYNTHETIC_TEST-project",
        "project_run_id": "SYNTHETIC_TEST-run",
        "provenance": {
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": primary_source_sha if primary_source_type == "document" else None,
            "source_document_sha256": primary_source_sha,
            "source_type": primary_source_type,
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
    evidence_source_type = evidence.get("source_type", "document")
    source_type = (
        evidence_source_type
        if evidence_source_type in {"owner_intake", "document"}
        else "document"
    )
    source_uri = evidence["source_uri"]
    source_sha = evidence["source_sha256"]
    source_record = (
        {"file_name": source_uri, "sha256": source_sha}
        if source_type == "owner_intake"
        else {"file_name": source_uri}
    )
    primary_source = {
        "source_type": source_type,
        "source_uri": source_uri,
        "source_sha256": source_sha,
    }
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "SYNTHETIC_TEST-project",
            "project_run_id": "SYNTHETIC_TEST-run",
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": source_sha if source_type == "document" else None,
            "source_document_sha256": source_sha,
            "source_type": source_type,
        },
        "provenance": {
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": source_sha if source_type == "document" else None,
            "source_document_sha256": source_sha,
            "source_type": source_type,
            "source_document": source_record if source_type == "document" else {},
            "intake_source": source_record if source_type == "owner_intake" else {},
            "evidence_sources": [_primary_source_summary(primary_source)],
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
            "intake_source": {
                "file_name": "SYNTHETIC_TEST-intake.toml",
                "sha256": DOCX_SHA,
            },
            "evidence_sources": [_primary_source_summary(formula_evidence)],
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

    result = plan_model_recipe_from_context(
        planning_input,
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
    assert default_row["operation_descriptor_version"] == "1.0.1"
    assert build_step["operation_descriptor_ref"]["descriptor_version"] == "1.0.1"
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
            "intake_source": {
                "file_name": "SYNTHETIC_TEST-generic-intake.toml",
                "sha256": DOCX_SHA,
            },
            "evidence_sources": [_primary_source_summary(formula_evidence)],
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

    result = plan_model_recipe_from_context(
        planning_input,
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
    assert default_row["operation_descriptor_version"] == "1.0.1"
    assert build_step["operation_descriptor_ref"]["descriptor_version"] == "1.0.1"
    descriptors = structure_operation_descriptors("FINITE_CLUSTER")
    validate_model_recipe_dag(recipe, capability_descriptors=descriptors)
    assert recipe["validation_contract"]["scientific_approval"] is False




def _mixed_owner_intake_docx_fixture():
    formula = {
        **deepcopy(FORMULA_EVIDENCE),
        "evidence_id": "SYNTHETIC_TEST-same-run-owner-formula",
        "source_type": "owner_intake",
        "source_uri": "SYNTHETIC_TEST-intake.toml",
        "source_sha256": "b" * 64,
        "locator": {
            "kind": "field",
            "value": "systems.Cu-20.cluster.formula@line=281",
        },
    }
    shape_sha = "c" * 64
    secondary = _secondary_docx_source_summary(source_sha256=shape_sha)
    shape = {
        **deepcopy(FORMULA_EVIDENCE),
        "evidence_id": "SYNTHETIC_TEST-same-run-frozen-docx-shape",
        "source_type": "document",
        "source_uri": secondary["source_uri"],
        "source_sha256": shape_sha,
        "locator": {"kind": "paragraph", "value": "word/document.xml#paragraph=17"},
    }
    planning_input = _planning_input(evidence=formula)
    planning_input["evidence_refs"].append(deepcopy(shape))
    planning_input["provenance"]["evidence_sources"].append(deepcopy(secondary))
    planning_input["model_requirements"].append({
        "record_kind": "field_claim",
        "source_manifest_path": "claims[5]",
        "raw_value": "icosahedral",
        "claim_status": "SOURCE_CONFIRMED",
        "evidence_ids": [shape["evidence_id"]],
        "source_field": "systems.Cu-20.cluster.shape",
        "raw_claim": {
            "claim_id": "SYNTHETIC_TEST-frozen-docx-cluster-shape",
            "field": "systems.Cu-20.cluster.shape",
            "value": "icosahedral",
            "status": "SOURCE_CONFIRMED",
            "evidence_ids": [shape["evidence_id"]],
        },
    })
    semantic_context = _semantic_context(target_evidence=formula)
    target = semantic_context["structure_inventory"]["targets"][0]
    target["source_evidence_ids"].append(shape["evidence_id"])
    target["source_evidence_refs"].append(deepcopy(shape))
    inventory = semantic_context["structure_inventory"]
    inventory.pop("inventory_sha256", None)
    inventory["inventory_sha256"] = canonical_sha256(inventory)
    semantic_context["structure_selection"] = create_selection_record(
        inventory,
        mode="ALL",
        selected_by="SYNTHETIC_TEST owner",
        rationale="SYNTHETIC_TEST selected target binds same-Run primary and secondary evidence",
        selection_revision=2,
    )
    return planning_input, semantic_context, formula, shape, secondary


def test_same_run_primary_toml_and_custodied_secondary_docx_claims_are_both_accepted():
    pytest.importorskip("pymatgen")
    pytest.importorskip("ase")
    planning_input, semantic_context, formula, shape, _ = _mixed_owner_intake_docx_fixture()
    target = semantic_context["structure_inventory"]["targets"][0]

    claims, _ = _claims_for_target(planning_input, target)

    by_field = {row["field_path"]: row for row in claims}
    formula_claim = by_field["systems.Cu-20.cluster.formula"]
    shape_claim = by_field["systems.Cu-20.cluster.shape"]
    assert formula_claim["evidence_ref"]["evidence_id"] == formula["evidence_id"]
    assert formula_claim["evidence_ref"]["source_type"] == "owner_intake"
    assert formula_claim["evidence_ref"]["source_sha256"] == formula["source_sha256"]
    assert formula_claim["evidence_ref"]["source_uri"] == formula["source_uri"]
    assert formula_claim["evidence_ref"]["locator"] == formula["locator"]
    assert shape_claim["value"] == "icosahedral"
    assert shape_claim["evidence_ref"]["evidence_id"] == shape["evidence_id"]
    assert shape_claim["evidence_ref"]["source_type"] == "document"
    assert shape_claim["evidence_ref"]["source_sha256"] == shape["source_sha256"]
    assert shape_claim["evidence_ref"]["source_uri"] == shape["source_uri"]
    assert shape_claim["evidence_ref"]["locator"] == shape["locator"]

    result = build_finite_cluster_planning_context(planning_input, semantic_context)
    assert result["status"] == "CANDIDATES_READY_SHAPE_CONSTRAINED"
    assert result["candidate_set"]["composition"] == {"Cu": 13}
    assert result["candidate_set"]["shape_resolution"]["explicit_shape"] == "icosahedron"
    shape_refs = [
        ref for ref in result["candidate_set"]["source_evidence_refs"]
        if ref["evidence_id"] == shape["evidence_id"]
    ]
    assert len(shape_refs) == 1
    assert shape_refs[0]["source_sha256"] == shape["source_sha256"]
    assert shape_refs[0]["source_uri"] == shape["source_uri"]
    assert shape_refs[0]["locator"] == shape["locator"]


@pytest.mark.parametrize(
    "rejection",
    [
        "unregistered_secondary",
        "missing_artifact_id",
        "missing_artifact_schema",
        "mismatched_artifact_sha",
        "mismatched_artifact_uri",
        "missing_locator",
        "target_ids_refs_mismatch",
    ],
)
def test_secondary_docx_claim_is_rejected_without_exact_same_run_custody(rejection):
    planning_input, semantic_context, formula, shape, _ = _mixed_owner_intake_docx_fixture()
    target = semantic_context["structure_inventory"]["targets"][0]
    secondary = planning_input["provenance"]["evidence_sources"][1]

    if rejection == "unregistered_secondary":
        planning_input["provenance"]["evidence_sources"].pop()
    elif rejection == "missing_artifact_id":
        secondary.pop("artifact_id")
    elif rejection == "missing_artifact_schema":
        secondary.pop("artifact_schema_version")
    elif rejection == "mismatched_artifact_sha":
        secondary["source_sha256"] = "d" * 64
    elif rejection == "mismatched_artifact_uri":
        secondary["source_uri"] = "data-analysis://artifact/SYNTHETIC_TEST-wrong-artifact"
    elif rejection == "missing_locator":
        shape_without_locator = {**shape, "locator": {}}
        planning_input["evidence_refs"] = [
            shape_without_locator if item["evidence_id"] == shape["evidence_id"] else item
            for item in planning_input["evidence_refs"]
        ]
        target["source_evidence_refs"] = [
            shape_without_locator if item["evidence_id"] == shape["evidence_id"] else item
            for item in target["source_evidence_refs"]
        ]
    elif rejection == "target_ids_refs_mismatch":
        target["source_evidence_ids"].remove(shape["evidence_id"])

    claims, _ = _claims_for_target(planning_input, target)
    expected_fields = (
        set() if rejection == "target_ids_refs_mismatch"
        else {"systems.Cu-20.cluster.formula"}
    )
    assert {row["field_path"] for row in claims} == expected_fields


def test_cross_run_planning_input_cannot_borrow_same_target_secondary_evidence():
    planning_input, semantic_context, _, _, _ = _mixed_owner_intake_docx_fixture()
    planning_input["project"]["project_run_id"] = "SYNTHETIC_TEST-other-run"

    result = build_finite_cluster_planning_context(planning_input, semantic_context)

    assert result["status"] == "PENDING_SELECTED_TARGET"
    assert any("same Project ID, Project Run ID" in item for item in result["blockers"])


def test_cu20_evidence_refs_are_not_inherited_by_a_different_selected_sncu20_target():
    planning_input, semantic_context, _, _, _ = _mixed_owner_intake_docx_fixture()
    target = semantic_context["structure_inventory"]["targets"][0]
    target["target_id"] = "SYNTHETIC_TEST-sncu20-target"
    target["name"] = "SnCu-20 cluster component"
    target["source_evidence_ids"] = []
    target["source_evidence_refs"] = []

    claims, _ = _claims_for_target(planning_input, target)

    assert claims == []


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
        # Same primary Run source, but this EvidenceRef is not attached to the selected target.
        "source_sha256": DOCX_SHA,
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
