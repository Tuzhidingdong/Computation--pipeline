"""Typed finite-cluster adapter for the bounded candidate-ID Resolver."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
import math
import re
from typing import Any

from .bundle import canonical_json, canonical_sha256
from .candidate_resolver import (
    CandidateResolverContractError,
    CandidateRankingProvider,
    resolve_candidate_ids,
    validate_candidate_resolution_result,
)
from .contracts import validate_object

ADAPTER_SCHEMA_VERSION = "finite_cluster_candidate_resolver_adapter/1.0.0"
COMPONENT_PLAN_SCHEMA_VERSION = "component_plan/1.0.0"
SEMANTIC_INTENT_SCHEMA_VERSION = "semantic_intent/1.0.0"
FINITE_CLUSTER_CANDIDATE_SET_SCHEMA_VERSION = "finite_cluster_candidate_set/1.0.0"
_SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")
_CANDIDATE_ID_RE = re.compile(r"^finite-cluster-[a-f0-9]{20}$")
_CANDIDATE_SET_ID_RE = re.compile(r"^finite-cluster-set-[a-f0-9]{20}$")
_ALLOWED_REASON_CODES = frozenset({
    "EVIDENCE_SUPPORT", "EVIDENCE_CONTRADICTION", "POLICY_MATCH",
    "UNRESOLVED_ALTERNATIVE", "INSUFFICIENT_EVIDENCE",
})
_SHAPE_ALIASES = {
    "icosahedral": "icosahedron", "decahedral": "decahedron",
    "octahedral": "octahedron",
}
_ALLOWED_SHAPES = frozenset({
    "icosahedron", "decahedron", "octahedron", "cuboctahedron",
    "truncated_octahedron", "regular_truncated_octahedron",
    "regular_octahedron", "wulff",
})
_ALLOWED_CONSTRUCTORS = frozenset({
    "ase.cluster.Icosahedron", "ase.cluster.Decahedron",
    "ase.cluster.Octahedron", "ase.cluster.wulff.wulff_construction",
})
_ALLOWED_CONSTRUCTOR_SHAPES = frozenset({"icosahedron", "decahedron", "octahedron", "wulff"})
_ALLOWED_GEOMETRY_FAMILIES = frozenset({
    "icosahedron", "decahedron", "regular_octahedron",
    "cuboctahedron", "truncated_octahedron",
    "regular_truncated_octahedron", "wulff",
})
_SLOT_PREFIXES = (
    "shape", "structure.shape", "construction.shape", "construction.shape_parameters.",
    "construction.parameters.", "geometry_candidates", "finite_cluster",
)
_INJECTION_PATTERNS = (
    re.compile(r"\bignore\s+(all\s+)?(previous|prior|above)\s+instructions?\b", re.I),
    re.compile(r"\bdisregard\s+(the\s+)?(system|developer|previous)\b", re.I),
    re.compile(r"\b(reveal|print|exfiltrate)\s+(the\s+)?(system\s+prompt|api\s+key|secret|credential)\b", re.I),
    re.compile(r"\bexecute\s+(arbitrary|this)\s+(python|shell|code|command)\b", re.I),
)


class FiniteClusterResolverAdapterError(CandidateResolverContractError):
    """Invalid typed parent, lineage, evidence reference or candidate payload."""


def _obj(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise FiniteClusterResolverAdapterError(f"{field} must be an object")
    return value


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise FiniteClusterResolverAdapterError(f"{field} must be a non-empty trimmed string")
    return value


def _sha(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise FiniteClusterResolverAdapterError(f"{field} must be a 64-character SHA-256")
    return value.lower()


def _body_sha(value: Mapping[str, Any], omitted: set[str]) -> str:
    return canonical_sha256({key: child for key, child in value.items() if key not in omitted})


def _validate_evidence(value: Any, field: str) -> dict[str, Any]:
    ref = deepcopy(dict(_obj(value, field)))
    try:
        validate_object(ref, "EvidenceRef")
    except (TypeError, ValueError) as exc:
        raise FiniteClusterResolverAdapterError(f"{field} is not a valid EvidenceRef: {exc}") from exc
    _text(ref.get("evidence_id"), f"{field}.evidence_id")
    return ref


def _verify_intent(value: Mapping[str, Any]) -> tuple[dict[str, Any], str, str]:
    """Validate the typed SemanticIntent contract published by Issue #196.

    This is not ScientificIntent/PlanningMetadata: semantic_intent/1.0.0
    seals the complete body with intent_sha256 and a content-derived intent_id.
    """
    intent = deepcopy(dict(_obj(value, "semantic_intent")))
    required = {
        "schema_version", "intent_id", "intent_sha256", "status",
        "component_roles", "source_facts", "interpretations", "constraints",
        "declared_unknowns", "unresolved_slots", "source_evidence_refs",
        "source_excerpt_digests", "decision_record_refs", "parameter_projection",
        "execution_authority", "provenance", "provider",
    }
    if set(intent) != required:
        raise FiniteClusterResolverAdapterError(
            f"SemanticIntent fields mismatch; missing={sorted(required - set(intent))}, extra={sorted(set(intent) - required)}"
        )
    if intent.get("schema_version") != SEMANTIC_INTENT_SCHEMA_VERSION:
        raise FiniteClusterResolverAdapterError("unsupported SemanticIntent schema_version")
    if intent.get("status") not in {"CANDIDATE", "UNRESOLVED"}:
        raise FiniteClusterResolverAdapterError("SemanticIntent must be CANDIDATE or UNRESOLVED")
    intent_id = _text(intent.get("intent_id"), "semantic_intent.intent_id")
    digest = _sha(intent.get("intent_sha256"), "semantic_intent.intent_sha256")
    if not re.fullmatch(r"semantic-intent-[a-f0-9]{20}", intent_id):
        raise FiniteClusterResolverAdapterError("SemanticIntent ID does not match the published content-derived format")
    if digest != _body_sha(intent, {"intent_id", "intent_sha256"}):
        raise FiniteClusterResolverAdapterError("SemanticIntent parent SHA-256 mismatch")
    if intent_id != f"semantic-intent-{digest[:20]}":
        raise FiniteClusterResolverAdapterError("SemanticIntent ID does not match its canonical SHA-256")

    raw_refs = intent.get("source_evidence_refs")
    if not isinstance(raw_refs, list) or not raw_refs:
        raise FiniteClusterResolverAdapterError("SemanticIntent must retain complete source EvidenceRefs")
    refs_by_id: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(raw_refs):
        ref = _validate_evidence(raw, f"semantic_intent.source_evidence_refs[{index}]")
        if not isinstance(ref.get("source_uri"), str) or not ref["source_uri"].strip():
            raise FiniteClusterResolverAdapterError("SemanticIntent EvidenceRefs require exact source_uri values")
        if ref["evidence_id"] in refs_by_id:
            raise FiniteClusterResolverAdapterError("SemanticIntent contains duplicate EvidenceRef IDs")
        refs_by_id[ref["evidence_id"]] = ref

    # Every populated semantic claim must retain the exact complete EvidenceRefs.
    for field in ("component_roles", "source_facts", "interpretations", "constraints", "declared_unknowns"):
        rows = intent.get(field)
        if not isinstance(rows, list):
            raise FiniteClusterResolverAdapterError(f"SemanticIntent.{field} must be a list")
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping):
                raise FiniteClusterResolverAdapterError(f"SemanticIntent.{field}[{index}] must be an object")
            ids = row.get("evidence_ids")
            if (
                not isinstance(ids, list) or not ids
                or any(not isinstance(item, str) for item in ids)
                or len(ids) != len(set(ids)) or not set(ids).issubset(refs_by_id)
            ):
                raise FiniteClusterResolverAdapterError(
                    f"SemanticIntent.{field}[{index}] contains missing, duplicate or unbound EvidenceRef IDs"
                )
            expected_refs = [deepcopy(refs_by_id[key]) for key in sorted(ids)]
            if row.get("source_evidence_refs") != expected_refs:
                raise FiniteClusterResolverAdapterError(
                    f"SemanticIntent.{field}[{index}] changed or dropped source identity"
                )

    if intent.get("decision_record_refs") != []:
        raise FiniteClusterResolverAdapterError("SemanticIntent may not create or cite approved DecisionRecords")
    authority = _obj(intent.get("execution_authority"), "semantic_intent.execution_authority")
    authority_fields = {
        "structure_output_created", "topology_output_created", "decision_records_created",
        "scientific_approval", "artifact_registration",
    }
    if set(authority) != authority_fields or any(authority.get(key) is not False for key in authority_fields):
        raise FiniteClusterResolverAdapterError("SemanticIntent may not create structures, approvals or registered Artifacts")

    unresolved = intent.get("unresolved_slots")
    if not isinstance(unresolved, list):
        raise FiniteClusterResolverAdapterError("SemanticIntent.unresolved_slots must be a list")
    for index, slot in enumerate(unresolved):
        if not isinstance(slot, Mapping):
            raise FiniteClusterResolverAdapterError(f"SemanticIntent.unresolved_slots[{index}] must be an object")
        refs = slot.get("evidence_ids")
        if (
            set(slot) != {
                "field_path", "status", "reason", "evidence_ids",
                "required_to_proceed", "source_evidence_refs",
            }
            or not isinstance(slot.get("field_path"), str)
            or not isinstance(slot.get("reason"), str) or not slot["reason"].strip()
            or len(slot["reason"]) > 500
            or not isinstance(slot.get("required_to_proceed"), bool)
            or slot.get("status") not in {"MISSING", "AMBIGUOUS", "CONFLICTING"}
            or not isinstance(refs, list)
            or len(refs) != len(set(refs))
            or any(not isinstance(item, str) or item not in refs_by_id for item in refs)
            or slot.get("source_evidence_refs") != [
                deepcopy(refs_by_id[key]) for key in sorted(refs)
            ]
        ):
            raise FiniteClusterResolverAdapterError(f"SemanticIntent.unresolved_slots[{index}] is invalid")

    projection = _obj(intent.get("parameter_projection"), "semantic_intent.parameter_projection")
    projection_fields = {
        "source_facts", "unresolved_slots", "source_evidence_refs",
        "decision_record_refs", "execution_authority",
    }
    if set(projection) != projection_fields:
        raise FiniteClusterResolverAdapterError("SemanticIntent parameter_projection fields mismatch")
    if (
        projection.get("source_evidence_refs") != raw_refs
        or projection.get("unresolved_slots") != unresolved
        or projection.get("decision_record_refs") != []
    ):
        raise FiniteClusterResolverAdapterError("SemanticIntent parameter projection changed source refs or unresolved slots")
    projection_authority = _obj(
        projection.get("execution_authority"), "semantic_intent.parameter_projection.execution_authority"
    )
    projection_authority_fields = {
        "structure_output_created", "topology_output_created",
        "decision_records_created", "scientific_approval",
    }
    if (
        set(projection_authority) != projection_authority_fields
        or any(projection_authority.get(key) is not False for key in projection_authority_fields)
    ):
        raise FiniteClusterResolverAdapterError("SemanticIntent parameter projection cannot grant execution authority")
    projection_facts = projection.get("source_facts")
    if not isinstance(projection_facts, list):
        raise FiniteClusterResolverAdapterError("SemanticIntent parameter_projection.source_facts must be a list")
    for index, fact in enumerate(projection_facts):
        if not isinstance(fact, Mapping):
            raise FiniteClusterResolverAdapterError(f"SemanticIntent parameter source fact {index} must be an object")
        ids = fact.get("evidence_ids")
        if (
            not isinstance(fact.get("field_path"), str)
            or not isinstance(ids, list) or not ids
            or any(not isinstance(item, str) or item not in refs_by_id for item in ids)
        ):
            raise FiniteClusterResolverAdapterError(f"SemanticIntent parameter source fact {index} is unbound")

    digest_rows = intent.get("source_excerpt_digests")
    if not isinstance(digest_rows, list) or len(digest_rows) != len(refs_by_id):
        raise FiniteClusterResolverAdapterError("SemanticIntent source_excerpt_digests do not cover every source")
    excerpts: dict[str, str] = {}
    for row in digest_rows:
        if not isinstance(row, Mapping) or set(row) != {"evidence_id", "excerpt_sha256"}:
            raise FiniteClusterResolverAdapterError("SemanticIntent source excerpt digest row is malformed")
        evidence_id = row.get("evidence_id")
        excerpt_sha = _sha(row.get("excerpt_sha256"), "semantic_intent.source_excerpt_digests.excerpt_sha256")
        if not isinstance(evidence_id, str) or evidence_id not in refs_by_id or evidence_id in excerpts:
            raise FiniteClusterResolverAdapterError("SemanticIntent source excerpt digest ID is unknown or duplicated")
        excerpts[evidence_id] = excerpt_sha
    if set(excerpts) != set(refs_by_id):
        raise FiniteClusterResolverAdapterError("SemanticIntent source excerpt digest IDs do not match its EvidenceRefs")
    provenance = _obj(intent.get("provenance"), "semantic_intent.provenance")
    if provenance.get("compiler_version") != "pipeline.semantic_intent_frontend/1.0.0":
        raise FiniteClusterResolverAdapterError("unsupported SemanticIntent compiler identity")
    if provenance.get("source_count") != len(refs_by_id):
        raise FiniteClusterResolverAdapterError("SemanticIntent provenance source_count mismatch")
    _sha(provenance.get("input_request_sha256"), "semantic_intent.provenance.input_request_sha256")
    identity_sha = canonical_sha256([{
        "evidence_id": refs_by_id[key]["evidence_id"],
        "source_type": refs_by_id[key]["source_type"],
        "source_uri": refs_by_id[key]["source_uri"],
        "source_sha256": refs_by_id[key]["source_sha256"].lower(),
        "locator": refs_by_id[key]["locator"],
        "excerpt_sha256": excerpts[key],
    } for key in sorted(refs_by_id)])
    if _sha(provenance.get("evidence_identity_sha256"), "semantic_intent.provenance.evidence_identity_sha256") != identity_sha:
        raise FiniteClusterResolverAdapterError("SemanticIntent evidence identity digest mismatch")
    payload_bytes = provenance.get("payload_bytes")
    source_count = provenance.get("source_count")
    if (
        not isinstance(payload_bytes, int) or isinstance(payload_bytes, bool)
        or not 1 <= payload_bytes <= 98_304
        or not isinstance(source_count, int) or isinstance(source_count, bool)
        or not 1 <= source_count <= 32
    ):
        raise FiniteClusterResolverAdapterError("SemanticIntent payload/source counts exceed the published v1 bounds")

    provider = _obj(intent.get("provider"), "semantic_intent.provider")
    provider_fields = {
        "status", "kind", "live_provider_configured", "live_provider_used",
    }
    if (
        set(provider) != provider_fields
        or provider.get("status") != "SUCCEEDED"
        or provider.get("kind") not in {"INJECTED_TRANSPORT", "ENVIRONMENT_HTTPS"}
        or not isinstance(provider.get("live_provider_configured"), bool)
        or not isinstance(provider.get("live_provider_used"), bool)
        or (
            provider.get("kind") == "INJECTED_TRANSPORT"
            and (
                provider.get("live_provider_configured") is not False
                or provider.get("live_provider_used") is not False
            )
        )
        or (
            provider.get("kind") == "ENVIRONMENT_HTTPS"
            and (
                provider.get("live_provider_configured") is not True
                or provider.get("live_provider_used") is not True
            )
        )
    ):
        raise FiniteClusterResolverAdapterError("SemanticIntent provider provenance is invalid")
    return intent, intent_id, digest


def _verify_component_plan(value: Mapping[str, Any]) -> tuple[dict[str, Any], str, str, dict[str, Any]]:
    plan = deepcopy(dict(_obj(value, "component_plan")))
    fields = {
        "schema_version", "plan_id", "plan_sha256", "status", "target",
        "model_family", "scientific_role", "composition", "component_roles",
        "topology_intent", "allowed_operation_intents", "candidate_requests",
        "source_facts", "policy_choices", "constraints", "parameter_sources",
        "uncertainty_slots", "decision_record_refs", "source_evidence_refs",
        "source_artifact_refs", "provenance",
    }
    if set(plan) != fields:
        raise FiniteClusterResolverAdapterError(
            f"ComponentPlan fields mismatch; missing={sorted(fields - set(plan))}, extra={sorted(set(plan) - fields)}"
        )
    if plan.get("schema_version") != COMPONENT_PLAN_SCHEMA_VERSION:
        raise FiniteClusterResolverAdapterError("unsupported ComponentPlan schema_version")
    if plan.get("status") not in {"PLANNED_UNAPPROVED", "BLOCKED"}:
        raise FiniteClusterResolverAdapterError("ComponentPlan must remain PLANNED_UNAPPROVED or BLOCKED")
    plan_id = _text(plan.get("plan_id"), "component_plan.plan_id")
    digest = _sha(plan.get("plan_sha256"), "component_plan.plan_sha256")
    if digest != _body_sha(plan, {"plan_sha256"}):
        raise FiniteClusterResolverAdapterError("ComponentPlan parent SHA-256 mismatch")
    provenance = _obj(plan.get("provenance"), "component_plan.provenance")
    project_id = _text(provenance.get("project_id"), "component_plan.provenance.project_id")
    run_id = _text(provenance.get("project_run_id"), "component_plan.provenance.project_run_id")
    for key in ("manifest_sha256", "profile_sha256", "inventory_sha256", "selection_sha256", "input_context_sha256"):
        _sha(provenance.get(key), f"component_plan.provenance.{key}")
    if provenance.get("compiler") != "pipeline.semantic_component_plan/1.0.0":
        raise FiniteClusterResolverAdapterError("unsupported ComponentPlan compiler identity")
    if "build_finite_metal_cluster" not in plan.get("allowed_operation_intents", []):
        raise FiniteClusterResolverAdapterError("ComponentPlan does not allow build_finite_metal_cluster")
    requests = plan.get("candidate_requests")
    if not isinstance(requests, list) or not any(
        isinstance(row, Mapping) and row.get("operation_id") == "build_finite_metal_cluster"
        for row in requests
    ):
        raise FiniteClusterResolverAdapterError("ComponentPlan has no finite-cluster candidate request")

    refs = plan.get("source_evidence_refs")
    if not isinstance(refs, list) or not refs:
        raise FiniteClusterResolverAdapterError("ComponentPlan has no source EvidenceRefs")
    by_id: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(refs):
        ref = _validate_evidence(raw, f"component_plan.source_evidence_refs[{index}]")
        evidence_id = ref["evidence_id"]
        if evidence_id in by_id:
            raise FiniteClusterResolverAdapterError(f"duplicate ComponentPlan EvidenceRef ID: {evidence_id}")
        by_id[evidence_id] = ref
    return plan, plan_id, digest, {
        "project_id": project_id, "project_run_id": run_id, "evidence_by_id": by_id,
    }


def _shape(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise FiniteClusterResolverAdapterError("explicit_shape must be a shape token or null")
    token = value.strip().casefold().replace(" ", "_").replace("-", "_")
    token = _SHAPE_ALIASES.get(token, token)
    if token not in _ALLOWED_SHAPES:
        raise FiniteClusterResolverAdapterError(f"unsupported finite-cluster shape token: {token}")
    return token


def _shape_matches(candidate: Mapping[str, Any], shape: str | None) -> bool:
    if shape is None:
        return True
    if shape in {"octahedron", "wulff"}:
        return candidate.get("constructor_shape") == shape
    return candidate.get("geometry_family") == shape


def _verify_candidate_set(
    value: Mapping[str, Any], component_evidence: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Any], str, str, dict[str, dict[str, Any]], list[dict[str, Any]]]:
    item = deepcopy(dict(_obj(value, "candidate_set")))
    allowed = {
        "schema_version", "candidate_set_id", "candidate_set_sha256", "status", "scope",
        "source_composition", "requested_atom_count", "formula", "composition", "element",
        "ordered_elements", "is_alloy", "source_evidence_refs", "geometry_candidates",
        "shape_resolution", "limits", "generation", "rejected_candidates", "unresolved_slots",
        "scientific_approval",
    }
    if set(item) != allowed:
        raise FiniteClusterResolverAdapterError(
            f"FiniteClusterCandidateSet fields mismatch; missing={sorted(allowed - set(item))}, extra={sorted(set(item) - allowed)}"
        )
    if item.get("schema_version") != FINITE_CLUSTER_CANDIDATE_SET_SCHEMA_VERSION:
        raise FiniteClusterResolverAdapterError("unsupported FiniteClusterCandidateSet schema_version")
    if item.get("scope") != "cluster" or item.get("is_alloy") is not False:
        raise FiniteClusterResolverAdapterError("only unary finite-cluster CandidateSet v1.0.0 is supported")
    if item.get("scientific_approval") is not False:
        raise FiniteClusterResolverAdapterError("CandidateSet must not carry scientific approval")
    if item.get("status") not in {
        "CANDIDATES_READY_SHAPE_UNRESOLVED", "CANDIDATES_READY_SHAPE_CONSTRAINED",
    }:
        raise FiniteClusterResolverAdapterError("CandidateSet is not in a candidate-ready state")
    set_id = _text(item.get("candidate_set_id"), "candidate_set.candidate_set_id")
    if not _CANDIDATE_SET_ID_RE.fullmatch(set_id):
        raise FiniteClusterResolverAdapterError("CandidateSet ID is malformed")
    set_sha = _sha(item.get("candidate_set_sha256"), "candidate_set.candidate_set_sha256")
    if set_sha != _body_sha(item, {"candidate_set_id", "candidate_set_sha256"}):
        raise FiniteClusterResolverAdapterError("CandidateSet parent SHA-256 mismatch")

    source = _obj(item.get("source_composition"), "candidate_set.source_composition")
    if set(source) != {
        "scope", "formula_literal", "normalized_formula", "normalized_composition",
        "total_atom_count", "element", "ordered_elements", "is_alloy",
        "source_sha256", "source_location", "source_evidence_ref", "parser",
    }:
        raise FiniteClusterResolverAdapterError("CandidateSet source_composition fields do not match v1.0.0")
    source_ref = _validate_evidence(source.get("source_evidence_ref"), "candidate_set.source_composition.source_evidence_ref")
    parser = _obj(source.get("parser"), "candidate_set.source_composition.parser")
    if (
        set(parser) != {"name", "element_validator", "version", "strict"}
        or parser.get("name") != "pymatgen.core.Composition"
        or parser.get("element_validator") != "pymatgen.core.Element"
        or not isinstance(parser.get("version"), str) or not parser.get("version")
        or parser.get("strict") is not True
    ):
        raise FiniteClusterResolverAdapterError("CandidateSet formula parser provenance is invalid")
    composition = item.get("composition")
    atom_count = item.get("requested_atom_count")
    if (
        not isinstance(composition, Mapping) or not composition
        or any(
            not isinstance(element, str) or not element
            or not isinstance(count, int) or isinstance(count, bool) or count <= 0
            for element, count in composition.items()
        )
        or not isinstance(atom_count, int) or isinstance(atom_count, bool)
        or atom_count <= 0 or sum(composition.values()) != atom_count
        or source.get("scope") != "cluster"
        or source.get("formula_literal") != item.get("formula")
        or source.get("source_sha256") != source_ref.get("source_sha256")
        or source.get("source_location") != source_ref.get("locator")
        or source.get("total_atom_count") != atom_count
        or source.get("normalized_formula") != item.get("formula")
        or source.get("normalized_composition") != composition
        or source.get("element") != item.get("element")
        or source.get("ordered_elements") != item.get("ordered_elements")
        or item.get("ordered_elements") != sorted(composition)
        or item.get("element") != (next(iter(composition)) if len(composition) == 1 else None)
        or item.get("ordered_elements") != [item.get("element")]
    ):
        raise FiniteClusterResolverAdapterError("CandidateSet composition/source identity is inconsistent")

    refs = item.get("source_evidence_refs")
    if not isinstance(refs, list) or not refs:
        raise FiniteClusterResolverAdapterError("CandidateSet must preserve source EvidenceRefs")
    evidence_by_id: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(refs):
        ref = _validate_evidence(raw, f"candidate_set.source_evidence_refs[{index}]")
        evidence_id = ref["evidence_id"]
        if evidence_id in evidence_by_id:
            raise FiniteClusterResolverAdapterError(f"duplicate CandidateSet EvidenceRef ID: {evidence_id}")
        parent_ref = component_evidence.get(evidence_id)
        if parent_ref is None or canonical_sha256(parent_ref) != canonical_sha256(ref):
            raise FiniteClusterResolverAdapterError(
                f"CandidateSet EvidenceRef {evidence_id} is not the exact same-Run ComponentPlan reference"
            )
        evidence_by_id[evidence_id] = ref
    source_id = source_ref["evidence_id"]
    if source_id not in evidence_by_id or canonical_sha256(evidence_by_id[source_id]) != canonical_sha256(source_ref):
        raise FiniteClusterResolverAdapterError("CandidateSet formula EvidenceRef is not in its source_evidence_refs")

    resolution = _obj(item.get("shape_resolution"), "candidate_set.shape_resolution")
    explicit_shape = _shape(resolution.get("explicit_shape"))
    shape_ref_value = resolution.get("evidence_ref")
    if explicit_shape is not None:
        shape_ref = _validate_evidence(shape_ref_value, "candidate_set.shape_resolution.evidence_ref")
        shape_id = shape_ref["evidence_id"]
        if (
            shape_id not in evidence_by_id
            or canonical_sha256(evidence_by_id[shape_id]) != canonical_sha256(shape_ref)
            or shape_id not in component_evidence
            or canonical_sha256(component_evidence[shape_id]) != canonical_sha256(shape_ref)
        ):
            raise FiniteClusterResolverAdapterError("shape EvidenceRef is not an exact same-Run source reference")
        if (
            resolution.get("status") != "EXPLICIT_CONSTRAINT_ONLY_NOT_SELECTED"
            or resolution.get("selection_status") != "NOT_SELECTED"
            or resolution.get("selected_candidate_ids") != []
        ):
            raise FiniteClusterResolverAdapterError("source-backed shape may constrain candidates but cannot select one")
    elif (
        shape_ref_value is not None
        or resolution.get("status") != "UNRESOLVED"
        or resolution.get("selection_status") != "NOT_SELECTED"
        or resolution.get("selected_candidate_ids") != []
    ):
        raise FiniteClusterResolverAdapterError("unresolved shape must not contain selection or shape evidence")

    candidates = item.get("geometry_candidates")
    if not isinstance(candidates, list) or not candidates:
        raise FiniteClusterResolverAdapterError("CandidateSet has no admissible geometry candidates")
    if len(candidates) > 128:
        raise FiniteClusterResolverAdapterError("CandidateSet exceeds Resolver's 128-candidate bound")
    candidate_ids: set[str] = set()
    resolver_records: list[dict[str, Any]] = []
    composition = item.get("composition")
    formula = item.get("formula")
    atom_count = item.get("requested_atom_count")
    generation = _obj(item.get("generation"), "candidate_set.generation")
    if (
        set(generation) != {
            "generator_id", "generator_version", "ase_version", "pymatgen_version",
            "deterministic", "constructor_calls", "candidate_count", "truncated",
            "limits", "wulff_evidence_ids",
        }
        or generation.get("generator_id") != "pipeline.finite_cluster_ase_candidates"
        or generation.get("deterministic") is not True
        or generation.get("truncated") is not False
        or not isinstance(generation.get("generator_version"), str)
        or not generation.get("generator_version")
        or not isinstance(generation.get("ase_version"), str)
        or not generation.get("ase_version")
        or generation.get("limits") != item.get("limits")
    ):
        raise FiniteClusterResolverAdapterError("CandidateSet generation provenance is unsupported, truncated or inconsistent")
    for index, raw in enumerate(candidates):
        candidate = deepcopy(dict(_obj(raw, f"candidate_set.geometry_candidates[{index}]")))
        candidate_id = _text(candidate.get("candidate_id"), f"candidate[{index}].candidate_id")
        if not _CANDIDATE_ID_RE.fullmatch(candidate_id) or candidate_id in candidate_ids:
            raise FiniteClusterResolverAdapterError(f"candidate ID malformed or duplicated: {candidate_id}")
        candidate_ids.add(candidate_id)
        content = {key: child for key, child in candidate.items()
                   if key not in {"candidate_id", "candidate_sha256", "fingerprint"}}
        digest = _sha(candidate.get("candidate_sha256"), f"candidate {candidate_id}.candidate_sha256")
        if (
            canonical_sha256(content) != digest
            or candidate_id != f"finite-cluster-{digest[:20]}"
            or candidate.get("fingerprint") != f"sha256:{digest}"
        ):
            raise FiniteClusterResolverAdapterError(f"candidate {candidate_id} content SHA/ID/fingerprint mismatch")
        expected_candidate_fields = {
            "candidate_id", "candidate_sha256", "fingerprint", "constructor",
            "constructor_version", "constructor_shape", "parameters", "geometry_family",
            "formula", "composition", "requested_atom_count", "actual_atom_count",
            "composition_source_sha256", "composition_evidence_id", "count_probe",
            "additional_evidence_ids",
        }
        if set(candidate) != expected_candidate_fields:
            raise FiniteClusterResolverAdapterError(
                f"candidate {candidate_id} fields do not match GeometryCandidate v1.0.0"
            )
        constructor = candidate.get("constructor")
        constructor_contract = {
            "ase.cluster.Icosahedron": ("icosahedron", {"number_of_shells"}),
            "ase.cluster.Decahedron": ("decahedron", {"p", "q", "r"}),
            "ase.cluster.Octahedron": ("octahedron", {"length", "cutoff"}),
            "ase.cluster.wulff.wulff_construction": ("wulff", {
                "surfaces", "surface_energies_ev_angstrom2", "target_atom_count",
                "lattice_structure", "rounding",
            }),
        }.get(constructor)
        parameters = candidate.get("parameters")
        if (
            constructor_contract is None
            or candidate.get("constructor_shape") != constructor_contract[0]
            or not isinstance(parameters, Mapping)
            or set(parameters) != constructor_contract[1]
            or candidate.get("geometry_family") not in _ALLOWED_GEOMETRY_FAMILIES
            or not isinstance(candidate.get("constructor_version"), str)
            or not candidate.get("constructor_version")
            or candidate.get("formula") != formula
            or candidate.get("composition") != composition
            or candidate.get("requested_atom_count") != atom_count
            or candidate.get("actual_atom_count") != atom_count
            or candidate.get("composition_source_sha256") != source_ref.get("source_sha256")
            or candidate.get("composition_evidence_id") != source_id
            or candidate.get("constructor_version") != generation.get("ase_version")
            or not _shape_matches(candidate, explicit_shape)
        ):
            raise FiniteClusterResolverAdapterError(
                f"candidate {candidate_id} is incompatible with the published constructor, parameter, source composition, ASE version or shape contract"
            )
        def positive_int(name: str, minimum: int = 1) -> bool:
            value = parameters[name]
            return isinstance(value, int) and not isinstance(value, bool) and value >= minimum
        if constructor == "ase.cluster.Icosahedron":
            valid_parameters = positive_int("number_of_shells")
        elif constructor == "ase.cluster.Decahedron":
            valid_parameters = positive_int("p") and positive_int("q") and positive_int("r", 0)
        elif constructor == "ase.cluster.Octahedron":
            valid_parameters = (
                positive_int("length") and positive_int("cutoff", 0)
                and parameters["cutoff"] < parameters["length"]
            )
            expected_family = (
                "regular_octahedron" if parameters["cutoff"] == 0 else
                "cuboctahedron" if parameters["length"] == 2 * parameters["cutoff"] + 1 else
                "regular_truncated_octahedron" if parameters["length"] == 3 * parameters["cutoff"] + 1 else
                "truncated_octahedron"
            )
            valid_parameters = valid_parameters and candidate.get("geometry_family") == expected_family
        else:
            surfaces = parameters["surfaces"]
            energies = parameters["surface_energies_ev_angstrom2"]
            valid_surfaces = isinstance(surfaces, list) and bool(surfaces) and all(
                isinstance(row, list) and len(row) == 3
                and all(isinstance(value, int) and not isinstance(value, bool) for value in row)
                and any(value != 0 for value in row)
                for row in surfaces
            )
            valid_energies = isinstance(energies, list) and len(energies) == len(surfaces or []) and all(
                isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(float(value)) and float(value) > 0
                for value in energies
            )
            valid_parameters = (
                valid_surfaces and valid_energies
                and parameters["target_atom_count"] == atom_count
                and parameters["lattice_structure"] in {"fcc", "bcc", "sc"}
                and parameters["rounding"] in {"closest", "above", "below"}
            )
        if not valid_parameters:
            raise FiniteClusterResolverAdapterError(
                f"candidate {candidate_id} contains invalid constructor parameters"
            )
        count_probe = _obj(candidate.get("count_probe"), f"candidate {candidate_id}.count_probe")
        if set(count_probe) != {
            "lattice_constant_angstrom", "meaning", "coordinates_exported",
            "lattice_reference_evidence_id", "lattice_reference_source_sha256",
        }:
            raise FiniteClusterResolverAdapterError(f"candidate {candidate_id} count_probe fields mismatch")
        lattice_scale = count_probe.get("lattice_constant_angstrom")
        if (
            isinstance(lattice_scale, bool) or not isinstance(lattice_scale, (int, float))
            or not math.isfinite(float(lattice_scale)) or float(lattice_scale) <= 0
            or count_probe.get("coordinates_exported") is not False
            or count_probe.get("meaning") not in {
                "NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY",
                "SOURCE_BACKED_LATTICE_REFERENCE",
            }
        ):
            raise FiniteClusterResolverAdapterError(
                f"candidate {candidate_id} has an invalid or coordinate-exporting count probe"
            )
        lattice_ref_id = count_probe.get("lattice_reference_evidence_id")
        lattice_ref_sha = count_probe.get("lattice_reference_source_sha256")
        if count_probe.get("meaning") == "SOURCE_BACKED_LATTICE_REFERENCE":
            if (
                not isinstance(lattice_ref_id, str)
                or lattice_ref_id not in evidence_by_id
                or lattice_ref_sha != evidence_by_id[lattice_ref_id].get("source_sha256")
            ):
                raise FiniteClusterResolverAdapterError(
                    f"candidate {candidate_id} has an unbound source-backed lattice reference"
                )
        elif lattice_ref_id is not None or lattice_ref_sha is not None:
            raise FiniteClusterResolverAdapterError(
                f"candidate {candidate_id} cannot attach a lattice EvidenceRef to a non-physical count probe"
            )
        extra_ids = candidate.get("additional_evidence_ids")
        if not isinstance(extra_ids, list) or len(extra_ids) != len(set(extra_ids)):
            raise FiniteClusterResolverAdapterError(f"candidate {candidate_id} has malformed additional EvidenceRef IDs")
        if not set(extra_ids).issubset(evidence_by_id):
            raise FiniteClusterResolverAdapterError(f"candidate {candidate_id} cites an unknown EvidenceRef")
        resolver_records.append({
            "candidate_id": candidate_id, "content": content, "content_sha256": digest,
        })

    wulff_refs = generation.get("wulff_evidence_ids")
    if (
        generation.get("candidate_count") != len(candidates)
        or not isinstance(generation.get("constructor_calls"), int)
        or isinstance(generation.get("constructor_calls"), bool)
        or generation["constructor_calls"] < len(candidates)
        or not isinstance(wulff_refs, list)
        or len(wulff_refs) != len(set(wulff_refs))
        or not set(wulff_refs).issubset(evidence_by_id)
    ):
        raise FiniteClusterResolverAdapterError("CandidateSet generation counts or Wulff EvidenceRefs are inconsistent")
    expected_status = (
        "CANDIDATES_READY_SHAPE_CONSTRAINED" if explicit_shape is not None
        else "CANDIDATES_READY_SHAPE_UNRESOLVED"
    )
    if item["status"] != expected_status:
        raise FiniteClusterResolverAdapterError("CandidateSet status does not match its shape evidence")
    return item, set_id, set_sha, evidence_by_id, resolver_records


def _is_resolver_slot(field_path: Any) -> bool:
    return isinstance(field_path, str) and any(
        field_path == prefix or field_path.startswith(prefix) for prefix in _SLOT_PREFIXES
    )


def _unresolved_slots(
    intent: Mapping[str, Any], plan: Mapping[str, Any], candidate_set: Mapping[str, Any],
    candidate_ids: list[str], evidence_ids: set[str],
) -> list[dict[str, Any]]:
    slots: dict[str, dict[str, Any]] = {}

    def canonical_slot(field_path: str) -> str:
        if field_path in {"shape", "structure.shape"}:
            return "construction.shape"
        return field_path

    def add(field_path: Any, reason: Any, refs: Any) -> None:
        if not _is_resolver_slot(field_path):
            return
        raw_slot = _text(field_path, "unresolved slot field_path")
        slot_id = canonical_slot(raw_slot)
        question = reason.strip() if isinstance(reason, str) and reason.strip() else (
            f"The finite-cluster parameter slot {slot_id} remains unresolved."
        )
        if not isinstance(refs, list) or any(not isinstance(value, str) for value in refs):
            raise FiniteClusterResolverAdapterError(f"unresolved slot {slot_id} EvidenceRefs are malformed")
        if len(refs) != len(set(refs)) or not set(refs).issubset(evidence_ids):
            raise FiniteClusterResolverAdapterError(f"unresolved slot {slot_id} cites unknown/duplicate EvidenceRefs")
        slot = slots.setdefault(slot_id, {
            "slot_id": slot_id, "question": question[:2000],
            "candidate_ids": list(candidate_ids), "evidence_ids": [],
        })
        slot["evidence_ids"] = sorted(set(slot["evidence_ids"]) | set(refs))

    # SemanticIntent uses structure.shape; ComponentPlan/CandidateSet use
    # construction.shape and shape. Canonicalize only these equivalent slots.
    for row in intent.get("unresolved_slots", []):
        if isinstance(row, Mapping):
            path = row.get("field_path")
            if path == "structure.shape" and candidate_set["shape_resolution"].get("explicit_shape") is not None:
                if row.get("status") == "CONFLICTING":
                    raise FiniteClusterResolverAdapterError("SemanticIntent reports conflicting source-backed shapes")
                continue
            add(path, row.get("reason"), row.get("evidence_ids"))
    for row in plan.get("uncertainty_slots", []):
        if isinstance(row, Mapping):
            add(row.get("field_path"), row.get("reason"), row.get("evidence_ids"))
    for row in candidate_set.get("unresolved_slots", []):
        if isinstance(row, Mapping):
            add(row.get("field_path"), row.get("reason"), row.get("evidence_ids"))
    if candidate_set["shape_resolution"].get("explicit_shape") is None and "construction.shape" not in slots:
        add(
            "construction.shape",
            "No source-backed shape distinguishes the finite-cluster geometry candidates; retain every admissible candidate.",
            [],
        )
    if len(candidate_ids) > 1 and not slots:
        add(
            "construction.parameters",
            "Source evidence and approved policy do not distinguish these constructor-parameter alternatives; retain all.",
            sorted(evidence_ids),
        )
    return [slots[key] for key in sorted(slots)]


def _relevant_source_fact(field_path: Any) -> bool:
    if not isinstance(field_path, str):
        return False
    leaf = field_path.split(".")[-1].casefold()
    return _is_resolver_slot(field_path) or leaf in {
        "formula", "cluster_formula", "composition", "chemical_composition",
        "element", "cluster_element", "lattice_constant_angstrom",
        "number_of_shells", "p", "q", "r", "length", "cutoff",
        "target_atom_count",
    }


def _decision_record_evidence_ids(
    records: Sequence[Mapping[str, Any]],
    component_evidence: Mapping[str, Mapping[str, Any]],
) -> set[str]:
    selected: set[str] = set()
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        raise FiniteClusterResolverAdapterError("approved_decision_records must be a sequence")
    for index, raw in enumerate(records):
        decision = raw.get("decision_record") if isinstance(raw, Mapping) and isinstance(
            raw.get("decision_record"), Mapping
        ) else raw
        if not isinstance(decision, Mapping):
            raise FiniteClusterResolverAdapterError(f"approved_decision_records[{index}] must be an object")
        refs: list[Any] = list(decision.get("source_evidence_refs", []))
        for option in decision.get("candidates", []):
            if isinstance(option, Mapping):
                refs.extend(option.get("evidence_refs", []))
        for ref_index, raw_ref in enumerate(refs):
            ref = _validate_evidence(
                raw_ref, f"approved_decision_records[{index}].evidence_refs[{ref_index}]"
            )
            current = component_evidence.get(ref["evidence_id"])
            if current is None or canonical_sha256(current) != canonical_sha256(ref):
                raise FiniteClusterResolverAdapterError(
                    f"approved DecisionRecord EvidenceRef {ref['evidence_id']} is not the exact same-Run ComponentPlan reference"
                )
            selected.add(ref["evidence_id"])
    return selected


def _relevant_source_fact_evidence_ids(
    source_objects: Sequence[Mapping[str, Any]],
    component_evidence: Mapping[str, Mapping[str, Any]],
) -> set[str]:
    selected: set[str] = set()
    for source_name, source in zip(("SemanticIntent", "ComponentPlan"), source_objects):
        for index, fact in enumerate(source.get("source_facts", [])):
            if not isinstance(fact, Mapping) or not _relevant_source_fact(fact.get("field_path")):
                continue
            refs = fact.get("evidence_ids")
            if not isinstance(refs, list) or not refs or any(not isinstance(item, str) for item in refs):
                raise FiniteClusterResolverAdapterError(
                    f"relevant {source_name}.source_facts[{index}] must cite EvidenceRef IDs"
                )
            if len(refs) != len(set(refs)) or not set(refs).issubset(component_evidence):
                raise FiniteClusterResolverAdapterError(
                    f"relevant {source_name}.source_facts[{index}] cites duplicate or unavailable EvidenceRefs"
                )
            selected.update(refs)
    return selected


def _evidence_snippets(
    plan: Mapping[str, Any], evidence_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, str]:
    facts: dict[str, list[str]] = {key: [] for key in evidence_by_id}
    for fact in plan.get("source_facts", []):
        if (
            not isinstance(fact, Mapping)
            or not isinstance(fact.get("evidence_ids"), list)
            or not _relevant_source_fact(fact.get("field_path"))
        ):
            continue
        try:
            value_text = canonical_json(fact.get("value"))
            quote = fact.get("evidence_quote")
            quote_text = f"; source excerpt: {quote}" if isinstance(quote, str) and quote else ""
            line = f"{fact.get('field_path')}: {value_text}{quote_text}"[:600]
        except (TypeError, ValueError):
            continue
        for evidence_id in fact["evidence_ids"]:
            if evidence_id in facts and line not in facts[evidence_id]:
                facts[evidence_id].append(line)
    snippets: dict[str, str] = {}
    for evidence_id, ref in evidence_by_id.items():
        metadata = "; ".join(
            str(ref.get(key)).strip() for key in ("scope", "notes") if ref.get(key)
        )
        snippet = ("; ".join(facts[evidence_id]) or metadata or
                   "Source-backed EvidenceRef; no concise excerpt is published.")[:600]
        if any(pattern.search(snippet) for pattern in _INJECTION_PATTERNS):
            raise FiniteClusterResolverAdapterError(
                f"prompt-injection text in EvidenceRef {evidence_id} cannot be sent to the ranking provider"
            )
        snippets[evidence_id] = snippet
    return snippets


def _bounded_provider(
    provider: CandidateRankingProvider, slots: list[dict[str, Any]],
    snippets: Mapping[str, str],
) -> CandidateRankingProvider:
    def call(request: Mapping[str, Any], *, timeout_seconds: float) -> Mapping[str, Any]:
        candidate_ids = list(request["candidate_ids"])
        evidence = [{
            "evidence_ref": deepcopy(dict(ref)),
            "snippet": snippets[ref["evidence_id"]],
        } for ref in request["evidence_refs"] if ref["evidence_id"] in snippets]
        descriptions = []
        for record in request["candidates"]:
            content = record["content"]
            descriptions.append({
                "candidate_id": record["candidate_id"],
                "candidate_content_sha256": record["content_sha256"],
                "constructor": content.get("constructor"),
                "constructor_version": content.get("constructor_version"),
                "constructor_shape": content.get("constructor_shape"),
                "geometry_family": content.get("geometry_family"),
                "formula": content.get("formula"),
                "composition": deepcopy(content.get("composition")),
                "requested_atom_count": content.get("requested_atom_count"),
                "actual_atom_count": content.get("actual_atom_count"),
                "parameters": deepcopy(content.get("parameters")),
            })
        model_request = {
            "operation": "rank_candidate_ids",
            "candidate_ids": candidate_ids,
            "candidate_descriptions": descriptions,
            "source_backed_evidence": evidence,
            "unresolved_slots": deepcopy(slots),
            "output_contract": {
                "ranked_candidate_ids": "unique subset/permutation of supplied IDs only",
                "reason_codes_by_candidate": sorted(_ALLOWED_REASON_CODES),
                "evidence_ids_by_candidate": "exact supplied EvidenceRef IDs only",
                "unresolved_slots": "echo every supplied slot as UNRESOLVED / RETAIN_ALL with exact candidate/evidence IDs",
                "forbidden": ["new IDs/payloads", "coordinates/parameter edits", "selection", "approval", "freeze"],
            },
        }
        raw = provider(model_request, timeout_seconds=timeout_seconds)
        keys = {
            "ranked_candidate_ids", "reason_codes_by_candidate",
            "evidence_ids_by_candidate", "unresolved_slots",
        }
        if not isinstance(raw, Mapping) or set(raw) != keys:
            raise FiniteClusterResolverAdapterError("provider response must contain exactly the four adapter output fields")
        ranking = raw["ranked_candidate_ids"]
        if (
            not isinstance(ranking, list) or any(not isinstance(value, str) for value in ranking)
            or len(ranking) != len(set(ranking)) or not set(ranking).issubset(candidate_ids)
        ):
            raise FiniteClusterResolverAdapterError("provider ranking must be a unique subset of supplied candidate IDs")
        reasons, citations = raw["reason_codes_by_candidate"], raw["evidence_ids_by_candidate"]
        if not isinstance(reasons, Mapping) or not isinstance(citations, Mapping):
            raise FiniteClusterResolverAdapterError("provider reason/evidence maps must be objects")
        if set(reasons) != set(ranking) or set(citations) != set(ranking):
            raise FiniteClusterResolverAdapterError("provider reason/evidence maps must exactly match ranked IDs")
        allowed_refs = set(snippets)
        norm_reasons: dict[str, list[str]] = {}
        norm_citations: dict[str, list[str]] = {}
        for candidate_id in ranking:
            codes, refs = reasons[candidate_id], citations[candidate_id]
            if (
                not isinstance(codes, list) or any(not isinstance(code, str) or code not in _ALLOWED_REASON_CODES for code in codes)
                or len(codes) != len(set(codes))
            ):
                raise FiniteClusterResolverAdapterError(f"invalid reason code list for {candidate_id}")
            if (
                not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs)
                or len(refs) != len(set(refs)) or not set(refs).issubset(allowed_refs)
            ):
                raise FiniteClusterResolverAdapterError(f"provider invented/duplicated EvidenceRefs for {candidate_id}")
            if any(code in {"EVIDENCE_SUPPORT", "EVIDENCE_CONTRADICTION"} for code in codes) and not refs:
                raise FiniteClusterResolverAdapterError(f"evidence reason code for {candidate_id} requires EvidenceRefs")
            norm_reasons[candidate_id] = list(codes)
            norm_citations[candidate_id] = list(refs)

        unresolved = raw["unresolved_slots"]
        if not isinstance(unresolved, list) or len(unresolved) != len(slots):
            raise FiniteClusterResolverAdapterError("provider must explicitly preserve every unresolved slot")
        by_id: dict[str, Mapping[str, Any]] = {}
        for row in unresolved:
            if not isinstance(row, Mapping) or set(row) != {"slot_id", "resolution", "candidate_ids", "evidence_ids"}:
                raise FiniteClusterResolverAdapterError("provider unresolved slot fields are malformed")
            slot_id = row.get("slot_id")
            if not isinstance(slot_id, str) or slot_id in by_id:
                raise FiniteClusterResolverAdapterError("provider unresolved slot IDs are unknown or duplicated")
            by_id[slot_id] = row
        for slot in slots:
            row = by_id.get(slot["slot_id"])
            if (
                row is None or row.get("resolution") != "UNRESOLVED / RETAIN_ALL"
                or row.get("candidate_ids") != slot["candidate_ids"]
                or row.get("evidence_ids") != slot["evidence_ids"]
            ):
                raise FiniteClusterResolverAdapterError(
                    f"provider narrowed, resolved or altered unresolved slot {slot['slot_id']}"
                )

        # The reused core requires a complete permutation. Missing model ranks
        # are appended in generator order and explicitly remain alternatives.
        padded = list(ranking) + [value for value in candidate_ids if value not in set(ranking)]
        return {
            "ranked_candidate_ids": padded,
            "reason_codes_by_candidate": {
                value: norm_reasons.get(value, ["UNRESOLVED_ALTERNATIVE"]) for value in candidate_ids
            },
            "evidence_ids_by_candidate": {
                value: norm_citations.get(value, []) for value in candidate_ids
            },
        }
    return call


def _check_parent_refs(
    value: Mapping[str, Any], expected: Mapping[str, str],
) -> dict[str, str]:
    supplied = dict(_obj(value, "parent_refs"))
    if set(supplied) != set(expected):
        raise FiniteClusterResolverAdapterError(f"parent_refs keys must be exactly {sorted(expected)}")
    for key, wanted in expected.items():
        actual = _sha(supplied.get(key), f"parent_refs.{key}") if key.endswith("sha256") else _text(
            supplied.get(key), f"parent_refs.{key}"
        )
        if actual != wanted:
            raise FiniteClusterResolverAdapterError(f"parent_refs.{key} does not match its parent object")
    return dict(expected)


def resolve_finite_cluster_candidate_set(
    *,
    semantic_intent: Mapping[str, Any],
    component_plan: Mapping[str, Any],
    candidate_set: Mapping[str, Any],
    parent_refs: Mapping[str, Any],
    resolver_policy: Mapping[str, Any],
    approved_decision_records: Sequence[Mapping[str, Any]] = (),
    provider: CandidateRankingProvider | None = None,
    resolver_id: str = "finite-cluster-candidate-resolver",
    resolver_version: str = "1.0.0",
    model_id: str | None = None,
) -> dict[str, Any]:
    """Bind the three exact parents and call PR #100's Resolver core."""
    # Snapshot the caller-owned objects before copying/validating them. This
    # also catches a provider closure mutating the original objects indirectly.
    intent_input = _obj(semantic_intent, "semantic_intent")
    plan_input = _obj(component_plan, "component_plan")
    candidate_input = _obj(candidate_set, "candidate_set")
    try:
        caller_snapshots = {
            "semantic_intent": canonical_sha256(intent_input),
            "component_plan": canonical_sha256(plan_input),
            "candidate_set": canonical_sha256(candidate_input),
            "parent_refs": canonical_sha256(dict(_obj(parent_refs, "parent_refs"))),
        }
    except (TypeError, ValueError) as exc:
        raise FiniteClusterResolverAdapterError("caller-supplied parent objects are not canonical JSON") from exc

    intent, intent_id, intent_sha = _verify_intent(intent_input)
    plan, plan_id, plan_sha, context = _verify_component_plan(plan_input)
    intent_evidence = {
        item["evidence_id"]: item
        for item in intent.get("source_evidence_refs", [])
    }
    for evidence_id, intent_ref in intent_evidence.items():
        plan_ref = context["evidence_by_id"].get(evidence_id)
        if plan_ref is None or canonical_sha256(intent_ref) != canonical_sha256(plan_ref):
            raise FiniteClusterResolverAdapterError(
                f"SemanticIntent EvidenceRef {evidence_id} is not an exact same-Run ComponentPlan reference"
            )
    candidate, candidate_id, candidate_sha, evidence_by_id, records = _verify_candidate_set(
        candidate_set, context["evidence_by_id"]
    )
    parent_binding = _check_parent_refs(parent_refs, {
        "semantic_intent_id": intent_id,
        "semantic_intent_sha256": intent_sha,
        "component_plan_id": plan_id,
        "component_plan_sha256": plan_sha,
        "candidate_set_id": candidate_id,
        "candidate_set_sha256": candidate_sha,
        "project_id": context["project_id"],
        "project_run_id": context["project_run_id"],
    })

    explicit_shape = _shape(candidate["shape_resolution"].get("explicit_shape"))
    shape_facts = [
        (label, fact)
        for label, rows in (
            ("ComponentPlan", plan.get("source_facts", [])),
            ("SemanticIntent", intent.get("source_facts", [])),
        )
        for fact in rows if isinstance(fact, Mapping)
        and (
            str(fact.get("field_path", "")).split(".")[-1].casefold()
            in {"shape", "cluster_shape"}
        )
    ]
    for label, fact in shape_facts:
        fact_value = fact.get("normalized_value")
        if fact_value is None:
            fact_value = fact.get("value", fact.get("raw_value"))
        fact_shape = _shape(fact_value)
        if fact_shape is not None and fact_shape != explicit_shape:
            raise FiniteClusterResolverAdapterError(
                f"{label} and CandidateSet disagree about source-backed shape"
            )
        if fact_shape is not None:
            shape_ref = candidate["shape_resolution"].get("evidence_ref") or {}
            if shape_ref.get("evidence_id") not in fact.get("evidence_ids", []):
                raise FiniteClusterResolverAdapterError(
                    f"CandidateSet shape EvidenceRef is not bound to the {label} shape fact"
                )
    semantic_shape_conflicts = [
        row for row in intent.get("unresolved_slots", [])
        if row.get("field_path") == "structure.shape" and row.get("status") == "CONFLICTING"
    ]
    if explicit_shape is not None and semantic_shape_conflicts:
        raise FiniteClusterResolverAdapterError(
            "CandidateSet cannot constrain a shape while SemanticIntent reports conflicting source shapes"
        )

    formula_ref = candidate["source_composition"]["source_evidence_ref"]
    formula_evidence_id = formula_ref["evidence_id"]
    formula_supported = False
    plan_formula_facts = [
        fact for fact in plan.get("source_facts", []) if isinstance(fact, Mapping)
        and str(fact.get("field_path", "")).split(".")[-1].casefold()
        in {"formula", "cluster_formula", "composition_formula"}
    ]
    for fact in plan_formula_facts:
        value = fact.get("value", fact.get("raw_value"))
        normalized = fact.get("normalized_value")
        same_formula = value == candidate["formula"] or (
            isinstance(normalized, Mapping) and dict(normalized) == candidate["composition"]
        )
        if same_formula and formula_evidence_id in fact.get("evidence_ids", []):
            formula_supported = True
        elif formula_evidence_id in fact.get("evidence_ids", []) and value is not None:
            raise FiniteClusterResolverAdapterError(
                "ComponentPlan formula fact conflicts with CandidateSet composition"
            )
    if not formula_supported:
        raise FiniteClusterResolverAdapterError(
            "CandidateSet formula must be an exact source-backed ComponentPlan fact"
        )

    semantic_formula_facts = [
        fact for fact in intent.get("source_facts", []) if isinstance(fact, Mapping)
        and str(fact.get("field_path", "")).split(".")[-1].casefold()
        in {"formula", "cluster_formula"}
    ]
    for fact in semantic_formula_facts:
        value = fact.get("raw_value", fact.get("value"))
        normalized = fact.get("normalized_value")
        if (
            (isinstance(normalized, Mapping) and dict(normalized) != candidate["composition"])
            or (isinstance(value, str) and value != candidate["formula"]
                and not (isinstance(normalized, Mapping) and dict(normalized) == candidate["composition"]))
        ):
            raise FiniteClusterResolverAdapterError(
                "SemanticIntent source formula conflicts with CandidateSet composition"
            )
    if any(
        row.get("field_path") in {
            "composition.cluster_formula", "components.metal_core.formula"
        } and row.get("status") == "CONFLICTING"
        for row in intent.get("unresolved_slots", [])
    ) or any(
        row.get("field_path") == "target.composition" and row.get("status") == "CONFLICTING"
        for row in plan.get("uncertainty_slots", []) if isinstance(row, Mapping)
    ):
        raise FiniteClusterResolverAdapterError(
            "CandidateSet cannot constrain composition while a parent reports conflicting source formulas"
        )

    candidate_ids = [row["candidate_id"] for row in records]
    component_evidence = context["evidence_by_id"]
    slots = _unresolved_slots(intent, plan, candidate, candidate_ids, set(component_evidence))
    slot_evidence_ids = {
        evidence_id for slot in slots for evidence_id in slot["evidence_ids"]
    }
    decision_evidence_ids = _decision_record_evidence_ids(
        approved_decision_records, component_evidence
    )
    source_fact_evidence_ids = _relevant_source_fact_evidence_ids(
        (intent, plan), component_evidence
    )
    model_evidence_ids = (
        set(evidence_by_id) | slot_evidence_ids | source_fact_evidence_ids
    )
    resolver_evidence_ids = model_evidence_ids | decision_evidence_ids
    evidence_refs = [
        deepcopy(component_evidence[key]) for key in sorted(resolver_evidence_ids)
    ]
    model_evidence = {
        key: component_evidence[key] for key in sorted(model_evidence_ids)
    }
    snippet_source = {
        "source_facts": [
            *intent.get("source_facts", []),
            *plan.get("source_facts", []),
        ],
    }
    snippets = _evidence_snippets(snippet_source, model_evidence)

    # Snapshot the immutable parents and their hashes before calling the provider.
    intent_snapshot = canonical_sha256(intent)
    plan_snapshot = canonical_sha256(plan)
    candidate_snapshot = canonical_sha256(candidate)
    binding_snapshot = canonical_sha256(parent_binding)
    wrapped_provider = _bounded_provider(provider, slots, snippets) if provider is not None else None
    result = resolve_candidate_ids(
        component_plan_id=plan_id,
        component_plan_sha256=plan_sha,
        candidate_set_id=candidate_id,
        candidate_set_sha256=candidate_sha,
        candidate_records=records,
        evidence_refs=evidence_refs,
        approved_decision_records=list(approved_decision_records),
        unresolved_scientific_slots=slots,
        resolver_policy=resolver_policy,
        provider=wrapped_provider,
        resolver_id=resolver_id,
        resolver_version=resolver_version,
        model_id=model_id,
    )
    validate_candidate_resolution_result(result)

    if canonical_sha256(intent_input) != caller_snapshots["semantic_intent"]:
        raise FiniteClusterResolverAdapterError("caller-owned semantic_intent mutated during Resolver execution")
    if canonical_sha256(plan_input) != caller_snapshots["component_plan"]:
        raise FiniteClusterResolverAdapterError("caller-owned ComponentPlan mutated during Resolver execution")
    if canonical_sha256(candidate_input) != caller_snapshots["candidate_set"]:
        raise FiniteClusterResolverAdapterError("caller-owned CandidateSet mutated during Resolver execution")
    if canonical_sha256(dict(parent_refs)) != caller_snapshots["parent_refs"]:
        raise FiniteClusterResolverAdapterError("caller-owned parent_refs mutated during Resolver execution")
    if canonical_sha256(intent) != intent_snapshot:
        raise FiniteClusterResolverAdapterError("semantic_intent snapshot mutated during Resolver execution")
    if canonical_sha256(plan) != plan_snapshot or _body_sha(plan, {"plan_sha256"}) != plan_sha:
        raise FiniteClusterResolverAdapterError("ComponentPlan snapshot mutated during Resolver execution")
    if canonical_sha256(candidate) != candidate_snapshot or _body_sha(
        candidate, {"candidate_set_id", "candidate_set_sha256"}
    ) != candidate_sha:
        raise FiniteClusterResolverAdapterError("CandidateSet snapshot mutated during Resolver execution")
    if canonical_sha256(parent_binding) != binding_snapshot:
        raise FiniteClusterResolverAdapterError("parent binding snapshot mutated during Resolver execution")

    input_material = {
        "parent_refs": parent_binding,
        "resolver_input_sha256": result["provenance"]["input_sha256"],
        "candidate_content_sha256": result["provenance"]["candidate_content_sha256"],
        "resolver_policy_sha256": result["policy"]["policy_sha256"],
        "unresolved_slots": slots,
    }
    output: dict[str, Any] = {
        "schema_version": ADAPTER_SCHEMA_VERSION,
        "status": result["status"],
        "availability_status": result["availability_status"],
        "parent_refs": parent_binding,
        "unresolved_scientific_slots": slots,
        "retention_policy": "UNRESOLVED / RETAIN_ALL",
        "resolver_result": result,
        "provenance": {
            "input_sha256": canonical_sha256(input_material),
            "output_sha256": "0" * 64,
            "adapter_version": "1.0.0",
        },
    }
    output_material = deepcopy(output)
    output_material["provenance"].pop("output_sha256")
    output["provenance"]["output_sha256"] = canonical_sha256(output_material)
    return output


__all__ = [
    "ADAPTER_SCHEMA_VERSION",
    "COMPONENT_PLAN_SCHEMA_VERSION",
    "SEMANTIC_INTENT_SCHEMA_VERSION",
    "FINITE_CLUSTER_CANDIDATE_SET_SCHEMA_VERSION",
    "FiniteClusterResolverAdapterError",
    "resolve_finite_cluster_candidate_set",
]
