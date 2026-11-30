"""Bridge ComponentPlan -> deterministic topology candidates -> DecisionRecord resolver.

This adapter consumes only schema-valid ComponentPlan and source-backed FragmentRecords.
It does not parse source structures, generate coordinates, optimize geometry, evaluate
energies, or approve candidates. Those boundaries remain owned by the existing
Artifact, Provider, Validator, and Review/Approval lifecycle contracts.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .bundle import canonical_sha256
from .candidate_resolver import (
    RESOLVER_OPERATION,
    resolve_candidate_ids,
    validate_candidate_resolution_result,
)
from .semantic_component_plan import validate_component_plan
from .structure_candidates import generate_structure_candidates


def _validate_candidate_set(candidate_set: Mapping[str, Any]) -> None:
    try:
        from jsonschema import Draft202012Validator, FormatChecker
    except ImportError as exc:
        raise RuntimeError("StructureCandidateSet validation requires jsonschema") from exc
    schema_path = (
        Path(__file__).resolve().parents[2]
        / "docs" / "architecture" / "schemas" / "structure-candidate-set.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    errors = sorted(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(candidate_set),
        key=lambda error: (list(error.absolute_path), error.message),
    )
    if errors:
        details = [
            (".".join(str(part) for part in error.absolute_path) or "$")
            + " " + error.message
            for error in errors
        ]
        raise ValueError("StructureCandidateSet schema validation failed: " + "; ".join(details))


def build_and_resolve_candidates(
    component_plan: Mapping[str, Any],
    fragment_records: Sequence[Mapping[str, Any]],
    *,
    candidate_space: Mapping[str, Any],
    limits: Mapping[str, Any] | None = None,
    builder_context: Mapping[str, Any] | None = None,
    approved_decision_records: Sequence[Mapping[str, Any]] = (),
    resolver_policy: Mapping[str, Any] | None = None,
    ranking_provider: Callable[..., Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run the existing #97 generator and #98 resolver through their public contracts."""
    if not isinstance(component_plan, Mapping):
        raise TypeError("component_plan must be a Mapping")
    if not isinstance(fragment_records, Sequence) or isinstance(fragment_records, (str, bytes)):
        raise TypeError("fragment_records must be a sequence of validated FragmentRecords")
    if not fragment_records:
        return {
            "status": "NOT_RUN",
            "candidate_set": None,
            "candidate_resolution": None,
            "blockers": [{
                "code": "VERIFIED_FRAGMENT_RECORDS_REQUIRED",
                "message": "No verified FragmentRecords were supplied; the bridge will not invent atom IDs, donors, anchors, or connectivity.",
            }],
            "scientific_approval": False,
            "artifact_registration": "NOT_PERFORMED",
        }

    validate_component_plan(component_plan)
    candidate_set = generate_structure_candidates(
        component_plan,
        fragment_records,
        candidate_space=candidate_space,
        limits=limits,
        builder_context=builder_context,
        approved_decision_records=approved_decision_records,
    )
    if not isinstance(candidate_set, Mapping):
        raise TypeError("structure candidate engine returned no mapping")
    _validate_candidate_set(candidate_set)
    candidates = candidate_set.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return {
            "status": "BLOCKED",
            "candidate_set": dict(candidate_set),
            "candidate_resolution": None,
            "blockers": [{
                "code": str(candidate_set.get("status") or "CANDIDATE_GENERATION_BLOCKED"),
                "message": "The deterministic candidate engine produced no candidate IDs. See candidate_set.unresolved_slots and rejected_candidates.",
            }],
            "scientific_approval": False,
            "artifact_registration": "NOT_PERFORMED",
        }

    candidate_records: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates):
        if not isinstance(candidate, Mapping):
            raise ValueError(f"candidate_set.candidates[{index}] must be an object")
        candidate_id = candidate.get("candidate_id")
        expected_sha = candidate.get("candidate_sha256")
        content = {
            key: deepcopy(value)
            for key, value in candidate.items()
            if key not in {"candidate_id", "candidate_sha256", "status", "approval", "builder_request"}
        }
        actual_sha = canonical_sha256(content)
        if not isinstance(expected_sha, str) or actual_sha.lower() != expected_sha.lower():
            raise ValueError(f"candidate {candidate_id!r} content SHA-256 does not match the generator digest")
        candidate_records.append({
            "candidate_id": str(candidate_id),
            "content": content,
            "content_sha256": actual_sha,
        })

    policy = dict(resolver_policy or {
        "policy_id": "candidate-resolution-no-model-ranking",
        "policy_version": "1.0.0",
        "allowed_operations": [RESOLVER_OPERATION],
        "model_ranking_enabled": False,
        "max_candidates": min(128, max(1, len(candidate_records))),
        "max_unresolved_slots": 32,
        "timeout_seconds": 10,
    })
    if policy.get("model_ranking_enabled") is True and ranking_provider is None:
        # The resolver returns a precise BLOCKED result; do not silently turn off
        # an explicitly enabled ranking policy or invent a provider.
        pass

    resolution = resolve_candidate_ids(
        component_plan_id=str(candidate_set["parent_component_plan_id"]),
        component_plan_sha256=str(candidate_set["parent_component_plan_sha256"]),
        candidate_set_id=str(candidate_set["candidate_set_id"]),
        candidate_set_sha256=str(candidate_set["candidate_set_sha256"]),
        candidate_records=candidate_records,
        evidence_refs=list(candidate_set.get("source_evidence_refs") or []),
        approved_decision_records=approved_decision_records,
        # Candidate-set uncertainty remains separately visible below. The resolver
        # creates its own candidate-selection DecisionRecord when multiple IDs exist.
        unresolved_scientific_slots=[],
        resolver_policy=policy,
        provider=ranking_provider,
    )
    validate_candidate_resolution_result(resolution)

    pending = list(resolution.get("proposed_decision_records") or [])
    return {
        "status": "DECISION_REQUIRED" if pending else "CANDIDATES_READY_UNAPPROVED",
        "candidate_set": dict(candidate_set),
        "candidate_resolution": dict(resolution),
        "builder_requests": [
            deepcopy(candidate["builder_request"])
            for candidate in candidates
            if isinstance(candidate.get("builder_request"), Mapping)
            and candidate["builder_request"].get("status") == "READY_FOR_EXISTING_BUILDER"
        ],
        "unresolved_component_plan_slots": deepcopy(candidate_set.get("unresolved_slots") or []),
        "pending_decision_records": pending,
        "ranked_candidate_ids": list(resolution.get("ranked_candidate_ids") or []),
        "selected_candidate_ids": list(resolution.get("selected_candidate_ids") or []),
        "scientific_approval": False,
        "artifact_registration": "NOT_PERFORMED",
        "geometry_status": "NOT_GENERATED_BY_CANDIDATE_ENGINE",
        "energy_status": "NOT_SCHEDULED",
    }


__all__ = ["build_and_resolve_candidates"]
