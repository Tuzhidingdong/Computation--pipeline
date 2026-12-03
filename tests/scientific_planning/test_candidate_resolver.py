"""Synthetic contract tests for the bounded candidate-ID resolver."""
from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.candidate_resolver import (
    CandidateResolverContractError,
    resolve_candidate_ids,
    validate_candidate_resolution_result,
)


def _evidence():
    return {
        "evidence_id": "evidence-source-1",
        "source_type": "document",
        "source_sha256": "a" * 64,
        "locator": {"kind": "section", "value": "Synthetic fixture only"},
    }


def _candidates():
    records = []
    for candidate_id, atom_map in (
        ("candidate-A", {"atom-1": "fragment-1"}),
        ("candidate-B", {"atom-1": "fragment-2"}),
    ):
        content = {
            "fixture_label": "SYNTHETIC_NOT_SCIENTIFIC_EVIDENCE",
            "atom_lineage_fixture": atom_map,
        }
        records.append({
            "candidate_id": candidate_id,
            "content": content,
            "content_sha256": canonical_sha256(content),
        })
    return records


def _policy(**updates):
    value = {
        "policy_id": "candidate-id-ranking-policy",
        "policy_version": "1.0.0",
        "allowed_operations": ["rank_candidate_ids"],
        "model_ranking_enabled": True,
        "max_candidates": 12,
        "max_unresolved_slots": 12,
        "timeout_seconds": 5,
    }
    value.update(updates)
    return value


def _response(evidence_id="evidence-source-1"):
    return {
        "ranked_candidate_ids": ["candidate-B", "candidate-A"],
        "reason_codes_by_candidate": {
            "candidate-A": ["EVIDENCE_SUPPORT"],
            "candidate-B": ["UNRESOLVED_ALTERNATIVE"],
        },
        "evidence_ids_by_candidate": {
            "candidate-A": [evidence_id],
            "candidate-B": [],
        },
    }


def _slot(slot_id):
    return {
        "slot_id": slot_id,
        "question": f"Which explicit option resolves {slot_id}?",
        "candidate_ids": ["candidate-A", "candidate-B"],
        "evidence_ids": ["evidence-source-1"],
    }


def _approved_decision():
    evidence = _evidence()
    return {
        "decision_id": "decision-user-approved-candidate",
        "subject": "candidate_selection",
        "selection_mode": "A_EVIDENCE_OR_APPROVED_FACT",
        "status": "APPROVED_BY_USER",
        "selected_value": "candidate-A",
        "source_evidence_refs": [evidence],
        "policy_ref": None,
        "applicable_scope": "CandidateSet candidate-set-fixture",
        "candidates": [{
            "candidate_id": "candidate-A",
            "value": "candidate-A",
            "evidence_refs": [evidence],
            "compatibility_status": "ESTABLISHED",
        }, {
            "candidate_id": "candidate-B",
            "value": "candidate-B",
            "evidence_refs": [evidence],
            "compatibility_status": "NOT_ASSESSED",
        }],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": False,
        "approval_ref": {
            "object_type": "ApprovalRecord",
            "object_id": "approval-record-1",
            "schema_version": "1.0.0",
            "sha256": "b" * 64,
        },
        "missing_information": [],
        "minimum_questions": [],
    }


def _resolve(*, provider=None, slots=(), policy=None, approvals=(), records=None):
    return resolve_candidate_ids(
        component_plan_id="component-plan-fixture",
        component_plan_sha256="1" * 64,
        candidate_set_id="candidate-set-fixture",
        candidate_set_sha256="2" * 64,
        candidate_records=records or _candidates(),
        evidence_refs=[_evidence()],
        approved_decision_records=list(approvals),
        unresolved_scientific_slots=list(slots),
        resolver_policy=policy or _policy(),
        provider=provider,
        model_id="test-model",
    )


def _provider(response=None):
    value = response or _response()

    def call(request, *, timeout_seconds):
        assert request["operation"] == "rank_candidate_ids"
        assert request["candidate_ids"] == ["candidate-A", "candidate-B"]
        assert timeout_seconds == 5
        return deepcopy(value)

    return call


