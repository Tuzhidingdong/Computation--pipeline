"""Single-path bridge from ComponentPlan to SemanticIntent, parameter candidates and Resolver.

The bridge deliberately keeps SemanticIntent optional: a missing semantic provider
blocks only semantic interpretation, not deterministic source parsing/enumeration.
It does not invoke Builder or claim scientific approval.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from .bundle import canonical_sha256
from .candidate_resolver import (
    resolve_candidate_ids,
    validate_candidate_resolution_result,
)
from .finite_cluster_parameter_engine import (
    DEFAULT_ENGINE_LIMITS,
    FiniteClusterIntentAdapter,
    ParentArtifactRef,
    SizeEnumerationPolicy,
    SourceBoundValue,
    build_finite_cluster_parameter_candidates,
    validate_finite_cluster_parameter_candidate_set,
)
from .semantic_intent_frontend import (
    compile_semantic_intent,
    validate_semantic_intent,
)

INTEGRATION_SCHEMA_VERSION = "finite_cluster_modelrecipe_integration/1.0.0"
DEFAULT_RESOLVER_POLICY = {
    "policy_id": "finite-cluster-modelrecipe-resolver",
    "policy_version": "1.0.0",
    "allowed_operations": ["rank_candidate_ids"],
    # The default is intentionally deterministic. No model preference selects
    # a candidate and every alternative remains available for owner review.
    "model_ranking_enabled": False,
    "max_candidates": 128,
    "max_unresolved_slots": 32,
    "timeout_seconds": 10,
}


class FiniteClusterIntegrationError(ValueError):
    """Invalid cross-stage identity, evidence or candidate contract."""


def _mapping(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise FiniteClusterIntegrationError(f"{field} must be an object")
    return value


def _sha(value: Any, field: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise FiniteClusterIntegrationError(f"{field} must be a 64-character SHA-256")
    try:
        int(value, 16)
    except ValueError as exc:
        raise FiniteClusterIntegrationError(f"{field} must be hexadecimal") from exc
    return value.lower()


def _verify_component_plan(plan: Mapping[str, Any]) -> tuple[str, str, dict[str, dict[str, Any]]]:
    value = _mapping(plan, "component_plan")
    if value.get("schema_version") != "component_plan/1.0.0":
        raise FiniteClusterIntegrationError("unsupported ComponentPlan schema")
    if value.get("status") not in {"PLANNED_UNAPPROVED", "BLOCKED"}:
        raise FiniteClusterIntegrationError("ComponentPlan must remain unapproved")
    plan_id = value.get("plan_id")
    if not isinstance(plan_id, str) or not plan_id.strip():
        raise FiniteClusterIntegrationError("ComponentPlan plan_id is missing")
    plan_sha = _sha(value.get("plan_sha256"), "component_plan.plan_sha256")
    body = {key: deepcopy(item) for key, item in value.items() if key != "plan_sha256"}
    if canonical_sha256(body) != plan_sha:
        raise FiniteClusterIntegrationError("ComponentPlan body SHA-256 mismatch")
    raw_refs = value.get("source_evidence_refs")
    if not isinstance(raw_refs, list) or not raw_refs:
        raise FiniteClusterIntegrationError("ComponentPlan has no source EvidenceRefs")
    refs: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(raw_refs):
        ref = dict(_mapping(raw, f"component_plan.source_evidence_refs[{index}]"))
        evidence_id = ref.get("evidence_id")
        if not isinstance(evidence_id, str) or not evidence_id:
            raise FiniteClusterIntegrationError("ComponentPlan EvidenceRef has no evidence_id")
        if evidence_id in refs:
            raise FiniteClusterIntegrationError(f"duplicate ComponentPlan EvidenceRef {evidence_id}")
        refs[evidence_id] = ref
    return plan_id, plan_sha, refs


def _fact_value(row: Mapping[str, Any]) -> tuple[Any, str | None]:
    value = row.get("raw_value")
    if value is None:
        value = row.get("value")
    if value is None:
        value = row.get("normalized_value")
    unit = row.get("unit")
    if isinstance(value, Mapping):
        unit = unit or value.get("unit")
    return deepcopy(value), str(unit) if unit is not None else None


def _fact_path(row: Mapping[str, Any]) -> str:
    value = row.get("field_path")
    return value.strip().casefold().replace("-", "_") if isinstance(value, str) else ""


def _all_source_facts(
    component_plan: Mapping[str, Any],
    semantic_intent: Mapping[str, Any] | None,
    refs_by_id: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    raw = component_plan.get("source_facts")
    if isinstance(raw, list):
        result.extend(dict(item) for item in raw if isinstance(item, Mapping))
    if semantic_intent is not None:
        projection = semantic_intent.get("parameter_projection")
        projection = projection if isinstance(projection, Mapping) else {}
        projected = projection.get("source_facts")
        if isinstance(projected, list):
            for item in projected:
                if not isinstance(item, Mapping):
                    continue
                row = dict(item)
                ids = row.get("evidence_ids")
                if not isinstance(ids, list) or not ids:
                    continue
                # SemanticIntent may use only the exact same-Run EvidenceRefs
                # already retained by this ComponentPlan.
                for evidence_id in ids:
                    ref = refs_by_id.get(str(evidence_id))
                    intent_ref = next(
                        (x for x in semantic_intent.get("source_evidence_refs", [])
                         if isinstance(x, Mapping) and x.get("evidence_id") == evidence_id),
                        None,
                    )
                    if ref is None or intent_ref is None or dict(ref) != dict(intent_ref):
                        raise FiniteClusterIntegrationError(
                            f"SemanticIntent EvidenceRef {evidence_id!r} is not an exact same-Run ComponentPlan reference"
                        )
                result.append(row)
    return result


def _unique_bound(
    rows: Sequence[Mapping[str, Any]],
    refs_by_id: Mapping[str, Mapping[str, Any]],
    matches,
    label: str,
) -> SourceBoundValue | None:
    candidates: list[SourceBoundValue] = []
    fingerprints: set[str] = set()
    for row in rows:
        path = _fact_path(row)
        if not matches(path):
            continue
        ids = row.get("evidence_ids")
        if not isinstance(ids, list) or not ids:
            continue
        evidence_id = next((str(item) for item in ids if str(item) in refs_by_id), None)
        if evidence_id is None:
            continue
        value, unit = _fact_value(row)
        fingerprint = canonical_sha256({"value": value, "unit": unit})
        if fingerprint in fingerprints:
            continue
        fingerprints.add(fingerprint)
        candidates.append(SourceBoundValue(
            value=value,
            evidence_ref=refs_by_id[evidence_id],
            source_field=str(row.get("field_path") or label),
            unit=unit,
        ))
    if len(candidates) > 1:
        raise FiniteClusterIntegrationError(
            f"conflicting source-backed values exist for {label}; no candidate was selected"
        )
    return candidates[0] if candidates else None


def build_finite_cluster_intent_adapter(
    component_plan: Mapping[str, Any],
    semantic_intent: Mapping[str, Any] | None = None,
) -> FiniteClusterIntentAdapter:
    """Project only exact source facts into the parameter engine's stable input."""
    plan_id, plan_sha, refs_by_id = _verify_component_plan(component_plan)
    if semantic_intent is not None:
        validate_semantic_intent(semantic_intent)
        intent_id = str(semantic_intent["intent_id"])
        intent_sha = str(semantic_intent["intent_sha256"])
        for ref in semantic_intent.get("source_evidence_refs", []):
            evidence_id = str(ref.get("evidence_id") or "")
            if evidence_id not in refs_by_id or dict(refs_by_id[evidence_id]) != dict(ref):
                raise FiniteClusterIntegrationError(
                    f"SemanticIntent source {evidence_id!r} is not bound to this Project Run"
                )
        semantic_ref = ParentArtifactRef("SEMANTIC_INTENT", intent_id, intent_sha)
    else:
        semantic_ref = None

    facts = _all_source_facts(component_plan, semantic_intent, refs_by_id)
    formula = _unique_bound(
        facts, refs_by_id,
        lambda p: p.endswith(".cluster_formula") or p.endswith(".metal_core.formula"),
        "cluster formula",
    )
    element = _unique_bound(
        facts, refs_by_id,
        lambda p: p == "composition.element" or p.endswith(".cluster_element") or p.endswith(".composition.element"),
        "cluster element",
    )
    atom_count = _unique_bound(
        facts, refs_by_id,
        lambda p: p == "atom_count" or p.endswith(".cluster_atom_count") or p.endswith(".atom_count"),
        "cluster atom count",
    )
    shape = _unique_bound(
        facts, refs_by_id,
        lambda p: p == "structure.shape" or p.endswith(".cluster_shape") or p.endswith(".structure.shape") or p == "construction.shape",
        "cluster shape",
    )
    scale_names = (
        "pair_distance", "nearest_neighbor_distance", "nearest_neighbour_distance",
        "core_shell_distance",
    )
    scale_claims = []
    for row in facts:
        path = _fact_path(row)
        if not any(path.endswith(name) for name in scale_names):
            continue
        ids = row.get("evidence_ids")
        if not isinstance(ids, list) or not ids:
            continue
        evidence_id = next((str(item) for item in ids if str(item) in refs_by_id), None)
        if evidence_id is None:
            continue
        value, unit = _fact_value(row)
        if isinstance(value, Mapping) and "kind" in value and unit is None:
            unit = value.get("unit")
        scale_claims.append(SourceBoundValue(
            value=value, evidence_ref=refs_by_id[evidence_id],
            source_field=str(row.get("field_path") or "geometry_scale"),
            unit=str(unit) if unit is not None else None,
        ))
    crystal_structure = _unique_bound(
        facts, refs_by_id,
        lambda p: p.endswith(".crystal_structure") or p.endswith(".lattice_structure"),
        "crystal structure",
    )
    phase = _unique_bound(
        facts, refs_by_id, lambda p: p.endswith(".phase"), "phase",
    )
    alloy_ordering = _unique_bound(
        facts, refs_by_id,
        lambda p: p.endswith(".alloy_site_ordering") or p.endswith(".site_ordering"),
        "alloy site ordering",
    )
    return FiniteClusterIntentAdapter(
        component_plan_ref=ParentArtifactRef("COMPONENT_PLAN", plan_id, plan_sha),
        semantic_intent_ref=semantic_ref,
        formula=formula,
        element=element,
        atom_count=atom_count,
        shape=shape,
        geometry_scale_claims=tuple(scale_claims),
        crystal_structure=crystal_structure,
        phase=phase,
        alloy_site_ordering=alloy_ordering,
    )


