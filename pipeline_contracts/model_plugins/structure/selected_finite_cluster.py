"""Selected finite-cluster candidate materialization and independent read-back validation.

This module is a narrow normalized adapter boundary. It consumes the published
FiniteClusterCandidateSet/1.0.0 and CandidateResolutionResult/1.0.0 contracts,
plus the explicit FiniteClusterBuildParameters/1.0.0 contract owned here.
Upstream parameter-engine adapters remain blocked until their schema is published.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import io
import json
import math
from pathlib import Path
from typing import Any, Mapping

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.cluster_scale import (
    DEFAULT_NEAREST_NEIGHBOR_DISTANCE_TOLERANCE_ANGSTROM,
    nearest_neighbor_scale_validation_report,
    resolve_ase_lattice_constant_angstrom,
    resolve_ase_nearest_neighbor_distance_angstrom,
)
from pipeline_contracts.interatomic_distance import (
    DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM,
    minimum_interatomic_distance_report,
    format_interatomic_distance_violations,
)
from pipeline_contracts.scientific_planning.candidate_resolver import (
    validate_candidate_resolution_result,
)
from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
    validate_finite_cluster_candidate_set,
)
from .core import artifact_record, dependency_version, write_json
from .operation_policy import materialize_operation_parameters

BUILD_REQUEST_SCHEMA_VERSION = "selected_finite_cluster_build_request/1.0.0"
PARAMETER_CANDIDATE_SCHEMA_VERSION = "finite_cluster_build_parameters/1.0.0"
VALIDATOR_OPERATION_ID = "validate_selected_finite_cluster_candidate_readback"
BUILDER_OPERATION_ID = "build_selected_finite_cluster_candidate"
UPSTREAM_PARAMETER_ADAPTER_STATUS = "PENDING_UPSTREAM_SCHEMA_PUBLICATION"

_ASE_CONSTRUCTORS = {
    "icosahedron": "ase.cluster.Icosahedron",
    "decahedron": "ase.cluster.Decahedron",
    "octahedron": "ase.cluster.Octahedron",
    "cuboctahedron": "ase.cluster.Octahedron",
    "wulff": "ase.cluster.wulff.wulff_construction",
}


def _generic_scope(geometry: Any, constructor: Any) -> dict[str, Any]:
    geometry_name = str(geometry or "").strip().lower()
    expected = _ASE_CONSTRUCTORS.get(geometry_name)
    if expected is None or str(constructor or "") != expected:
        raise SelectedFiniteClusterBuildError(
            "candidate geometry and constructor must match a registered ASE finite-cluster constructor"
        )
    return {
        "builder_shape": "octahedron" if geometry_name == "cuboctahedron" else geometry_name,
        "scale_meaning": "NEAREST_NEIGHBOR_DISTANCE",
        "topology_check": "CONNECTED_NONDEGENERATE_3D",
    }


class SelectedFiniteClusterBuildError(ValueError):
    """A selected candidate or its parameter/provenance contract is incomplete."""


def _is_sha256(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return True


def _has_exact_owner_approval_object_ref(decision: Mapping[str, Any]) -> bool:
    """Validate the immutable ObjectRef independently from the semantic decision_id."""
    approval_ref = decision.get("approval_ref")
    if not isinstance(approval_ref, Mapping):
        return False
    object_id = str(approval_ref.get("object_id") or "").strip()
    digest = str(approval_ref.get("sha256") or "").lower()
    recorded_object_id = decision.get("decision_record_id")
    return bool(
        approval_ref.get("object_type") == "LifecycleOwnerDecisionRecord"
        and object_id
        and _is_sha256(digest)
        and (
            recorded_object_id is None
            or str(recorded_object_id).strip() == object_id
        )
    )


def _require_sha256(value: Any, field: str) -> str:
    if not _is_sha256(value):
        raise SelectedFiniteClusterBuildError(f"{field} must be a 64-character SHA-256 digest")
    return str(value).lower()


def _finite_positive(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SelectedFiniteClusterBuildError(f"{field} must be a finite positive number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise SelectedFiniteClusterBuildError(f"{field} must be a finite positive number")
    return number


def _validate_evidence_ref(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise SelectedFiniteClusterBuildError(f"{field} must be a typed EvidenceRef")
    ref = deepcopy(dict(value))
    try:
        validate_object(ref, "EvidenceRef")
    except Exception as exc:
        raise SelectedFiniteClusterBuildError(f"{field} is not a valid EvidenceRef: {exc}") from exc
    _require_sha256(ref.get("source_sha256"), f"{field}.source_sha256")
    return ref


# The checked-in build-request schemas keep additionalProperties=false. The
# Owner decision receipts and the exact Project/Run/target binding are
# legitimate, fail-closed audit inputs consumed by this adapter, so declare
# them explicitly here rather than relaxing the schema or bypassing validation.
# setdefault() preserves any stricter declaration already published by a
# schema document.
_BUILD_REQUEST_AUDIT_PROPERTIES: dict[str, dict[str, Any]] = {
    "approved_decision_records": {
        "type": "array",
        "minItems": 1,
        "items": {"type": "object", "minProperties": 1},
    },
    "target_id": {"type": "string", "minLength": 1},
    "project_id": {"type": "string", "minLength": 1},
    "project_run_id": {"type": "string", "minLength": 1},
    "component_plan": {"type": "object", "minProperties": 1},
}


def _validate_request_schema(request: Mapping[str, Any]) -> None:
    schema_name = (
        "selected-finite-cluster-parameter-build-request.schema.json"
        if request.get("schema_version") == "selected_finite_cluster_parameter_build_request/1.0.0"
        else "selected-finite-cluster-build-request.schema.json"
    )
    schema_path = (
        Path(__file__).resolve().parents[3]
        / "docs" / "architecture" / "schemas"
        / schema_name
    )
    try:
        import jsonschema
    except ImportError as exc:
        raise RuntimeError("jsonschema is required for selected finite-cluster build validation") from exc
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    properties = schema.setdefault("properties", {})
    for field, declaration in _BUILD_REQUEST_AUDIT_PROPERTIES.items():
        properties.setdefault(field, deepcopy(declaration))
    errors = sorted(
        jsonschema.Draft202012Validator(schema).iter_errors(dict(request)),
        key=lambda error: (list(error.absolute_path), error.message),
    )
    if errors:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error.absolute_path) or '$'}: {error.message}"
            for error in errors[:12]
        )
        raise SelectedFiniteClusterBuildError(f"build request schema validation failed: {details}")


def _candidate_content(candidate: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: deepcopy(value)
        for key, value in candidate.items()
        if key not in {"candidate_id", "candidate_sha256", "fingerprint"}
    }



def _normalise_parameter_request(request: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a v2 parameter-candidate request without downgrading policy hypotheses to source facts."""
    from pipeline_contracts.scientific_planning.finite_cluster_parameter_engine import (
        validate_finite_cluster_parameter_candidate_set,
    )

    if request.get("schema_version") != "selected_finite_cluster_parameter_build_request/1.0.0":
        raise SelectedFiniteClusterBuildError("unsupported parameter-candidate build-request schema version")
    _validate_request_schema(request)
    candidate_set = deepcopy(dict(request["parameter_candidate_set"]))
    validate_finite_cluster_parameter_candidate_set(candidate_set)

    plan = deepcopy(dict(request["component_plan"]))
    if plan.get("schema_version") != "component_plan/1.0.0":
        raise SelectedFiniteClusterBuildError("parameter-candidate build requires ComponentPlan/1.0.0")
    plan_sha = _require_sha256(plan.get("plan_sha256"), "component_plan.plan_sha256")
    plan_body = {key: deepcopy(value) for key, value in plan.items() if key != "plan_sha256"}
    if canonical_sha256(plan_body) != plan_sha:
        raise SelectedFiniteClusterBuildError("ComponentPlan body SHA-256 does not match its declared identity")
    plan_id = str(plan.get("plan_id") or "")
    if not plan_id:
        raise SelectedFiniteClusterBuildError("ComponentPlan plan_id is missing")
    upstream = candidate_set.get("upstream") or {}
    component_ref = upstream.get("component_plan_ref") or {}
    if component_ref.get("artifact_id") != plan_id or str(component_ref.get("sha256") or "").lower() != plan_sha:
        raise SelectedFiniteClusterBuildError("parameter candidate set is not bound to the exact ComponentPlan ID/SHA")
    plan_provenance = plan.get("provenance") or {}
    if not all(str(plan_provenance.get(key) or "").strip() for key in ("project_id", "project_run_id", "manifest_sha256")):
        raise SelectedFiniteClusterBuildError("ComponentPlan lacks Project/Run/Manifest provenance")

    semantic_ref = upstream.get("semantic_intent_ref")
    semantic = request.get("semantic_intent")
    if semantic_ref is not None:
        if not isinstance(semantic, Mapping):
            raise SelectedFiniteClusterBuildError("candidate set names SemanticIntent but the exact parent object was not supplied")
        from pipeline_contracts.scientific_planning.semantic_intent_frontend import validate_semantic_intent
        validate_semantic_intent(semantic)
        if (
            semantic_ref.get("artifact_id") != semantic.get("intent_id")
            or semantic_ref.get("sha256") != semantic.get("intent_sha256")
        ):
            raise SelectedFiniteClusterBuildError("parameter candidate set is not bound to the supplied SemanticIntent")
        plan_refs = {
            str(item.get("evidence_id")): dict(item)
            for item in plan.get("source_evidence_refs", [])
            if isinstance(item, Mapping) and item.get("evidence_id")
        }
        for ref in semantic.get("source_evidence_refs", []):
            if plan_refs.get(str(ref.get("evidence_id"))) != dict(ref):
                raise SelectedFiniteClusterBuildError("SemanticIntent contains a cross-Run or altered EvidenceRef")

    plan_refs: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(plan.get("source_evidence_refs", [])):
        ref = _validate_evidence_ref(raw, f"component_plan.source_evidence_refs[{index}]")
        evidence_id = ref["evidence_id"]
        if evidence_id in plan_refs:
            raise SelectedFiniteClusterBuildError(f"duplicate ComponentPlan EvidenceRef ID: {evidence_id}")
        plan_refs[evidence_id] = ref

    request_refs: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(request.get("source_evidence_refs", [])):
        ref = _validate_evidence_ref(raw, f"source_evidence_refs[{index}]")
        evidence_id = ref["evidence_id"]
        if evidence_id in request_refs:
            raise SelectedFiniteClusterBuildError(f"duplicate build-request EvidenceRef ID: {evidence_id}")
        request_refs[evidence_id] = ref
        if plan_refs.get(evidence_id) != ref:
            raise SelectedFiniteClusterBuildError(f"build-request EvidenceRef {evidence_id!r} is not byte-for-byte in the same-Run ComponentPlan")

    for ref in (candidate_set.get("source_composition") or {}).get("source_evidence_refs", []):
        if not isinstance(ref, Mapping) or request_refs.get(str(ref.get("evidence_id"))) != dict(ref):
            raise SelectedFiniteClusterBuildError("source-composition EvidenceRef is missing or altered")

    selection = deepcopy(dict(request["selection_result"]))
    validate_candidate_resolution_result(selection)
    candidate_set_id = str(candidate_set["candidate_set_id"])
    candidate_set_sha = _require_sha256(candidate_set.get("candidate_set_sha256"), "parameter_candidate_set.candidate_set_sha256")
    if (
        selection.get("candidate_set_id") != candidate_set_id
        or str(selection.get("candidate_set_sha256") or "").lower() != candidate_set_sha
    ):
        raise SelectedFiniteClusterBuildError("Resolver result is not bound to the exact parameter candidate-set ID/SHA")
    selected_id = request.get("selected_candidate_id")
    if (
        not isinstance(selected_id, str)
        or selection.get("selected_candidate_ids") != [selected_id]
        or selection.get("requires_decision") is not False
        or selection.get("decision_status") != "NO_DECISION_REQUIRED"
        or selection.get("proposed_decision_records") != []
    ):
        raise SelectedFiniteClusterBuildError("Builder requires exactly one Resolver-selected candidate and no pending DecisionRecord")

    candidates = candidate_set.get("geometry_candidates")
    if not isinstance(candidates, list):
        raise SelectedFiniteClusterBuildError("parameter candidate set geometry_candidates must be a list")
    matches = [row for row in candidates if isinstance(row, Mapping) and row.get("candidate_id") == selected_id]
    if len(matches) != 1:
        raise SelectedFiniteClusterBuildError("selected parameter candidate ID does not resolve exactly once")
    candidate = deepcopy(dict(matches[0]))
    candidate_sha = _require_sha256(candidate.get("candidate_sha256"), "parameter candidate candidate_sha256")
    candidate_content = {
        key: deepcopy(value) for key, value in candidate.items()
        if key not in {"candidate_id", "candidate_sha256"}
    }
    if canonical_sha256(candidate_content) != candidate_sha:
        raise SelectedFiniteClusterBuildError("parameter candidate content SHA-256 mismatch")
    option_rows = [
        row for row in selection.get("candidate_options", [])
        if isinstance(row, Mapping) and row.get("candidate_id") == selected_id
    ]
    if len(option_rows) != 1 or str(option_rows[0].get("candidate_content_sha256") or "").lower() != candidate_sha:
        raise SelectedFiniteClusterBuildError("Resolver did not pin the selected parameter candidate's exact content SHA")
    resolver_hashes = (selection.get("provenance") or {}).get("candidate_content_sha256")
    if not isinstance(resolver_hashes, Mapping) or str(resolver_hashes.get(selected_id) or "").lower() != candidate_sha:
        raise SelectedFiniteClusterBuildError("Resolver candidate-content provenance does not match the selected candidate")

    approved = []
    for index, raw in enumerate(request.get("approved_decision_records", [])):
        if not isinstance(raw, Mapping):
            raise SelectedFiniteClusterBuildError(
                f"approved_decision_records[{index}] must be a DecisionRecord object"
            )
        decision = deepcopy(dict(raw))
        try:
            validate_object(decision, "DecisionRecord")
        except Exception as exc:
            raise SelectedFiniteClusterBuildError(f"approved DecisionRecord {index} is invalid: {exc}") from exc
        if (
            decision.get("status") == "APPROVED_BY_USER"
            and decision.get("approval_ref")
            and decision.get("subject") == "finite_cluster_candidate_selection"
            and str(decision.get("applicable_scope") or "").startswith("CandidateSet ")
            and str(decision.get("applicable_scope") or "") != "CandidateSet "
            and decision.get("selected_value") == selected_id
            and decision.get("selection_mode") in {
                "A_EVIDENCE_OR_APPROVED_FACT", "B_APPROVED_POLICY",
                "C_MISSING_DECISIVE_INFORMATION",
            }
            and decision.get("requires_user_approval") is False
            and str(decision.get("decision_id") or "").strip()
            and str(decision.get("owner_identity") or "").strip()
            and decision.get("owner_authority") in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
            and str(decision.get("project_id") or "").strip()
            and str(decision.get("project_run_id") or "").strip()
            and str(decision.get("target_id") or "").strip()
            and _has_exact_owner_approval_object_ref(decision)
        ):
            approved.append(decision)
    if len(approved) != 1:
        raise SelectedFiniteClusterBuildError("exactly one approved, same-CandidateSet owner DecisionRecord is required")
    approved_decision = approved[0]
    approved_ids = (selection.get("provenance") or {}).get("approved_decision_ids") or []
    if approved_decision.get("decision_id") not in approved_ids:
        raise SelectedFiniteClusterBuildError("Resolver provenance does not identify the supplied approved DecisionRecord")
    expected_ids = [row.get("candidate_id") for row in candidate_set.get("geometry_candidates", [])]
    decision_ids = [
        row.get("candidate_id") for row in approved_decision.get("candidates", [])
        if isinstance(row, Mapping)
    ]
    if len(decision_ids) != len(set(decision_ids)) or set(decision_ids) != set(expected_ids):
        raise SelectedFiniteClusterBuildError("approved DecisionRecord options do not exactly cover this immutable candidate set")
    decision_refs = {
        str(ref.get("evidence_id")): dict(ref)
        for ref in approved_decision.get("source_evidence_refs", [])
        if isinstance(ref, Mapping) and ref.get("evidence_id")
    }
    candidate_source_refs = {
        str(ref.get("evidence_id")): dict(ref)
        for ref in candidate_set.get("source_evidence_refs", [])
        if isinstance(ref, Mapping) and ref.get("evidence_id")
    }
    if not set(candidate_source_refs).issubset(decision_refs) or any(
        decision_refs.get(evidence_id) != ref
        for evidence_id, ref in candidate_source_refs.items()
    ):
        raise SelectedFiniteClusterBuildError(
            "approved DecisionRecord must cite the exact same-Run EvidenceRefs used to generate this CandidateSet"
        )

    composition = candidate.get("composition_hypothesis")
    if not isinstance(composition, Mapping) or not composition:
        raise SelectedFiniteClusterBuildError("selected parameter candidate must declare an exact element-count composition")
    normalized_composition = {}
    for symbol, amount in composition.items():
        if (
            not isinstance(symbol, str) or not symbol.strip()
            or isinstance(amount, bool) or not isinstance(amount, int) or amount < 1
        ):
            raise SelectedFiniteClusterBuildError("composition must contain element symbols and positive integer counts")
        normalized_composition[symbol] = amount
    expected_atom_count = sum(normalized_composition.values())
    count = expected_atom_count
    if (
        candidate.get("atom_count") != expected_atom_count
        or candidate.get("actual_atom_count") != expected_atom_count
    ):
        raise SelectedFiniteClusterBuildError("selected parameter candidate count does not equal the exact composition total")
    element = str(candidate.get("element") or sorted(normalized_composition)[0])
    if element not in normalized_composition:
        raise SelectedFiniteClusterBuildError("constructor seed element must be present in the exact composition")

    source_composition = candidate_set.get("source_composition") or {}
    source_value = source_composition.get("composition")
    if source_value is not None and dict(source_value) != normalized_composition:
        raise SelectedFiniteClusterBuildError("candidate composition differs from its source-backed composition record")
    count_provenance = candidate.get("atom_count_provenance")
    if not isinstance(count_provenance, Mapping):
        raise SelectedFiniteClusterBuildError("atom-count provenance is missing")
    if count_provenance.get("source_kind") == "ENUMERATION_POLICY":
        size_policy = candidate_set.get("size_enumeration_policy")
        if not isinstance(size_policy, Mapping) or (
            size_policy.get("provenance_class") != "ENUMERATION_POLICY"
            or count not in size_policy.get("candidate_atom_counts", [])
            or count_provenance.get("policy_id") != size_policy.get("policy_id")
            or count_provenance.get("policy_version") != size_policy.get("version")
            or count_provenance.get("evidence_ref") is not None
        ):
            raise SelectedFiniteClusterBuildError("policy-derived atom count lost its exact ENUMERATION_POLICY provenance")
    else:
        # The engine's internal parser calls this explicit_atom_count; its
        # published CandidateSet contract exposes it as source_atom_count.
        if source_composition.get("source_atom_count") != count:
            raise SelectedFiniteClusterBuildError("non-policy atom count is not the exact source-backed source_atom_count")
        # ParameterEngine publishes the source link as evidence_ref_id +
        # source_sha256, while the typed ComponentPlan carries the full
        # EvidenceRef. Rejoin only that exact same-Run object; do not construct
        # a synthetic EvidenceRef or infer its locator/URI.
        count_ref = count_provenance.get("evidence_ref")
        if isinstance(count_ref, Mapping):
            matched_ref = request_refs.get(str(count_ref.get("evidence_id")))
            if matched_ref != dict(count_ref):
                raise SelectedFiniteClusterBuildError("source-backed atom-count EvidenceRef differs from this Project Run")
        else:
            count_evidence_id = str(count_provenance.get("evidence_ref_id") or "")
            matched_ref = request_refs.get(count_evidence_id)
            if (
                not isinstance(matched_ref, Mapping)
                or str(matched_ref.get("source_sha256") or "").lower()
                != str(count_provenance.get("source_sha256") or "").lower()
            ):
                raise SelectedFiniteClusterBuildError("source-backed atom count has no matching same-Run EvidenceRef ID/SHA")

    geometry = candidate.get("geometry_family")
    constructor = candidate.get("constructor")
    scope = _generic_scope(geometry, constructor)
    if candidate.get("constructor_shape") != scope["builder_shape"]:
        raise SelectedFiniteClusterBuildError("selected parameter candidate constructor shape differs from its registered ASE geometry family")
    if candidate.get("constructor_version") != candidate_set.get("generation", {}).get("ase_version"):
        raise SelectedFiniteClusterBuildError("candidate constructor version differs from parameter candidate-set generation")
    if (candidate.get("count_probe") or {}).get("coordinates_exported") is not False:
        raise SelectedFiniteClusterBuildError("non-physical count-probe must not be exported as physical coordinates")
    constructor_parameters = candidate.get("constructor_parameters")
    if not isinstance(constructor_parameters, Mapping) or not constructor_parameters:
        raise SelectedFiniteClusterBuildError("selected parameter candidate requires explicit constructor parameters")
    shape_required = {
        # The pinned parameter schema admits any one of these registered ASE
        # size aliases; requiring all three would reject the exact candidate
        # the ParameterEngine emits.
        "icosahedron": ({"number_of_shells"}, {"noshells"}, {"layers"}),
        "decahedron": ({"p", "q", "r"},),
        "octahedron": ({"length", "cutoff"},),
        "wulff": ({"surfaces", "surface_energies_ev_angstrom2", "target_atom_count", "lattice_structure", "rounding"},),
    }[scope["builder_shape"]]
    if not any(required.issubset(constructor_parameters) for required in shape_required):
        raise SelectedFiniteClusterBuildError(f"{scope['builder_shape']} candidate lacks its registered ASE size parameters")

    scale_claims = (candidate_set.get("geometry_scale_resolution") or {}).get("claims")
    if not isinstance(scale_claims, list):
        raise SelectedFiniteClusterBuildError("geometry-scale source claims are missing")
    matching_scale = [
        row for row in scale_claims
        if isinstance(row, Mapping) and row.get("kind") == "nearest_neighbor_distance"
    ]
    if len(matching_scale) != 1:
        raise SelectedFiniteClusterBuildError("the selected candidate requires exactly one source-backed nearest-neighbor scale claim")
    scale_claim = matching_scale[0]
    scale_ref = _validate_evidence_ref(scale_claim.get("evidence_ref"), "nearest_neighbor_distance.evidence_ref")
    if request_refs.get(scale_ref["evidence_id"]) != scale_ref:
        raise SelectedFiniteClusterBuildError("physical geometry scale EvidenceRef is not in this same-Run ComponentPlan")
    scale_values = scale_claim.get("values_angstrom")
    scale_value = _finite_positive(
        scale_values.get("value") if isinstance(scale_values, Mapping) else None,
        "nearest_neighbor_distance.value_angstrom",
    )
    candidate_scale = (candidate.get("geometry_scale") or {}).get("values_angstrom") or {}
    if not isinstance(candidate_scale, Mapping) or candidate_scale.get("nearest_neighbor_distance") != {"value": scale_value}:
        raise SelectedFiniteClusterBuildError("selected candidate geometry-scale value does not match its source-backed scale claim")

    geometry_scale = candidate.get("geometry_scale") or {}
    scale_resolution = candidate_set.get("geometry_scale_resolution") or {}
    semantic_intent = request.get("semantic_intent") or {}
    lattice_structure = str(
        scale_claim.get("lattice_structure")
        or candidate.get("lattice_structure")
        or constructor_parameters.get("lattice_structure")
        or geometry_scale.get("lattice_structure")
        or scale_resolution.get("lattice_structure")
        or semantic_intent.get("lattice_structure")
        or ""
    ).strip().lower()
    if lattice_structure not in {"fcc", "bcc", "sc"}:
        raise SelectedFiniteClusterBuildError(
            "nearest-neighbor scale requires a source-declared lattice_structure=fcc, bcc, or sc"
        )

    materialized = materialize_operation_parameters("build_finite_metal_cluster", {}, {})
    if materialized.get("status") != "READY":
        raise SelectedFiniteClusterBuildError("pinned Builder operation descriptor could not materialize the versioned vacuum default")
    vacuum = materialized["parameters"].get("vacuum_padding_per_side_angstrom")
    vacuum_sources = materialized["parameter_sources"].get("vacuum_padding_per_side_angstrom", [])
    vacuum_ref = materialized.get("operation_descriptor_ref") or {}
    if (
        isinstance(vacuum, bool) or not isinstance(vacuum, (int, float))
        or not math.isfinite(float(vacuum)) or float(vacuum) < 0
        or len(vacuum_sources) != 1 or vacuum_sources[0].get("source_kind") != "OPERATION_DEFAULT"
        or vacuum_ref.get("descriptor_version") != "1.0.2"
    ):
        raise SelectedFiniteClusterBuildError("per-side vacuum default lacks pinned descriptor provenance")

    # Map the immutable parameter candidate to the existing Builder's internal
    # constructor shape. The original candidate/set SHA values are retained.
    internal_candidate = {
        "candidate_id": selected_id,
        "candidate_sha256": candidate_sha,
        "constructor": constructor,
        "constructor_version": candidate["constructor_version"],
        "constructor_shape": candidate["constructor_shape"],
        "geometry_family": geometry,
        "parameters": deepcopy(dict(constructor_parameters)),
        "composition": deepcopy(dict(composition)),
        "requested_atom_count": count,
        "actual_atom_count": count,
        "count_probe": deepcopy(dict(candidate["count_probe"])),
        "formula_hypothesis": candidate.get("formula_hypothesis"),
        "composition_hypothesis": deepcopy(dict(composition)),
        "atom_count_provenance": deepcopy(dict(count_provenance)),
        "geometry_scale": deepcopy(dict(candidate["geometry_scale"])),
    }
    parameter_sources = {
        name: {
            "parameter_path": name,
            "source_kind": "CANDIDATE_FIELD",
            "candidate_id": selected_id,
            "candidate_sha256": candidate_sha,
            "candidate_field_path": f"constructor_parameters.{name}",
            "unit": "1",
        }
        for name in constructor_parameters
    }
    synthetic_set = {
        "candidate_set_id": candidate_set_id,
        "candidate_set_sha256": candidate_set_sha,
        "generation": {"ase_version": candidate_set.get("generation", {}).get("ase_version")},
    }
    return {
        "request": deepcopy(dict(request)),
        "candidate_set": synthetic_set,
        "selection_result": selection,
        "selected_candidate": internal_candidate,
        "selected_candidate_id": selected_id,
        "candidate_sha256": candidate_sha,
        "candidate_set_sha256": candidate_set_sha,
        "owner_selection_decision": deepcopy(approved_decision),
        "element": element,
        "composition": dict(composition),
        "geometry_family": geometry,
        "constructor": constructor,
        "constructor_shape": candidate["constructor_shape"],
        "constructor_parameters": deepcopy(dict(constructor_parameters)),
        "constructor_parameter_sources": parameter_sources,
        "scale_parameter": {
            "parameter_name": "ase_length_scale_angstrom",
            "value": scale_value,
            "unit": "angstrom",
            "meaning": "NEAREST_NEIGHBOR_DISTANCE",
            "source_kind": "EVIDENCE_REF",
            "evidence_ref": scale_ref,
        },
        "scale_value_angstrom": scale_value,
        "scale_evidence_ref": scale_ref,
        "lattice_structure": lattice_structure,
        "lattice_constant_angstrom": resolve_ase_lattice_constant_angstrom(
            scale_value, scale_meaning="NEAREST_NEIGHBOR_DISTANCE", lattice_structure=lattice_structure
        ),
        "expected_nearest_neighbor_distance_angstrom": resolve_ase_nearest_neighbor_distance_angstrom(
            resolve_ase_lattice_constant_angstrom(
                scale_value, scale_meaning="NEAREST_NEIGHBOR_DISTANCE", lattice_structure=lattice_structure
            ),
            lattice_structure=lattice_structure,
        ),
        "nearest_neighbor_distance_tolerance_angstrom": DEFAULT_NEAREST_NEIGHBOR_DISTANCE_TOLERANCE_ANGSTROM,
        "min_interatomic_distance_angstrom": DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM,
        "source_evidence_refs": [deepcopy(item) for item in request_refs.values()],
        "vacuum_padding_per_side_angstrom": float(vacuum),
        "vacuum_parameter_source": deepcopy(vacuum_sources[0]),
        "operation_descriptor_ref": deepcopy(vacuum_ref),
        "verified_scope": deepcopy(scope),
        "ase_version": dependency_version("ase", "ase"),
        "upstream_parameter_candidate_adapter_status": "GENERIC_ASE_CONSTRUCTOR_PARAMETERS_VALIDATED",
    }