def test_valid_ranking_is_advisory_and_emits_schema_valid_pending_decision():
    result = _resolve(provider=_provider())

    assert result["ranked_candidate_ids"] == ["candidate-B", "candidate-A"]
    assert result["selected_candidate_ids"] == []
    assert result["requires_decision"] is True
    assert result["decision_status"] == "DECISION_REQUIRED"
    assert result["proposed_decision_records"][0]["status"] == "AWAITING_USER_APPROVAL"
    assert result["proposed_decision_records"][0]["selected_value"] is None
    assert result["proposed_decision_records"][0]["requires_user_approval"] is True
    assert result["rationale_evidence_ids"] == ["evidence-source-1"]
    validate_candidate_resolution_result(result)


@pytest.mark.parametrize(
    "ranking",
    [
        ["candidate-A", "invented-candidate"],
        ["candidate-A", "candidate-A"],
        ["candidate-A"],
    ],
)
def test_unknown_duplicate_or_incomplete_candidate_ids_are_rejected(ranking):
    response = _response()
    response["ranked_candidate_ids"] = ranking
    result = _resolve(provider=_provider(response))

    assert result["status"] == "BLOCKED"
    assert result["availability_status"] == "MALFORMED_PROVIDER_RESPONSE"
    assert result["ranked_candidate_ids"] == []
    assert result["requires_decision"] is True


def test_provider_cannot_invent_evidence_refs():
    response = _response(evidence_id="invented-evidence")
    result = _resolve(provider=_provider(response))

    assert result["status"] == "BLOCKED"
    assert result["availability_status"] == "MALFORMED_PROVIDER_RESPONSE"
    assert result["rationale_evidence_ids"] == []


def test_altered_candidate_content_hash_is_rejected_before_provider_call():
    records = _candidates()
    records[0]["content"]["atom_lineage_fixture"]["atom-1"] = "changed"
    with pytest.raises(CandidateResolverContractError, match="SHA-256 mismatch"):
        _resolve(provider=_provider(), records=records)


def test_scientific_topology_donor_charge_and_spin_alternatives_remain_pending():
    slots = [
        _slot("metal_core_topology"),
        _slot("donor_atom_assignment"),
        _slot("total_charge"),
        _slot("spin_multiplicity"),
    ]
    result = _resolve(provider=_provider(), slots=slots)

    assert result["ranked_candidate_ids"] == ["candidate-B", "candidate-A"]
    assert result["selected_candidate_ids"] == []
    assert result["requires_decision"] is True
    assert {item["subject"] for item in result["proposed_decision_records"]} == {
        "metal_core_topology", "donor_atom_assignment", "total_charge", "spin_multiplicity"
    }
    assert all(item["status"] == "AWAITING_USER_APPROVAL" for item in result["proposed_decision_records"])


def test_ranking_cannot_add_candidate_data_or_mark_anything_approved_or_frozen():
    original = _candidates()

    def mutating_provider(request, *, timeout_seconds):
        request["candidates"][0]["content"]["injected_bond"] = ["atom-1", "atom-999"]
        return _response()

    result = _resolve(provider=mutating_provider, records=original)

    assert "injected_bond" not in original[0]["content"]
    assert result["candidate_options"][0]["candidate_content_sha256"] == original[0]["content_sha256"]
    assert all(item["status"] == "AWAITING_USER_APPROVAL" for item in result["proposed_decision_records"])
    assert all(item["approval_ref"] is None for item in result["proposed_decision_records"])
    assert result["selected_candidate_ids"] == []


def test_missing_provider_blocks_ranking_but_preserves_all_alternatives():
    result = _resolve(provider=None)

    assert result["status"] == "BLOCKED"
    assert result["availability_status"] == "PROVIDER_NOT_CONFIGURED"
    assert result["ranked_candidate_ids"] == []
    assert result["unresolved_scientific_slots"][0]["candidate_ids"] == [
        "candidate-A", "candidate-B"
    ]
    assert result["proposed_decision_records"][0]["status"] == "AWAITING_USER_APPROVAL"


def test_provider_timeout_blocks_without_dropping_candidates():
    def timeout_provider(request, *, timeout_seconds):
        raise TimeoutError("synthetic timeout")

    result = _resolve(provider=timeout_provider)

    assert result["status"] == "BLOCKED"
    assert result["availability_status"] == "PROVIDER_TIMEOUT"
    assert result["ranked_candidate_ids"] == []
    assert len(result["candidate_options"]) == 2
    assert result["requires_decision"] is True


