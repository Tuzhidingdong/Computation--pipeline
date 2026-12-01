"""ModelRecipe integration tests for SemanticIntent -> parameter engine -> Resolver."""
from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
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
        "locator": {"kind": "line", "value": str(line)},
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
    ])


def _element_only_plan() -> dict:
    element_ref = _ref("ev-cu-element", 21)
    return _plan([{
        "field_path": "composition.element",
        "value": "Cu",
        "evidence_ids": [element_ref["evidence_id"]],
        "evidence_ref": element_ref,
    }])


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
    assert result["builder_handoff"]["status"].startswith("BLOCKED_")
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
        {"schema_version": "manifest-planning-input/v1"},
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
        {"schema_version": "manifest-planning-input/v1"},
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
        {"schema_version": "manifest-planning-input/v1"},
        _element_only_plan(),
        semantic_transport=None,
        size_enumeration_policy=MAGIC_NUMBER_SIZE_POLICY_V1,
    )
    candidate_set = result["parameter_candidate_set"]
    assert candidate_set is not None, result.get("stage_error")
    assert candidate_set["size_enumeration_policy"]["provenance_class"] == "ENUMERATION_POLICY"
    assert {row["atom_count"] for row in candidate_set["size_candidates"]} == {13, 38, 55}
    assert result["execution"]["scientific_approval"] is False
