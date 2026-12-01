"""Deterministic parameter hypotheses for incomplete finite-cluster intents.

This module is a composition/orchestration layer over the existing strict
composition parser, ASE geometry enumerator, lattice-reference resolver and
versioned operation descriptors. It never calls an LLM, generates coordinates,
selects a geometry, or invokes a Builder.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from pipeline_contracts.model_plugins.structure.operation_policy import (
    materialize_operation_parameters,
    load_operation_descriptor,
)
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
    DEFAULT_LIMITS as DEFAULT_ASE_LIMITS,
    enumerate_ase_cluster_candidates,
    parse_source_formula_claim,
)
from pipeline_contracts.scientific_planning.structure_sources.lattice_reference import (
    LatticeReferenceRequest,
    resolve_lattice_reference,
)

PARAMETER_ENGINE_SCHEMA_VERSION = "finite_cluster_parameter_candidate_set/1.0.0"
INTENT_ADAPTER_SCHEMA_VERSION = "finite_cluster_intent_adapter/1.0.0"
SIZE_POLICY_SCHEMA_VERSION = "finite_cluster_size_enumeration_policy/1.0.0"
DEFAULT_OPERATION_DESCRIPTOR_VERSION = "1.0.1"
DEFAULT_ENGINE_LIMITS = {
    "max_size_candidates": 8,
    "max_total_geometry_candidates": 256,
    "max_target_atoms": 2000,
}
_HARD_ENGINE_LIMITS = {
    "max_size_candidates": 32,
    "max_total_geometry_candidates": 1024,
    "max_target_atoms": 10000,
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_LENGTH_TO_ANGSTROM = {
    "angstrom": 1.0, "angstroms": 1.0, "å": 1.0, "a": 1.0,
    "nm": 10.0, "nanometer": 10.0, "nanometers": 10.0,
    "pm": 0.01, "picometer": 0.01, "picometers": 0.01,
    "bohr": 0.529177210903, "a0": 0.529177210903,
}
_ALLOWED_GEOMETRY_SCALE_KINDS = {
    "pair_distance", "nearest_neighbor_distance", "core_shell_distance",
}


class ParameterEngineInputError(ValueError):
    """Invalid source-bound input or an internally conflicting request."""


class ParameterCandidateIntegrityError(ValueError):
    """A parameter-candidate set or one of its candidate hashes was altered."""


@dataclass(frozen=True)
class ParentArtifactRef:
    """Opaque upstream artifact identity; no unpublished upstream schema is imported."""

    role: str
    artifact_id: str
    sha256: str

    def as_dict(self) -> dict[str, str]:
        if self.role not in {"COMPONENT_PLAN", "SEMANTIC_INTENT"}:
            raise ParameterEngineInputError("parent role must be COMPONENT_PLAN or SEMANTIC_INTENT")
        if not isinstance(self.artifact_id, str) or not self.artifact_id.strip():
            raise ParameterEngineInputError("parent artifact_id must be non-empty")
        if not isinstance(self.sha256, str) or not _SHA256_RE.fullmatch(self.sha256):
            raise ParameterEngineInputError("parent SHA-256 must be 64 lowercase hexadecimal characters")
        return {"role": self.role, "artifact_id": self.artifact_id, "sha256": self.sha256}


@dataclass(frozen=True)
class SourceBoundValue:
    """One source value with its exact EvidenceRef and source-field name."""

    value: Any
    evidence_ref: Mapping[str, Any]
    source_field: str
    unit: str | None = None

    def as_dict(self) -> dict[str, Any]:
        if not isinstance(self.source_field, str) or not self.source_field.strip():
            raise ParameterEngineInputError("source_field must be non-empty")
        evidence = _validate_evidence_ref(self.evidence_ref)
        return {
            "value": deepcopy(self.value),
            "evidence_ref": evidence,
            "source_field": self.source_field,
            "unit": self.unit,
        }


@dataclass(frozen=True)
class FiniteClusterIntentAdapter:
    """Published narrow adapter contract for SemanticIntent / ComponentPlan consumers.

    The producer maps its own typed upstream objects to this stable contract. The
    engine deliberately does not import a parallel task's unpublished schema.
    """

    component_plan_ref: ParentArtifactRef
    semantic_intent_ref: ParentArtifactRef | None = None
    formula: SourceBoundValue | None = None
    element: SourceBoundValue | None = None
    atom_count: SourceBoundValue | None = None
    shape: SourceBoundValue | None = None
    geometry_scale_claims: tuple[SourceBoundValue, ...] = ()
    crystal_structure: SourceBoundValue | None = None
    phase: SourceBoundValue | None = None
    alloy_site_ordering: SourceBoundValue | None = None
    composition_scope: str = "cluster"
    adapter_schema_version: str = INTENT_ADAPTER_SCHEMA_VERSION

    def as_dict(self) -> dict[str, Any]:
        if self.adapter_schema_version != INTENT_ADAPTER_SCHEMA_VERSION:
            raise ParameterEngineInputError(
                f"unsupported intent adapter schema {self.adapter_schema_version!r}"
            )
        if self.composition_scope != "cluster":
            raise ParameterEngineInputError("finite-cluster adapter requires composition_scope='cluster'")
        parents = [self.component_plan_ref.as_dict()]
        if parents[0]["role"] != "COMPONENT_PLAN":
            raise ParameterEngineInputError("component_plan_ref must have role COMPONENT_PLAN")
        if self.semantic_intent_ref is not None:
            semantic = self.semantic_intent_ref.as_dict()
            if semantic["role"] != "SEMANTIC_INTENT":
                raise ParameterEngineInputError("semantic_intent_ref must have role SEMANTIC_INTENT")
            parents.append(semantic)
        claims: dict[str, Any] = {}
        for name in ("formula", "element", "atom_count", "shape",
                     "crystal_structure", "phase", "alloy_site_ordering"):
            claim = getattr(self, name)
            claims[name] = claim.as_dict() if claim is not None else None
        if not isinstance(self.geometry_scale_claims, Sequence) or isinstance(
            self.geometry_scale_claims, (str, bytes)
        ):
            raise ParameterEngineInputError("geometry_scale_claims must be a sequence")
        claims["geometry_scale_claims"] = [item.as_dict() for item in self.geometry_scale_claims]
        return {
            "schema_version": self.adapter_schema_version,
            "composition_scope": self.composition_scope,
            "parents": parents,
            "claims": claims,
        }


@dataclass(frozen=True)
class SizeEnumerationPolicy:
    """Explicit, versioned atom-count hypotheses; never source evidence."""

    policy_id: str
    version: str
    candidate_atom_counts: tuple[int, ...]
    minimum_atom_count: int
    maximum_atom_count: int
    rationale: str

    def as_dict(self) -> dict[str, Any]:
        if not isinstance(self.policy_id, str) or not self.policy_id.strip():
            raise ParameterEngineInputError("size policy_id must be non-empty")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ParameterEngineInputError("size policy version must be non-empty")
        for name, value in (
            ("minimum_atom_count", self.minimum_atom_count),
            ("maximum_atom_count", self.maximum_atom_count),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ParameterEngineInputError(f"{name} must be a positive integer")
        if self.minimum_atom_count > self.maximum_atom_count:
            raise ParameterEngineInputError("size policy minimum exceeds maximum")
        counts = tuple(self.candidate_atom_counts)
        if not counts or len(counts) != len(set(counts)):
            raise ParameterEngineInputError("size policy requires a non-empty unique atom-count list")
        if any(
            isinstance(value, bool) or not isinstance(value, int)
            or not self.minimum_atom_count <= value <= self.maximum_atom_count
            for value in counts
        ):
            raise ParameterEngineInputError("size policy counts must be integers within its declared bounds")
        if len(counts) > 32:
            raise ParameterEngineInputError("size policy exceeds the hard candidate-count cap of 32")
        if not isinstance(self.rationale, str) or not self.rationale.strip():
            raise ParameterEngineInputError("size policy rationale must be non-empty")
        return {
            "schema_version": SIZE_POLICY_SCHEMA_VERSION,
            "policy_id": self.policy_id,
            "version": self.version,
            "candidate_atom_counts": sorted(counts),
            "bounds": {
                "minimum_atom_count": self.minimum_atom_count,
                "maximum_atom_count": self.maximum_atom_count,
            },
            "rationale": self.rationale,
            "provenance_class": "ENUMERATION_POLICY",
        }


MAGIC_NUMBER_SIZE_POLICY_V1 = SizeEnumerationPolicy(
    policy_id="finite_cluster_magic_number_sizes",
    version="1.0.0",
    candidate_atom_counts=(13, 38, 55),
    minimum_atom_count=13,
    maximum_atom_count=55,
    rationale=(
        "Bounded enumeration hypotheses only. Counts 13, 38 and 55 are not "
        "source facts and require downstream scientific review."
    ),
)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _validate_evidence_ref(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ParameterEngineInputError("EvidenceRef must be a mapping")
    evidence_id = value.get("evidence_id")
    source_sha = value.get("source_sha256")
    locator = value.get("locator")
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise ParameterEngineInputError("EvidenceRef.evidence_id must be non-empty")
    if not isinstance(source_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", source_sha):
        raise ParameterEngineInputError("EvidenceRef.source_sha256 must be a SHA-256")
    if (
        not isinstance(locator, Mapping)
        or not isinstance(locator.get("kind"), str) or not locator.get("kind", "").strip()
        or not isinstance(locator.get("value"), (str, int))
        or str(locator.get("value")).strip() == ""
    ):
        raise ParameterEngineInputError("EvidenceRef.locator requires explicit kind and value")
    checked = deepcopy(dict(value))
    checked["source_sha256"] = source_sha.lower()
    return checked


def _claim(value: SourceBoundValue | None, field_name: str) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, SourceBoundValue):
        raise ParameterEngineInputError(f"{field_name} must use SourceBoundValue")
    return value.as_dict()


def _periodic_element(symbol: Any) -> str:
    if not isinstance(symbol, str) or not symbol.strip():
        raise ParameterEngineInputError("element must be an explicit element symbol")
    try:
        from pymatgen.core import Element
        element = Element(symbol.strip())
    except Exception as exc:
        raise ParameterEngineInputError(f"invalid element symbol {symbol!r}: {exc}") from exc
    if str(element.symbol) != symbol.strip():
        raise ParameterEngineInputError("element symbol must use canonical periodic-table capitalization")
    return str(element.symbol)


def _elements_from_element_only_formula(formula: str) -> list[str]:
    """Use the same pymatgen composition parser to derive symbols, not atom counts."""
    try:
        from pymatgen.core import Composition
        parsed = Composition(formula, strict=True)
        symbols = sorted(
            {str(species.symbol if hasattr(species, "symbol") else species)
             for species in parsed.elements}
        )
        if not symbols:
            raise ValueError("formula contains no elements")
        return symbols
    except Exception as exc:
        raise ParameterEngineInputError(f"formula cannot be parsed for element identity: {exc}") from exc


def _source_composition(adapter: Mapping[str, Any]) -> dict[str, Any]:
    claims = adapter["claims"]
    formula_claim = claims["formula"]
    element_claim = claims["element"]
    count_claim = claims["atom_count"]
    parsed_formula = None
    formula_text = None
    formula_ref = None
    formula_status = None
    formula_elements: list[str] = []
    formula_composition: dict[str, int] | None = None
    formula_count: int | None = None

    if formula_claim is not None:
        formula_text = formula_claim["value"]
        if not isinstance(formula_text, str) or not formula_text.strip():
            raise ParameterEngineInputError("formula claim must contain an explicit formula string")
        formula_ref = formula_claim["evidence_ref"]
        parsed_formula = parse_source_formula_claim({
            "formula": formula_text,
            "scope": "cluster",
            "evidence_ref": formula_ref,
            "source_field": formula_claim["source_field"],
        })
        formula_status = parsed_formula.get("status")
        if formula_status == "PARSED":
            formula_composition = deepcopy(parsed_formula["normalized_composition"])
            formula_elements = list(parsed_formula["ordered_elements"])
            formula_count = int(parsed_formula["total_atom_count"])
        elif parsed_formula.get("code") == "ATOM_COUNT_NOT_EXPLICIT":
            formula_elements = _elements_from_element_only_formula(formula_text)
        else:
            raise ParameterEngineInputError(
                f"source formula is not valid: {parsed_formula.get('code')}: "
                f"{parsed_formula.get('reason')}"
            )

    explicit_element = None
    element_ref = None
    if element_claim is not None:
        explicit_element = _periodic_element(element_claim["value"])
        element_ref = element_claim["evidence_ref"]
        if formula_elements and explicit_element not in formula_elements:
            raise ParameterEngineInputError("element claim conflicts with the source formula")
    if formula_elements and len(formula_elements) == 1:
        derived_element = formula_elements[0]
        if explicit_element is not None and explicit_element != derived_element:
            raise ParameterEngineInputError("element claim conflicts with the source formula")
        element = derived_element
        element_provenance = {
            "source_kind": "EVIDENCE_REF",
            "evidence_ref_id": formula_ref["evidence_id"] if formula_ref else element_ref["evidence_id"],
            "source_sha256": formula_ref["source_sha256"] if formula_ref else element_ref["source_sha256"],
            "derived_from": "formula",
        }
    elif not formula_elements and explicit_element is not None:
        element = explicit_element
        element_provenance = {
            "source_kind": "EVIDENCE_REF",
            "evidence_ref_id": element_ref["evidence_id"],
            "source_sha256": element_ref["source_sha256"],
            "derived_from": "element",
        }
        formula_elements = [element]
    else:
        element = None
        element_provenance = None

    if not formula_elements:
        raise ParameterEngineInputError("an explicit source formula or element claim is required")

    explicit_count = formula_count
    count_provenance = None
    if formula_count is not None:
        count_provenance = {
            "source_kind": "EVIDENCE_REF",
            "evidence_ref_id": formula_ref["evidence_id"],
            "source_sha256": formula_ref["source_sha256"],
            "source_field": formula_claim["source_field"],
        }
    if count_claim is not None:
        value = count_claim["value"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ParameterEngineInputError("atom_count claim must be a positive integer")
        if explicit_count is not None and explicit_count != value:
            raise ParameterEngineInputError("atom_count claim conflicts with the source formula")
        explicit_count = value
        count_provenance = {
            "source_kind": "EVIDENCE_REF",
            "evidence_ref_id": count_claim["evidence_ref"]["evidence_id"],
            "source_sha256": count_claim["evidence_ref"]["source_sha256"],
            "source_field": count_claim["source_field"],
        }

    if formula_composition is not None:
        composition = formula_composition
    elif element is not None and explicit_count is not None:
        composition = {element: explicit_count}
    else:
        composition = None

    is_alloy = len(formula_elements) > 1 or (composition is not None and len(composition) > 1)
    source_refs: dict[str, dict[str, Any]] = {}
    for name in ("formula", "element", "atom_count", "shape", "crystal_structure",
                 "phase", "alloy_site_ordering"):
        item = claims.get(name)
        if item is not None:
            source_refs[item["evidence_ref"]["evidence_id"]] = deepcopy(item["evidence_ref"])
    for item in claims.get("geometry_scale_claims", []):
        source_refs[item["evidence_ref"]["evidence_id"]] = deepcopy(item["evidence_ref"])

    return {
        "formula_literal": formula_text,
        "formula_status": formula_status,
        "formula_evidence_ref": formula_ref,
        "formula_composition": formula_composition,
        "elements": formula_elements,
        "element": element,
        "element_provenance": element_provenance,
        "composition": composition,
        "explicit_atom_count": explicit_count,
        "atom_count_provenance": count_provenance,
        "is_alloy": is_alloy,
        "source_evidence_refs": [source_refs[key] for key in sorted(source_refs)],
    }


def _count_hypotheses(
    composition: Mapping[str, Any],
    size_policy: SizeEnumerationPolicy | None,
    limits: Mapping[str, int],
) -> list[dict[str, Any]]:
    explicit_count = composition["explicit_atom_count"]
    if explicit_count is not None:
        if size_policy is not None:
            raise ParameterEngineInputError(
                "size_enumeration_policy must be omitted when atom count is source-backed"
            )
        if explicit_count > limits["max_target_atoms"]:
            raise ParameterEngineInputError("source-backed atom count exceeds max_target_atoms")
        provenance = deepcopy(composition["atom_count_provenance"])
        return [{"atom_count": explicit_count, "provenance": provenance,
                 "hypothesis_id": f"source-count-{explicit_count}"}]
    if size_policy is None:
        return []
    policy = size_policy.as_dict()
    counts = policy["candidate_atom_counts"]
    if len(counts) > limits["max_size_candidates"]:
        raise ParameterEngineInputError("size policy exceeds max_size_candidates")
    if any(value > limits["max_target_atoms"] for value in counts):
        raise ParameterEngineInputError("size policy count exceeds max_target_atoms")
    policy_sha = _sha256(policy)
    return [{
        "atom_count": value,
        "provenance": {
            "source_kind": "ENUMERATION_POLICY",
            "policy_id": policy["policy_id"],
            "policy_version": policy["version"],
            "policy_sha256": policy_sha,
            "evidence_ref": None,
        },
        "hypothesis_id": f"policy-{policy['policy_id']}-{policy['version']}-{value}",
    } for value in counts]


def _geometry_scale_claims(claims: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    rejected: list[dict[str, Any]] = []
    for claim in claims:
        raw = claim["value"]
        if not isinstance(raw, Mapping):
            rejected.append({"source_field": claim["source_field"], "reason": "SCALE_VALUE_MUST_BE_OBJECT"})
            continue
        kind = raw.get("kind")
        unit = claim.get("unit") or raw.get("unit")
        if kind not in _ALLOWED_GEOMETRY_SCALE_KINDS:
            rejected.append({"source_field": claim["source_field"], "reason": "UNSUPPORTED_GEOMETRY_SCALE_KIND"})
            continue
        if not isinstance(unit, str) or unit.strip().casefold() not in _LENGTH_TO_ANGSTROM:
            rejected.append({"source_field": claim["source_field"], "reason": "EXPLICIT_LENGTH_UNIT_REQUIRED"})
            continue
        factor = _LENGTH_TO_ANGSTROM[unit.strip().casefold()]
        values = raw.get("values", raw.get("value"))
        if kind == "core_shell_distance":
            if not isinstance(values, Mapping) or not values:
                rejected.append({"source_field": claim["source_field"], "reason": "CORE_SHELL_VALUES_REQUIRED"})
                continue
            normalized: dict[str, float] = {}
            valid = True
            for key, value in sorted(values.items()):
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) <= 0:
                    valid = False
                    break
                normalized[str(key)] = float(value) * factor
            if not valid:
                rejected.append({"source_field": claim["source_field"], "reason": "INVALID_CORE_SHELL_DISTANCE"})
                continue
        else:
            if isinstance(values, bool) or not isinstance(values, (int, float)) or not math.isfinite(float(values)) or float(values) <= 0:
                rejected.append({"source_field": claim["source_field"], "reason": "INVALID_GEOMETRY_DISTANCE"})
                continue
            normalized = {"value": float(values) * factor}
        grouped.setdefault(str(kind), []).append({
            "kind": str(kind),
            "values_angstrom": normalized,
            "original_unit": unit,
            "source_field": claim["source_field"],
            "evidence_ref": deepcopy(claim["evidence_ref"]),
        })

    resolved: dict[str, Any] = {}
    conflicts: list[dict[str, Any]] = []
    for kind, records in sorted(grouped.items()):
        signatures = {_canonical_json(record["values_angstrom"]) for record in records}
        if len(signatures) > 1:
            conflicts.append({
                "kind": kind,
                "evidence_ids": sorted(row["evidence_ref"]["evidence_id"] for row in records),
                "reason_code": "CONFLICTING_SOURCE_BACKED_SCALE_VALUES",
            })
        else:
            resolved[kind] = records[0]["values_angstrom"]
    return {
        "status": "CONFLICTING_SOURCES" if conflicts else (
            "SOURCE_BACKED" if resolved else "PENDING"
        ),
        "resolved": resolved,
        "claims": [row for kind in sorted(grouped) for row in grouped[kind]],
        "conflicts": conflicts,
        "rejected": rejected,
    }


def _normalise_engine_limits(limits: Mapping[str, Any] | None) -> dict[str, int]:
    result = dict(DEFAULT_ENGINE_LIMITS)
    if limits is not None:
        if not isinstance(limits, Mapping):
            raise ParameterEngineInputError("limits must be a mapping")
        unknown = set(limits) - set(result)
        if unknown:
            raise ParameterEngineInputError(f"unsupported engine limits: {sorted(unknown)}")
        result.update(limits)
    for name, cap in _HARD_ENGINE_LIMITS.items():
        value = result[name]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= cap:
            raise ParameterEngineInputError(f"{name} must be an integer from 1 to {cap}")
    return result


def _internal_probe_composition(
    element: str,
    atom_count: int,
    upstream: Sequence[Mapping[str, Any]],
    count_provenance: Mapping[str, Any],
) -> dict[str, Any]:
    """Create an internal-only formula for ASE count probes; never expose its fake ref."""
    formula = f"{element}{atom_count}"
    source_sha = _sha256({
        "engine": PARAMETER_ENGINE_SCHEMA_VERSION,
        "formula": formula,
        "upstream": list(upstream),
        "count_provenance": dict(count_provenance),
    })
    internal_ref = {
        "evidence_id": f"ENGINE_INTERNAL_COUNT_PROBE_{source_sha[:20]}",
        "source_sha256": source_sha,
        "locator": {"kind": "internal_count_probe", "value": source_sha},
    }
    parsed = parse_source_formula_claim({
        "formula": formula,
        "scope": "cluster",
        "evidence_ref": internal_ref,
        "source_field": "engine_internal_count_probe",
    })
    if parsed.get("status") != "PARSED":
        raise ParameterEngineInputError("internal ASE count-probe formula could not be parsed")
    return parsed


def _resolve_octrahedral_lattice(
    element: str,
    claims: Mapping[str, Any],
    *,
    project_references: Sequence[Mapping[str, Any]],
    cod_records: Sequence[Any],
) -> dict[str, Any]:
    structure_claim = claims.get("crystal_structure")
    phase_claim = claims.get("phase")
    structure = structure_claim["value"] if structure_claim else None
    phase = phase_claim["value"] if phase_claim else None
    if structure is not None and not isinstance(structure, str):
        raise ParameterEngineInputError("crystal_structure claim must be a string")
    if phase is not None and not isinstance(phase, str):
        raise ParameterEngineInputError("phase claim must be a string")
    shape_claim = claims.get("shape")
    constructor = (
        "WulffConstruction"
        if shape_claim is not None and str(shape_claim["value"]).casefold() == "wulff"
        else "Octahedron"
    )
    request = LatticeReferenceRequest(
        element=element,
        crystal_structure=structure,
        phase=phase,
        target_constructor=constructor,
        requires_single_lattice=True,
    )
    # Offline resolver only. Missing phase/structure is intentionally PENDING.
    return resolve_lattice_reference(
        request,
        project_references=project_references,
        cod_records=cod_records,
        include_ase_reference_state=True,
    )


def _operation_default(descriptor_version: str) -> dict[str, Any]:
    materialized = materialize_operation_parameters(
        "build_finite_metal_cluster", {}, {}, descriptor_version=descriptor_version
    )
    if materialized.get("status") != "READY":
        return {
            "status": materialized.get("status"),
            "operation_id": "build_finite_metal_cluster",
            "operation_descriptor_ref": materialized.get("operation_descriptor_ref"),
            "parameters": materialized.get("parameters", {}),
            "parameter_sources": materialized.get("parameter_sources", {}),
            "blockers": materialized.get("blockers", []),
        }
    descriptor = load_operation_descriptor("build_finite_metal_cluster", descriptor_version)
    name = "vacuum_padding_per_side_angstrom"
    default = descriptor["default_parameters"][name]
    provenance = materialized["parameter_sources"][name][0]
    if (
        provenance.get("source_kind") != "OPERATION_DEFAULT"
        or default.get("provenance_class") != "OPERATION_DEFAULT"
        or provenance.get("operation_descriptor_version") != descriptor_version
        or materialized["parameters"].get(name) != default.get("value")
    ):
        raise ParameterEngineInputError("finite-cluster vacuum default did not retain descriptor provenance")
    return {
        "status": "READY",
        "operation_id": "build_finite_metal_cluster",
        "operation_descriptor_ref": materialized["operation_descriptor_ref"],
        "parameters": {name: materialized["parameters"][name]},
        "parameter_sources": {name: [provenance]},
        "unit": default.get("unit"),
        "semantics": default.get("semantics"),
        "scope": descriptor.get("scope"),
    }


def _candidate_record(
    *,
    count_row: Mapping[str, Any],
    composition: Mapping[str, Any],
    ase_candidate: Mapping[str, Any],
    geometry_scale: Mapping[str, Any],
    lattice_resolution: Mapping[str, Any] | None,
) -> dict[str, Any]:
    constructor_shape = ase_candidate["constructor_shape"]
    if constructor_shape == "icosahedron":
        scale = {
            "status": geometry_scale["status"],
            "kind": "GEOMETRY_SPECIFIC_LENGTH",
            "values_angstrom": geometry_scale["resolved"],
            "source_evidence_ids": sorted({
                row["evidence_ref"]["evidence_id"] for row in geometry_scale["claims"]
            }),
        }
        lattice = {"status": "NOT_REQUIRED", "reason": "icosahedron is treated as a non-crystalline motif"}
    elif constructor_shape == "decahedron":
        scale = {
            "status": geometry_scale["status"],
            "kind": "GEOMETRY_SPECIFIC_LENGTH",
            "values_angstrom": geometry_scale["resolved"],
            "source_evidence_ids": sorted({
                row["evidence_ref"]["evidence_id"] for row in geometry_scale["claims"]
            }),
        }
        lattice = {"status": "NOT_REQUIRED_BY_PARAMETER_ENGINE"}
    else:
        scale = {"status": "NOT_APPLICABLE", "kind": "BULK_LATTICE_REFERENCE"}
        lattice = deepcopy(dict(lattice_resolution or {"status": "PENDING"}))

    content = {
        "atom_count": int(count_row["atom_count"]),
        "atom_count_provenance": deepcopy(dict(count_row["provenance"])),
        "hypothesis_id": str(count_row["hypothesis_id"]),
        "formula_hypothesis": (
            composition["formula_literal"]
            if composition["formula_composition"] is not None
            else f"{composition['element']}{count_row['atom_count']}"
            if composition["element"] else None
        ),
        "composition_hypothesis": (
            deepcopy(composition["composition"])
            if composition["explicit_atom_count"] is not None and composition["composition"] is not None
            else {composition["element"]: int(count_row["atom_count"])}
            if composition["element"] else None
        ),
        "constructor": ase_candidate["constructor"],
        "constructor_version": ase_candidate["constructor_version"],
        "constructor_shape": constructor_shape,
        "geometry_family": ase_candidate["geometry_family"],
        "constructor_parameters": deepcopy(dict(ase_candidate["parameters"])),
        "constructor_parameter_provenance": {
            "source_kind": "ASE_ENUMERATION",
            "library": "ase",
            "version": ase_candidate["constructor_version"],
            "bounds": "recorded in generation.limits.ase",
        },
        "actual_atom_count": int(ase_candidate["actual_atom_count"]),
        "count_probe": {
            "probe_scale_angstrom": 1.0,
            "scale_kind": "NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY",
            "physical_scale": False,
            "coordinates_exported": False,
        },
        "geometry_scale": scale,
        "lattice_reference": lattice,
        "builder_handoff_allowed": False,
        "builder_handoff_blocker": (
            "Candidates are unselected planning hypotheses; count-probe coordinates are non-physical "
            "and this engine never invokes the production Builder."
        ),
    }
    digest = _sha256(content)
    return {
        "candidate_id": f"finite-cluster-parameter-{digest[:20]}",
        "candidate_sha256": digest,
        **content,
    }


def validate_finite_cluster_parameter_candidate_set(candidate_set: Mapping[str, Any]) -> None:
    """Validate the published JSON Schema and recompute all stable identities."""
    if not isinstance(candidate_set, Mapping):
        raise TypeError("parameter candidate set must be a mapping")
    if candidate_set.get("schema_version") != PARAMETER_ENGINE_SCHEMA_VERSION:
        raise ParameterCandidateIntegrityError("unsupported parameter-candidate schema version")
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:
        raise RuntimeError("parameter-candidate schema validation requires jsonschema") from exc
    schema_path = (
        Path(__file__).resolve().parents[2] / "docs" / "architecture" / "schemas"
        / "finite-cluster-parameter-candidate-set.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema_errors = sorted(
        Draft202012Validator(schema).iter_errors(candidate_set),
        key=lambda error: (tuple(str(item) for item in error.absolute_path), error.message),
    )
    if schema_errors:
        details = "; ".join(
            f"{'.'.join(str(item) for item in error.absolute_path) or '$'}: {error.message}"
            for error in schema_errors[:20]
        )
        raise ParameterCandidateIntegrityError(
            "parameter candidate-set schema validation failed: " + details
        )

    size_candidates = candidate_set.get("size_candidates")
    geometry_candidates = candidate_set.get("geometry_candidates")
    if not isinstance(size_candidates, list) or not isinstance(geometry_candidates, list):
        raise ParameterCandidateIntegrityError("size_candidates and geometry_candidates must be lists")

    seen_size_ids: set[str] = set()
    for candidate in size_candidates:
        if not isinstance(candidate, Mapping):
            raise ParameterCandidateIntegrityError("size candidate must be an object")
        candidate_id = candidate.get("size_candidate_id")
        if not isinstance(candidate_id, str) or candidate_id in seen_size_ids:
            raise ParameterCandidateIntegrityError("size candidate IDs must be unique")
        seen_size_ids.add(candidate_id)
        content = {
            key: value for key, value in candidate.items()
            if key not in {"size_candidate_id", "size_candidate_sha256"}
        }
        digest = _sha256(content)
        if (
            candidate.get("size_candidate_sha256") != digest
            or candidate_id != f"finite-cluster-size-{digest[:20]}"
        ):
            raise ParameterCandidateIntegrityError(f"size candidate SHA mismatch: {candidate_id}")
        provenance = candidate.get("provenance") or {}
        if provenance.get("source_kind") == "ENUMERATION_POLICY":
            if provenance.get("evidence_ref") is not None:
                raise ParameterCandidateIntegrityError(
                    "enumerated atom counts must not claim an EvidenceRef"
                )
            policy = candidate_set.get("size_enumeration_policy") or {}
            if (
                provenance.get("policy_id") != policy.get("policy_id")
                or provenance.get("policy_version") != policy.get("version")
                or provenance.get("policy_sha256") != _sha256(policy)
            ):
                raise ParameterCandidateIntegrityError(
                    "enumerated atom count provenance does not match the pinned size policy"
                )
        elif provenance.get("source_kind") != "EVIDENCE_REF":
            raise ParameterCandidateIntegrityError("size candidate has unsupported count provenance")

    seen_geometry_ids: set[str] = set()
    size_by_count = {
        row.get("atom_count"): row for row in size_candidates if isinstance(row, Mapping)
    }
    for candidate in geometry_candidates:
        if not isinstance(candidate, Mapping):
            raise ParameterCandidateIntegrityError("geometry candidate must be an object")
        candidate_id = candidate.get("candidate_id")
        if not isinstance(candidate_id, str) or candidate_id in seen_geometry_ids:
            raise ParameterCandidateIntegrityError("geometry candidate IDs must be unique")
        seen_geometry_ids.add(candidate_id)
        content = {
            key: value for key, value in candidate.items()
            if key not in {"candidate_id", "candidate_sha256"}
        }
        digest = _sha256(content)
        if (
            candidate.get("candidate_sha256") != digest
            or candidate_id != f"finite-cluster-parameter-{digest[:20]}"
        ):
            raise ParameterCandidateIntegrityError(f"candidate SHA mismatch: {candidate_id}")
        if candidate.get("builder_handoff_allowed") is not False:
            raise ParameterCandidateIntegrityError(
                "parameter-engine candidates must never authorize Builder handoff"
            )
        if candidate.get("actual_atom_count") != candidate.get("atom_count"):
            raise ParameterCandidateIntegrityError("ASE actual atom count differs from the parameter hypothesis")
        if candidate.get("atom_count") not in size_by_count:
            raise ParameterCandidateIntegrityError("geometry candidate references an absent size candidate")
        probe = candidate.get("count_probe") or {}
        if (
            probe.get("physical_scale") is not False
            or probe.get("coordinates_exported") is not False
            or probe.get("scale_kind") != "NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY"
            or "lattice_constant_angstrom" in candidate.get("constructor_parameters", {})
        ):
            raise ParameterCandidateIntegrityError(
                "non-physical count-probe scale leaked into constructor parameters"
            )
        provenance = candidate.get("atom_count_provenance") or {}
        if provenance != size_by_count[candidate["atom_count"]].get("provenance"):
            raise ParameterCandidateIntegrityError(
                "geometry candidate count provenance differs from its size candidate"
            )

    body = {
        key: value for key, value in candidate_set.items()
        if key not in {"candidate_set_id", "candidate_set_sha256"}
    }
    digest = _sha256(body)
    if (
        candidate_set.get("candidate_set_sha256") != digest
        or candidate_set.get("candidate_set_id") != f"finite-cluster-parameter-set-{digest[:20]}"
    ):
        raise ParameterCandidateIntegrityError("parameter candidate-set SHA mismatch")

def build_finite_cluster_parameter_candidates(
    intent: FiniteClusterIntentAdapter,
    *,
    size_enumeration_policy: SizeEnumerationPolicy | None = None,
    limits: Mapping[str, Any] | None = None,
    ase_limits: Mapping[str, Any] | None = None,
    operation_descriptor_version: str = DEFAULT_OPERATION_DESCRIPTOR_VERSION,
    project_lattice_references: Sequence[Mapping[str, Any]] = (),
    cod_lattice_records: Sequence[Any] = (),
) -> dict[str, Any]:
    """Create bounded, deterministic construction hypotheses without selecting one.

    This function accepts only the published adapter dataclass, calls no LLM and
    never invokes Builder/coordinate generation. A count-only 1 Å probe remains
    explicitly non-physical and is removed from all constructor parameters.
    """
    if not isinstance(intent, FiniteClusterIntentAdapter):
        raise TypeError("intent must be a FiniteClusterIntentAdapter")
    adapter = intent.as_dict()
    engine_limits = _normalise_engine_limits(limits)
    checked_ase_limits = dict(DEFAULT_ASE_LIMITS)
    if ase_limits is not None:
        if not isinstance(ase_limits, Mapping):
            raise ParameterEngineInputError("ase_limits must be a mapping")
        unknown = set(ase_limits) - set(checked_ase_limits)
        if unknown:
            raise ParameterEngineInputError(f"unsupported ASE limits: {sorted(unknown)}")
        checked_ase_limits.update(ase_limits)
    if not isinstance(operation_descriptor_version, str) or not operation_descriptor_version.strip():
        raise ParameterEngineInputError("operation_descriptor_version must be explicit")
    if not isinstance(project_lattice_references, Sequence) or isinstance(
        project_lattice_references, (str, bytes)
    ):
        raise ParameterEngineInputError("project_lattice_references must be a sequence")
    if not isinstance(cod_lattice_records, Sequence) or isinstance(cod_lattice_records, (str, bytes)):
        raise ParameterEngineInputError("cod_lattice_records must be a sequence")

    composition = _source_composition(adapter)
    claims = adapter["claims"]
    scale_result = _geometry_scale_claims(claims["geometry_scale_claims"])
    count_rows = _count_hypotheses(composition, size_enumeration_policy, engine_limits)
    operation_default = _operation_default(operation_descriptor_version)

    unresolved: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = list(scale_result["rejected"])
    if composition["explicit_atom_count"] is None and not count_rows:
        unresolved.append({
            "field_path": "atom_count",
            "status": "MISSING",
            "reason": "No source-backed atom count or explicit versioned size-enumeration policy was supplied.",
            "evidence_ids": [],
            "required_to_proceed": True,
        })
    if claims["shape"] is None:
        unresolved.append({
            "field_path": "shape",
            "status": "MISSING",
            "reason": "All permitted ASE shape families are retained; no geometry is selected.",
            "evidence_ids": [],
            "required_to_proceed": True,
        })
    if not scale_result["resolved"]:
        unresolved.append({
            "field_path": "geometry_scale",
            "status": "MISSING",
            "reason": "No source-backed pair-distance, nearest-neighbour or core-shell length was provided.",
            "evidence_ids": [],
            "required_to_proceed": True,
        })
    if scale_result["conflicts"]:
        unresolved.append({
            "field_path": "geometry_scale",
            "status": "CONFLICT",
            "reason": "Conflicting source-backed values exist for the same geometry-scale quantity.",
            "evidence_ids": sorted({
                evidence_id for item in scale_result["conflicts"] for evidence_id in item["evidence_ids"]
            }),
            "required_to_proceed": True,
        })

    alloy_ordering = claims["alloy_site_ordering"]
    if composition["is_alloy"] and alloy_ordering is None:
        unresolved.append({
            "field_path": "alloy_site_ordering",
            "status": "MISSING",
            "reason": "Multi-element occupancy/order is not inferred from composition or ASE enumeration.",
            "evidence_ids": [],
            "required_to_proceed": True,
        })

    element = composition["element"]
    lattice_resolution = None
    if element is not None and (
        claims["shape"] is None or str(claims["shape"]["value"]).casefold() in
        {"octahedron", "octahedral", "wulff"}
    ):
        lattice_resolution = _resolve_octrahedral_lattice(
            element, claims,
            project_references=project_lattice_references,
            cod_records=cod_lattice_records,
        )
        if lattice_resolution.get("status") != "RESOLVED":
            unresolved.append({
                "field_path": "crystal_structure_or_phase",
                "status": "PENDING",
                "reason": "The existing lattice resolver did not resolve one reference; phase/structure context is never guessed.",
                "evidence_ids": [
                    item["evidence_ref"]["evidence_id"]
                    for item in (claims["crystal_structure"], claims["phase"]) if item
                ],
                "required_to_proceed": True,
                "resolver_status": lattice_resolution.get("status"),
                "pending_reasons": deepcopy(lattice_resolution.get("pending_reasons", [])),
            })

    geometry_candidates: list[dict[str, Any]] = []
    size_candidates: list[dict[str, Any]] = []
    shape_claim = claims["shape"]
    shape_constraint = None
    if shape_claim is not None:
        if not isinstance(shape_claim["value"], str):
            raise ParameterEngineInputError("shape claim must be a string")
        shape_constraint = {
            "value": shape_claim["value"],
            "evidence_ref": shape_claim["evidence_ref"],
        }

    if composition["is_alloy"]:
        rejected.append({
            "reason_code": "UNARY_ASE_ROUTE_DOES_NOT_ASSIGN_ALLOY_OCCUPANCY",
            "reason": "Alloy site ordering remains unresolved or source-backed but is outside the current unary ASE constructor route.",
        })
    elif element is None:
        rejected.append({"reason_code": "ELEMENT_IDENTITY_UNRESOLVED"})
    else:
        for count_row in count_rows:
            size_candidate_content = {
                "atom_count": count_row["atom_count"],
                "provenance": deepcopy(count_row["provenance"]),
                "hypothesis_id": count_row["hypothesis_id"],
            }
            size_digest = _sha256(size_candidate_content)
            size_candidates.append({
                "size_candidate_id": f"finite-cluster-size-{size_digest[:20]}",
                "size_candidate_sha256": size_digest,
                **size_candidate_content,
            })
            if len(geometry_candidates) >= engine_limits["max_total_geometry_candidates"]:
                rejected.append({"reason_code": "TOTAL_GEOMETRY_CANDIDATE_LIMIT_REACHED"})
                break
            probe_record = (
                parse_source_formula_claim({
                    "formula": composition["formula_literal"],
                    "scope": "cluster",
                    "evidence_ref": composition["formula_evidence_ref"],
                    "source_field": "source_formula_count_probe",
                })
                if composition["formula_status"] == "PARSED"
                and composition["formula_composition"] is not None
                else _internal_probe_composition(
                    element, int(count_row["atom_count"]), adapter["parents"], count_row["provenance"]
                )
            )
            enum = enumerate_ase_cluster_candidates(
                probe_record,
                shape_constraint=shape_constraint,
                limits=checked_ase_limits,
            )
            if enum.get("candidate_set") is None:
                rejected.append({
                    "atom_count": count_row["atom_count"],
                    "reason_code": enum.get("status", "ASE_ENUMERATION_FAILED"),
                    "errors": deepcopy(enum.get("errors", [])),
                })
                continue
            for rejected_row in enum["candidate_set"].get("rejected_candidates", []):
                rejected.append({
                    "atom_count": count_row["atom_count"],
                    "hypothesis_id": count_row["hypothesis_id"],
                    **deepcopy(dict(rejected_row)),
                })
            if enum["candidate_set"].get("generation", {}).get("truncated"):
                rejected.append({
                    "atom_count": count_row["atom_count"],
                    "reason_code": "ASE_ENUMERATION_TRUNCATED_AT_CONFIGURED_LIMIT",
                    "limits": deepcopy(enum["candidate_set"].get("limits", {})),
                })
            for ase_candidate in enum["candidate_set"]["geometry_candidates"]:
                candidate = _candidate_record(
                    count_row=count_row,
                    composition=composition,
                    ase_candidate=ase_candidate,
                    geometry_scale=scale_result,
                    lattice_resolution=lattice_resolution,
                )
                geometry_candidates.append(candidate)
                if len(geometry_candidates) >= engine_limits["max_total_geometry_candidates"]:
                    break

    if operation_default.get("status") != "READY":
        unresolved.append({
            "field_path": "vacuum_padding_per_side_angstrom",
            "status": "PENDING",
            "reason": "Pinned FINITE_CLUSTER operation descriptor did not materialize its versioned default.",
            "evidence_ids": [],
            "required_to_proceed": True,
            "blockers": deepcopy(operation_default.get("blockers", [])),
        })

    if composition["is_alloy"] and alloy_ordering is None:
        status = "ALLOY_ORDERING_UNRESOLVED"
    elif composition["is_alloy"]:
        status = "ALLOY_GEOMETRY_ENUMERATION_UNSUPPORTED"
    elif not count_rows:
        status = "PENDING_ATOM_COUNT"
    elif geometry_candidates:
        status = "CANDIDATES_READY"
    else:
        status = "NO_EXACT_COUNT_GEOMETRY_CANDIDATES"

    body = {
        "schema_version": PARAMETER_ENGINE_SCHEMA_VERSION,
        "status": status,
        "upstream": {
            "component_plan_ref": adapter["parents"][0],
            "semantic_intent_ref": next(
                (item for item in adapter["parents"] if item["role"] == "SEMANTIC_INTENT"), None
            ),
            "adapter_schema_version": adapter["schema_version"],
        },
        "source_composition": {
            "scope": "cluster",
            "formula_literal": composition["formula_literal"],
            "formula_status": composition["formula_status"],
            "elements": composition["elements"],
            "element": composition["element"],
            "element_provenance": composition["element_provenance"],
            "source_atom_count": composition["explicit_atom_count"],
            "source_atom_count_provenance": composition["atom_count_provenance"],
            "is_alloy": composition["is_alloy"],
            "alloy_site_ordering": (
                {
                    "value": deepcopy(alloy_ordering["value"]),
                    "evidence_ref": deepcopy(alloy_ordering["evidence_ref"]),
                    "status": "SOURCE_BACKED",
                } if alloy_ordering else {"status": "UNRESOLVED"}
            ),
            "source_evidence_refs": composition["source_evidence_refs"],
        },
        "size_enumeration_policy": (
            size_enumeration_policy.as_dict() if size_enumeration_policy is not None else None
        ),
        "size_candidates": size_candidates,
        "geometry_candidates": geometry_candidates,
        "geometry_scale_resolution": scale_result,
        "lattice_reference_resolution": lattice_resolution,
        "operation_defaults": operation_default,
        "limits": {
            "engine": engine_limits,
            "ase": checked_ase_limits,
            "candidate_limits_are_hard_caps": True,
        },
        "generation": {
            "engine_version": "1.0.0",
            "ase_enumerator": "pipeline_contracts.scientific_planning.finite_cluster_candidates",
            "ase_version": (
                geometry_candidates[0]["constructor_version"] if geometry_candidates else None
            ),
            "deterministic": True,
            "llm_calls": 0,
            "builder_invoked": False,
            "coordinates_generated": False,
            "candidate_count": len(geometry_candidates),
            "size_candidate_count": len(size_candidates),
        },
        "rejected_candidates": rejected,
        "unresolved_slots": unresolved,
        "candidate_selection": {"status": "NOT_SELECTED", "selected_candidate_ids": []},
        "scientific_approval": False,
        "artifact_registration": "NOT_PERFORMED",
    }
    digest = _sha256(body)
    result = {
        "candidate_set_id": f"finite-cluster-parameter-set-{digest[:20]}",
        "candidate_set_sha256": digest,
        **body,
    }
    validate_finite_cluster_parameter_candidate_set(result)
    return result


def assert_candidate_not_builder_ready(candidate: Mapping[str, Any]) -> None:
    """Fail-closed guard for downstream adapters: hypotheses are never Builder inputs."""
    if not isinstance(candidate, Mapping):
        raise TypeError("candidate must be a mapping")
    if candidate.get("builder_handoff_allowed") is not False:
        raise ParameterCandidateIntegrityError(
            "parameter-engine candidate has an invalid Builder handoff flag"
        )
    raise ParameterEngineInputError(
        "parameter-engine geometry hypotheses are unselected and cannot be passed to Builder"
    )


__all__ = [
    "PARAMETER_ENGINE_SCHEMA_VERSION",
    "INTENT_ADAPTER_SCHEMA_VERSION",
    "SIZE_POLICY_SCHEMA_VERSION",
    "DEFAULT_OPERATION_DESCRIPTOR_VERSION",
    "MAGIC_NUMBER_SIZE_POLICY_V1",
    "ParentArtifactRef",
    "SourceBoundValue",
    "FiniteClusterIntentAdapter",
    "SizeEnumerationPolicy",
    "ParameterEngineInputError",
    "ParameterCandidateIntegrityError",
    "build_finite_cluster_parameter_candidates",
    "validate_finite_cluster_parameter_candidate_set",
    "assert_candidate_not_builder_ready",
]
}: {error.message}"
            for error in schema_errors[:20]
        )
        raise ParameterCandidateIntegrityError("parameter candidate-set schema validation failed: " + details)
    candidates = candidate_set.get("geometry_candidates")
    if not isinstance(candidates, list):
        raise ParameterCandidateIntegrityError("geometry_candidates must be a list")
    seen: set[str] = set()
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            raise ParameterCandidateIntegrityError("geometry candidate must be an object")
        candidate_id = candidate.get("candidate_id")
        if not isinstance(candidate_id, str) or candidate_id in seen:
            raise ParameterCandidateIntegrityError("candidate IDs must be unique non-empty strings")
        seen.add(candidate_id)
        content = {key: value for key, value in candidate.items()
                   if key not in {"candidate_id", "candidate_sha256"}}
        digest = _sha256(content)
        if candidate.get("candidate_sha256") != digest or candidate_id != f"finite-cluster-parameter-{digest[:20]}":
            raise ParameterCandidateIntegrityError(f"candidate SHA mismatch: {candidate_id}")
        if candidate.get("builder_handoff_allowed") is not False:
            raise ParameterCandidateIntegrityError("parameter-engine candidates must never authorize Builder handoff")
        probe = candidate.get("count_probe") or {}
        if (
            probe.get("physical_scale") is not False
            or probe.get("coordinates_exported") is not False
            or probe.get("scale_kind") != "NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY"
            or "lattice_constant_angstrom" in candidate.get("constructor_parameters", {})
        ):
            raise ParameterCandidateIntegrityError("non-physical count-probe scale leaked into constructor parameters")
        provenance = candidate.get("atom_count_provenance") or {}
        if provenance.get("source_kind") == "ENUMERATION_POLICY" and provenance.get("evidence_ref") is not None:
            raise ParameterCandidateIntegrityError("enumerated atom counts must not claim an EvidenceRef")
    body = {key: value for key, value in candidate_set.items()
            if key not in {"candidate_set_id", "candidate_set_sha256"}}
    digest = _sha256(body)
    if (
        candidate_set.get("candidate_set_sha256") != digest
        or candidate_set.get("candidate_set_id") != f"finite-cluster-parameter-set-{digest[:20]}"
    ):
        raise ParameterCandidateIntegrityError("parameter candidate-set SHA mismatch")


def build_finite_cluster_parameter_candidates(
    intent: FiniteClusterIntentAdapter,
    *,
    size_enumeration_policy: SizeEnumerationPolicy | None = None,
    limits: Mapping[str, Any] | None = None,
    ase_limits: Mapping[str, Any] | None = None,
    operation_descriptor_version: str = DEFAULT_OPERATION_DESCRIPTOR_VERSION,
    project_lattice_references: Sequence[Mapping[str, Any]] = (),
    cod_lattice_records: Sequence[Any] = (),
) -> dict[str, Any]:
    """Create bounded, deterministic construction hypotheses without selecting one.

    This function accepts only the published adapter dataclass, calls no LLM and
    never invokes Builder/coordinate generation. A count-only 1 Å probe remains
    explicitly non-physical and is removed from all constructor parameters.
    """
    if not isinstance(intent, FiniteClusterIntentAdapter):
        raise TypeError("intent must be a FiniteClusterIntentAdapter")
    adapter = intent.as_dict()
    engine_limits = _normalise_engine_limits(limits)
    checked_ase_limits = dict(DEFAULT_ASE_LIMITS)
    if ase_limits is not None:
        if not isinstance(ase_limits, Mapping):
            raise ParameterEngineInputError("ase_limits must be a mapping")
        unknown = set(ase_limits) - set(checked_ase_limits)
        if unknown:
            raise ParameterEngineInputError(f"unsupported ASE limits: {sorted(unknown)}")
        checked_ase_limits.update(ase_limits)
    if not isinstance(operation_descriptor_version, str) or not operation_descriptor_version.strip():
        raise ParameterEngineInputError("operation_descriptor_version must be explicit")
    if not isinstance(project_lattice_references, Sequence) or isinstance(
        project_lattice_references, (str, bytes)
    ):
        raise ParameterEngineInputError("project_lattice_references must be a sequence")
    if not isinstance(cod_lattice_records, Sequence) or isinstance(cod_lattice_records, (str, bytes)):
        raise ParameterEngineInputError("cod_lattice_records must be a sequence")

    composition = _source_composition(adapter)
    claims = adapter["claims"]
    scale_result = _geometry_scale_claims(claims["geometry_scale_claims"])
    count_rows = _count_hypotheses(composition, size_enumeration_policy, engine_limits)
    operation_default = _operation_default(operation_descriptor_version)

    unresolved: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = list(scale_result["rejected"])
    if composition["explicit_atom_count"] is None and not count_rows:
        unresolved.append({
            "field_path": "atom_count",
            "status": "MISSING",
            "reason": "No source-backed atom count or explicit versioned size-enumeration policy was supplied.",
            "evidence_ids": [],
            "required_to_proceed": True,
        })
    if claims["shape"] is None:
        unresolved.append({
            "field_path": "shape",
            "status": "MISSING",
            "reason": "All permitted ASE shape families are retained; no geometry is selected.",
            "evidence_ids": [],
            "required_to_proceed": True,
        })
    if not scale_result["resolved"]:
        unresolved.append({
            "field_path": "geometry_scale",
            "status": "MISSING",
            "reason": "No source-backed pair-distance, nearest-neighbour or core-shell length was provided.",
            "evidence_ids": [],
            "required_to_proceed": True,
        })
    if scale_result["conflicts"]:
        unresolved.append({
            "field_path": "geometry_scale",
            "status": "CONFLICT",
            "reason": "Conflicting source-backed values exist for the same geometry-scale quantity.",
            "evidence_ids": sorted({
                evidence_id for item in scale_result["conflicts"] for evidence_id in item["evidence_ids"]
            }),
            "required_to_proceed": True,
        })

    alloy_ordering = claims["alloy_site_ordering"]
    if composition["is_alloy"] and alloy_ordering is None:
        unresolved.append({
            "field_path": "alloy_site_ordering",
            "status": "MISSING",
            "reason": "Multi-element occupancy/order is not inferred from composition or ASE enumeration.",
            "evidence_ids": [],
            "required_to_proceed": True,
        })

    element = composition["element"]
    lattice_resolution = None
    if element is not None and (
        claims["shape"] is None or str(claims["shape"]["value"]).casefold() in
        {"octahedron", "octahedral", "wulff"}
    ):
        lattice_resolution = _resolve_octrahedral_lattice(
            element, claims,
            project_references=project_lattice_references,
            cod_records=cod_lattice_records,
        )
        if lattice_resolution.get("status") != "RESOLVED":
            unresolved.append({
                "field_path": "crystal_structure_or_phase",
                "status": "PENDING",
                "reason": "The existing lattice resolver did not resolve one reference; phase/structure context is never guessed.",
                "evidence_ids": [
                    item["evidence_ref"]["evidence_id"]
                    for item in (claims["crystal_structure"], claims["phase"]) if item
                ],
                "required_to_proceed": True,
                "resolver_status": lattice_resolution.get("status"),
                "pending_reasons": deepcopy(lattice_resolution.get("pending_reasons", [])),
            })

    geometry_candidates: list[dict[str, Any]] = []
    size_candidates: list[dict[str, Any]] = []
    shape_claim = claims["shape"]
    shape_constraint = None
    if shape_claim is not None:
        if not isinstance(shape_claim["value"], str):
            raise ParameterEngineInputError("shape claim must be a string")
        shape_constraint = {
            "value": shape_claim["value"],
            "evidence_ref": shape_claim["evidence_ref"],
        }

    if composition["is_alloy"]:
        rejected.append({
            "reason_code": "UNARY_ASE_ROUTE_DOES_NOT_ASSIGN_ALLOY_OCCUPANCY",
            "reason": "Alloy site ordering remains unresolved or source-backed but is outside the current unary ASE constructor route.",
        })
    elif element is None:
        rejected.append({"reason_code": "ELEMENT_IDENTITY_UNRESOLVED"})
    else:
        for count_row in count_rows:
            size_candidate_content = {
                "atom_count": count_row["atom_count"],
                "provenance": deepcopy(count_row["provenance"]),
                "hypothesis_id": count_row["hypothesis_id"],
            }
            size_digest = _sha256(size_candidate_content)
            size_candidates.append({
                "size_candidate_id": f"finite-cluster-size-{size_digest[:20]}",
                "size_candidate_sha256": size_digest,
                **size_candidate_content,
            })
            if len(geometry_candidates) >= engine_limits["max_total_geometry_candidates"]:
                rejected.append({"reason_code": "TOTAL_GEOMETRY_CANDIDATE_LIMIT_REACHED"})
                break
            probe_record = (
                parse_source_formula_claim({
                    "formula": composition["formula_literal"],
                    "scope": "cluster",
                    "evidence_ref": composition["formula_evidence_ref"],
                    "source_field": "source_formula_count_probe",
                })
                if composition["formula_status"] == "PARSED"
                and composition["formula_composition"] is not None
                else _internal_probe_composition(
                    element, int(count_row["atom_count"]), adapter["parents"], count_row["provenance"]
                )
            )
            enum = enumerate_ase_cluster_candidates(
                probe_record,
                shape_constraint=shape_constraint,
                limits=checked_ase_limits,
            )
            if enum.get("candidate_set") is None:
                rejected.append({
                    "atom_count": count_row["atom_count"],
                    "reason_code": enum.get("status", "ASE_ENUMERATION_FAILED"),
                    "errors": deepcopy(enum.get("errors", [])),
                })
                continue
            for rejected_row in enum["candidate_set"].get("rejected_candidates", []):
                rejected.append({
                    "atom_count": count_row["atom_count"],
                    "hypothesis_id": count_row["hypothesis_id"],
                    **deepcopy(dict(rejected_row)),
                })
            if enum["candidate_set"].get("generation", {}).get("truncated"):
                rejected.append({
                    "atom_count": count_row["atom_count"],
                    "reason_code": "ASE_ENUMERATION_TRUNCATED_AT_CONFIGURED_LIMIT",
                    "limits": deepcopy(enum["candidate_set"].get("limits", {})),
                })
            for ase_candidate in enum["candidate_set"]["geometry_candidates"]:
                candidate = _candidate_record(
                    count_row=count_row,
                    composition=composition,
                    ase_candidate=ase_candidate,
                    geometry_scale=scale_result,
                    lattice_resolution=lattice_resolution,
                )
                geometry_candidates.append(candidate)
                if len(geometry_candidates) >= engine_limits["max_total_geometry_candidates"]:
                    break

    if operation_default.get("status") != "READY":
        unresolved.append({
            "field_path": "vacuum_padding_per_side_angstrom",
            "status": "PENDING",
            "reason": "Pinned FINITE_CLUSTER operation descriptor did not materialize its versioned default.",
            "evidence_ids": [],
            "required_to_proceed": True,
            "blockers": deepcopy(operation_default.get("blockers", [])),
        })

    if composition["is_alloy"] and alloy_ordering is None:
        status = "ALLOY_ORDERING_UNRESOLVED"
    elif composition["is_alloy"]:
        status = "ALLOY_GEOMETRY_ENUMERATION_UNSUPPORTED"
    elif not count_rows:
        status = "PENDING_ATOM_COUNT"
    elif geometry_candidates:
        status = "CANDIDATES_READY"
    else:
        status = "NO_EXACT_COUNT_GEOMETRY_CANDIDATES"

    body = {
        "schema_version": PARAMETER_ENGINE_SCHEMA_VERSION,
        "status": status,
        "upstream": {
            "component_plan_ref": adapter["parents"][0],
            "semantic_intent_ref": next(
                (item for item in adapter["parents"] if item["role"] == "SEMANTIC_INTENT"), None
            ),
            "adapter_schema_version": adapter["schema_version"],
        },
        "source_composition": {
            "scope": "cluster",
            "formula_literal": composition["formula_literal"],
            "formula_status": composition["formula_status"],
            "elements": composition["elements"],
            "element": composition["element"],
            "element_provenance": composition["element_provenance"],
            "source_atom_count": composition["explicit_atom_count"],
            "source_atom_count_provenance": composition["atom_count_provenance"],
            "is_alloy": composition["is_alloy"],
            "alloy_site_ordering": (
                {
                    "value": deepcopy(alloy_ordering["value"]),
                    "evidence_ref": deepcopy(alloy_ordering["evidence_ref"]),
                    "status": "SOURCE_BACKED",
                } if alloy_ordering else {"status": "UNRESOLVED"}
            ),
            "source_evidence_refs": composition["source_evidence_refs"],
        },
        "size_enumeration_policy": (
            size_enumeration_policy.as_dict() if size_enumeration_policy is not None else None
        ),
        "size_candidates": size_candidates,
        "geometry_candidates": geometry_candidates,
        "geometry_scale_resolution": scale_result,
        "lattice_reference_resolution": lattice_resolution,
        "operation_defaults": operation_default,
        "limits": {
            "engine": engine_limits,
            "ase": checked_ase_limits,
            "candidate_limits_are_hard_caps": True,
        },
        "generation": {
            "engine_version": "1.0.0",
            "ase_enumerator": "pipeline_contracts.scientific_planning.finite_cluster_candidates",
            "ase_version": (
                geometry_candidates[0]["constructor_version"] if geometry_candidates else None
            ),
            "deterministic": True,
            "llm_calls": 0,
            "builder_invoked": False,
            "coordinates_generated": False,
            "candidate_count": len(geometry_candidates),
            "size_candidate_count": len(size_candidates),
        },
        "rejected_candidates": rejected,
        "unresolved_slots": unresolved,
        "candidate_selection": {"status": "NOT_SELECTED", "selected_candidate_ids": []},
        "scientific_approval": False,
        "artifact_registration": "NOT_PERFORMED",
    }
    digest = _sha256(body)
    result = {
        "candidate_set_id": f"finite-cluster-parameter-set-{digest[:20]}",
        "candidate_set_sha256": digest,
        **body,
    }
    validate_finite_cluster_parameter_candidate_set(result)
    return result


def assert_candidate_not_builder_ready(candidate: Mapping[str, Any]) -> None:
    """Fail-closed guard for downstream adapters: hypotheses are never Builder inputs."""
    if not isinstance(candidate, Mapping):
        raise TypeError("candidate must be a mapping")
    if candidate.get("builder_handoff_allowed") is not False:
        raise ParameterCandidateIntegrityError(
            "parameter-engine candidate has an invalid Builder handoff flag"
        )
    raise ParameterEngineInputError(
        "parameter-engine geometry hypotheses are unselected and cannot be passed to Builder"
    )


__all__ = [
    "PARAMETER_ENGINE_SCHEMA_VERSION",
    "INTENT_ADAPTER_SCHEMA_VERSION",
    "SIZE_POLICY_SCHEMA_VERSION",
    "DEFAULT_OPERATION_DESCRIPTOR_VERSION",
    "MAGIC_NUMBER_SIZE_POLICY_V1",
    "ParentArtifactRef",
    "SourceBoundValue",
    "FiniteClusterIntentAdapter",
    "SizeEnumerationPolicy",
    "ParameterEngineInputError",
    "ParameterCandidateIntegrityError",
    "build_finite_cluster_parameter_candidates",
    "validate_finite_cluster_parameter_candidate_set",
    "assert_candidate_not_builder_ready",
]
