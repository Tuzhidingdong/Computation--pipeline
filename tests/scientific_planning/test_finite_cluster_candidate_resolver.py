"""Synthetic end-to-end tests for the finite-cluster Resolver adapter.

All objects are synthetic contract fixtures; no project Run data or coordinates
are included. The tests invoke PR #100's real resolve_candidate_ids core.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.candidate_resolver import CandidateResolverContractError
from pipeline_contracts.scientific_planning.finite_cluster_candidate_resolver import (
    FiniteClusterResolverAdapterError,
    resolve_finite_cluster_candidate_set,
)


def _evidence(evidence_id: str, *, source_type: str = "owner_intake", line: str = "line=12"):
    return {
        "evidence_id": evidence_id,
        "source_type": source_type,
        "source_uri": "owner-intake://synthetic-fixture",
        "source_sha256": "a" * 64 if evidence_id.endswith("formula") else "b" * 64,
        "locator": {"kind": "line", "value": line},
        "scope": "synthetic finite-cluster claim",
        "notes": "SYNTHETIC TEST EVIDENCE ONLY",
    }


def _candidate(formula_ref: dict[str, Any], family: str):
    if family == "icosahedron":
        constructor = "ase.cluster.Icosahedron"
        constructor_shape = "icosahedron"
        parameters = {"number_of_shells": 1}
    elif family == "decahedron":
        constructor = "ase.cluster.Decahedron"
        constructor_shape = "decahedron"
        parameters = {"p": 1, "q": 1, "r": 0}
    else:
        raise AssertionError(family)
    content = {
        "constructor": constructor,
        "constructor_version": "3.30.0",
        "constructor_shape": constructor_shape,
        "parameters": parameters,
        "geometry_family": family,
        "formula": "Cu13",
        "composition": {"Cu": 13},
        "requested_atom_count": 13,
        "actual_atom_count": 13,
        "composition_source_sha256": formula_ref["source_sha256"],
        "composition_evidence_id": formula_ref["evidence_id"],
        "count_probe": {
            "lattice_constant_angstrom": 1.0,
            "meaning": "NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY",
            "coordinates_exported": False,
            "lattice_reference_evidence_id": None,
            "lattice_reference_source_sha256": None,
        },
        "additional_evidence_ids": [],
    }
    digest = canonical_sha256(content)
    return {
        "candidate_id": f"finite-cluster-{digest[:20]}",
        "candidate_sha256": digest,
        "fingerprint": f"sha256:{digest}",
        **content,
    }


def _reseal_candidate_set(candidate_set: dict[str, Any]):
    candidate_set.pop("candidate_set_id", None)
    candidate_set.pop("candidate_set_sha256", None)
    digest = canonical_sha256(candidate_set)
    candidate_set["candidate_set_id"] = f"finite-cluster-set-{digest[:20]}"
    candidate_set["candidate_set_sha256"] = digest
    return candidate_set


def _semantic_intent(refs, formula_ref, *, explicit_shape: bool, shape_ref):
    refs = sorted(deepcopy(refs), key=lambda ref: ref["evidence_id"])
    ref_by_id = {ref["evidence_id"]: ref for ref in refs}
    formula_fact = {
        "field_path": "composition.cluster_formula",
        "value": "Cu13",
        "raw_value": "Cu13",
        "normalized_value": {"Cu": 13},
        "parser_status": "PARSED",
        "parser_reason": None,
        "evidence_ids": [formula_ref["evidence_id"]],
        "evidence_quote": "Cu13 copper cluster",
        "source_evidence_refs": [deepcopy(formula_ref)],
    }
    source_facts = [formula_fact]
    projection_facts = [{
        "field_path": "composition.cluster_formula",
        "value": "Cu13",
        "evidence_ids": [formula_ref["evidence_id"]],
    }, {
        "field_path": "composition",
        "value": {"Cu": 13},
        "evidence_ids": [formula_ref["evidence_id"]],
    }]
    if explicit_shape:
        source_facts.append({
            "field_path": "structure.shape",
            "value": "icosahedral",
            "raw_value": "icosahedral",
            "normalized_value": "icosahedron",
            "parser_status": "NORMALIZED",
            "parser_reason": None,
            "evidence_ids": [shape_ref["evidence_id"]],
            "evidence_quote": "icosahedral copper cluster",
            "source_evidence_refs": [deepcopy(shape_ref)],
        })
        projection_facts.append({
            "field_path": "construction.shape",
            "value": "icosahedron",
            "evidence_ids": [shape_ref["evidence_id"]],
        })
    unresolved = [] if explicit_shape else [{
        "field_path": "structure.shape",
        "status": "MISSING",
        "reason": "No explicit source-backed cluster shape is available.",
        "evidence_ids": [],
        "required_to_proceed": True,
        "source_evidence_refs": [],
    }]
    authority = {
        "structure_output_created": False,
        "topology_output_created": False,
        "decision_records_created": False,
        "scientific_approval": False,
        "artifact_registration": False,
    }
    excerpt_digests = [{
        "evidence_id": evidence_id,
        "excerpt_sha256": ("c" if evidence_id == formula_ref["evidence_id"] else "d") * 64,
    } for evidence_id in sorted(ref_by_id)]
    identity_sha = canonical_sha256([{
        "evidence_id": ref_by_id[eid]["evidence_id"],
        "source_type": ref_by_id[eid]["source_type"],
        "source_uri": ref_by_id[eid]["source_uri"],
        "source_sha256": ref_by_id[eid]["source_sha256"].lower(),
        "locator": ref_by_id[eid]["locator"],
        "excerpt_sha256": next(row["excerpt_sha256"] for row in excerpt_digests if row["evidence_id"] == eid),
    } for eid in sorted(ref_by_id)])
    body = {
        "schema_version": "semantic_intent/1.0.0",
        "status": "CANDIDATE",
        "component_roles": [{
            "classification": "MODEL_INTERPRETATION",
            "status": "CANDIDATE",
            "role": "metal_core",
            "description": "copper cluster metal core",
            "evidence_quote": "Cu13 copper cluster",
            "evidence_ids": [formula_ref["evidence_id"]],
            "source_evidence_refs": [deepcopy(formula_ref)],
        }],
        "source_facts": source_facts,
        "interpretations": [{
            "classification": "MODEL_INTERPRETATION",
            "status": "CANDIDATE",
            "field_path": "target.model_family",
            "candidate_value": "FINITE_CLUSTER",
            "rationale": "The source describes a finite copper cluster; this remains a candidate interpretation.",
            "evidence_ids": [formula_ref["evidence_id"]],
            "source_evidence_refs": [deepcopy(formula_ref)],
        }],
        "constraints": [],
        "declared_unknowns": [],
        "unresolved_slots": unresolved,
        "source_evidence_refs": refs,
        "source_excerpt_digests": excerpt_digests,
        "decision_record_refs": [],
        "parameter_projection": {
            "source_facts": projection_facts,
            "unresolved_slots": deepcopy(unresolved),
            "source_evidence_refs": deepcopy(refs),
            "decision_record_refs": [],
            "execution_authority": {
                "structure_output_created": False,
                "topology_output_created": False,
                "decision_records_created": False,
                "scientific_approval": False,
            },
        },
        "execution_authority": authority,
        "provenance": {
            "compiler_version": "pipeline.semantic_intent_frontend/1.0.0",
            "input_request_sha256": "f" * 64,
            "evidence_identity_sha256": identity_sha,
            "source_count": len(refs),
            "payload_bytes": 256,
        },
        "provider": {
            "status": "SUCCEEDED",
            "kind": "INJECTED_TRANSPORT",
            "live_provider_configured": False,
            "live_provider_used": False,
        },
    }
    digest = canonical_sha256(body)
    return {
        **body,
        "intent_id": f"semantic-intent-{digest[:20]}",
        "intent_sha256": digest,
    }


def _fixture(*, explicit_shape: bool = False):
    formula_ref = _evidence("evidence-cu13-formula", line="line=281")
    shape_ref = _evidence("evidence-cu13-shape", source_type="document", line="paragraph=17")
    slot_ref = _evidence("evidence-cu13-open-parameter", source_type="document", line="paragraph=22")
    refs = [formula_ref, shape_ref] if explicit_shape else [formula_ref, slot_ref]
    intent = _semantic_intent(
        refs, formula_ref, explicit_shape=explicit_shape, shape_ref=shape_ref
    )

    facts = [{"field_path": "formula", "value": "Cu13", "evidence_ids": [formula_ref["evidence_id"]]}]
    request_evidence_ids = [formula_ref["evidence_id"]]
    if explicit_shape:
        facts.append({
            "field_path": "construction.shape",
            "value": "icosahedron",
            "evidence_ids": [shape_ref["evidence_id"]],
        })
        request_evidence_ids.append(shape_ref["evidence_id"])
    plan = {
        "schema_version": "component_plan/1.0.0",
        "plan_id": "component-plan-" + "d" * 24,
        "plan_sha256": "0" * 64,
        "status": "PLANNED_UNAPPROVED",
        "target": {"target_id": "target-cu13", "name": "synthetic Cu13", "role": "finite cluster"},
        "model_family": "FINITE_CLUSTER",
        "scientific_role": "synthetic adapter fixture",
        "composition": {"Cu": 13},
        "component_roles": [],
        "topology_intent": None,
        "allowed_operation_intents": ["build_finite_metal_cluster"],
        "candidate_requests": [{
            "request_id": "candidate-request-001",
            "operation_id": "build_finite_metal_cluster",
            "intent": "Resolve the already-generated synthetic finite-cluster parameter candidates.",
            "parameter_paths": ["construction.shape", "construction.parameters"],
            "evidence_ids": request_evidence_ids,
        }],
        "source_facts": facts,
        "policy_choices": [],
        "constraints": [],
        "parameter_sources": [],
        "uncertainty_slots": [] if explicit_shape else [{
            "field_path": "shape",
            "status": "MISSING",
            "reason": "No source-backed shape claim distinguishes the synthetic candidates.",
            "evidence_ids": [slot_ref["evidence_id"]],
            "required_to_proceed": True,
        }],
        "decision_record_refs": [],
        "source_evidence_refs": deepcopy(refs),
        "source_artifact_refs": [],
        "provenance": {
            "project_id": "project-synthetic-198",
            "project_run_id": "run-synthetic-198",
            "manifest_sha256": "1" * 64,
            "frozen_docx_sha256": None,
            "source_document_sha256": "a" * 64,
            "source_type": "owner_intake",
            "profile_sha256": "2" * 64,
            "inventory_sha256": "3" * 64,
            "selection_sha256": "4" * 64,
            "input_context_sha256": "5" * 64,
            "compiler": "pipeline.semantic_component_plan/1.0.0",
        },
    }
    plan["plan_sha256"] = canonical_sha256({
        key: value for key, value in plan.items() if key != "plan_sha256"
    })

    candidates = [_candidate(formula_ref, "icosahedron")]
    if not explicit_shape:
        candidates.append(_candidate(formula_ref, "decahedron"))
    candidate_set = {
        "schema_version": "finite_cluster_candidate_set/1.0.0",
        "candidate_set_id": "",
        "candidate_set_sha256": "",
        "status": (
            "CANDIDATES_READY_SHAPE_CONSTRAINED"
            if explicit_shape else "CANDIDATES_READY_SHAPE_UNRESOLVED"
        ),
        "scope": "cluster",
        "source_composition": {
            "scope": "cluster",
            "formula_literal": "Cu13",
            "normalized_formula": "Cu13",
            "normalized_composition": {"Cu": 13},
            "total_atom_count": 13,
            "element": "Cu",
            "ordered_elements": ["Cu"],
            "is_alloy": False,
            "source_sha256": formula_ref["source_sha256"],
            "source_location": deepcopy(formula_ref["locator"]),
            "source_evidence_ref": deepcopy(formula_ref),
            "parser": {
                "name": "pymatgen.core.Composition",
                "element_validator": "pymatgen.core.Element",
                "version": "synthetic",
                "strict": True,
            },
        },
        "requested_atom_count": 13,
        "formula": "Cu13",
        "composition": {"Cu": 13},
        "element": "Cu",
        "ordered_elements": ["Cu"],
        "is_alloy": False,
        "source_evidence_refs": deepcopy([formula_ref, shape_ref] if explicit_shape else [formula_ref]),
        "geometry_candidates": candidates,
        "shape_resolution": {
            "status": (
                "EXPLICIT_CONSTRAINT_ONLY_NOT_SELECTED"
                if explicit_shape else "UNRESOLVED"
            ),
            "explicit_shape": "icosahedron" if explicit_shape else None,
            "evidence_ref": deepcopy(shape_ref) if explicit_shape else None,
            "selected_candidate_ids": [],
            "selection_status": "NOT_SELECTED",
        },
        "limits": {
            "max_icosahedron_shells": 6,
            "max_decahedron_p": 5,
            "max_decahedron_q": 5,
            "max_decahedron_r": 3,
            "max_octahedron_length": 8,
            "max_octahedron_cutoff": 4,
            "max_candidates": 128,
            "max_constructor_calls": 256,
            "max_target_atoms": 2000,
        },
        "generation": {
            "generator_id": "pipeline.finite_cluster_ase_candidates",
            "generator_version": "1.0.0",
            "ase_version": "3.30.0",
            "pymatgen_version": "synthetic",
            "deterministic": True,
            "constructor_calls": len(candidates),
            "candidate_count": len(candidates),
            "truncated": False,
            "limits": {
                "max_icosahedron_shells": 6,
                "max_decahedron_p": 5,
                "max_decahedron_q": 5,
                "max_decahedron_r": 3,
                "max_octahedron_length": 8,
                "max_octahedron_cutoff": 4,
                "max_candidates": 128,
                "max_constructor_calls": 256,
                "max_target_atoms": 2000,
            },
            "wulff_evidence_ids": [],
        },
        "rejected_candidates": [],
        "unresolved_slots": [] if explicit_shape else [{
            "field_path": "shape",
            "status": "MISSING",
            "reason": "No source-backed shape distinguishes the synthetic geometry candidates.",
            "evidence_ids": [],
            "required_to_proceed": True,
        }],
        "scientific_approval": False,
    }
    _reseal_candidate_set(candidate_set)

    parent_refs = {
        "semantic_intent_id": intent["intent_id"],
        "semantic_intent_sha256": intent["intent_sha256"],
        "component_plan_id": plan["plan_id"],
        "component_plan_sha256": plan["plan_sha256"],
        "candidate_set_id": candidate_set["candidate_set_id"],
        "candidate_set_sha256": candidate_set["candidate_set_sha256"],
        "project_id": plan["provenance"]["project_id"],
        "project_run_id": plan["provenance"]["project_run_id"],
    }
    return {
        "semantic_intent": intent,
        "component_plan": plan,
        "candidate_set": candidate_set,
        "parent_refs": parent_refs,
        "formula_ref": formula_ref,
        "shape_ref": shape_ref,
    }


def _policy(**updates):
    policy = {
        "policy_id": "finite-cluster-advisory-ranking",
        "policy_version": "1.0.0",
        "allowed_operations": ["rank_candidate_ids"],
        "model_ranking_enabled": True,
        "max_candidates": 12,
        "max_unresolved_slots": 12,
        "timeout_seconds": 5,
    }
    policy.update(updates)
    return policy


def _run(fixture, *, provider=None, policy=None, approvals=()):
    return resolve_finite_cluster_candidate_set(
        semantic_intent=fixture["semantic_intent"],
        component_plan=fixture["component_plan"],
        candidate_set=fixture["candidate_set"],
        parent_refs=fixture["parent_refs"],
        resolver_policy=policy or _policy(),
        approved_decision_records=list(approvals),
        provider=provider,
        model_id="synthetic-test-model",
    )


def _subset_provider(request, *, timeout_seconds):
    assert timeout_seconds == 5
    ids = request["candidate_ids"]
    assert len(ids) >= 1
    assert request["operation"] == "rank_candidate_ids"
    assert len(request["candidate_descriptions"]) == len(ids)
    assert all(
        "candidate_id" in item and "constructor" in item and "parameters" in item
        and "candidate_content_sha256" in item
        for item in request["candidate_descriptions"]
    )
    assert all("coordinates" not in repr(item).casefold() for item in request["candidate_descriptions"])
    assert request["source_backed_evidence"]
    if request["unresolved_slots"]:
        assert any(
            row["evidence_ref"]["evidence_id"] == "evidence-cu13-open-parameter"
            for row in request["source_backed_evidence"]
        )
        assert any(
            "Cu13 copper cluster" in row["snippet"]
            for row in request["source_backed_evidence"]
            if row["evidence_ref"]["evidence_id"] == "evidence-cu13-formula"
        )
    # Rank only the last item. The adapter must retain and append all omitted IDs.
    ranked = [ids[-1]]
    return {
        "ranked_candidate_ids": ranked,
        "reason_codes_by_candidate": {ids[-1]: ["INSUFFICIENT_EVIDENCE"]},
        "evidence_ids_by_candidate": {ids[-1]: []},
        "unresolved_slots": [{
            "slot_id": slot["slot_id"],
            "resolution": "UNRESOLVED / RETAIN_ALL",
            "candidate_ids": list(slot["candidate_ids"]),
            "evidence_ids": list(slot["evidence_ids"]),
        } for slot in request["unresolved_slots"]],
    }


def test_end_to_end_subset_ranking_reuses_real_core_and_retains_every_candidate():
    fixture = _fixture()
    result = _run(fixture, provider=_subset_provider)

    candidate_ids = [row["candidate_id"] for row in fixture["candidate_set"]["geometry_candidates"]]
    resolver_result = result["resolver_result"]
    assert resolver_result["ranked_candidate_ids"] == [candidate_ids[-1], candidate_ids[0]]
    assert {row["candidate_id"] for row in resolver_result["candidate_options"]} == set(candidate_ids)
    assert resolver_result["selected_candidate_ids"] == []
    assert result["retention_policy"] == "UNRESOLVED / RETAIN_ALL"
    assert result["unresolved_scientific_slots"][0]["candidate_ids"] == candidate_ids
    assert result["unresolved_scientific_slots"][0]["slot_id"] == "construction.shape"
    assert resolver_result["status"] == "RANKED_ADVISORY"
    assert resolver_result["proposed_decision_records"][0]["status"] == "AWAITING_USER_APPROVAL"
    assert resolver_result["proposed_decision_records"][0]["selected_value"] is None
    assert resolver_result["proposed_decision_records"][0]["approval_ref"] is None
    assert result["parent_refs"]["component_plan_sha256"] == fixture["component_plan"]["plan_sha256"]
    assert resolver_result["provenance"]["candidate_content_sha256"] == {
        row["candidate_id"]: row["candidate_sha256"]
        for row in fixture["candidate_set"]["geometry_candidates"]
    }
    assert fixture["formula_ref"]["source_type"] == "owner_intake"
    assert fixture["formula_ref"]["locator"]["kind"] == "line"


def test_source_backed_shape_filters_incompatible_candidates_before_resolver():
    fixture = _fixture(explicit_shape=True)
    result = _run(fixture, provider=_subset_provider)

    options = result["resolver_result"]["candidate_options"]
    assert len(options) == 1
    assert options[0]["candidate_id"] == fixture["candidate_set"]["geometry_candidates"][0]["candidate_id"]
    assert result["resolver_result"]["selected_candidate_ids"] == []
    assert fixture["candidate_set"]["shape_resolution"]["selected_candidate_ids"] == []
    assert result["resolver_result"]["requires_decision"] is False


def test_missing_provider_blocks_but_preserves_all_candidate_options():
    fixture = _fixture()
    result = _run(fixture, provider=None)

    assert result["status"] == "BLOCKED"
    assert result["availability_status"] == "PROVIDER_NOT_CONFIGURED"
    assert len(result["resolver_result"]["candidate_options"]) == 2
    assert result["resolver_result"]["selected_candidate_ids"] == []
    assert result["resolver_result"]["proposed_decision_records"][0]["status"] == "AWAITING_USER_APPROVAL"


def test_timeout_fails_closed_without_dropping_candidate_options():
    fixture = _fixture()

    def timeout_provider(request, *, timeout_seconds):
        raise TimeoutError("synthetic timeout")

    result = _run(fixture, provider=timeout_provider)
    assert result["status"] == "BLOCKED"
    assert result["availability_status"] == "PROVIDER_TIMEOUT"
    assert len(result["resolver_result"]["candidate_options"]) == 2
    assert result["resolver_result"]["selected_candidate_ids"] == []


def test_provider_cannot_resolve_or_narrow_unresolved_slot():
    fixture = _fixture()

    def overreaching_provider(request, *, timeout_seconds):
        response = _subset_provider(request, timeout_seconds=timeout_seconds)
        response["unresolved_slots"][0]["resolution"] = "RESOLVED"
        return response

    result = _run(fixture, provider=overreaching_provider)
    assert result["status"] == "BLOCKED"
    assert result["availability_status"] == "MALFORMED_PROVIDER_RESPONSE"
    assert len(result["resolver_result"]["candidate_options"]) == 2
    assert result["resolver_result"]["selected_candidate_ids"] == []


def test_invented_evidence_ref_is_rejected_and_options_survive():
    fixture = _fixture()

    def invented_evidence_provider(request, *, timeout_seconds):
        response = _subset_provider(request, timeout_seconds=timeout_seconds)
        candidate_id = response["ranked_candidate_ids"][0]
        response["reason_codes_by_candidate"][candidate_id] = ["EVIDENCE_SUPPORT"]
        response["evidence_ids_by_candidate"][candidate_id] = ["invented-evidence-id"]
        return response

    result = _run(fixture, provider=invented_evidence_provider)
    assert result["status"] == "BLOCKED"
    assert result["availability_status"] == "MALFORMED_PROVIDER_RESPONSE"
    assert len(result["resolver_result"]["candidate_options"]) == 2
    assert result["resolver_result"]["rationale_evidence_ids"] == []


def test_candidate_content_sha_tampering_is_rejected_before_model_call():
    fixture = _fixture()
    fixture["candidate_set"]["geometry_candidates"][0]["parameters"]["number_of_shells"] = 999
    _reseal_candidate_set(fixture["candidate_set"])
    called = False

    def provider(request, *, timeout_seconds):
        nonlocal called
        called = True
        return _subset_provider(request, timeout_seconds=timeout_seconds)

    with pytest.raises(FiniteClusterResolverAdapterError, match="candidate .* content SHA/ID/fingerprint mismatch"):
        _run(fixture, provider=provider)
    assert called is False


def test_component_plan_sha_tampering_is_rejected():
    fixture = _fixture()
    fixture["component_plan"]["source_facts"][0]["value"] = "Cu12"
    with pytest.raises(FiniteClusterResolverAdapterError, match="ComponentPlan parent SHA-256 mismatch"):
        _run(fixture, provider=_subset_provider)


def test_parent_ref_wrong_run_is_rejected():
    fixture = _fixture()
    fixture["parent_refs"]["project_run_id"] = "another-run"
    with pytest.raises(FiniteClusterResolverAdapterError, match="parent_refs.project_run_id"):
        _run(fixture, provider=_subset_provider)


def test_candidate_set_evidence_must_be_exact_same_run_plan_ref():
    fixture = _fixture()
    fixture["candidate_set"]["source_evidence_refs"][0]["source_uri"] = "owner-intake://other-run"
    _reseal_candidate_set(fixture["candidate_set"])
    with pytest.raises(FiniteClusterResolverAdapterError, match="not the exact same-Run ComponentPlan reference"):
        _run(fixture, provider=_subset_provider)


def test_provider_mutation_of_caller_owned_parent_is_detected_after_call():
    fixture = _fixture()

    def mutating_provider(request, *, timeout_seconds):
        fixture["component_plan"]["source_facts"][0]["value"] = "tampered outside copied request"
        return _subset_provider(request, timeout_seconds=timeout_seconds)

    with pytest.raises(FiniteClusterResolverAdapterError, match="caller-owned ComponentPlan mutated"):
        _run(fixture, provider=mutating_provider)


def test_pending_decision_record_cannot_be_reused_as_an_approval():
    fixture = _fixture()
    pending = _run(fixture, provider=None)["resolver_result"]["proposed_decision_records"][0]
    policy = _policy(
        model_ranking_enabled=False,
        deterministic_selection={
            "decision_id": pending["decision_id"],
            "decision_subject": pending["subject"],
            "candidate_id": pending["candidates"][0]["candidate_id"],
            "applicable_scope": pending["applicable_scope"],
        },
    )
    with pytest.raises(CandidateResolverContractError, match="not an explicit final user approval"):
        _run(fixture, provider=None, policy=policy, approvals=[pending])


def test_adapter_output_digest_is_stable_and_covers_resolver_result():
    fixture = _fixture()
    first = _run(fixture, provider=_subset_provider)
    second = _run(fixture, provider=_subset_provider)
    assert first["provenance"]["input_sha256"] == second["provenance"]["input_sha256"]
    assert first["provenance"]["output_sha256"] == second["provenance"]["output_sha256"]
    output_material = deepcopy(first)
    actual = output_material["provenance"].pop("output_sha256")
    assert actual == canonical_sha256(output_material)
