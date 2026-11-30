"""Bounded candidate-ID resolver with the existing DecisionRecord handoff.

The raw ComponentPlan and StructureCandidateSet adapters remain pending until
Issues #96 and #97 publish their schemas. This module exposes a normalized core
and never writes to candidate data or lifecycle state.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from pathlib import Path
import json
import re
from typing import Any, Protocol

from .bundle import canonical_json, canonical_sha256
from .contracts import validate_object

CANDIDATE_RESOLUTION_SCHEMA_VERSION = "candidate_resolution_result/1.0.0"
RESOLVER_OPERATION = "rank_candidate_ids"
RUNTIME_ADAPTER_STATUS = "PENDING_UPSTREAM_SCHEMA_PUBLICATION"
_MAX_CANDIDATE_COUNT = 128
_MAX_SLOT_COUNT = 32
_MAX_CANDIDATE_PAYLOAD_BYTES = 2 * 1024 * 1024
_ALLOWED_REASON_CODES = frozenset({
    "EVIDENCE_SUPPORT",
    "EVIDENCE_CONTRADICTION",
    "POLICY_MATCH",
    "UNRESOLVED_ALTERNATIVE",
    "INSUFFICIENT_EVIDENCE",
})
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class CandidateResolverContractError(ValueError):
    """Raised when caller-supplied contracts, hashes or policy are invalid."""


class CandidateRankingProvider(Protocol):
    """Injectable structured-output transport; it receives IDs and read-only copies."""

    def __call__(
        self, request: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        ...


def _text(value: Any, field: str, *, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise CandidateResolverContractError(f"{field} must be a non-empty trimmed string")
    if len(value) > maximum:
        raise CandidateResolverContractError(f"{field} exceeds {maximum} characters")
    return value


def _sha256(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise CandidateResolverContractError(f"{field} must be a 64-character SHA-256 hex digest")
    return value.lower()


def _exact_keys(value: Mapping[str, Any], required: set[str], optional: set[str], field: str) -> None:
    missing = required - set(value)
    extra = set(value) - required - optional
    if missing or extra:
        raise CandidateResolverContractError(
            f"{field} keys invalid; missing={sorted(missing)}, extra={sorted(extra)}"
        )


def _normalise_candidate_records(
    records: Sequence[Mapping[str, Any]], maximum: int
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)) or not records:
        raise CandidateResolverContractError("candidate_records must be a non-empty sequence")
    if len(records) > maximum or len(records) > _MAX_CANDIDATE_COUNT:
        raise CandidateResolverContractError("candidate_records exceeds the bounded candidate limit")

    normalised: list[dict[str, Any]] = []
    hashes: dict[str, str] = {}
    total_bytes = 0
    for index, raw in enumerate(records):
        if not isinstance(raw, Mapping):
            raise CandidateResolverContractError(f"candidate_records[{index}] must be an object")
        _exact_keys(raw, {"candidate_id", "content", "content_sha256"}, set(), f"candidate_records[{index}]")
        candidate_id = _text(raw["candidate_id"], f"candidate_records[{index}].candidate_id")
        if candidate_id in hashes:
            raise CandidateResolverContractError(f"duplicate candidate ID: {candidate_id}")
        if not isinstance(raw["content"], Mapping):
            raise CandidateResolverContractError(f"candidate {candidate_id} content must be an object")
        candidate_content = deepcopy(dict(raw["content"]))
        expected_hash = _sha256(raw["content_sha256"], f"candidate {candidate_id}.content_sha256")
        try:
            actual_hash = canonical_sha256(candidate_content)
            total_bytes += len(canonical_json(candidate_content).encode("utf-8"))
        except (TypeError, ValueError) as exc:
            raise CandidateResolverContractError(f"candidate {candidate_id} content is not canonical JSON") from exc
        if actual_hash != expected_hash:
            raise CandidateResolverContractError(
                f"candidate {candidate_id} content SHA-256 mismatch: expected {expected_hash}, computed {actual_hash}"
            )
        normalised.append({
            "candidate_id": candidate_id,
            "content": candidate_content,
            "content_sha256": expected_hash,
        })
        hashes[candidate_id] = expected_hash

    if total_bytes > _MAX_CANDIDATE_PAYLOAD_BYTES:
        raise CandidateResolverContractError("candidate payloads exceed the 2 MiB resolver input bound")
    return normalised, hashes


def _normalise_evidence_refs(refs: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    if not isinstance(refs, Sequence) or isinstance(refs, (str, bytes)):
        raise CandidateResolverContractError("evidence_refs must be a sequence")
    result: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(refs):
        if not isinstance(raw, Mapping):
            raise CandidateResolverContractError(f"evidence_refs[{index}] must be an object")
        ref = deepcopy(dict(raw))
        try:
            validate_object(ref, "EvidenceRef")
        except (TypeError, ValueError) as exc:
            raise CandidateResolverContractError(
                f"evidence_refs[{index}] violates the existing EvidenceRef schema: {exc}"
            ) from exc
        evidence_id = ref["evidence_id"]
        if evidence_id in result:
            raise CandidateResolverContractError(f"duplicate EvidenceRef ID: {evidence_id}")
        result[evidence_id] = ref
    return result


def _normalise_approved_decisions(
    records: Sequence[Mapping[str, Any]], evidence_by_id: Mapping[str, Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        raise CandidateResolverContractError("approved_decision_records must be a sequence")
    result: dict[str, dict[str, Any]] = {}
    allowed_evidence_ids = set(evidence_by_id)
    for index, raw in enumerate(records):
        if not isinstance(raw, Mapping):
            raise CandidateResolverContractError(f"approved_decision_records[{index}] must be an object")
        decision = raw.get("decision_record") if isinstance(raw.get("decision_record"), Mapping) else raw
        decision = deepcopy(dict(decision))
        try:
            validate_object(decision, "DecisionRecord")
        except (TypeError, ValueError) as exc:
            raise CandidateResolverContractError(
                f"approved_decision_records[{index}] violates the existing DecisionRecord schema: {exc}"
            ) from exc
        if (
            decision.get("status") != "APPROVED_BY_USER"
            or not decision.get("approval_ref")
            or decision.get("selected_value") is None
            or decision.get("selection_mode") not in {"A_EVIDENCE_OR_APPROVED_FACT", "B_APPROVED_POLICY"}
        ):
            raise CandidateResolverContractError(
                f"DecisionRecord {decision.get('decision_id')} is not an explicit final user approval"
            )
        decision_id = decision["decision_id"]
        if decision_id in result:
            raise CandidateResolverContractError(f"duplicate approved DecisionRecord ID: {decision_id}")
        cited = {
            item.get("evidence_id")
            for item in decision.get("source_evidence_refs", [])
            if isinstance(item, Mapping)
        }
        for candidate in decision.get("candidates", []):
            cited.update(
                item.get("evidence_id")
                for item in candidate.get("evidence_refs", [])
                if isinstance(item, Mapping)
            )
        if not cited.issubset(allowed_evidence_ids):
            missing = sorted(cited - allowed_evidence_ids)
            raise CandidateResolverContractError(
                f"approved DecisionRecord {decision_id} cites EvidenceRefs not supplied to the resolver: {missing}"
            )
        result[decision_id] = decision
    return result


def _normalise_policy(policy: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(policy, Mapping):
        raise CandidateResolverContractError("resolver_policy must be an object")
    _exact_keys(
        policy,
        {
            "policy_id", "policy_version", "allowed_operations", "model_ranking_enabled",
            "max_candidates", "max_unresolved_slots", "timeout_seconds",
        },
        {"deterministic_selection"},
        "resolver_policy",
    )
    value = deepcopy(dict(policy))
    _text(value["policy_id"], "resolver_policy.policy_id")
    _text(value["policy_version"], "resolver_policy.policy_version")
    operations = value["allowed_operations"]
    if operations != [RESOLVER_OPERATION]:
        raise CandidateResolverContractError(
            f"resolver_policy.allowed_operations must be exactly [{RESOLVER_OPERATION!r}]"
        )
    if not isinstance(value["model_ranking_enabled"], bool):
        raise CandidateResolverContractError("resolver_policy.model_ranking_enabled must be boolean")
    maximum = value["max_candidates"]
    if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= _MAX_CANDIDATE_COUNT:
        raise CandidateResolverContractError(f"resolver_policy.max_candidates must be 1..{_MAX_CANDIDATE_COUNT}")
    slot_limit = value["max_unresolved_slots"]
    if isinstance(slot_limit, bool) or not isinstance(slot_limit, int) or not 1 <= slot_limit <= _MAX_SLOT_COUNT:
        raise CandidateResolverContractError(f"resolver_policy.max_unresolved_slots must be 1..{_MAX_SLOT_COUNT}")
    timeout = value["timeout_seconds"]
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 60:
        raise CandidateResolverContractError("resolver_policy.timeout_seconds must be between 1 and 60 seconds")
    selection = value.get("deterministic_selection")
    if selection is not None:
        if not isinstance(selection, Mapping):
            raise CandidateResolverContractError("resolver_policy.deterministic_selection must be an object")
        _exact_keys(
            selection,
            {"decision_id", "decision_subject", "candidate_id", "applicable_scope"},
            set(),
            "resolver_policy.deterministic_selection",
        )
        for name in ("decision_id", "decision_subject", "candidate_id", "applicable_scope"):
            _text(selection[name], f"resolver_policy.deterministic_selection.{name}")
        value["deterministic_selection"] = dict(selection)
    return value


def _normalise_slots(
    slots: Sequence[Mapping[str, Any]],
    candidate_ids: set[str],
    evidence_ids: set[str],
    maximum: int,
) -> list[dict[str, Any]]:
    if not isinstance(slots, Sequence) or isinstance(slots, (str, bytes)):
        raise CandidateResolverContractError("unresolved_scientific_slots must be a sequence")
    if len(slots) > maximum or len(slots) > _MAX_SLOT_COUNT:
        raise CandidateResolverContractError("unresolved_scientific_slots exceeds the policy limit")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(slots):
        if not isinstance(raw, Mapping):
            raise CandidateResolverContractError(f"unresolved_scientific_slots[{index}] must be an object")
        _exact_keys(raw, {"slot_id", "question", "candidate_ids", "evidence_ids"}, set(), f"unresolved slot {index}")
        slot_id = _text(raw["slot_id"], f"unresolved slot {index}.slot_id")
        question = _text(raw["question"], f"unresolved slot {index}.question", maximum=2000)
        if slot_id in seen:
            raise CandidateResolverContractError(f"duplicate unresolved scientific slot: {slot_id}")
        seen.add(slot_id)
        option_ids = raw["candidate_ids"]
        ref_ids = raw["evidence_ids"]
        if (
            not isinstance(option_ids, list)
            or not option_ids
            or any(not isinstance(item, str) for item in option_ids)
        ):
            raise CandidateResolverContractError(f"unresolved slot {slot_id}.candidate_ids must be a non-empty string list")
        if len(option_ids) != len(set(option_ids)):
            raise CandidateResolverContractError(f"unresolved slot {slot_id} contains duplicate candidate IDs")
        unknown_candidates = set(option_ids) - candidate_ids
        if unknown_candidates:
            raise CandidateResolverContractError(
                f"unresolved slot {slot_id} references out-of-set candidates: {sorted(unknown_candidates)}"
            )
        if (
            not isinstance(ref_ids, list)
            or any(not isinstance(item, str) for item in ref_ids)
            or len(ref_ids) != len(set(ref_ids))
        ):
            raise CandidateResolverContractError(f"unresolved slot {slot_id}.evidence_ids must be a unique string list")
        unknown_evidence = set(ref_ids) - evidence_ids
        if unknown_evidence:
            raise CandidateResolverContractError(
                f"unresolved slot {slot_id} references unsupplied EvidenceRefs: {sorted(unknown_evidence)}"
            )
        result.append({
            "slot_id": slot_id,
            "question": question,
            "candidate_ids": list(option_ids),
            "evidence_ids": list(ref_ids),
        })
    return result


def _selection_from_approved_record(
    policy: Mapping[str, Any],
    approved_by_id: Mapping[str, Mapping[str, Any]],
    candidate_ids: set[str],
) -> tuple[str | None, str | None]:
    selection = policy.get("deterministic_selection")
    if selection is None:
        return None, None
    candidate_id = selection["candidate_id"]
    if candidate_id not in candidate_ids:
        raise CandidateResolverContractError(
            "deterministic_selection candidate_id is not present in the input candidate set"
        )
    decision = approved_by_id.get(selection["decision_id"])
    if decision is None:
        raise CandidateResolverContractError(
            "deterministic_selection must reference an input, schema-valid, approved DecisionRecord"
        )
    if (
        decision.get("subject") != selection["decision_subject"]
        or decision.get("applicable_scope") != selection["applicable_scope"]
        or decision.get("selected_value") != candidate_id
        or decision.get("status") != "APPROVED_BY_USER"
        or not decision.get("approval_ref")
        or candidate_id not in {
            item.get("candidate_id")
            for item in decision.get("candidates", [])
            if isinstance(item, Mapping)
        }
    ):
        raise CandidateResolverContractError(
            "deterministic_selection does not exactly match the existing approved DecisionRecord and its candidate options"
        )
    return candidate_id, selection["decision_subject"]


def _decision_proposal(
    slot: Mapping[str, Any],
    evidence_by_id: Mapping[str, Mapping[str, Any]],
    candidate_set_id: str,
) -> dict[str, Any]:
    candidate_ids = list(slot["candidate_ids"])
    evidence = [deepcopy(evidence_by_id[item]) for item in slot["evidence_ids"]]
    candidates = [{
        "candidate_id": candidate_id,
        "value": candidate_id,
        "evidence_refs": [deepcopy(evidence_by_id[item]) for item in slot["evidence_ids"]],
        "compatibility_status": "NOT_ASSESSED",
    } for candidate_id in candidate_ids]
    decision_id = "candidate-resolver-choice-" + canonical_sha256({
        "candidate_set_id": candidate_set_id,
        "slot_id": slot["slot_id"],
        "candidate_ids": candidate_ids,
    })[:16]
    record = {
        "decision_id": decision_id,
        "subject": slot["slot_id"],
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "status": "AWAITING_USER_APPROVAL",
        "selected_value": None,
        "source_evidence_refs": evidence,
        "policy_ref": None,
        "applicable_scope": f"CandidateSet {candidate_set_id}",
        "candidates": candidates,
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [
            "Candidate ranking is advisory only and does not establish a scientifically correct alternative."
        ],
        "requires_user_approval": True,
        "approval_ref": None,
        "missing_information": [slot["slot_id"]],
        "minimum_questions": [{
            "question_id": decision_id + "-question",
            "question": slot["question"],
            "field_path": slot["slot_id"],
            "answer_type": "user_scientific_decision",
        }],
    }
    validate_object(record, "DecisionRecord")
    return record


def _validate_provider_response(
    response: Any,
    candidate_ids: list[str],
    evidence_ids: set[str],
) -> tuple[list[str], dict[str, list[str]], dict[str, list[str]]]:
    if not isinstance(response, Mapping):
        raise CandidateResolverContractError("provider response must be an object")
    _exact_keys(
        response,
        {"ranked_candidate_ids", "reason_codes_by_candidate", "evidence_ids_by_candidate"},
        set(),
        "provider response",
    )
    ranking = response["ranked_candidate_ids"]
    if not isinstance(ranking, list) or any(not isinstance(item, str) for item in ranking):
        raise CandidateResolverContractError("ranked_candidate_ids must be a list of candidate ID strings")
    if len(ranking) != len(set(ranking)):
        raise CandidateResolverContractError("ranked_candidate_ids contains duplicate IDs")
    if len(ranking) != len(candidate_ids) or set(ranking) != set(candidate_ids):
        raise CandidateResolverContractError("ranked_candidate_ids must be a permutation of the supplied candidate IDs")

    reason_map = response["reason_codes_by_candidate"]
    evidence_map = response["evidence_ids_by_candidate"]
    if not isinstance(reason_map, Mapping) or not isinstance(evidence_map, Mapping):
        raise CandidateResolverContractError("reason_codes_by_candidate and evidence_ids_by_candidate must be objects")
    expected_ids = set(candidate_ids)
    if set(reason_map) != expected_ids or set(evidence_map) != expected_ids:
        raise CandidateResolverContractError("provider reason/evidence maps must contain exactly the supplied candidate IDs")

    reasons: dict[str, list[str]] = {}
    citations: dict[str, list[str]] = {}
    for candidate_id in candidate_ids:
        codes = reason_map[candidate_id]
        refs = evidence_map[candidate_id]
        if not isinstance(codes, list) or any(not isinstance(code, str) for code in codes):
            raise CandidateResolverContractError(f"reason codes for {candidate_id} must be a string list")
        if len(codes) != len(set(codes)):
            raise CandidateResolverContractError(f"duplicate reason codes for {candidate_id}")
        if any(code not in _ALLOWED_REASON_CODES for code in codes):
            raise CandidateResolverContractError(f"unsupported reason code for {candidate_id}")
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            raise CandidateResolverContractError(f"evidence IDs for {candidate_id} must be a string list")
        if len(refs) != len(set(refs)):
            raise CandidateResolverContractError(f"duplicate evidence IDs for {candidate_id}")
        unknown = set(refs) - evidence_ids
        if unknown:
            raise CandidateResolverContractError(
                f"provider cited EvidenceRefs not supplied to the resolver: {sorted(unknown)}"
            )
        if any(code in {"EVIDENCE_SUPPORT", "EVIDENCE_CONTRADICTION"} for code in codes) and not refs:
            raise CandidateResolverContractError(
                f"evidence-related reason codes for {candidate_id} require supplied EvidenceRef IDs"
            )
        reasons[candidate_id] = list(codes)
        citations[candidate_id] = list(refs)
    return list(ranking), reasons, citations


def validate_candidate_resolution_result(result: Mapping[str, Any]) -> None:
    """Validate the public result schema and every proposed existing DecisionRecord."""
    try:
        from jsonschema import Draft202012Validator, FormatChecker
    except ImportError as exc:
        raise RuntimeError("CandidateResolutionResult validation requires jsonschema") from exc
    root = Path(__file__).resolve().parents[2]
    schema_path = root / "docs" / "architecture" / "schemas" / "candidate-resolution-result.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    errors = sorted(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(result),
        key=lambda error: (list(error.absolute_path), error.message),
    )
    if errors:
        details = [
            (".".join(str(part) for part in error.absolute_path) or "$:") + " " + error.message
            for error in errors
        ]
        raise ValueError("CandidateResolutionResult schema validation failed: " + "; ".join(details))

    candidate_options = result.get("candidate_options", [])
    candidate_ids = [item["candidate_id"] for item in candidate_options]
    if len(candidate_ids) != len(set(candidate_ids)):
        raise ValueError("CandidateResolutionResult contains duplicate candidate IDs")
    candidate_id_set = set(candidate_ids)
    ranked_ids = result.get("ranked_candidate_ids", [])
    if not set(ranked_ids).issubset(candidate_id_set):
        raise ValueError("CandidateResolutionResult ranks an ID outside the input candidate set")
    if result.get("status") == "RANKED_ADVISORY" and (len(ranked_ids) != len(candidate_ids) or set(ranked_ids) != candidate_id_set):
        raise ValueError("a RANKED_ADVISORY result must contain a full permutation of candidate IDs")
    if not set(result.get("selected_candidate_ids", [])).issubset(candidate_id_set):
        raise ValueError("CandidateResolutionResult selects an ID outside the input candidate set")
    if set(result.get("reason_codes_by_candidate", {})) - candidate_id_set:
        raise ValueError("CandidateResolutionResult reason codes refer to an unknown candidate ID")
    expected_hashes = {item["candidate_id"]: item["candidate_content_sha256"] for item in candidate_options}
    if result.get("provenance", {}).get("candidate_content_sha256") != expected_hashes:
        raise ValueError("CandidateResolutionResult candidate hashes do not match candidate options")

    proposed = result.get("proposed_decision_records", [])
    requires_decision = bool(proposed)
    if result.get("requires_decision") is not requires_decision:
        raise ValueError("requires_decision must match the proposed DecisionRecord list")
    expected_decision_status = "DECISION_REQUIRED" if requires_decision else "NO_DECISION_REQUIRED"
    if result.get("decision_status") != expected_decision_status:
        raise ValueError("decision_status does not match the proposed DecisionRecord list")
    if requires_decision and result.get("selected_candidate_ids"):
        raise ValueError("a result with unresolved DecisionRecords cannot select a candidate")
    for record in proposed:
        validate_object(record, "DecisionRecord")
        if (
            record.get("status") != "AWAITING_USER_APPROVAL"
            or record.get("selected_value") is not None
            or record.get("approval_ref") is not None
            or record.get("requires_user_approval") is not True
        ):
            raise ValueError("proposed DecisionRecords must remain pending existing user approval")

    output_material = deepcopy(dict(result))
    actual_output_sha256 = output_material.get("provenance", {}).pop("output_sha256", None)
    if actual_output_sha256 != canonical_sha256(output_material):
        raise ValueError("CandidateResolutionResult output SHA-256 mismatch")
def resolve_candidate_ids(
    *,
    component_plan_id: str,
    component_plan_sha256: str,
    candidate_set_id: str,
    candidate_set_sha256: str,
    candidate_records: Sequence[Mapping[str, Any]],
    evidence_refs: Sequence[Mapping[str, Any]],
    approved_decision_records: Sequence[Mapping[str, Any]],
    unresolved_scientific_slots: Sequence[Mapping[str, Any]],
    resolver_policy: Mapping[str, Any],
    provider: CandidateRankingProvider | None = None,
    resolver_id: str = "bounded-candidate-id-resolver",
    resolver_version: str = "1.0.0",
    model_id: str | None = None,
) -> dict[str, Any]:
    """Rank only supplied candidate IDs and bridge unresolved choices to DecisionRecords.

    candidate_records is the resolver's normalized adapter input. It contains
    candidate_id, content and content_sha256. The raw #96/#97 adapters are
    intentionally pending publication of those upstream schemas.
    """
    component_plan_id = _text(component_plan_id, "component_plan_id")
    component_plan_sha256 = _sha256(component_plan_sha256, "component_plan_sha256")
    candidate_set_id = _text(candidate_set_id, "candidate_set_id")
    candidate_set_sha256 = _sha256(candidate_set_sha256, "candidate_set_sha256")
    resolver_id = _text(resolver_id, "resolver_id")
    resolver_version = _text(resolver_version, "resolver_version")
    if model_id is not None:
        model_id = _text(model_id, "model_id")

    policy = _normalise_policy(resolver_policy)
    candidates, candidate_hashes = _normalise_candidate_records(
        candidate_records, policy["max_candidates"]
    )
    candidate_ids = [item["candidate_id"] for item in candidates]
    candidate_id_set = set(candidate_ids)
    evidence_by_id = _normalise_evidence_refs(evidence_refs)
    approved_by_id = _normalise_approved_decisions(approved_decision_records, evidence_by_id)
    slots = _normalise_slots(
        unresolved_scientific_slots,
        candidate_id_set,
        set(evidence_by_id),
        policy["max_unresolved_slots"],
    )
    selected_id, approved_subject = _selection_from_approved_record(policy, approved_by_id, candidate_id_set)

    remaining_slots = [item for item in slots if item["slot_id"] != approved_subject]
    if len(candidate_ids) > 1 and selected_id is None and not remaining_slots:
        remaining_slots = [{
            "slot_id": "candidate_selection",
            "question": "Which candidate ID, if any, represents the intended scientifically permissible alternative?",
            "candidate_ids": list(candidate_ids),
            "evidence_ids": [],
        }]

    input_material = {
        "component_plan_id": component_plan_id,
        "component_plan_sha256": component_plan_sha256,
        "candidate_set_id": candidate_set_id,
        "candidate_set_sha256": candidate_set_sha256,
        "candidate_content_sha256": candidate_hashes,
        "evidence_refs": list(evidence_by_id.values()),
        "approved_decision_ids": sorted(approved_by_id),
        "unresolved_scientific_slots": remaining_slots,
        "resolver_policy": policy,
        "resolver_id": resolver_id,
        "resolver_version": resolver_version,
    }
    input_sha256 = canonical_sha256(input_material)

    availability_status = "DISABLED_BY_POLICY"
    resolver_status = "DETERMINISTIC_ONLY"
    ranked_ids: list[str] = []
    reason_codes: dict[str, list[str]] = {}
    rationale_ids: set[str] = set()
    provider_response_sha256: str | None = None
    unavailable_reason: str | None = None

    if policy["model_ranking_enabled"]:
        if provider is None:
            availability_status = "PROVIDER_NOT_CONFIGURED"
            resolver_status = "BLOCKED"
            unavailable_reason = "Model ranking is enabled by policy but no provider is configured."
        else:
            request = {
                "operation": RESOLVER_OPERATION,
                "candidate_ids": list(candidate_ids),
                "candidates": deepcopy(candidates),
                "evidence_refs": deepcopy(list(evidence_by_id.values())),
                "allowed_operations": list(policy["allowed_operations"]),
                "output_contract": {
                    "ranked_candidate_ids": "permutation of candidate_ids",
                    "reason_codes_by_candidate": sorted(_ALLOWED_REASON_CODES),
                    "evidence_ids_by_candidate": "input EvidenceRef.evidence_id values only",
                },
            }
            try:
                raw_response = provider(deepcopy(request), timeout_seconds=float(policy["timeout_seconds"]))
                try:
                    provider_response_sha256 = canonical_sha256(raw_response)
                except (TypeError, ValueError):
                    provider_response_sha256 = None
                ranked_ids, reason_codes, citations = _validate_provider_response(
                    raw_response, candidate_ids, set(evidence_by_id)
                )
                rationale_ids = {
                    evidence_id for values in citations.values() for evidence_id in values
                }
                availability_status = "AVAILABLE"
                resolver_status = "RANKED_ADVISORY"
            except TimeoutError:
                availability_status = "PROVIDER_TIMEOUT"
                resolver_status = "BLOCKED"
                unavailable_reason = "Candidate ranking provider exceeded the policy timeout."
                ranked_ids, reason_codes = [], {}
            except CandidateResolverContractError as exc:
                availability_status = "MALFORMED_PROVIDER_RESPONSE"
                resolver_status = "BLOCKED"
                unavailable_reason = str(exc)
                ranked_ids, reason_codes = [], {}
            except Exception as exc:
                availability_status = "PROVIDER_UNAVAILABLE"
                resolver_status = "BLOCKED"
                unavailable_reason = f"Candidate ranking provider failed with {type(exc).__name__}."
                ranked_ids, reason_codes = [], {}

    for item in candidates:
        if canonical_sha256(item["content"]) != candidate_hashes[item["candidate_id"]]:
            raise CandidateResolverContractError(
                f"candidate {item['candidate_id']} content changed during resolver execution"
            )

    proposals = [
        _decision_proposal(slot, evidence_by_id, candidate_set_id)
        for slot in remaining_slots
    ]

    result: dict[str, Any] = {
        "schema_version": CANDIDATE_RESOLUTION_SCHEMA_VERSION,
        "resolution_id": "candidate-resolution-" + input_sha256[:20],
        "component_plan_id": component_plan_id,
        "component_plan_sha256": component_plan_sha256,
        "candidate_set_id": candidate_set_id,
        "candidate_set_sha256": candidate_set_sha256,
        "candidate_options": [
            {
                "candidate_id": candidate_id,
                "candidate_content_sha256": candidate_hashes[candidate_id],
            }
            for candidate_id in candidate_ids
        ],
        "ranked_candidate_ids": ranked_ids,
        "selected_candidate_ids": [selected_id] if selected_id is not None and not remaining_slots else [],
        "reason_codes_by_candidate": reason_codes,
        "rationale_evidence_ids": sorted(rationale_ids),
        "requires_decision": bool(proposals),
        "decision_status": "DECISION_REQUIRED" if proposals else "NO_DECISION_REQUIRED",
        "unresolved_scientific_slots": remaining_slots,
        "proposed_decision_records": proposals,
        "status": resolver_status,
        "availability_status": availability_status,
        "resolver": {
            "resolver_id": resolver_id,
            "resolver_version": resolver_version,
            "model_id": model_id if ranked_ids else None,
        },
        "policy": {
            "policy_id": policy["policy_id"],
            "policy_version": policy["policy_version"],
            "allowed_operations": list(policy["allowed_operations"]),
            "policy_sha256": canonical_sha256(policy),
        },
        "provenance": {
            "input_sha256": input_sha256,
            "output_sha256": "0" * 64,
            "candidate_content_sha256": candidate_hashes,
            "provider_response_sha256": provider_response_sha256,
            "approved_decision_ids": sorted(approved_by_id),
            "runtime_adapter_status": RUNTIME_ADAPTER_STATUS,
            "lifecycle_handoff": "EXISTING_REVIEW_APPROVAL_FREEZE_ONLY",
        },
    }
    if unavailable_reason:
        result["unavailable_reason"] = unavailable_reason

    output_material = deepcopy(result)
    output_material["provenance"].pop("output_sha256")
    result["provenance"]["output_sha256"] = canonical_sha256(output_material)
    validate_candidate_resolution_result(result)
    return result


__all__ = [
    "CANDIDATE_RESOLUTION_SCHEMA_VERSION",
    "RESOLVER_OPERATION",
    "RUNTIME_ADAPTER_STATUS",
    "CandidateResolverContractError",
    "CandidateRankingProvider",
    "resolve_candidate_ids",
    "validate_candidate_resolution_result",
]
}: {error.message}"
            for error in errors
        ]
        raise ValueError("CandidateResolutionResult schema validation failed: " + "; ".join(details))

    candidate_options = result.get("candidate_options", [])
    candidate_ids = [item["candidate_id"] for item in candidate_options]
    if len(candidate_ids) != len(set(candidate_ids)):
        raise ValueError("CandidateResolutionResult contains duplicate candidate IDs")
    candidate_id_set = set(candidate_ids)
    if not set(result.get("ranked_candidate_ids", [])).issubset(candidate_id_set):
        raise ValueError("CandidateResolutionResult ranks an ID outside the input candidate set")
    if result.get("status") == "RANKED_ADVISORY" and set(result.get("ranked_candidate_ids", [])) != candidate_id_set:
        raise ValueError("a RANKED_ADVISORY result must contain a full permutation of candidate IDs")
    if not set(result.get("selected_candidate_ids", [])).issubset(candidate_id_set):
        raise ValueError("CandidateResolutionResult selects an ID outside the input candidate set")
    if set(result.get("reason_codes_by_candidate", {})) - candidate_id_set:
        raise ValueError("CandidateResolutionResult reason codes refer to an unknown candidate ID")
    expected_hashes = {
        item["candidate_id"]: item["candidate_content_sha256"]
        for item in candidate_options
    }
    if result.get("provenance", {}).get("candidate_content_sha256") != expected_hashes:
        raise ValueError("CandidateResolutionResult candidate hashes do not match candidate options")

    proposed = result.get("proposed_decision_records", [])
    requires_decision = bool(proposed)
    if result.get("requires_decision") is not requires_decision:
        raise ValueError("requires_decision must match the proposed DecisionRecord list")
    expected_decision_status = "DECISION_REQUIRED" if requires_decision else "NO_DECISION_REQUIRED"
    if result.get("decision_status") != expected_decision_status:
        raise ValueError("decision_status does not match the proposed DecisionRecord list")
    if requires_decision and result.get("selected_candidate_ids"):
        raise ValueError("a result with unresolved DecisionRecords cannot select a candidate")
    for record in proposed:
        validate_object(record, "DecisionRecord")
        if (
            record.get("status") != "AWAITING_USER_APPROVAL"
            or record.get("selected_value") is not None
            or record.get("approval_ref") is not None
            or record.get("requires_user_approval") is not True
        ):
            raise ValueError("proposed DecisionRecords must remain pending existing user approval")

    output_material = deepcopy(dict(result))
    actual_output_sha256 = output_material.get("provenance", {}).pop("output_sha256", None)
    if actual_output_sha256 != canonical_sha256(output_material):
        raise ValueError("CandidateResolutionResult output SHA-256 mismatch")


def resolve_candidate_ids(
    *,
    component_plan_id: str,
    component_plan_sha256: str,
    candidate_set_id: str,
    candidate_set_sha256: str,
    candidate_records: Sequence[Mapping[str, Any]],
    evidence_refs: Sequence[Mapping[str, Any]],
    approved_decision_records: Sequence[Mapping[str, Any]],
    unresolved_scientific_slots: Sequence[Mapping[str, Any]],
    resolver_policy: Mapping[str, Any],
    provider: CandidateRankingProvider | None = None,
    resolver_id: str = "bounded-candidate-id-resolver",
    resolver_version: str = "1.0.0",
    model_id: str | None = None,
) -> dict[str, Any]:
    """Rank only supplied candidate IDs and bridge unresolved choices to DecisionRecords.

    candidate_records is the resolver's normalized adapter input. It contains
    candidate_id, content and content_sha256. The raw #96/#97 adapters are
    intentionally pending publication of those upstream schemas.
    """
    component_plan_id = _text(component_plan_id, "component_plan_id")
    component_plan_sha256 = _sha256(component_plan_sha256, "component_plan_sha256")
    candidate_set_id = _text(candidate_set_id, "candidate_set_id")
    candidate_set_sha256 = _sha256(candidate_set_sha256, "candidate_set_sha256")
    resolver_id = _text(resolver_id, "resolver_id")
    resolver_version = _text(resolver_version, "resolver_version")
    if model_id is not None:
        model_id = _text(model_id, "model_id")

    policy = _normalise_policy(resolver_policy)
    candidates, candidate_hashes = _normalise_candidate_records(
        candidate_records, policy["max_candidates"]
    )
    candidate_ids = [item["candidate_id"] for item in candidates]
    candidate_id_set = set(candidate_ids)
    evidence_by_id = _normalise_evidence_refs(evidence_refs)
    approved_by_id = _normalise_approved_decisions(approved_decision_records, evidence_by_id)
    slots = _normalise_slots(
        unresolved_scientific_slots,
        candidate_id_set,
        set(evidence_by_id),
        policy["max_unresolved_slots"],
    )
    selected_id, approved_subject = _selection_from_approved_record(policy, approved_by_id, candidate_id_set)

    remaining_slots = [item for item in slots if item["slot_id"] != approved_subject]
    if len(candidate_ids) > 1 and selected_id is None and not remaining_slots:
        remaining_slots = [{
            "slot_id": "candidate_selection",
            "question": "Which candidate ID, if any, represents the intended scientifically permissible alternative?",
            "candidate_ids": list(candidate_ids),
            "evidence_ids": [],
        }]

    input_material = {
        "component_plan_id": component_plan_id,
        "component_plan_sha256": component_plan_sha256,
        "candidate_set_id": candidate_set_id,
        "candidate_set_sha256": candidate_set_sha256,
        "candidate_content_sha256": candidate_hashes,
        "evidence_refs": list(evidence_by_id.values()),
        "approved_decision_ids": sorted(approved_by_id),
        "unresolved_scientific_slots": remaining_slots,
        "resolver_policy": policy,
        "resolver_id": resolver_id,
        "resolver_version": resolver_version,
    }
    input_sha256 = canonical_sha256(input_material)

    availability_status = "DISABLED_BY_POLICY"
    resolver_status = "DETERMINISTIC_ONLY"
    ranked_ids: list[str] = []
    reason_codes: dict[str, list[str]] = {}
    rationale_ids: set[str] = set()
    provider_response_sha256: str | None = None
    unavailable_reason: str | None = None

    if policy["model_ranking_enabled"]:
        if provider is None:
            availability_status = "PROVIDER_NOT_CONFIGURED"
            resolver_status = "BLOCKED"
            unavailable_reason = "Model ranking is enabled by policy but no provider is configured."
        else:
            request = {
                "operation": RESOLVER_OPERATION,
                "candidate_ids": list(candidate_ids),
                "candidates": deepcopy(candidates),
                "evidence_refs": deepcopy(list(evidence_by_id.values())),
                "allowed_operations": list(policy["allowed_operations"]),
                "output_contract": {
                    "ranked_candidate_ids": "permutation of candidate_ids",
                    "reason_codes_by_candidate": sorted(_ALLOWED_REASON_CODES),
                    "evidence_ids_by_candidate": "input EvidenceRef.evidence_id values only",
                },
            }
            try:
                raw_response = provider(deepcopy(request), timeout_seconds=float(policy["timeout_seconds"]))
                try:
                    provider_response_sha256 = canonical_sha256(raw_response)
                except (TypeError, ValueError):
                    provider_response_sha256 = None
                ranked_ids, reason_codes, citations = _validate_provider_response(
                    raw_response, candidate_ids, set(evidence_by_id)
                )
                rationale_ids = {
                    evidence_id for values in citations.values() for evidence_id in values
                }
                availability_status = "AVAILABLE"
                resolver_status = "RANKED_ADVISORY"
            except TimeoutError:
                availability_status = "PROVIDER_TIMEOUT"
                resolver_status = "BLOCKED"
                unavailable_reason = "Candidate ranking provider exceeded the policy timeout."
                ranked_ids, reason_codes = [], {}
            except CandidateResolverContractError as exc:
                availability_status = "MALFORMED_PROVIDER_RESPONSE"
                resolver_status = "BLOCKED"
                unavailable_reason = str(exc)
                ranked_ids, reason_codes = [], {}
            except Exception as exc:
                availability_status = "PROVIDER_UNAVAILABLE"
                resolver_status = "BLOCKED"
                unavailable_reason = f"Candidate ranking provider failed with {type(exc).__name__}."
                ranked_ids, reason_codes = [], {}

    for item in candidates:
        if canonical_sha256(item["content"]) != candidate_hashes[item["candidate_id"]]:
            raise CandidateResolverContractError(
                f"candidate {item['candidate_id']} content changed during resolver execution"
            )

    proposals = [
        _decision_proposal(slot, evidence_by_id, candidate_set_id)
        for slot in remaining_slots
    ]

    result: dict[str, Any] = {
        "schema_version": CANDIDATE_RESOLUTION_SCHEMA_VERSION,
        "resolution_id": "candidate-resolution-" + input_sha256[:20],
        "component_plan_id": component_plan_id,
        "component_plan_sha256": component_plan_sha256,
        "candidate_set_id": candidate_set_id,
        "candidate_set_sha256": candidate_set_sha256,
        "candidate_options": [
            {
                "candidate_id": candidate_id,
                "candidate_content_sha256": candidate_hashes[candidate_id],
            }
            for candidate_id in candidate_ids
        ],
        "ranked_candidate_ids": ranked_ids,
        "selected_candidate_ids": [selected_id] if selected_id is not None and not remaining_slots else [],
        "reason_codes_by_candidate": reason_codes,
        "rationale_evidence_ids": sorted(rationale_ids),
        "requires_decision": bool(proposals),
        "decision_status": "DECISION_REQUIRED" if proposals else "NO_DECISION_REQUIRED",
        "unresolved_scientific_slots": remaining_slots,
        "proposed_decision_records": proposals,
        "status": resolver_status,
        "availability_status": availability_status,
        "resolver": {
            "resolver_id": resolver_id,
            "resolver_version": resolver_version,
            "model_id": model_id if ranked_ids else None,
        },
        "policy": {
            "policy_id": policy["policy_id"],
            "policy_version": policy["policy_version"],
            "allowed_operations": list(policy["allowed_operations"]),
            "policy_sha256": canonical_sha256(policy),
        },
        "provenance": {
            "input_sha256": input_sha256,
            "output_sha256": "0" * 64,
            "candidate_content_sha256": candidate_hashes,
            "provider_response_sha256": provider_response_sha256,
            "approved_decision_ids": sorted(approved_by_id),
            "runtime_adapter_status": RUNTIME_ADAPTER_STATUS,
            "lifecycle_handoff": "EXISTING_REVIEW_APPROVAL_FREEZE_ONLY",
        },
    }
    if unavailable_reason:
        result["unavailable_reason"] = unavailable_reason

    output_material = deepcopy(result)
    output_material["provenance"].pop("output_sha256")
    result["provenance"]["output_sha256"] = canonical_sha256(output_material)
    validate_candidate_resolution_result(result)
    return result


__all__ = [
    "CANDIDATE_RESOLUTION_SCHEMA_VERSION",
    "RESOLVER_OPERATION",
    "RUNTIME_ADAPTER_STATUS",
    "CandidateResolverContractError",
    "CandidateRankingProvider",
    "resolve_candidate_ids",
    "validate_candidate_resolution_result",
]
