"""ModelRecipe integration tests for SemanticIntent -> parameter engine -> Resolver."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Mapping

import pytest

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.planning_orchestrator import (
    _register_validated_parameter_candidate_artifact,
)
from pipeline_contracts.scientific_planning.model_recipe_finite_cluster_integration import (
    resolve_parameter_candidates,
    run_finite_cluster_parameter_pipeline,
)


_SOURCE_SHA = "a" * 64


def _ref(evidence_id: str, line: int) -> dict:
    return {
        "evidence_id": evidence_id,
        "source_type": "owner_intake",
        "source_uri": "https://example.invalid/issue201/owner-intake.toml",
        "source_sha256": _SOURCE_SHA,
        "locator": {"kind": "fixture", "value": f"issue201:line={line}"},
    }


def _plan(facts: list[dict]) -> dict:
    refs = []
    for fact in facts:
        refs.append(fact["evidence_ref"])
    unique = {item["evidence_id"]: item for item in refs}
    body = {
        "schema_version": "component_plan/1.0.0",
        "plan_id": "component-plan-issue201-synthetic",
        "status": "PLANNED_UNAPPROVED",
        "provenance": {
            "project_id": "synthetic-project",
            "project_run_id": "synthetic-run",
            "manifest_sha256": "b" * 64,
            "profile_sha256": "c" * 64,
            "inventory_sha256": "d" * 64,
            "selection_sha256": "e" * 64,
            "input_context_sha256": "f" * 64,
            "compiler": "pipeline.semantic_component_plan/1.0.0",
        },
        "source_facts": [
            {key: deepcopy(value) for key, value in fact.items() if key != "evidence_ref"}
            for fact in facts
        ],
        "source_evidence_refs": list(unique.values()),
    }
    body["plan_sha256"] = canonical_sha256(body)
    return body


def _planning_input() -> dict:
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {"project_id": "synthetic-project", "project_run_id": "synthetic-run"},
        "provenance": {"manifest_sha256": "b" * 64},
    }


def _unavailable_transport(request):
    raise RuntimeError("synthetic semantic provider unavailable")


def _cu13_plan() -> dict:
    formula_ref = _ref("ev-cu13-formula", 11)
    shape_ref = _ref("ev-cu13-shape", 12)
    scale_ref = _ref("ev-cu13-scale", 13)
    lattice_ref = _ref("ev-cu13-lattice-structure", 14)
    return _plan([
        {
            "field_path": "composition.cluster_formula",
            "value": "Cu13",
            "evidence_ids": [formula_ref["evidence_id"]],
            "evidence_ref": formula_ref,
        },
        {
            "field_path": "structure.shape",
            "value": "icosahedron",
            "evidence_ids": [shape_ref["evidence_id"]],
            "evidence_ref": shape_ref,
        },
        {
            "field_path": "construction.nearest_neighbor_distance",
            "value": {
                "kind": "nearest_neighbor_distance",
                "value": 2.322,
                "unit": "angstrom",
            },
            "unit": "angstrom",
            "evidence_ids": [scale_ref["evidence_id"]],
            "evidence_ref": scale_ref,
        },
        {
            # An explicit, source-backed lattice family is required to convert
            # the nearest-neighbor distance; the Builder must never assume FCC.
            "field_path": "construction.lattice_structure",
            "value": "fcc",
            "evidence_ids": [lattice_ref["evidence_id"]],
            "evidence_ref": lattice_ref,
        },
    ])


def _element_only_plan() -> dict:
    element_ref = _ref("ev-cu-element", 21)
    return _plan([{
        "field_path": "composition.element",
        "value": "Cu",
        "evidence_ids": [element_ref["evidence_id"]],
        "evidence_ref": element_ref,
    }])


def test_validated_cu13_bytes_register_through_existing_data_analysis_api(tmp_path):
    import hashlib
    import shutil

    plan = _cu13_plan()
    initial = run_finite_cluster_parameter_pipeline(
        _planning_input(), plan, semantic_transport=_unavailable_transport,
    )
    approval = _approved_candidate_selection(initial["parameter_candidate_set"], plan)
    output_dir = tmp_path / "structure_candidates" / "finite_cluster_parameter"
    result = run_finite_cluster_parameter_pipeline(
        _planning_input(),
        plan,
        semantic_transport=_unavailable_transport,
        approved_decision_records=[approval],
        builder_output_dir=output_dir,
    )
    assert result["builder_handoff"]["status"] == "VALIDATED_UNAPPROVED_STRUCTURE_CANDIDATE"

    class FakeDataAnalysisAPI:
        registered_path = None
        source_ids = None
        provenance = None

        def register_derived_artifact(self, root, source_path, *, source_artifact_ids, format_id, provenance):
            assert format_id == "extxyz"
            self.source_ids = list(source_artifact_ids)
            self.provenance = dict(provenance)
            registry = Path(root)
            registry.mkdir(parents=True, exist_ok=True)
            self.registered_path = registry / "finite-cluster-cu13.extxyz"
            shutil.copyfile(source_path, self.registered_path)
            return {
                "artifact_id": "artifact-finite-cluster-cu13",
                "sha256": hashlib.sha256(self.registered_path.read_bytes()).hexdigest(),
            }

        def resolve_artifact_path(self, root, artifact_id):
            assert artifact_id == "artifact-finite-cluster-cu13"
            return str(self.registered_path)

    api = FakeDataAnalysisAPI()
    planner_result = {
        "component_plan": plan,
        "finite_cluster_parameter_pipeline_result": result,
    }
    artifact_ref = _register_validated_parameter_candidate_artifact(
        planner_result,
        run_root=tmp_path,
        data_analysis_api=api,
        data_analysis_project_root=tmp_path / "data-analysis",
    )

    expected_sha = result["builder_handoff"]["output_record"]["sha256"]
    assert artifact_ref["artifact_id"] == "artifact-finite-cluster-cu13"
    assert artifact_ref["sha256"] == expected_sha
    assert result["execution"]["artifact_registration"] == "NOT_PERFORMED"
    registered_pipeline = planner_result["finite_cluster_parameter_pipeline_result"]
    assert registered_pipeline["execution"]["artifact_registration"] == "REGISTERED_VERIFIED"
    assert registered_pipeline["builder_handoff"]["artifact_registration_status"] == "REGISTERED_VERIFIED"
    assert registered_pipeline["artifact_ref"]["sha256"] == expected_sha
    assert planner_result["finite_cluster_parameter_pipeline_result"]["builder_handoff"]["output_record"]["registered_path"] == str(api.registered_path)
    assert _sha_local(api.registered_path) == expected_sha
    assert api.provenance["scientific_approval"] is False
    assert api.provenance["freeze_status"] == "NOT_FROZEN"


def _sha_local(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _approved_candidate_selection(candidate_set: dict, plan: dict) -> dict:
    refs = deepcopy(plan["source_evidence_refs"])
    candidate_rows = candidate_set["geometry_candidates"]
    selected_id = candidate_rows[0]["candidate_id"]
    return {
        "decision_id": "decision-approved-" + candidate_set["candidate_set_id"][-12:],
        "subject": "finite_cluster_candidate_selection",
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "status": "APPROVED_BY_USER",
        "selected_value": selected_id,
        "source_evidence_refs": refs,
        "policy_ref": None,
        # Exact same-Run Owner lineage required by the registered
        # selected-candidate Builder and the construction-step provenance gate.
        "owner_identity": "owner@synthetic-project.invalid",
        "owner_authority": "PROJECT_OWNER",
        "project_id": plan["provenance"]["project_id"],
        "project_run_id": plan["provenance"]["project_run_id"],
        "target_id": "synthetic-cu13-target",
        "applicable_scope": f"CandidateSet {candidate_set['candidate_set_id']}",
        "candidates": [{
            "candidate_id": row["candidate_id"],
            "value": row["candidate_id"],
            "evidence_refs": deepcopy(refs),
            "compatibility_status": "ESTABLISHED" if row["candidate_id"] == selected_id else "NOT_ASSESSED",
        } for row in candidate_rows],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": False,
        "approval_ref": {
            "object_type": "LifecycleOwnerDecisionRecord",
            "object_id": "immutable-decision-record-" + candidate_set["candidate_set_id"][-12:],
            "schema_version": "1.0.0",
            "sha256": "9" * 64,
        },
        "missing_information": [],
        "minimum_questions": [],
    }


def test_approved_cu13_selection_invokes_registered_builder_and_independent_validator(tmp_path):
    plan = _cu13_plan()
    initial = run_finite_cluster_parameter_pipeline(
        _planning_input(), plan, semantic_transport=_unavailable_transport,
    )
    candidate_set = initial["parameter_candidate_set"]
    assert candidate_set is not None, initial.get("stage_error")
    approval = _approved_candidate_selection(candidate_set, plan)
    selected_row = next(
        row for row in candidate_set["geometry_candidates"]
        if row["candidate_id"] == approval["selected_value"]
    )
    assert selected_row["constructor_parameters"] == {
        "number_of_shells": 2, "lattice_structure": "fcc",
    }

    result = run_finite_cluster_parameter_pipeline(
        _planning_input(),
        plan,
        semantic_transport=_unavailable_transport,
        approved_decision_records=[approval],
        builder_output_dir=tmp_path / "selected-cu13",
    )

    assert result["candidate_resolution"]["selected_candidate_ids"] == [approval["selected_value"]]
    assert result["builder_handoff"]["status"] == "VALIDATED_UNAPPROVED_STRUCTURE_CANDIDATE", (result["builder_handoff"], result["builder_result"])
    assert result["builder_result"]["status"] == "STRUCTURE_BUILT_FOR_REVIEW"
    assert result["validator_result"]["status"] == "PASS"
    assert result["builder_handoff"]["output_record"]["sha256"] == result["validator_result"]["output_sha256"]
    assert result["execution"]["builder_invoked"] is True
    assert result["execution"]["coordinates_generated"] is True
    assert result["execution"]["validator_invoked"] is True
    assert result["execution"]["scientific_approval"] is False
    assert result["execution"]["artifact_registration"] == "NOT_PERFORMED"
    assert result["execution"]["freeze_status"] == "NOT_FROZEN"

    dag = result["construction_dag"]
    assert dag["status"] == "CANDIDATES_READY_FOR_REVIEW", dag["diagnostics"]
    decision_identity = dag["provenance"]["decision_identity"]
    assert len(decision_identity) == 1
    assert decision_identity[0]["decision_id"] == approval["decision_id"]
    assert decision_identity[0]["decision_record_id"] == approval["approval_ref"]["object_id"]
    assert decision_identity[0]["decision_object_type"] == "LifecycleOwnerDecisionRecord"
    assert decision_identity[0]["decision_record_sha256"] == approval["approval_ref"]["sha256"]
    assert decision_identity[0]["decision_id"] != decision_identity[0]["decision_record_id"]
    assert dag["provenance"]["decision_record_id"] == approval["approval_ref"]["object_id"]
    assert dag["provenance"]["decision_record_id"] != dag["provenance"]["decision_id"]
    assert dag["provenance"]["execution_order"] == [
        "prepare-selected-finite-cluster-build-request",
        "build-selected-finite-cluster-candidate",
    ]
    assert dag["step_states"] == {
        "prepare-selected-finite-cluster-build-request": "SUCCEEDED",
        "build-selected-finite-cluster-candidate": "SUCCEEDED",
    }
    assert len(dag["step_receipts"]) == 2
    assert all(receipt["receipt_sha256"] for receipt in dag["step_receipts"])
    prepare_receipt = next(
        receipt for receipt in dag["step_receipts"]
        if receipt["step_id"] == "prepare-selected-finite-cluster-build-request"
    )
    builder_receipt = next(
        receipt for receipt in dag["step_receipts"]
        if receipt["step_id"] == "build-selected-finite-cluster-candidate"
    )
    prepared_output = prepare_receipt["outputs"][0]
    builder_input = builder_receipt["input_refs"]["build_request"]
    assert builder_input["output_id"] == prepared_output["output_id"]
    assert builder_input["sha256"] == prepared_output["sha256"]
    assert builder_input["data_type"] == "selected_finite_cluster_parameter_build_request"
    assert builder_receipt["validations"][0]["status"] == "PASS"
    assert dag["provenance"]["scientific_approval"] is False
    assert dag["provenance"]["candidate_approval_state"] == "UNAPPROVED"


def test_parent_run_candidate_approval_rebinds_only_when_exact_ids_and_evidence_survive_child_run(tmp_path):
    parent_plan = _cu13_plan()
    parent = run_finite_cluster_parameter_pipeline(
        _planning_input(), parent_plan, semantic_transport=_unavailable_transport,
    )
    parent_set = parent["parameter_candidate_set"]
    assert parent_set is not None, parent.get("stage_error")
    approval = _approved_candidate_selection(parent_set, parent_plan)

    child_plan = deepcopy(parent_plan)
    child_plan["plan_id"] = "component-plan-issue201-synthetic-child"
    child_plan["provenance"]["project_run_id"] = "synthetic-child-run"
    child_plan["plan_sha256"] = canonical_sha256({
        key: value for key, value in child_plan.items() if key != "plan_sha256"
    })
    child_input = _planning_input()
    child_input["project"]["project_run_id"] = "synthetic-child-run"
    # Rebind the exact selection decision to the child Run and its CandidateSet;
    # candidate IDs and same-Run EvidenceRefs survive, so the approval remains
    # auditable and still pinned to the exact selected candidate.
    probe = run_finite_cluster_parameter_pipeline(
        child_input, child_plan, semantic_transport=_unavailable_transport,
    )
    child_set_id = probe["parameter_candidate_set"]["candidate_set_id"]
    child_approval = deepcopy(approval)
    record = child_approval.get("decision_record") if isinstance(
        child_approval.get("decision_record"), Mapping
    ) else child_approval
    record["project_run_id"] = "synthetic-child-run"
    record["applicable_scope"] = f"CandidateSet {child_set_id}"

    child = run_finite_cluster_parameter_pipeline(
        child_input,
        child_plan,
        semantic_transport=_unavailable_transport,
        approved_decision_records=[child_approval],
        builder_output_dir=tmp_path / "child-cu13",
    )

    assert child["parameter_candidate_set"]["candidate_set_id"] != parent_set["candidate_set_id"]
    assert child["candidate_ids"] == parent["candidate_ids"]
    assert child["candidate_resolution"]["selected_candidate_ids"] == [approval["selected_value"]]
    assert child["builder_handoff"]["status"] == "VALIDATED_UNAPPROVED_STRUCTURE_CANDIDATE", (child["builder_handoff"], child["builder_result"])
    assert child["validator_result"]["status"] == "PASS"


def test_missing_semantic_provider_does_not_suppress_deterministic_engine_or_resolver():
    result = run_finite_cluster_parameter_pipeline(
        _planning_input(),
        _cu13_plan(),
        semantic_transport=_unavailable_transport,
    )

    assert result["status"] == "CANDIDATES_READY", result.get("stage_error")
    assert result["semantic_intent"] is None
    assert result["semantic_intent_status"] == "BLOCKED"
    candidate_set = result["parameter_candidate_set"]
    assert candidate_set["source_composition"]["formula_literal"] == "Cu13"
    assert candidate_set["generation"]["llm_calls"] == 0
    assert candidate_set["generation"]["builder_invoked"] is False
    assert candidate_set["generation"]["coordinates_generated"] is False
    resolution = result["candidate_resolution"]
    expected_ids = {row["candidate_id"] for row in candidate_set["geometry_candidates"]}
    returned_ids = {row["candidate_id"] for row in resolution["candidate_options"]}
    assert returned_ids == expected_ids
    assert resolution["selected_candidate_ids"] == []
    assert resolution["requires_decision"] is True
    assert resolution["proposed_decision_records"][0]["status"] == "AWAITING_USER_APPROVAL"
    assert result["builder_handoff"]["status"] == "NOT_SELECTED_PENDING_APPROVED_DECISION"
    assert result["execution"]["builder_invoked"] is False
    assert result["execution"]["scientific_approval"] is False


def test_missing_atom_count_does_not_apply_magic_number_policy_implicitly():
    result = run_finite_cluster_parameter_pipeline(
        _planning_input(),
        _element_only_plan(),
        semantic_transport=None,
    )

    candidate_set = result["parameter_candidate_set"]
    assert candidate_set is not None, result.get("stage_error")
    assert candidate_set["status"] == "PENDING_ATOM_COUNT"
    assert candidate_set["size_enumeration_policy"] is None
    assert candidate_set["size_candidates"] == []
    assert candidate_set["geometry_candidates"] == []
    assert result["candidate_resolution"] is None
    assert result["execution"]["builder_invoked"] is False


def test_candidate_content_tampering_is_rejected_before_resolver():
    plan = _cu13_plan()
    result = run_finite_cluster_parameter_pipeline(
        _planning_input(),
        plan,
        semantic_transport=None,
    )
    assert result["parameter_candidate_set"] is not None, result.get("stage_error")
    candidate_set = deepcopy(result["parameter_candidate_set"])
    candidate_set["geometry_candidates"][0]["constructor_parameters"]["number_of_shells"] = 99

    with pytest.raises(Exception, match="SHA|hash|digest"):
        resolve_parameter_candidates(plan, candidate_set)


def test_component_plan_parent_sha_tampering_is_rejected():
    plan = _cu13_plan()
    plan["source_facts"][0]["value"] = "Au13"
    result = run_finite_cluster_parameter_pipeline(
        _planning_input(),
        plan,
        semantic_transport=None,
    )
    assert result["status"] == "BLOCKED"
    assert result["candidate_ids"] == []
    assert result["execution"]["builder_invoked"] is False


def test_size_enumeration_requires_explicit_versioned_policy():
    from pipeline_contracts.scientific_planning.finite_cluster_parameter_engine import (
        MAGIC_NUMBER_SIZE_POLICY_V1,
    )

    result = run_finite_cluster_parameter_pipeline(
        _planning_input(),
        _element_only_plan(),
        semantic_transport=None,
        size_enumeration_policy=MAGIC_NUMBER_SIZE_POLICY_V1,
    )
    candidate_set = result["parameter_candidate_set"]
    assert candidate_set is not None, result.get("stage_error")
    assert candidate_set["size_enumeration_policy"]["provenance_class"] == "ENUMERATION_POLICY"
    assert {row["atom_count"] for row in candidate_set["size_candidates"]} == {13, 38, 55}
    assert result["execution"]["scientific_approval"] is False