def _semantic_evidence_sources(component_plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Build bounded excerpts only from selected-target, source-bound ComponentPlan facts."""
    refs = {
        str(item.get("evidence_id")): dict(item)
        for item in component_plan.get("source_evidence_refs", [])
        if isinstance(item, Mapping) and item.get("evidence_id")
    }
    excerpts: dict[str, list[str]] = {}
    allowed_tokens = (
        "formula", "composition", "shape", "cluster",
        "metal_core", "ligand", "fragment", "support", "scientific_role",
        "model_family", "constraint",
    )
    for row in component_plan.get("source_facts", []):
        if not isinstance(row, Mapping):
            continue
        path = _fact_path(row)
        if not any(token in path for token in allowed_tokens):
            continue
        ids = row.get("evidence_ids")
        if not isinstance(ids, list):
            continue
        value, _unit = _fact_value(row)
        if value is None:
            continue
        excerpt = f"{row.get('field_path')}: {json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)}"
        if len(excerpt.encode("utf-8")) > 2048:
            continue
        for evidence_id in ids:
            key = str(evidence_id)
            if key not in refs:
                continue
            excerpts.setdefault(key, []).append(excerpt)
    sources = []
    for evidence_id in sorted(excerpts):
        ref = refs[evidence_id]
        if not isinstance(ref.get("source_uri"), str) or not ref.get("source_uri"):
            continue
        excerpt = "\n".join(dict.fromkeys(excerpts[evidence_id]))
        if excerpt.strip():
            sources.append({"evidence_ref": ref, "excerpt": excerpt})
    return sources[:32]


def _resolver_policy(
    value: Mapping[str, Any] | None,
    candidate_count: int,
    candidate_set_id: str,
    approved_decision_records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    policy = deepcopy(dict(value)) if isinstance(value, Mapping) else deepcopy(DEFAULT_RESOLVER_POLICY)
    policy["max_candidates"] = min(
        int(policy.get("max_candidates", 128)),
        max(1, candidate_count),
        128,
    )
    selection_decisions = []
    for raw in approved_decision_records:
        if not isinstance(raw, Mapping):
            continue
        decision = raw.get("decision_record") if isinstance(raw.get("decision_record"), Mapping) else raw
        if decision.get("subject") == "finite_cluster_candidate_selection":
            selection_decisions.append(dict(decision))
    if len(selection_decisions) > 1:
        raise FiniteClusterIntegrationError("multiple approved finite-cluster candidate-selection DecisionRecords were supplied")
    if selection_decisions and "deterministic_selection" not in policy:
        decision = selection_decisions[0]
        approved_scope = str(decision.get("applicable_scope") or "")
        if not approved_scope.startswith("CandidateSet ") or not approved_scope[len("CandidateSet "):].strip():
            raise FiniteClusterIntegrationError("approved candidate-selection DecisionRecord must retain its original CandidateSet scope")
        # A Lifecycle-approved Dossier can be attached to a child Run. Its
        # ComponentPlan SHA (and whole CandidateSet SHA) can change, but this
        # approval is rebound only if Resolver verifies every current candidate
        # ID and every current same-Run EvidenceRef exactly.
        selected_id = decision.get("selected_value")
        policy["deterministic_selection"] = {
            "decision_id": str(decision.get("decision_id") or ""),
            "decision_subject": "finite_cluster_candidate_selection",
            "candidate_id": str(selected_id or ""),
            "applicable_scope": approved_scope,
        }
    return policy


def resolve_parameter_candidates(
    component_plan: Mapping[str, Any],
    candidate_set: Mapping[str, Any],
    *,
    semantic_intent: Mapping[str, Any] | None = None,
    resolver_policy: Mapping[str, Any] | None = None,
    approved_decision_records: Sequence[Mapping[str, Any]] = (),
    ranking_provider=None,
) -> dict[str, Any]:
    """Send only immutable Python-generated candidate IDs/content hashes to Resolver."""
    plan_id, plan_sha, refs_by_id = _verify_component_plan(component_plan)
    validate_finite_cluster_parameter_candidate_set(candidate_set)
    upstream = candidate_set.get("upstream") or {}
    plan_ref = upstream.get("component_plan_ref") or {}
    if plan_ref.get("artifact_id") != plan_id or plan_ref.get("sha256") != plan_sha:
        raise FiniteClusterIntegrationError("parameter candidate set is not bound to the exact ComponentPlan")
    intent_ref = upstream.get("semantic_intent_ref")
    if semantic_intent is not None:
        validate_semantic_intent(semantic_intent)
        if (
            not isinstance(intent_ref, Mapping)
            or intent_ref.get("artifact_id") != semantic_intent.get("intent_id")
            or intent_ref.get("sha256") != semantic_intent.get("intent_sha256")
        ):
            raise FiniteClusterIntegrationError("parameter candidate set is not bound to the exact SemanticIntent")
    elif intent_ref is not None:
        raise FiniteClusterIntegrationError("candidate set names a SemanticIntent that was not supplied")

    candidate_rows = candidate_set.get("geometry_candidates")
    if not isinstance(candidate_rows, list) or not candidate_rows:
        return {
            "status": "NOT_RUN_NO_GEOMETRY_CANDIDATES",
            "candidate_resolution": None,
            "candidate_ids": [],
        }
    records = []
    for index, row in enumerate(candidate_rows):
        candidate = dict(_mapping(row, f"geometry_candidates[{index}]"))
        candidate_id = candidate.get("candidate_id")
        candidate_sha = _sha(candidate.get("candidate_sha256"), f"{candidate_id}.candidate_sha256")
        content = {
            key: deepcopy(item)
            for key, item in candidate.items()
            if key not in {"candidate_id", "candidate_sha256"}
        }
        if canonical_sha256(content) != candidate_sha:
            raise FiniteClusterIntegrationError(f"candidate {candidate_id} content SHA-256 mismatch")
        records.append({
            "candidate_id": str(candidate_id),
            "content": content,
            "content_sha256": candidate_sha,
        })

    evidence_refs = list(refs_by_id.values())
    evidence_ids = sorted(refs_by_id)
    candidate_ids = [row["candidate_id"] for row in records]
    unresolved_slots = [{
        "slot_id": "finite_cluster_candidate_selection",
        "question": (
            "Review the complete deterministic candidate set and select an option only "
            "through the existing owner DecisionRecord approval workflow."
        ),
        "candidate_ids": candidate_ids,
        "evidence_ids": evidence_ids,
    }]
    policy = _resolver_policy(
        resolver_policy, len(records), str(candidate_set["candidate_set_id"]),
        approved_decision_records,
    )
    result = resolve_candidate_ids(
        component_plan_id=plan_id,
        component_plan_sha256=plan_sha,
        candidate_set_id=str(candidate_set["candidate_set_id"]),
        candidate_set_sha256=str(candidate_set["candidate_set_sha256"]),
        candidate_records=records,
        evidence_refs=evidence_refs,
        approved_decision_records=list(approved_decision_records or []),
        unresolved_scientific_slots=unresolved_slots,
        resolver_policy=policy,
        provider=ranking_provider,
        resolver_id="finite-cluster-modelrecipe-resolver",
        resolver_version="1.0.0",
    )
    validate_candidate_resolution_result(result)
    returned_ids = [
        str(item.get("candidate_id")) for item in result.get("candidate_options", [])
        if isinstance(item, Mapping)
    ]
    if set(returned_ids) != set(candidate_ids) or len(returned_ids) != len(candidate_ids):
        raise FiniteClusterIntegrationError("Resolver dropped, duplicated or changed a deterministic candidate ID")
    if result.get("selected_candidate_ids") and result.get("requires_decision"):
        raise FiniteClusterIntegrationError("Resolver selected a candidate while a decision is still required")
    return {
        "status": result.get("status"),
        "candidate_resolution": result,
        "candidate_ids": candidate_ids,
        "resolver_policy": policy,
    }


def run_finite_cluster_parameter_pipeline(
    planning_input: Mapping[str, Any],
    component_plan: Mapping[str, Any],
    *,
    semantic_transport=None,
    semantic_intent: Mapping[str, Any] | None = None,
    size_enumeration_policy: SizeEnumerationPolicy | None = None,
    engine_limits: Mapping[str, Any] | None = None,
    resolver_policy: Mapping[str, Any] | None = None,
    approved_decision_records: Sequence[Mapping[str, Any]] = (),
    ranking_provider=None,
    builder_output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run SemanticIntent → deterministic engine → Resolver → approved Builder/Validator."""
    try:
        _verify_component_plan(component_plan)
        planning_project = _mapping(planning_input.get("project"), "planning_input.project")
        planning_provenance = _mapping(planning_input.get("provenance"), "planning_input.provenance")
        plan_provenance = _mapping(component_plan.get("provenance"), "component_plan.provenance")
        if (
            str(plan_provenance.get("project_id") or "") != str(planning_project.get("project_id") or "")
            or str(plan_provenance.get("project_run_id") or "") != str(planning_project.get("project_run_id") or "")
            or str(plan_provenance.get("manifest_sha256") or "").lower()
            != str(planning_provenance.get("manifest_sha256") or "").lower()
        ):
            raise FiniteClusterIntegrationError(
                "ComponentPlan Project/Run/Manifest identity does not match this planning input"
            )
        semantic_result = None
        intent = semantic_intent
        if intent is None:
            sources = _semantic_evidence_sources(component_plan)
            if sources:
                semantic_result = compile_semantic_intent(
                    sources,
                    intent_request="Extract the finite-cluster component intent from the selected target's source-backed facts.",
                    transport=semantic_transport,
                )
                intent = semantic_result.get("intent") if isinstance(semantic_result, Mapping) else None
            else:
                semantic_result = {
                    "status": "BLOCKED",
                    "intent": None,
                    "blockers": [{
                        "code": "SEMANTIC_INTENT_SOURCE_EXCERPTS_UNAVAILABLE",
                        "message": "No bounded source excerpt could be derived from the selected ComponentPlan facts.",
                    }],
                    "provider": {"status": "NOT_CALLED"},
                }

        adapter = build_finite_cluster_intent_adapter(component_plan, intent)
        limits = dict(DEFAULT_ENGINE_LIMITS)
        if isinstance(engine_limits, Mapping):
            limits.update(dict(engine_limits))
        limits["max_total_geometry_candidates"] = min(
            int(limits.get("max_total_geometry_candidates", 128)), 128
        )
        if isinstance(resolver_policy, Mapping):
            limits["max_total_geometry_candidates"] = min(
                limits["max_total_geometry_candidates"],
                int(resolver_policy.get("max_candidates", 128)),
            )
        candidate_set = build_finite_cluster_parameter_candidates(
            adapter,
            size_enumeration_policy=size_enumeration_policy,
            limits=limits,
        )
        resolution = resolve_parameter_candidates(
            component_plan,
            candidate_set,
            semantic_intent=intent,
            resolver_policy=resolver_policy,
            approved_decision_records=approved_decision_records,
            ranking_provider=ranking_provider,
        )
        semantic_status = (
            str(semantic_result.get("status")) if isinstance(semantic_result, Mapping)
            else ("SUCCEEDED" if intent is not None else "NOT_AVAILABLE")
        )
        resolution_result = resolution.get("candidate_resolution")
        selected_ids = (
            list(resolution_result.get("selected_candidate_ids") or [])
            if isinstance(resolution_result, Mapping) else []
        )
        builder_result = None
        validator_result = None
        builder_handoff: dict[str, Any] = {
            "status": "NOT_SELECTED_PENDING_APPROVED_DECISION",
            "reason": "Builder remains dormant until the existing Resolver validates an approved owner DecisionRecord.",
        }
        execution = {
            "builder_invoked": False,
            "coordinates_generated": False,
            "validator_invoked": False,
            "scientific_approval": False,
            "artifact_registration": "NOT_PERFORMED",
            "freeze_status": "NOT_FROZEN",
        }
        if selected_ids:
            if len(selected_ids) != 1 or not isinstance(resolution_result, Mapping) or resolution_result.get("requires_decision") is not False:
                raise FiniteClusterIntegrationError("Builder handoff requires exactly one Resolver-selected candidate and no pending decision")
            if builder_output_dir is None:
                builder_handoff = {
                    "status": "BLOCKED_BUILDER_OUTPUT_DIRECTORY_REQUIRED",
                    "reason": "An explicit same-Project-Run output directory is required; no global or stale output path is used.",
                }
            else:
                build_request = {
                    "schema_version": "selected_finite_cluster_parameter_build_request/1.0.0",
                    "parameter_candidate_set": deepcopy(dict(candidate_set)),
                    "selection_result": deepcopy(dict(resolution_result)),
                    "selected_candidate_id": selected_ids[0],
                    "component_plan": deepcopy(dict(component_plan)),
                    "source_evidence_refs": deepcopy(list(component_plan.get("source_evidence_refs") or [])),
                    "approved_decision_records": [
                        deepcopy(dict(item)) for item in approved_decision_records
                        if isinstance(item, Mapping)
                    ],
                    "output_format": "extxyz",
                }
                if isinstance(intent, Mapping):
                    build_request["semantic_intent"] = deepcopy(dict(intent))
                try:
                    from .plugin_registry import MODEL_PLUGIN_REGISTRY
                    execution["builder_invoked"] = True
                    builder_result = MODEL_PLUGIN_REGISTRY.invoke(
                        "build_selected_finite_cluster_candidate",
                        {"build_request": build_request},
                        output_dir=builder_output_dir,
                    )
                    output_record = builder_result.get("output_record") if isinstance(builder_result, Mapping) else None
                    if (
                        not isinstance(builder_result, Mapping)
                        or builder_result.get("status") != "STRUCTURE_BUILT_FOR_REVIEW"
                        or not isinstance(output_record, Mapping)
                        or not output_record.get("path")
                        or not output_record.get("sha256")
                    ):
                        reasons = (
                            (builder_result or {}).get("decision_required")
                            or (builder_result or {}).get("errors")
                            or ["Registered Builder did not return a verified output record."]
                        )
                        builder_handoff = {
                            "status": "BUILDER_BLOCKED",
                            "reason": "; ".join(str(item) for item in reasons),
                        }
                    else:
                        execution["coordinates_generated"] = True
                        execution["validator_invoked"] = True
                        validator_result = MODEL_PLUGIN_REGISTRY.invoke(
                            "validate_selected_finite_cluster_candidate_readback",
                            {
                                "build_request": build_request,
                                "output_record": deepcopy(dict(output_record)),
                            },
                            output_dir=Path(builder_output_dir) / "validation",
                        )
                        if validator_result.get("status") == "PASS":
                            builder_handoff = {
                                "status": "VALIDATED_UNAPPROVED_STRUCTURE_CANDIDATE",
                                "reason": "Exact extxyz bytes passed the registered independent read-back Validator; scientific approval and freeze remain pending.",
                                "output_record": deepcopy(dict(output_record)),
                                "validation_report_sha256": validator_result.get("report_sha256"),
                                "validation_report_path": validator_result.get("report_path"),
                            }
                        else:
                            builder_handoff = {
                                "status": "INDEPENDENT_VALIDATOR_FAILED",
                                "reason": "; ".join(
                                    str(item.get("message") or item.get("code") or "validation failure")
                                    for item in validator_result.get("violations", [])
                                    if isinstance(item, Mapping)
                                ) or "Independent read-back Validator did not return PASS.",
                            }
                except Exception as exc:
                    builder_handoff = {
                        "status": "BUILDER_OR_VALIDATOR_FAILED",
                        "reason": f"{type(exc).__name__}: {exc}",
                    }
        return {
            "schema_version": INTEGRATION_SCHEMA_VERSION,
            "status": (
                "VALIDATED_UNAPPROVED_STRUCTURE_CANDIDATE"
                if builder_handoff.get("status") == "VALIDATED_UNAPPROVED_STRUCTURE_CANDIDATE"
                else ("CANDIDATES_READY" if candidate_set.get("geometry_candidates") else candidate_set.get("status"))
            ),
            "semantic_intent_status": semantic_status,
            "semantic_intent": deepcopy(dict(intent)) if isinstance(intent, Mapping) else None,
            "semantic_intent_diagnostics": deepcopy(dict(semantic_result or {})) if isinstance(semantic_result, Mapping) else {},
            "parameter_candidate_set": candidate_set,
            "candidate_resolution": resolution.get("candidate_resolution"),
            "resolver_status": resolution.get("status"),
            "candidate_ids": list(resolution.get("candidate_ids") or []),
            "candidate_selection_status": "APPROVED_SELECTION" if selected_ids else "NOT_SELECTED",
            "builder_handoff": builder_handoff,
            "builder_result": deepcopy(dict(builder_result)) if isinstance(builder_result, Mapping) else None,
            "validator_result": deepcopy(dict(validator_result)) if isinstance(validator_result, Mapping) else None,
            "execution": execution,
        }
    except Exception as exc:
        return {
            "schema_version": INTEGRATION_SCHEMA_VERSION,
            "status": "BLOCKED",
            "stage_error": {
                "type": type(exc).__name__,
                "message": str(exc),
            },
            "semantic_intent_status": "NOT_RUN_OR_FAILED",
            "parameter_candidate_set": None,
            "candidate_resolution": None,
            "candidate_ids": [],
            "builder_handoff": {"status": "NOT_REACHED"},
            "builder_result": None,
            "validator_result": None,
            "execution": {
                "builder_invoked": False,
                "coordinates_generated": False,
                "validator_invoked": False,
                "scientific_approval": False,
                "artifact_registration": "NOT_PERFORMED",
                "freeze_status": "NOT_FROZEN",
            },
        }


__all__ = [
    "INTEGRATION_SCHEMA_VERSION",
    "DEFAULT_RESOLVER_POLICY",
    "FiniteClusterIntegrationError",
    "build_finite_cluster_intent_adapter",
    "resolve_parameter_candidates",
    "run_finite_cluster_parameter_pipeline",
]