def test_deterministic_no_model_mode_preserves_unresolved_candidates():
    result = _resolve(
        provider=None,
        policy=_policy(model_ranking_enabled=False),
    )

    assert result["status"] == "DETERMINISTIC_ONLY"
    assert result["availability_status"] == "DISABLED_BY_POLICY"
    assert result["ranked_candidate_ids"] == []
    assert result["selected_candidate_ids"] == []
    assert result["requires_decision"] is True
    assert len(result["proposed_decision_records"]) == 1


def test_only_matching_existing_approved_decision_can_select_candidate():
    decision = _approved_decision()
    policy = _policy(
        model_ranking_enabled=False,
        deterministic_selection={
            "decision_id": decision["decision_id"],
            "decision_subject": "candidate_selection",
            "candidate_id": "candidate-A",
            "applicable_scope": "CandidateSet candidate-set-fixture",
        },
    )
    result = _resolve(policy=policy, approvals=[decision])

    assert result["selected_candidate_ids"] == ["candidate-A"]
    assert result["requires_decision"] is False
    assert result["decision_status"] == "NO_DECISION_REQUIRED"
    assert result["proposed_decision_records"] == []
    assert result["status"] == "DETERMINISTIC_ONLY"


def test_pending_decision_record_cannot_be_used_as_approval():
    pending = deepcopy(_approved_decision())
    pending["status"] = "AWAITING_USER_APPROVAL"
    policy = _policy(
        model_ranking_enabled=False,
        deterministic_selection={
            "decision_id": pending["decision_id"],
            "decision_subject": "candidate_selection",
            "candidate_id": "candidate-A",
            "applicable_scope": "CandidateSet candidate-set-fixture",
        },
    )
    with pytest.raises(CandidateResolverContractError, match="not an explicit final user approval"):
        _resolve(policy=policy, approvals=[pending])


def test_unresolved_slot_rejects_candidate_or_evidence_ids_outside_input():
    slot = _slot("spin_multiplicity")
    slot["candidate_ids"] = ["candidate-A", "candidate-unknown"]
    with pytest.raises(CandidateResolverContractError, match="out-of-set candidates"):
        _resolve(slots=[slot])

    slot = _slot("spin_multiplicity")
    slot["evidence_ids"] = ["invented-evidence"]
    with pytest.raises(CandidateResolverContractError, match="unsupplied EvidenceRefs"):
        _resolve(slots=[slot])


def test_provider_extra_fields_are_rejected():
    response = _response()
    response["selected_candidate_id"] = "candidate-B"
    result = _resolve(provider=_provider(response))

    assert result["status"] == "BLOCKED"
    assert result["availability_status"] == "MALFORMED_PROVIDER_RESPONSE"
    assert result["selected_candidate_ids"] == []


def test_input_and_output_hashes_are_present_and_stable():
    first = _resolve(provider=_provider())
    second = _resolve(provider=_provider())

    assert first["provenance"]["input_sha256"] == second["provenance"]["input_sha256"]
    assert first["provenance"]["output_sha256"] == second["provenance"]["output_sha256"]
    assert first["provenance"]["candidate_content_sha256"] == {
        item["candidate_id"]: item["candidate_content_sha256"]
        for item in first["candidate_options"]
    }


def test_approved_decision_from_another_scope_cannot_select_candidate():
    decision = _approved_decision()
    decision["applicable_scope"] = "CandidateSet some-other-set"
    policy = _policy(
        model_ranking_enabled=False,
        deterministic_selection={
            "decision_id": decision["decision_id"],
            "decision_subject": "candidate_selection",
            "candidate_id": "candidate-A",
            "applicable_scope": "CandidateSet candidate-set-fixture",
        },
    )
    with pytest.raises(CandidateResolverContractError, match="does not exactly match"):
        _resolve(policy=policy, approvals=[decision])


def test_approval_must_cover_all_current_candidate_alternatives():
    decision = _approved_decision()
    decision["candidates"] = decision["candidates"][:1]
    policy = _policy(
        model_ranking_enabled=False,
        deterministic_selection={
            "decision_id": decision["decision_id"],
            "decision_subject": "candidate_selection",
            "candidate_id": "candidate-A",
            "applicable_scope": "CandidateSet candidate-set-fixture",
        },
    )
    with pytest.raises(CandidateResolverContractError, match="do not exactly cover"):
        _resolve(policy=policy, approvals=[decision])