def _normalise_request(request: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(request, Mapping):
        raise SelectedFiniteClusterBuildError("build_request must be a Mapping")
    if request.get("schema_version") == "selected_finite_cluster_parameter_build_request/1.0.0":
        return _normalise_parameter_request(request)
    _validate_request_schema(request)
    if request.get("schema_version") != BUILD_REQUEST_SCHEMA_VERSION:
        raise SelectedFiniteClusterBuildError("unsupported selected finite-cluster build-request schema version")

    candidate_set = deepcopy(dict(request["candidate_set"]))
    try:
        validate_finite_cluster_candidate_set(candidate_set)
    except Exception as exc:
        raise SelectedFiniteClusterBuildError(f"finite-cluster candidate set failed integrity validation: {exc}") from exc

    selection = deepcopy(dict(request["selection_result"]))
    try:
        validate_candidate_resolution_result(selection)
    except Exception as exc:
        raise SelectedFiniteClusterBuildError(f"candidate selection result failed contract validation: {exc}") from exc

    if (
        selection.get("candidate_set_id") != candidate_set.get("candidate_set_id")
        or str(selection.get("candidate_set_sha256", "")).lower()
        != str(candidate_set.get("candidate_set_sha256", "")).lower()
    ):
        raise SelectedFiniteClusterBuildError("selection result is not bound to this exact candidate-set ID and SHA-256")
    selected_ids = selection.get("selected_candidate_ids")
    selected_id = request.get("selected_candidate_id")
    if not isinstance(selected_ids, list) or selected_ids != [selected_id] or not isinstance(selected_id, str):
        raise SelectedFiniteClusterBuildError("exactly one explicit candidate ID must be selected by the validated resolver result")
    if (
        selection.get("requires_decision") is not False
        or selection.get("decision_status") != "NO_DECISION_REQUIRED"
        or selection.get("proposed_decision_records") != []
        or not selection.get("provenance", {}).get("approved_decision_ids")
    ):
        raise SelectedFiniteClusterBuildError(
            "candidate selection must resolve through an existing approved DecisionRecord; advisory ranking is not selection"
        )

    candidates = candidate_set.get("geometry_candidates")
    if not isinstance(candidates, list):
        raise SelectedFiniteClusterBuildError("candidate set has no geometry_candidates list")
    matches = [item for item in candidates if isinstance(item, Mapping) and item.get("candidate_id") == selected_id]
    if len(matches) != 1:
        raise SelectedFiniteClusterBuildError("selected candidate ID does not resolve to exactly one candidate in the parent set")
    candidate = deepcopy(dict(matches[0]))
    candidate_sha = _require_sha256(candidate.get("candidate_sha256"), "selected candidate candidate_sha256")
    content_sha = canonical_sha256(_candidate_content(candidate))
    if content_sha != candidate_sha:
        raise SelectedFiniteClusterBuildError("selected candidate content SHA-256 does not match its exact payload")
    option_matches = [
        option for option in selection.get("candidate_options", [])
        if isinstance(option, Mapping) and option.get("candidate_id") == selected_id
    ]
    if len(option_matches) != 1 or str(option_matches[0].get("candidate_content_sha256", "")).lower() != candidate_sha:
        raise SelectedFiniteClusterBuildError("resolver result does not pin the selected candidate's exact content SHA-256")
    resolver_hashes = selection.get("provenance", {}).get("candidate_content_sha256", {})
    if not isinstance(resolver_hashes, Mapping) or str(resolver_hashes.get(selected_id, "")).lower() != candidate_sha:
        raise SelectedFiniteClusterBuildError("resolver provenance candidate hash does not match the selected candidate")

    composition = candidate.get("composition")
    if not isinstance(composition, Mapping) or not composition:
        raise SelectedFiniteClusterBuildError("candidate requires an explicit element-count composition mapping")
    normalized_composition: dict[str, int] = {}
    for symbol, amount in composition.items():
        if (
            not isinstance(symbol, str) or not symbol.strip()
            or isinstance(amount, bool) or not isinstance(amount, int) or amount < 1
        ):
            raise SelectedFiniteClusterBuildError("candidate composition requires valid symbols and positive integer counts")
        normalized_composition[symbol] = amount
    count = sum(normalized_composition.values())
    element = str(candidate.get("element") or sorted(normalized_composition)[0])
    if element not in normalized_composition:
        raise SelectedFiniteClusterBuildError("candidate constructor seed element must be part of its explicit composition")
    if (
        candidate.get("actual_atom_count") != count
        or candidate.get("requested_atom_count") != count
        or candidate_set.get("requested_atom_count") != count
        or candidate_set.get("composition") != dict(normalized_composition)
    ):
        raise SelectedFiniteClusterBuildError("candidate atom count/composition does not match its exact source-bound candidate set")

    geometry = candidate.get("geometry_family")
    constructor = candidate.get("constructor")
    scope = _generic_scope(geometry, constructor)
    if candidate.get("constructor_shape") != scope["builder_shape"]:
        raise SelectedFiniteClusterBuildError("candidate constructor shape is inconsistent with its registered ASE geometry family")
    if candidate.get("constructor_version") != candidate_set.get("generation", {}).get("ase_version"):
        raise SelectedFiniteClusterBuildError("candidate constructor version differs from candidate-set generation version")
    if candidate.get("count_probe", {}).get("coordinates_exported") is not False:
        raise SelectedFiniteClusterBuildError("candidate count-probe must not be treated as exported coordinates")

    parameter_candidate = deepcopy(dict(request["parameter_candidate"]))
    if parameter_candidate.get("schema_version") != PARAMETER_CANDIDATE_SCHEMA_VERSION:
        raise SelectedFiniteClusterBuildError("unsupported finite-cluster build-parameter schema version")
    if (
        parameter_candidate.get("candidate_id") != selected_id
        or str(parameter_candidate.get("candidate_sha256", "")).lower() != candidate_sha
        or parameter_candidate.get("geometry_family") != geometry
    ):
        raise SelectedFiniteClusterBuildError("parameter candidate is not bound to the exact selected candidate ID/SHA/geometry")

    candidate_parameters = candidate.get("parameters")
    if not isinstance(candidate_parameters, Mapping) or not candidate_parameters:
        raise SelectedFiniteClusterBuildError("selected candidate has no deterministic constructor parameters")
    provenance_rows = parameter_candidate.get("constructor_parameter_sources")
    if not isinstance(provenance_rows, list):
        raise SelectedFiniteClusterBuildError("constructor_parameter_sources must be a typed list")
    source_by_path: dict[str, dict[str, Any]] = {}
    for row in provenance_rows:
        if not isinstance(row, Mapping):
            raise SelectedFiniteClusterBuildError("constructor parameter provenance entries must be objects")
        path = row.get("parameter_path")
        if not isinstance(path, str) or path in source_by_path:
            raise SelectedFiniteClusterBuildError("constructor parameter provenance paths must be unique strings")
        if (
            row.get("source_kind") != "CANDIDATE_FIELD"
            or row.get("candidate_id") != selected_id
            or str(row.get("candidate_sha256", "")).lower() != candidate_sha
            or row.get("candidate_field_path") != f"parameters.{path}"
            or row.get("unit") != "1"
        ):
            raise SelectedFiniteClusterBuildError(f"constructor parameter provenance does not bind {path!r} to the exact candidate field")
        if path not in candidate_parameters:
            raise SelectedFiniteClusterBuildError(f"constructor parameter provenance names unknown field {path!r}")
        source_by_path[path] = deepcopy(dict(row))
    if set(source_by_path) != set(candidate_parameters):
        raise SelectedFiniteClusterBuildError("every constructor parameter must have exactly one candidate-bound provenance row")

    scale = deepcopy(dict(parameter_candidate["scale_parameter"]))
    if scale.get("parameter_name") != "ase_length_scale_angstrom" or scale.get("unit") != "angstrom":
        raise SelectedFiniteClusterBuildError("the explicit ASE length-scale parameter must use angstrom units")
    scale_value = _finite_positive(scale.get("value"), "scale_parameter.value")
    scale_meaning = str(scale.get("meaning") or "").strip().upper()
    if scale_meaning not in {
        "NEAREST_NEIGHBOR_DISTANCE", "FCC_LATTICE_CONSTANT",
        "BCC_LATTICE_CONSTANT", "SC_LATTICE_CONSTANT", "LATTICE_CONSTANT",
    } or scale.get("source_kind") != "EVIDENCE_REF":
        raise SelectedFiniteClusterBuildError("geometry scale must be a source-backed lattice or nearest-neighbor length")
    lattice_structure = str(scale.get("lattice_structure") or "").strip().lower()
    if not lattice_structure and scale_meaning in {
        "FCC_LATTICE_CONSTANT", "BCC_LATTICE_CONSTANT", "SC_LATTICE_CONSTANT",
    }:
        lattice_structure = scale_meaning.split("_", 1)[0].lower()
    if lattice_structure and lattice_structure not in {"fcc", "bcc", "sc"}:
        raise SelectedFiniteClusterBuildError("lattice_structure must be one of fcc, bcc or sc when declared")
    try:
        lattice_constant = resolve_ase_lattice_constant_angstrom(
            scale_value, scale_meaning=scale_meaning, lattice_structure=lattice_structure or None
        )
    except ValueError as exc:
        raise SelectedFiniteClusterBuildError(str(exc)) from exc
    expected_nearest_neighbor_distance = resolve_ase_nearest_neighbor_distance_angstrom(
        lattice_constant, lattice_structure=lattice_structure
    )
    scale_ref = _validate_evidence_ref(scale.get("evidence_ref"), "scale_parameter.evidence_ref")

    evidence_refs = [_validate_evidence_ref(item, f"source_evidence_refs[{index}]")
                     for index, item in enumerate(request["source_evidence_refs"])]
    evidence_by_id: dict[str, dict[str, Any]] = {}
    for ref in evidence_refs:
        evidence_id = ref["evidence_id"]
        if evidence_id in evidence_by_id:
            raise SelectedFiniteClusterBuildError(f"duplicate source EvidenceRef ID: {evidence_id}")
        evidence_by_id[evidence_id] = ref
    if evidence_by_id.get(scale_ref["evidence_id"]) != scale_ref:
        raise SelectedFiniteClusterBuildError("scale EvidenceRef is not present byte-for-byte in source_evidence_refs")
    for ref in candidate_set.get("source_evidence_refs", []):
        if evidence_by_id.get(ref.get("evidence_id")) != ref:
            raise SelectedFiniteClusterBuildError("candidate-set source EvidenceRef is missing or altered in the build request")

    materialized = materialize_operation_parameters(
        "build_finite_metal_cluster", {}, {}
    )
    if materialized.get("status") != "READY":
        raise SelectedFiniteClusterBuildError(
            "the pinned Builder operation descriptor could not materialize its versioned vacuum default"
        )
    vacuum = materialized["parameters"].get("vacuum_padding_per_side_angstrom")
    vacuum_ref = materialized["operation_descriptor_ref"]
    vacuum_source_rows = materialized["parameter_sources"].get("vacuum_padding_per_side_angstrom", [])
    if (
        isinstance(vacuum, bool) or not isinstance(vacuum, (int, float))
        or not math.isfinite(float(vacuum)) or float(vacuum) < 0
        or len(vacuum_source_rows) != 1
        or vacuum_source_rows[0].get("source_kind") != "OPERATION_DEFAULT"
        or vacuum_ref.get("descriptor_version") != "1.0.2"
    ):
        raise SelectedFiniteClusterBuildError("versioned per-side vacuum default provenance is incomplete or unexpected")

    normalised = {
        "request": deepcopy(dict(request)),
        "candidate_set": candidate_set,
        "selection_result": selection,
        "selected_candidate": candidate,
        "selected_candidate_id": selected_id,
        "candidate_sha256": candidate_sha,
        "candidate_set_sha256": candidate_set["candidate_set_sha256"],
        "owner_selection_decision": deepcopy(next(
            (
                record.get("decision_record") if isinstance(record.get("decision_record"), Mapping) else record
                for record in (request.get("approved_decision_records") or [])
                if isinstance(record, Mapping)
                and (
                    (record.get("decision_record") if isinstance(record.get("decision_record"), Mapping) else record)
                    .get("decision_id") in (selection.get("provenance", {}).get("approved_decision_ids") or [])
                )
            ),
            {},
        )),
        "element": element,
        "composition": dict(composition),
        "geometry_family": geometry,
        "constructor": constructor,
        "constructor_shape": candidate["constructor_shape"],
        "constructor_parameters": deepcopy(dict(candidate_parameters)),
        "constructor_parameter_sources": source_by_path,
        "scale_parameter": scale,
        "scale_value_angstrom": scale_value,
        "scale_evidence_ref": scale_ref,
        "lattice_structure": lattice_structure,
        "lattice_constant_angstrom": lattice_constant,
        "expected_nearest_neighbor_distance_angstrom": expected_nearest_neighbor_distance,
        "nearest_neighbor_distance_tolerance_angstrom": DEFAULT_NEAREST_NEIGHBOR_DISTANCE_TOLERANCE_ANGSTROM,
        "min_interatomic_distance_angstrom": DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM,
        "source_evidence_refs": evidence_refs,
        "vacuum_padding_per_side_angstrom": float(vacuum),
        "vacuum_parameter_source": deepcopy(vacuum_source_rows[0]),
        "operation_descriptor_ref": deepcopy(vacuum_ref),
        "verified_scope": deepcopy(scope),
        "ase_version": dependency_version("ase", "ase"),
    }
    if normalised["ase_version"] != candidate.get("constructor_version"):
        raise SelectedFiniteClusterBuildError(
            "runtime ASE version does not match the candidate-generation constructor version"
        )
    return normalised


def _embedded_metadata(normalised: Mapping[str, Any]) -> dict[str, Any]:
    request_sha = canonical_sha256(normalised["request"])
    return {
        "schema_version": "finite_cluster_build_provenance/1.0.0",
        "builder_operation_id": "build_finite_metal_cluster",
        "registry_operation_id": BUILDER_OPERATION_ID,
        "validator_operation_id": VALIDATOR_OPERATION_ID,
        "candidate_set_id": normalised["candidate_set"]["candidate_set_id"],
        "candidate_set_sha256": normalised["candidate_set_sha256"],
        "selected_candidate_id": normalised["selected_candidate_id"],
        "selected_candidate_sha256": normalised["candidate_sha256"],
        "element": normalised["element"],
        "composition": normalised["composition"],
        "geometry_family": normalised["geometry_family"],
        "constructor": normalised["constructor"],
        "constructor_shape": normalised["constructor_shape"],
        "constructor_version": normalised["ase_version"],
        "constructor_parameters": normalised["constructor_parameters"],
        "constructor_parameter_units": {
            path: "1" for path in normalised["constructor_parameters"]
        },
        "constructor_parameter_sources": normalised["constructor_parameter_sources"],
        "expected_nearest_neighbor_distance_angstrom": normalised["expected_nearest_neighbor_distance_angstrom"],
        "nearest_neighbor_distance_tolerance_angstrom": normalised["nearest_neighbor_distance_tolerance_angstrom"],
        "scale_parameter": {
            "parameter_name": "ase_length_scale_angstrom",
            "builder_parameter": "lattice_constant_angstrom",
            "value": normalised["scale_value_angstrom"],
            "builder_value_angstrom": normalised["lattice_constant_angstrom"],
            "lattice_structure": normalised["lattice_structure"],
            "unit": "angstrom",
            "meaning": normalised["scale_parameter"]["meaning"],
            "source_kind": "EVIDENCE_REF",
            "evidence_ref": normalised["scale_evidence_ref"],
        },
        "vacuum_parameter": {
            "parameter_name": "vacuum_padding_per_side_angstrom",
            "builder_parameter": "vacuum_angstrom",
            "value": normalised["vacuum_padding_per_side_angstrom"],
            "unit": "angstrom",
            "source_kind": "OPERATION_DEFAULT",
            "provenance": normalised["vacuum_parameter_source"],
            "operation_descriptor_ref": normalised["operation_descriptor_ref"],
        },
        "source_evidence_refs": normalised["source_evidence_refs"],
        "owner_selection_decision": deepcopy(normalised.get("owner_selection_decision") or {}),
        "selected_candidate_binding": {
            "candidate_set_id": normalised["candidate_set"]["candidate_set_id"],
            "candidate_set_sha256": normalised["candidate_set_sha256"],
            "selected_candidate_id": normalised["selected_candidate_id"],
            "selected_candidate_sha256": normalised["candidate_sha256"],
        },
        "build_request_sha256": request_sha,
        "ase_version": normalised["ase_version"],
        "output_format": "extxyz",
        "pbc": [False, False, False],
        "scientific_approval": False,
        "artifact_approval": "NOT_APPROVED",
        "freeze_status": "NOT_FROZEN",
        "lifecycle_status": "PENDING_REVIEW",
        "upstream_parameter_candidate_adapter_status": normalised.get("upstream_parameter_candidate_adapter_status", UPSTREAM_PARAMETER_ADAPTER_STATUS),
        "candidate_set_schema_version": normalised["request"].get("parameter_candidate_set", {}).get("schema_version", normalised["request"].get("candidate_set", {}).get("schema_version")),
        "selected_parameter_candidate": deepcopy(normalised.get("selected_candidate")),
    }


def _blocked(reason: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "plugin": "selected_finite_cluster_candidate_builder",
        "status": "NEEDS_DECISION",
        "decision_required": [reason],
        "artifacts": [],
        "provenance": {
            "upstream_parameter_candidate_adapter_status": UPSTREAM_PARAMETER_ADAPTER_STATUS,
            "scientific_approval": False,
        },
    }


def build_selected_finite_cluster_candidate(
    build_request: Mapping[str, Any],
    *,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Validate a selected typed candidate, call the public ASE Builder, and stamp stable metadata."""
    try:
        normalised = _normalise_request(build_request)
    except Exception as exc:
        return _blocked(f"{type(exc).__name__}: {exc}")

    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = root / "selected_finite_cluster.extxyz"
    metadata_tmp = root / ".selected_finite_cluster.metadata.extxyz"
    if target.exists() or metadata_tmp.exists():
        return _blocked("selected finite-cluster output path already exists; existing outputs are never overwritten")

    owner_record = normalised.get("owner_selection_decision")
    approval_ref = owner_record.get("approval_ref") if isinstance(owner_record, Mapping) else None
    if not isinstance(owner_record, Mapping) or not isinstance(approval_ref, Mapping):
        return _blocked("exact Owner candidate-selection DecisionRecord and Lifecycle approval receipt are required")
    owner_sha = str(approval_ref.get("sha256") or "").lower()
    if (
        owner_record.get("subject") != "finite_cluster_candidate_selection"
        or owner_record.get("status") != "APPROVED_BY_USER"
        or owner_record.get("selected_value") != normalised["selected_candidate_id"]
        or owner_record.get("requires_user_approval") is not False
        or not str(owner_record.get("owner_identity") or "").strip()
        or owner_record.get("owner_authority") not in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
        or not _has_exact_owner_approval_object_ref(owner_record)
        or len(owner_sha) != 64
        or any(character not in "0123456789abcdef" for character in owner_sha)
    ):
        return _blocked("Owner selection DecisionRecord is not bound to an exact Lifecycle approval SHA")
    plan_provenance = (
        (normalised["request"].get("component_plan") or {}).get("provenance")
        if isinstance(normalised["request"].get("component_plan"), Mapping) else {}
    )
    project_id = str(owner_record.get("project_id") or "")
    project_run_id = str(owner_record.get("project_run_id") or "")
    target_id = str(owner_record.get("target_id") or "")
    plan_has_binding = bool(
        str((plan_provenance or {}).get("project_id") or "").strip()
        or str((plan_provenance or {}).get("project_run_id") or "").strip()
    )
    request_project_id = str(normalised["request"].get("project_id") or "")
    request_project_run_id = str(normalised["request"].get("project_run_id") or "")
    if not (
        project_id and project_run_id and target_id
        and target_id == str(normalised["request"].get("target_id") or "")
        and (not request_project_id or request_project_id == project_id)
        and (not request_project_run_id or request_project_run_id == project_run_id)
        and (
            not plan_has_binding
            or (
                project_id == str((plan_provenance or {}).get("project_id") or "")
                and project_run_id == str((plan_provenance or {}).get("project_run_id") or "")
            )
        )
    ):
        return _blocked("Owner selection DecisionRecord must itself bind the exact Project/Run/target and match any supplied ComponentPlan")
    builder_recipe = {
        "project_id": project_id,
        "project_run_id": project_run_id,
        "target_id": target_id,
        "owner_construction_decision": {
            "decision_id": owner_record.get("decision_id"),
            "decision_record_id": approval_ref.get("object_id"),
            "subject": owner_record.get("subject"),
            "selected_value": owner_record.get("selected_value"),
            "project_id": owner_record.get("project_id"),
            "project_run_id": owner_record.get("project_run_id"),
            "target_id": owner_record.get("target_id"),
            "owner_identity": owner_record.get("owner_identity"),
            "owner_authority": owner_record.get("owner_authority"),
            "requires_user_approval": owner_record.get("requires_user_approval"),
            "applicable_scope": owner_record.get("applicable_scope"),
            "decision_sha256": owner_sha,
            "approval_ref": deepcopy(dict(approval_ref)),
        },
        "selected_candidate_binding": {
            "candidate_set_id": normalised["candidate_set"]["candidate_set_id"],
            "candidate_set_sha256": normalised["candidate_set_sha256"],
            "selected_candidate_id": normalised["selected_candidate_id"],
            "selected_candidate_sha256": normalised["candidate_sha256"],
        },
        "shape": normalised["constructor_shape"],
        "element": normalised["element"],
        **normalised["constructor_parameters"],
        # The builder accepts exactly one physical scale: either an explicit
        # lattice constant or a nearest-neighbor distance with lattice family.
        "scale_value_angstrom": normalised["scale_value_angstrom"],
        "scale_meaning": normalised["scale_parameter"]["meaning"],
        "lattice_structure": normalised["lattice_structure"],
        "min_interatomic_distance_angstrom": normalised["min_interatomic_distance_angstrom"],
        "vacuum_padding_per_side_angstrom": normalised["vacuum_padding_per_side_angstrom"],
        "composition": normalised["composition"],
    }
    if normalised["scale_parameter"].get("meaning") == "NEAREST_NEIGHBOR_DISTANCE":
        builder_recipe["nearest_neighbor_distance_angstrom"] = normalised["scale_value_angstrom"]
        builder_recipe["lattice_structure"] = normalised["constructor_parameters"].get("lattice_structure")
    else:
        builder_recipe["lattice_constant_angstrom"] = normalised["scale_value_angstrom"]
    # This is the existing public ASE Builder; no alternate XYZ constructor exists here.
    builder_output_dir = root / ".ase-builder"
    from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
    built = MODEL_PLUGIN_REGISTRY.invoke(
        "build_finite_metal_cluster", builder_recipe, output_dir=builder_output_dir
    )
    generated = builder_output_dir / "ase_finite_metal_cluster.extxyz"
    if built.get("status") != "STRUCTURE_BUILT_FOR_REVIEW" or not generated.is_file():
        return built
    generated.replace(target)

    try:
        from ase.io import read, write
        import numpy as np

        atoms = read(str(target), format="extxyz")
        atom_ids = [f"{normalised['selected_candidate_id']}:atom:{index:04d}" for index in range(len(atoms))]
        steric_report = minimum_interatomic_distance_report(
            atoms.get_positions(), species=atoms.get_chemical_symbols(), atom_ids=atom_ids,
            min_interatomic_distance_angstrom=normalised["min_interatomic_distance_angstrom"],
        )
        if steric_report["status"] != "PASS":
            raise SelectedFiniteClusterBuildError(
                "finite-cluster read-back failed the minimum interatomic distance gate: "
                + format_interatomic_distance_violations(steric_report)
            )
        nearest_neighbor_validation = nearest_neighbor_scale_validation_report(
            steric_report["observed_minimum_distance_angstrom"],
            normalised["expected_nearest_neighbor_distance_angstrom"],
            tolerance_angstrom=normalised["nearest_neighbor_distance_tolerance_angstrom"],
        )
        if nearest_neighbor_validation["status"] != "PASS":
            raise SelectedFiniteClusterBuildError(
                "finite-cluster read-back first-shell nearest-neighbor distance does not match "
                "the declared scale semantics: "
                f"observed={nearest_neighbor_validation['observed_nearest_neighbor_distance_angstrom']!r} Å, "
                f"expected={normalised['expected_nearest_neighbor_distance_angstrom']:.6f} Å"
            )
        metadata = _embedded_metadata(normalised)
        metadata["minimum_interatomic_distance"] = steric_report
        metadata["nearest_neighbor_distance_validation"] = nearest_neighbor_validation
        atoms.info["pipeline_finite_cluster_build"] = json.dumps(
            metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        atoms.set_array(
            "pipeline_atom_id",
            np.asarray(
                [f"{normalised['selected_candidate_id']}:atom:{index:04d}" for index in range(len(atoms))],
                dtype=str,
            ),
        )
        with metadata_tmp.open("w", encoding="utf-8", newline="\n") as stream:
            write(stream, atoms, format="extxyz")
        metadata_tmp.replace(target)
    except Exception as exc:
        target.unlink(missing_ok=True)
        metadata_tmp.unlink(missing_ok=True)
        return {
            "schema_version": "1.0.0",
            "plugin": "selected_finite_cluster_candidate_builder",
            "status": "FAILED",
            "errors": [f"could not persist stable candidate metadata: {type(exc).__name__}: {exc}"],
            "artifacts": [],
            "provenance": {"scientific_approval": False},
        }

    if target.stat().st_size > 1048576:
        target.unlink(missing_ok=True)
        return _blocked("selected finite-cluster extxyz exceeds the declared 1 MiB output limit")
    file_sha = hashlib.sha256(target.read_bytes()).hexdigest()
    record = artifact_record(target, root)
    record["format"] = "extxyz"
    output_record = {
        "path": str(target),
        "format": "extxyz",
        "size_bytes": target.stat().st_size,
        "sha256": file_sha,
    }
    metadata = _embedded_metadata(normalised)
    built["plugin"] = "selected_finite_cluster_candidate_builder"
    built["output_record"] = output_record
    built["artifacts"] = [record]
    built["validation"] = {
        "status": "PENDING_INDEPENDENT_VALIDATOR",
        "validator_operation_id": VALIDATOR_OPERATION_ID,
    }
    built["structure"]["metadata"].update(metadata)
    built["provenance"].update({
        "builder_api": normalised["constructor"],
        "ase_version": normalised["ase_version"],
        "output_sha256": file_sha,
        "atom_count": sum(normalised["composition"].values()),
        "composition": normalised["composition"],
        "minimum_interatomic_distance": steric_report,
        "nearest_neighbor_distance_validation": nearest_neighbor_validation,
        "candidate_set_id": normalised["candidate_set"]["candidate_set_id"],
        "candidate_set_sha256": normalised["candidate_set_sha256"],
        "selected_candidate_id": normalised["selected_candidate_id"],
        "selected_candidate_sha256": normalised["candidate_sha256"],
        "scientific_approval": False,
        "artifact_approval": "NOT_APPROVED",
        "freeze_status": "NOT_FROZEN",
        "upstream_parameter_candidate_adapter_status": UPSTREAM_PARAMETER_ADAPTER_STATUS,
    })
    return built


def _geometry_signature(atoms: Any, geometry_family: str, scope: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
    """Independent, size-agnostic finite-geometry sanity check.

    The constructor/parameter tuple is pinned in the candidate and the ASE
    version is read back separately. This check independently verifies finite
    3-D coordinates and a connected nearest-neighbor graph; it never assumes a
    fixed element, atom count, shell topology or coordination number.
    """
    import numpy as np

    positions = np.asarray(atoms.get_positions(), dtype=float)
    if positions.ndim != 2 or positions.shape[1:] != (3,) or len(positions) < 2 or not np.isfinite(positions).all():
        return False, {"reason": "finite non-empty Nx3 Cartesian coordinates are required"}
    centered = positions - positions.mean(axis=0)
    if np.linalg.matrix_rank(centered, tol=1e-8) < 3:
        return False, {"reason": "finite-cluster coordinates must span three-dimensional space"}
    deltas = positions[:, None, :] - positions[None, :, :]
    distances = np.linalg.norm(deltas, axis=2)
    distances[distances < 1e-10] = np.inf
    nearest = np.min(distances, axis=1)
    threshold = float(np.min(nearest)) * 1.05 + 1e-8
    adjacency = np.isfinite(distances) & (distances <= threshold)
    seen = {0}
    frontier = [0]
    while frontier:
        current = frontier.pop()
        for neighbor in np.flatnonzero(adjacency[current]).tolist():
            if neighbor not in seen:
                seen.add(int(neighbor))
                frontier.append(int(neighbor))
    connected = len(seen) == len(positions)
    return connected, {
        "geometry_family": geometry_family,
        "actual_atom_count": len(positions),
        "minimum_neighbor_distance_angstrom": float(np.min(nearest)),
        "connected_nearest_neighbor_graph": connected,
        "coordinate_rank": int(np.linalg.matrix_rank(centered, tol=1e-8)),
    }


def _check(checks: list[dict[str, Any]], check_id: str, passed: bool, message: str, observed: Any = None) -> None:
    checks.append({
        "check_id": check_id,
        "status": "PASS" if passed else "FAIL",
        "message": message,
        "observed": observed,
    })


def _require_owner_selection_receipt(normalised: Mapping[str, Any]) -> dict[str, Any]:
    """Independently validate the exact Lifecycle Owner selection decision."""
    owner = normalised.get("owner_selection_decision")
    if not isinstance(owner, Mapping):
        raise SelectedFiniteClusterBuildError("selected candidate requires its exact Owner selection DecisionRecord")
    approval_ref = owner.get("approval_ref")
    digest = str(approval_ref.get("sha256") or "").lower() if isinstance(approval_ref, Mapping) else ""
    request = normalised.get("request") or {}
    candidate_set = normalised.get("candidate_set") or {}
    plan = request.get("component_plan") if isinstance(request, Mapping) else None
    plan_provenance = plan.get("provenance") if isinstance(plan, Mapping) else None
    project_id = str(owner.get("project_id") or "")
    project_run_id = str(owner.get("project_run_id") or "")
    target_id = str(owner.get("target_id") or "")
    plan_has_binding = bool(
        str((plan_provenance or {}).get("project_id") or "").strip()
        or str((plan_provenance or {}).get("project_run_id") or "").strip()
    )
    if not (
        owner.get("subject") == "finite_cluster_candidate_selection"
        and owner.get("status") == "APPROVED_BY_USER"
        and owner.get("selected_value") == normalised.get("selected_candidate_id")
        and owner.get("applicable_scope") == f"CandidateSet {candidate_set.get('candidate_set_id')}"
        and owner.get("requires_user_approval") is False
        and project_id and project_run_id and target_id
        and target_id == str(request.get("target_id") or "")
        and str(owner.get("owner_identity") or "").strip()
        and owner.get("owner_authority") in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
        and _has_exact_owner_approval_object_ref(owner)
        and len(digest) == 64
        and all(char in "0123456789abcdef" for char in digest)
        and (
            not plan_has_binding
            or (
                project_id == str((plan_provenance or {}).get("project_id") or "")
                and project_run_id == str((plan_provenance or {}).get("project_run_id") or "")
            )
        )
        and (
            not request.get("project_id")
            or str(request.get("project_id")) == project_id
        )
        and (
            not request.get("project_run_id")
            or str(request.get("project_run_id")) == project_run_id
        )
    ):
        raise SelectedFiniteClusterBuildError(
            "Owner selection DecisionRecord must be Lifecycle-SHA-pinned and bound to this exact CandidateSet/Project/Run/target"
        )
    return dict(owner)


def validate_selected_finite_cluster_candidate_readback(
    request: Mapping[str, Any],
    *,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Reopen exact extxyz bytes and independently verify build, scope, provenance and read-back."""
    checks: list[dict[str, Any]] = []
    violations: list[dict[str, str]] = []
    try:
        normalised = _normalise_request(request["build_request"])
        owner_selection = _require_owner_selection_receipt(normalised)
        _check(
            checks, "owner_selection_decision_binding", True,
            "Independent Validator verified the Lifecycle Owner DecisionRecord and exact Project/Run/target/CandidateSet binding.",
            {
                "decision_id": owner_selection.get("decision_id"),
                "approval_sha256": owner_selection.get("approval_ref", {}).get("sha256"),
            },
        )
        output_record = request.get("output_record")
        if not isinstance(output_record, Mapping):
            raise SelectedFiniteClusterBuildError("output_record is required for independent validation")
        path_value = output_record.get("path")
        if not isinstance(path_value, str) or not path_value.strip():
            raise SelectedFiniteClusterBuildError("output_record.path must identify the exact Builder output")
        path = Path(path_value).expanduser().resolve()
        if not path.is_file():
            raise SelectedFiniteClusterBuildError("the exact Builder output file does not exist")
        if output_record.get("format") != "extxyz" or path.suffix.lower() != ".extxyz":
            raise SelectedFiniteClusterBuildError("the selected Builder output must be extxyz")
        payload = path.read_bytes()
        if len(payload) > 1048576:
            raise SelectedFiniteClusterBuildError("exact output bytes exceed the declared 1 MiB validation limit")
        actual_sha = hashlib.sha256(payload).hexdigest()
        declared_sha = _require_sha256(output_record.get("sha256"), "output_record.sha256")
        _check(checks, "output_file_sha256", actual_sha == declared_sha,
               "Independent SHA-256 of exact output bytes matches the Builder output record.",
               {"actual": actual_sha, "declared": declared_sha})
        _check(checks, "output_file_size", len(payload) == output_record.get("size_bytes"),
               "Exact output byte length matches the Builder output record.",
               {"actual": len(payload), "declared": output_record.get("size_bytes")})

        from ase.io import read
        import numpy as np

        atoms = read(io.StringIO(payload.decode("utf-8")), format="extxyz")
        composition: dict[str, int] = {}
        for symbol in atoms.get_chemical_symbols():
            composition[symbol] = composition.get(symbol, 0) + 1
        expected_composition = normalised["composition"]
        _check(checks, "exact_atom_count_and_composition",
               len(atoms) == sum(expected_composition.values()) and composition == expected_composition,
               "Read-back atom count and exact unary/alloy composition match the selected candidate.",
               {"atom_count": len(atoms), "composition": composition, "expected": expected_composition})
        positions = np.asarray(atoms.get_positions(), dtype=float)
        atom_ids = (
            [str(item) for item in atoms.arrays["pipeline_atom_id"].tolist()]
            if "pipeline_atom_id" in atoms.arrays else [f"atom-{index}" for index in range(len(atoms))]
        )
        steric_report = minimum_interatomic_distance_report(
            positions, species=atoms.get_chemical_symbols(), atom_ids=atom_ids,
            min_interatomic_distance_angstrom=normalised["min_interatomic_distance_angstrom"],
        )
        _check(checks, "minimum_interatomic_distance", steric_report["status"] == "PASS",
               "Every finite-cluster atom pair meets the configured minimum interatomic distance.",
               steric_report)
        nearest_neighbor_validation = nearest_neighbor_scale_validation_report(
            steric_report["observed_minimum_distance_angstrom"],
            normalised["expected_nearest_neighbor_distance_angstrom"],
            tolerance_angstrom=normalised["nearest_neighbor_distance_tolerance_angstrom"],
        )
        _check(checks, "nearest_neighbor_distance", nearest_neighbor_validation["status"] == "PASS",
               "Read-back first-shell nearest-neighbor distance matches the source-declared lattice scale.",
               nearest_neighbor_validation)
        _check(checks, "finite_cartesian_coordinates",
               positions.shape == (sum(expected_composition.values()), 3) and bool(np.isfinite(positions).all()),
               "Read-back Cartesian coordinates are finite and have the expected shape.",
               {"shape": list(positions.shape), "all_finite": bool(np.isfinite(positions).all())})
        _check(checks, "isolated_cluster_pbc",
               atoms.pbc.tolist() == [False, False, False],
               "Read-back structure has isolated-cluster PBC=false semantics.",
               {"pbc": atoms.pbc.tolist()})

        expected_metadata = _embedded_metadata(normalised)
        expected_metadata["minimum_interatomic_distance"] = steric_report
        expected_metadata["nearest_neighbor_distance_validation"] = nearest_neighbor_validation
        embedded_raw = atoms.info.get("pipeline_finite_cluster_build")
        try:
            embedded = json.loads(embedded_raw) if isinstance(embedded_raw, str) else None
        except json.JSONDecodeError:
            embedded = None
        _check(checks, "candidate_and_parent_set_lineage",
               embedded == expected_metadata,
               "Embedded metadata exactly preserves candidate ID/SHA, parent set SHA, selection and build request.",
               {
                   "selected_candidate_id": embedded.get("selected_candidate_id") if isinstance(embedded, Mapping) else None,
                   "candidate_set_sha256": embedded.get("candidate_set_sha256") if isinstance(embedded, Mapping) else None,
               })
        expected_atom_ids = [
            f"{normalised['selected_candidate_id']}:atom:{index:04d}" for index in range(len(atoms))
        ]
        observed_atom_ids = atoms.arrays.get("pipeline_atom_id")
        atom_ids_ok = observed_atom_ids is not None and [str(item) for item in observed_atom_ids.tolist()] == expected_atom_ids
        _check(checks, "stable_atom_metadata", atom_ids_ok,
               "Stable builder-local atom IDs are preserved by the extxyz read-back.",
               {"atom_id_count": len(observed_atom_ids) if observed_atom_ids is not None else 0})

        geometry_ok, geometry_observed = _geometry_signature(
            atoms, normalised["geometry_family"], normalised["verified_scope"]
        )
        _check(checks, "declared_geometry_family", geometry_ok,
               "Independent shell-neighbor topology matches the declared finite-cluster geometry family.",
               geometry_observed)
        cell = np.asarray(atoms.cell.array, dtype=float)
        padding = normalised["vacuum_padding_per_side_angstrom"]
        diagonal_cell = cell.shape == (3, 3) and np.allclose(cell, np.diag(np.diag(cell)), atol=1e-8)
        lower_padding = positions.min(axis=0) if positions.size else np.array([])
        upper_padding = np.diag(cell) - positions.max(axis=0) if positions.size and diagonal_cell else np.array([])
        vacuum_ok = bool(
            diagonal_cell
            and lower_padding.shape == (3,)
            and upper_padding.shape == (3,)
            and np.allclose(lower_padding, padding, atol=1e-7, rtol=0.0)
            and np.allclose(upper_padding, padding, atol=1e-7, rtol=0.0)
        )
        _check(checks, "per_side_vacuum_padding", vacuum_ok,
               "Independent coordinate/cell read-back confirms the pinned per-side vacuum on all three axes.",
               {"expected_padding_angstrom": padding,
                "lower_padding_angstrom": lower_padding.tolist() if lower_padding.shape == (3,) else None,
                "upper_padding_angstrom": upper_padding.tolist() if upper_padding.shape == (3,) else None})
        _check(checks, "parameter_units_and_provenance",
               normalised["scale_parameter"].get("unit") == "angstrom"
               and all(row.get("unit") == "1" for row in normalised["constructor_parameter_sources"].values())
               and normalised["vacuum_parameter_source"].get("source_kind") == "OPERATION_DEFAULT"
               and normalised["operation_descriptor_ref"].get("descriptor_version") == "1.0.2",
               "Scale, constructor fields and per-side vacuum retain exact units and candidate/descriptor provenance.",
               {
                   "scale_unit": normalised["scale_parameter"].get("unit"),
                   "constructor_parameter_units": {key: row.get("unit") for key, row in normalised["constructor_parameter_sources"].items()},
                   "vacuum_source_kind": normalised["vacuum_parameter_source"].get("source_kind"),
                   "descriptor_ref": normalised["operation_descriptor_ref"],
               })
        _check(checks, "readback_consistency",
               positions.shape == (len(atoms), 3) and len(atoms) == sum(expected_composition.values()),
               "ASE read-back from the exact output bytes is internally consistent.",
               {"format": "extxyz", "atom_count": len(atoms)})

        report_status = "FAIL" if any(row["status"] == "FAIL" for row in checks) else "PASS"
        report = {
            "schema_version": "structure_validation_report/1.0.0",
            "validator_operation_id": VALIDATOR_OPERATION_ID,
            "status": report_status,
            "candidate_set_id": normalised["candidate_set"]["candidate_set_id"],
            "candidate_set_sha256": normalised["candidate_set_sha256"],
            "selected_candidate_id": normalised["selected_candidate_id"],
            "selected_candidate_sha256": normalised["candidate_sha256"],
            "output_sha256": actual_sha,
            "output_format": "extxyz",
            "checks": checks,
            "violations": violations + [
                {"code": row["check_id"].upper(), "message": row["message"]}
                for row in checks if row["status"] == "FAIL"
            ],
            "scientific_approval": False,
            "artifact_approval": "NOT_APPROVED",
            "freeze_status": "NOT_FROZEN",
            "lifecycle_status": "PENDING_REVIEW",
            "upstream_parameter_candidate_adapter_status": UPSTREAM_PARAMETER_ADAPTER_STATUS,
        }
    except Exception as exc:
        report = {
            "schema_version": "structure_validation_report/1.0.0",
            "validator_operation_id": VALIDATOR_OPERATION_ID,
            "status": "BLOCKED",
            "checks": checks,
            "violations": [{"code": "VALIDATOR_BLOCKED", "message": f"{type(exc).__name__}: {exc}"}],
            "scientific_approval": False,
            "artifact_approval": "NOT_APPROVED",
            "freeze_status": "NOT_FROZEN",
            "lifecycle_status": "PENDING_REVIEW",
            "upstream_parameter_candidate_adapter_status": normalised.get("upstream_parameter_candidate_adapter_status", UPSTREAM_PARAMETER_ADAPTER_STATUS),
        }

    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    report_material = deepcopy(report)
    report_material.pop("report_sha256", None)
    report["report_sha256"] = canonical_sha256(report_material)
    report_path = root / f"finite-cluster-validation-{report['report_sha256'][:20]}.json"
    if not report_path.exists():
        write_json(report_path, report)
    report["report_path"] = str(report_path)
    return report


__all__ = [
    "BUILD_REQUEST_SCHEMA_VERSION",
    "PARAMETER_CANDIDATE_SCHEMA_VERSION",
    "UPSTREAM_PARAMETER_ADAPTER_STATUS",
    "build_selected_finite_cluster_candidate",
    "validate_selected_finite_cluster_candidate_readback",
]
