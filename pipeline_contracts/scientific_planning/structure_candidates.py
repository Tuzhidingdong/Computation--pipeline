"""Deterministic, provenance-preserving atomistic topology candidate generation.

This module stops before geometry generation, calculation, validation, or
scientific approval. It consumes a validated ComponentPlan plus source-backed
FragmentRecords; it never asks a language model to author atom IDs, bonds,
donor IDs, or coordinates.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from itertools import product
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Sequence, TypedDict


COMPONENT_PLAN_SCHEMA_VERSION = "component_plan/1.0.0"
COMPONENT_PLAN_SCHEMA_BLOB_SHA = "5b2ae65e2dab4daca66061388e26fb28637db321"
FRAGMENT_RECORD_SCHEMA_VERSION = "fragment_record/1.0.0"
FRAGMENT_RECORD_SCHEMA_BLOB_SHA = "cd60ea6808ea6d671a947076f885cd338ea7bde6"
CANDIDATE_SPACE_SCHEMA_VERSION = "candidate_space/1.0.0"
CANDIDATE_SPACE_SCHEMA_BLOB_SHA = "651bd6da50ea416e89496b5bc8e3dc1091c6ee93"
STRUCTURE_CANDIDATE_SET_SCHEMA_VERSION = "structure_candidate_set/1.0.0"
GENERATOR_ID = "pipeline.structure_candidate_engine"
GENERATOR_VERSION = "1.0.0"

_SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")
_ELEMENT_RE = re.compile(r"^[A-Z][a-z]?$")

DEFAULT_LIMITS: dict[str, int] = {
    "max_candidates": 16,
    "max_expanded_candidates": 128,
    "max_topology_options": 32,
    "max_total_atoms": 500,
}


class CandidateGenerationError(ValueError):
    """A precise, machine-readable candidate-generation blocker."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class Provenance(TypedDict):
    evidence_ref_ids: list[str]
    decision_record_ids: list[str]


class CandidateAtom(TypedDict):
    atom_id: str
    element: str
    fragment_id: str
    source_artifact_id: str
    source_atom_id: str
    formal_charge: int | None
    formal_charge_provenance: Provenance


class CandidateBond(TypedDict):
    atom1_id: str
    atom2_id: str
    fragment_id: str
    kind: str
    bond_order: int | float | str | None
    bond_order_status: str
    provenance: Provenance


class CoordinationEdge(TypedDict):
    edge_id: str
    metal_fragment_id: str
    metal_atom_id: str
    ligand_fragment_id: str
    donor_atom_id: str
    source_metal_atom_id: str
    source_donor_atom_id: str
    coordination_mode: str | None
    provenance: Provenance


class UncertainValue(TypedDict):
    value: Any
    status: str


class CandidateElectronicState(TypedDict):
    formal_charge: UncertainValue
    multiplicity: UncertainValue
    oxidation_states: dict[str, UncertainValue]
    protonation_states: dict[str, UncertainValue]
    provenance: Provenance


class StructureCandidate(TypedDict):
    candidate_id: str
    candidate_sha256: str
    status: str
    parent_component_plan_id: str
    parent_component_plan_sha256: str
    component_plan_schema_blob_sha: str
    candidate_space_sha256: str
    candidate_space_schema_blob_sha: str
    fragment_record_schema_blob_sha: str
    target_id: str
    component_plan_context: dict[str, Any]
    source_artifact_refs: list[dict[str, Any]]
    source_evidence_refs: list[dict[str, Any]]
    topology_option_id: str
    electronic_state_option_id: str
    fragments: list[dict[str, Any]]
    atoms: list[CandidateAtom]
    internal_bonds: list[CandidateBond]
    coordination_edges: list[CoordinationEdge]
    composition: dict[str, int]
    electronic_state: CandidateElectronicState
    geometry: dict[str, Any]
    provenance: Provenance
    approval: dict[str, Any]
    builder_request: dict[str, Any]


class StructureCandidateSet(TypedDict):
    schema_version: str
    candidate_set_id: str
    candidate_set_sha256: str
    parent_component_plan_id: str
    parent_component_plan_sha256: str
    component_plan_schema_blob_sha: str
    candidate_space_sha256: str | None
    candidate_space_schema_blob_sha: str
    fragment_record_schema_blob_sha: str
    target_id: str
    status: str
    candidates: list[StructureCandidate]
    source_evidence_refs: list[dict[str, Any]]
    source_artifact_refs: list[dict[str, Any]]
    generation: dict[str, Any]
    rejected_candidates: list[dict[str, Any]]
    unresolved_slots: list[Any]


@dataclass(frozen=True)
class StructureCandidateSetModel:
    """Immutable wrapper for the published v1.0.0 mapping contract."""

    value: Mapping[str, Any]

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "StructureCandidateSetModel":
        if not isinstance(value, Mapping):
            raise TypeError("StructureCandidateSet must be a mapping")
        if value.get("schema_version") != STRUCTURE_CANDIDATE_SET_SCHEMA_VERSION:
            raise ValueError("unsupported StructureCandidateSet schema_version")
        required = (
            "candidate_set_id", "candidate_set_sha256",
            "parent_component_plan_id", "parent_component_plan_sha256",
            "component_plan_schema_blob_sha", "candidate_space_sha256",
            "candidate_space_schema_blob_sha", "fragment_record_schema_blob_sha",
            "target_id", "status", "candidates", "generation",
        )
        missing = [name for name in required if name not in value]
        if missing:
            raise ValueError(f"StructureCandidateSet missing required fields: {missing}")
        pinned_schema_blobs = {
            "component_plan_schema_blob_sha": COMPONENT_PLAN_SCHEMA_BLOB_SHA,
            "candidate_space_schema_blob_sha": CANDIDATE_SPACE_SCHEMA_BLOB_SHA,
            "fragment_record_schema_blob_sha": FRAGMENT_RECORD_SCHEMA_BLOB_SHA,
        }
        mismatched = {
            name: value.get(name) for name, expected in pinned_schema_blobs.items()
            if value.get(name) != expected
        }
        if mismatched:
            raise ValueError(f"StructureCandidateSet schema blob pins do not match this model: {mismatched}")
        if value.get("status") in {"CANDIDATES_READY", "PARTIAL_CANDIDATES_READY"}:
            for name in ("candidate_set_sha256", "parent_component_plan_sha256", "candidate_space_sha256"):
                digest = value.get(name)
                if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                    raise ValueError(f"StructureCandidateSet {name} must be a SHA-256 for a ready result")
        return cls(dict(value))

    def to_dict(self) -> dict[str, Any]:
        return json.loads(_canonical_json(dict(self.value)))


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _json_sha256(value: Any) -> str:
    return sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CandidateGenerationError("INVALID_INPUT", f"{label} must be a non-empty string")
    return value.strip()


def _ids(value: Any, label: str) -> list[str]:
    if not isinstance(value, list):
        raise CandidateGenerationError("INVALID_PROVENANCE", f"{label} must be a list")
    result = [_text(item, f"{label} item") for item in value]
    if len(result) != len(set(result)):
        raise CandidateGenerationError("INVALID_PROVENANCE", f"{label} contains duplicate IDs")
    return result


def _normalise_limits(limits: Mapping[str, Any] | None) -> dict[str, int]:
    values = dict(DEFAULT_LIMITS)
    if limits is not None:
        if not isinstance(limits, Mapping):
            raise CandidateGenerationError("INVALID_LIMIT", "limits must be a mapping")
        unknown = set(limits) - set(DEFAULT_LIMITS)
        if unknown:
            raise CandidateGenerationError("INVALID_LIMIT", f"unsupported limits: {sorted(unknown)}")
        values.update(limits)
    hard_caps = {
        "max_candidates": 256,
        "max_expanded_candidates": 4096,
        "max_topology_options": 256,
        "max_total_atoms": 5000,
    }
    for name, cap in hard_caps.items():
        value = values[name]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= cap:
            raise CandidateGenerationError("INVALID_LIMIT", f"{name} must be an integer from 1 to {cap}")
    return values


def _plan_identity(plan: Mapping[str, Any]) -> tuple[str, str, str]:
    if plan.get("schema_version") != COMPONENT_PLAN_SCHEMA_VERSION:
        raise CandidateGenerationError(
            "COMPONENT_PLAN_SCHEMA_UNSUPPORTED",
            f"expected {COMPONENT_PLAN_SCHEMA_VERSION}; received {plan.get('schema_version')!r}",
        )
    if plan.get("status") != "PLANNED_UNAPPROVED":
        raise CandidateGenerationError(
            "COMPONENT_PLAN_BLOCKED",
            "only a validated PLANNED_UNAPPROVED ComponentPlan may generate topology candidates",
        )
    target = plan.get("target")
    if not isinstance(target, Mapping):
        raise CandidateGenerationError("COMPONENT_PLAN_INVALID", "ComponentPlan.target must be an object")
    plan_id = _text(plan.get("plan_id"), "ComponentPlan plan_id")
    target_id = _text(target.get("target_id"), "ComponentPlan target.target_id")
    expected_sha = plan.get("plan_sha256")
    if not isinstance(expected_sha, str) or not _SHA256_RE.fullmatch(expected_sha):
        raise CandidateGenerationError("COMPONENT_PLAN_HASH_MISSING", "ComponentPlan.plan_sha256 is missing or invalid")
    body = {key: value for key, value in plan.items() if key != "plan_sha256"}
    actual_sha = _json_sha256(body)
    if actual_sha != expected_sha.lower():
        raise CandidateGenerationError("COMPONENT_PLAN_HASH_MISMATCH", "ComponentPlan.plan_sha256 does not match its canonical body")
    return plan_id, target_id, actual_sha


def _reference_indexes(
    plan: Mapping[str, Any],
    approved_decision_records: Sequence[Mapping[str, Any]] = (),
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    raw_evidence = plan.get("source_evidence_refs", [])
    raw_artifacts = plan.get("source_artifact_refs", [])
    raw_decision_refs = plan.get("decision_record_refs", [])
    if not isinstance(raw_evidence, list) or not isinstance(raw_artifacts, list):
        raise CandidateGenerationError("INVALID_PROVENANCE", "ComponentPlan evidence/artifact references must be lists")
    if not isinstance(raw_decision_refs, list) or any(not isinstance(item, str) or not item.strip() for item in raw_decision_refs):
        raise CandidateGenerationError("INVALID_DECISION_RECORDS", "ComponentPlan.decision_record_refs must be a list of IDs")
    if len(raw_decision_refs) != len(set(raw_decision_refs)):
        raise CandidateGenerationError("INVALID_DECISION_RECORDS", "ComponentPlan.decision_record_refs contains duplicates")

    evidence: dict[str, dict[str, Any]] = {}
    for raw in raw_evidence:
        if not isinstance(raw, Mapping):
            raise CandidateGenerationError("INVALID_PROVENANCE", "EvidenceRef must be a mapping")
        identifier = raw.get("evidence_id")
        if not isinstance(identifier, str) or not identifier.strip() or identifier in evidence:
            raise CandidateGenerationError("INVALID_PROVENANCE", "EvidenceRef IDs must be non-empty and unique")
        source_digest = raw.get("source_sha256", raw.get("sha256"))
        if source_digest is not None and (
            not isinstance(source_digest, str) or not _SHA256_RE.fullmatch(source_digest)
        ):
            raise CandidateGenerationError("INVALID_PROVENANCE", f"EvidenceRef {identifier} has an invalid source SHA-256")
        evidence[identifier] = dict(raw)

    artifacts: dict[str, dict[str, Any]] = {}
    for raw in raw_artifacts:
        if not isinstance(raw, Mapping):
            raise CandidateGenerationError("INVALID_PROVENANCE", "Source Artifact ref must be a mapping")
        identifier = raw.get("artifact_id")
        digest = raw.get("sha256")
        if not isinstance(identifier, str) or not identifier.strip() or identifier in artifacts:
            raise CandidateGenerationError("INVALID_PROVENANCE", "Source Artifact IDs must be non-empty and unique")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise CandidateGenerationError("SOURCE_SHA_MISSING", f"Source Artifact {identifier} requires a SHA-256")
        artifacts[identifier] = {
            "artifact_id": identifier,
            "sha256": digest.lower(),
        }

    decisions: dict[str, dict[str, Any]] = {}
    allowed_decision_ids = set(raw_decision_refs)
    for wrapped in approved_decision_records:
        if not isinstance(wrapped, Mapping):
            raise CandidateGenerationError("INVALID_DECISION_RECORDS", "approved DecisionRecord must be a mapping")
        raw = wrapped.get("decision_record") if isinstance(wrapped.get("decision_record"), Mapping) else wrapped
        identifier = raw.get("decision_id")
        if not isinstance(identifier, str) or not identifier.strip():
            raise CandidateGenerationError("INVALID_DECISION_RECORDS", "DecisionRecord ID must be non-empty")
        if identifier not in allowed_decision_ids:
            raise CandidateGenerationError("DECISION_NOT_IN_COMPONENT_PLAN", f"DecisionRecord {identifier!r} is not referenced by ComponentPlan")
        if identifier in decisions:
            raise CandidateGenerationError("INVALID_DECISION_RECORDS", f"duplicate approved DecisionRecord {identifier!r}")
        if raw.get("status") != "APPROVED_BY_USER" or not raw.get("approval_ref") or raw.get("selected_value") is None:
            raise CandidateGenerationError("DECISION_NOT_APPROVED", f"DecisionRecord {identifier!r} is not fully approved")
        try:
            from .contracts import validate_object
            validate_object(raw, "DecisionRecord")
        except (ImportError, FileNotFoundError):
            # The ComponentPlan's decision reference remains checked here; the
            # owning contract validator is used when it is available in runtime.
            pass
        except (TypeError, ValueError, RuntimeError) as exc:
            raise CandidateGenerationError("INVALID_DECISION_RECORDS", f"DecisionRecord {identifier!r}: {exc}") from exc
        decisions[identifier] = dict(raw)
    return evidence, artifacts, decisions


def _provenance(
    raw: Any,
    *,
    evidence: Mapping[str, Mapping[str, Any]],
    decisions: Mapping[str, Mapping[str, Any]],
    label: str,
    fallback_evidence_id: str | None = None,
) -> dict[str, list[str]]:
    if raw is None and fallback_evidence_id:
        raw = {"evidence_ref_ids": [fallback_evidence_id]}
    if not isinstance(raw, Mapping):
        raise CandidateGenerationError("UNSUPPORTED_INPUT_PROVENANCE", f"{label} lacks evidence/DecisionRecord provenance")
    evidence_ids = _ids(raw.get("evidence_ref_ids", []), f"{label}.evidence_ref_ids")
    decision_ids = _ids(raw.get("decision_record_ids", []), f"{label}.decision_record_ids")
    if not evidence_ids and not decision_ids:
        raise CandidateGenerationError("UNSUPPORTED_INPUT_PROVENANCE", f"{label} has no EvidenceRef or approved DecisionRecord")
    for identifier in evidence_ids:
        if identifier not in evidence:
            raise CandidateGenerationError("UNKNOWN_EVIDENCE_REF", f"{label} references unknown EvidenceRef {identifier!r}")
    for identifier in decision_ids:
        row = decisions.get(identifier)
        if row is None:
            raise CandidateGenerationError("UNKNOWN_DECISION_RECORD", f"{label} references unknown DecisionRecord {identifier!r}")
        if (
            row.get("status") != "APPROVED_BY_USER"
            or not row.get("approval_ref")
            or row.get("selected_value") is None
        ):
            raise CandidateGenerationError(
                "DECISION_NOT_APPROVED",
                f"{label} may use only APPROVED_BY_USER DecisionRecords with approval_ref and selected_value",
            )
    return {
        "evidence_ref_ids": sorted(evidence_ids),
        "decision_record_ids": sorted(decision_ids),
    }


def _verify_source_file(source: Mapping[str, Any], label: str) -> tuple[str, str]:
    path_value = source.get("path")
    expected = source.get("sha256")
    if not isinstance(path_value, str) or not path_value.strip():
        raise CandidateGenerationError("SOURCE_ARTIFACT_UNAVAILABLE", f"{label}.source.path must be locally materialized")
    if not isinstance(expected, str) or not _SHA256_RE.fullmatch(expected):
        raise CandidateGenerationError("SOURCE_SHA_MISSING", f"{label}.source.sha256 is missing or invalid")
    path = Path(path_value).expanduser()
    try:
        digest = sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise CandidateGenerationError(
            "SOURCE_ARTIFACT_UNAVAILABLE",
            f"{label} source bytes could not be read: {type(exc).__name__}: {exc}",
        ) from exc
    if digest.lower() != expected.lower():
        raise CandidateGenerationError("SOURCE_SHA_MISMATCH", f"{label} source bytes do not match the declared SHA-256")
    return str(path), digest.lower()


def _normalise_fragments(
    records: Sequence[Mapping[str, Any]],
    *,
    evidence: Mapping[str, Mapping[str, Any]],
    artifacts: Mapping[str, Mapping[str, Any]],
    decisions: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)) or not records:
        raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", "at least one verified FragmentRecord is required")
    fragments: dict[str, dict[str, Any]] = {}
    for raw in records:
        if not isinstance(raw, Mapping):
            raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", "FragmentRecord must be a mapping")
        if raw.get("schema_version", FRAGMENT_RECORD_SCHEMA_VERSION) != FRAGMENT_RECORD_SCHEMA_VERSION:
            raise CandidateGenerationError("FRAGMENT_SCHEMA_UNSUPPORTED", "unsupported FragmentRecord schema version")
        fragment_id = _text(raw.get("fragment_id"), "fragment_id")
        if fragment_id in fragments:
            raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"duplicate fragment_id {fragment_id!r}")
        role = raw.get("role")
        if role not in {"metal", "ligand"}:
            raise CandidateGenerationError("TOPOLOGY_UNSUPPORTED", f"{fragment_id} role must be metal or ligand")
        source = raw.get("source")
        if not isinstance(source, Mapping):
            raise CandidateGenerationError("SOURCE_ARTIFACT_UNAVAILABLE", f"{fragment_id} has no source Artifact ref")
        source_path, source_sha = _verify_source_file(source, fragment_id)
        artifact_id = source.get("artifact_id")
        if not isinstance(artifact_id, str) or artifact_id not in artifacts:
            raise CandidateGenerationError("UNKNOWN_SOURCE_ARTIFACT", f"{fragment_id} references an unknown source Artifact")
        if artifacts[artifact_id]["sha256"] != source_sha:
            raise CandidateGenerationError("SOURCE_SHA_MISMATCH", f"{fragment_id} Artifact SHA-256 differs from source bytes")

        evidence_ref = raw.get("evidence_ref")
        evidence_id = evidence_ref.get("evidence_id", evidence_ref.get("id")) if isinstance(evidence_ref, Mapping) else None
        if not isinstance(evidence_id, str) or evidence_id not in evidence:
            raise CandidateGenerationError("UNKNOWN_EVIDENCE_REF", f"{fragment_id} has no resolvable source EvidenceRef")
        if dict(evidence_ref) != evidence[evidence_id]:
            raise CandidateGenerationError("UNKNOWN_EVIDENCE_REF", f"{fragment_id} EvidenceRef does not exactly match its ComponentPlan reference")
        # The ComponentPlan EvidenceRef identifies the upstream document/claim;
        # the derived FragmentRecord Artifact has its own, separately verified
        # SHA-256. They are related by parser/extraction provenance, not by
        # requiring the document bytes to equal the derived fragment bytes.
        evidence_digest = evidence[evidence_id].get("source_sha256", evidence[evidence_id].get("sha256"))
        supplied_evidence_digest = evidence_ref.get("source_sha256", evidence_ref.get("sha256"))
        for digest in (evidence_digest, supplied_evidence_digest):
            if digest is not None and (
                not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest)
            ):
                raise CandidateGenerationError("INVALID_PROVENANCE", f"{fragment_id} EvidenceRef has an invalid source SHA-256")
        if supplied_evidence_digest is not None and evidence_digest is not None and supplied_evidence_digest.lower() != evidence_digest.lower():
            raise CandidateGenerationError("UNKNOWN_EVIDENCE_REF", f"{fragment_id} EvidenceRef differs from the exact ComponentPlan reference")

        parser = raw.get("parser")
        extraction = raw.get("extraction")
        if not isinstance(parser, Mapping) or not parser.get("name") or not parser.get("version"):
            raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"{fragment_id} lacks parser name/version")
        if not isinstance(extraction, Mapping) or not extraction.get("method") or not extraction.get("version"):
            raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"{fragment_id} lacks extraction method/version")

        atoms_raw = raw.get("atoms")
        if not isinstance(atoms_raw, list) or not atoms_raw:
            raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"{fragment_id} has no explicit atom graph")
        atoms: list[dict[str, Any]] = []
        source_atom_ids: list[str] = []
        for atom in atoms_raw:
            if not isinstance(atom, Mapping):
                raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"{fragment_id} has an invalid atom record")
            atom_id = _text(atom.get("source_atom_id", atom.get("atom_id")), f"{fragment_id}.source_atom_id")
            element = _text(atom.get("element"), f"{fragment_id}.{atom_id}.element")
            if not _ELEMENT_RE.fullmatch(element):
                raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"{fragment_id} has invalid element {element!r}")
            if atom_id in source_atom_ids:
                raise CandidateGenerationError("ATOM_LINEAGE_INVALID", f"{fragment_id} repeats source atom ID {atom_id!r}")
            charge = atom.get("formal_charge")
            if charge is not None and (isinstance(charge, bool) or not isinstance(charge, int)):
                raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"{fragment_id}.{atom_id}.formal_charge must be integer or unknown")
            charge_prov = (
                _provenance(atom.get("formal_charge_provenance"), evidence=evidence, decisions=decisions,
                            label=f"{fragment_id}.{atom_id}.formal_charge")
                if charge is not None else {"evidence_ref_ids": [], "decision_record_ids": []}
            )
            atoms.append({
                "source_atom_id": atom_id,
                "element": element,
                "formal_charge": charge,
                "formal_charge_provenance": charge_prov,
            })
            source_atom_ids.append(atom_id)
        if raw.get("atom_ids") != source_atom_ids:
            raise CandidateGenerationError("ATOM_LINEAGE_INVALID", f"{fragment_id}.atom_ids must preserve parser/file atom order")

        if raw.get("connectivity_status") != "EXPLICIT" or not isinstance(raw.get("bonds"), list):
            raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"{fragment_id} internal connectivity is not explicitly established")
        bonds: list[dict[str, Any]] = []
        seen_bonds: set[tuple[str, str]] = set()
        for bond in raw["bonds"]:
            if not isinstance(bond, Mapping):
                raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"{fragment_id} contains an invalid bond")
            left = bond.get("atom1_source_atom_id", bond.get("atom1_id"))
            right = bond.get("atom2_source_atom_id", bond.get("atom2_id"))
            if left not in source_atom_ids or right not in source_atom_ids or left == right:
                raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"{fragment_id} bond references missing/identical atoms")
            key = tuple(sorted((str(left), str(right))))
            if key in seen_bonds:
                raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"{fragment_id} repeats internal bond {key}")
            seen_bonds.add(key)
            bond_prov = _provenance(
                bond.get("provenance"), evidence=evidence, decisions=decisions,
                label=f"{fragment_id} internal bond {left}-{right}",
            )
            order = bond.get("bond_order")
            if isinstance(order, bool) or (
                order is not None and not isinstance(order, (int, float, str))
            ) or (isinstance(order, float) and not math.isfinite(order)):
                raise CandidateGenerationError("FRAGMENT_GRAPH_UNRESOLVED", f"{fragment_id} has invalid bond_order")
            bonds.append({
                "atom1_source_atom_id": str(left),
                "atom2_source_atom_id": str(right),
                "bond_order": order,
                "bond_order_status": "SOURCE_OR_APPROVED_INPUT" if order is not None else "UNKNOWN",
                "provenance": bond_prov,
            })

        donors = raw.get("donor_atom_ids", [])
        if not isinstance(donors, list) or len(donors) != len(set(donors)):
            raise CandidateGenerationError("DONOR_MAPPING_UNRESOLVED", f"{fragment_id}.donor_atom_ids must be a unique list")
        if any(donor not in source_atom_ids for donor in donors):
            raise CandidateGenerationError("DONOR_MAPPING_UNRESOLVED", f"{fragment_id} donor map references a missing source atom")
        anchor = raw.get("metal_anchor_atom_id")
        if role == "metal" and (not isinstance(anchor, str) or anchor not in source_atom_ids):
            raise CandidateGenerationError("TOPOLOGY_UNSUPPORTED", f"{fragment_id} needs an explicit metal_anchor_atom_id")

        builder = dict(raw.get("builder", {})) if isinstance(raw.get("builder", {}), Mapping) else {}
        protonation = builder.get("protonation_state")
        protonation_provenance = builder.get("protonation_state_provenance")
        if isinstance(protonation, str) and protonation.strip() and isinstance(protonation_provenance, Mapping):
            protonation_record = {
                "value": protonation,
                "status": "SOURCE_OR_APPROVED_INPUT",
                "provenance": _provenance(
                    protonation_provenance,
                    evidence=evidence, decisions=decisions,
                    label=f"{fragment_id}.protonation_state",
                ),
            }
        else:
            # A value without field-level provenance is not promoted to
            # chemistry; preserve its presence only for audit and keep UNKNOWN.
            protonation_record = {
                "value": None,
                "status": "UNKNOWN",
                "provenance": {"evidence_ref_ids": [], "decision_record_ids": []},
                "unproven_value_present": isinstance(protonation, str) and bool(protonation.strip()),
            }
        fragments[fragment_id] = {
            "fragment_id": fragment_id,
            "role": role,
            "source": {
                "artifact_id": artifact_id,
                "uri": source.get("uri", artifacts[artifact_id].get("uri")),
                "sha256": source_sha,
            },
            "evidence_ref": dict(evidence[evidence_id]),
            "parser": dict(parser),
            "extraction": dict(extraction),
            "atoms": atoms,
            "atom_ids": source_atom_ids,
            "bonds": bonds,
            "donor_atom_ids": list(donors),
            "metal_anchor_atom_id": anchor,
            "provenance": {"evidence_ref_ids": [evidence_id], "decision_record_ids": []},
            "builder": builder,
            "protonation_state": protonation_record,
        }
    return fragments


def _topology_authority_evidence_ids(plan: Mapping[str, Any], evidence: Mapping[str, Mapping[str, Any]]) -> set[str]:
    tokens = ("topology", "coordination", "connectivity", "bond", "donor", "fragment", "structure")
    allowed: set[str] = set()
    facts = plan.get("source_facts", [])
    constraints = plan.get("constraints", [])
    parameter_sources = plan.get("parameter_sources", [])
    for row in facts if isinstance(facts, list) else []:
        if not isinstance(row, Mapping):
            continue
        field_path = str(row.get("field_path", "")).lower()
        if any(token in field_path for token in tokens):
            ids = row.get("evidence_ids", [])
            if isinstance(ids, list):
                allowed.update(str(item) for item in ids if isinstance(item, str))
    for row in constraints if isinstance(constraints, list) else []:
        if not isinstance(row, Mapping):
            continue
        field_path = str(row.get("field_path", "")).lower()
        if row.get("source_kind") == "EVIDENCE_REF" and any(token in field_path for token in tokens):
            ids = row.get("evidence_ids", [])
            source_ref = row.get("source_ref")
            if isinstance(ids, list) and isinstance(source_ref, str) and source_ref in ids:
                allowed.add(source_ref)
    for row in parameter_sources if isinstance(parameter_sources, list) else []:
        if not isinstance(row, Mapping):
            continue
        field_path = str(row.get("parameter_path", "")).lower()
        source_ref = row.get("source_ref")
        if row.get("source_kind") == "EVIDENCE_REF" and isinstance(source_ref, str) and any(token in field_path for token in tokens):
            allowed.add(source_ref)
    unknown = allowed - set(evidence)
    if unknown:
        raise CandidateGenerationError("UNKNOWN_EVIDENCE_REF", f"ComponentPlan topology provenance references unknown EvidenceRefs: {sorted(unknown)}")
    if not allowed:
        raise CandidateGenerationError(
            "TOPOLOGY_PROVENANCE_UNAVAILABLE",
            "ComponentPlan has no source-backed topology/connectivity/bond/donor constraint to authorize candidate enumeration",
        )
    return allowed


def _candidate_space(
    supplied: Mapping[str, Any] | None,
    *,
    plan_id: str,
    plan_sha: str,
) -> Mapping[str, Any]:
    space = supplied
    if not isinstance(space, Mapping) or space.get("schema_version") != CANDIDATE_SPACE_SCHEMA_VERSION:
        raise CandidateGenerationError(
            "TOPOLOGY_UNSUPPORTED",
            f"an explicit {CANDIDATE_SPACE_SCHEMA_VERSION} is required; ComponentPlan does not contain atom-level topology",
        )
    if space.get("parent_component_plan_id") != plan_id or space.get("parent_component_plan_sha256") != plan_sha:
        raise CandidateGenerationError(
            "CANDIDATE_SPACE_PLAN_MISMATCH",
            "candidate_space must be cryptographically bound to this exact ComponentPlan ID and SHA-256",
        )
    if not isinstance(space.get("topology_options"), list) or not space["topology_options"]:
        raise CandidateGenerationError("TOPOLOGY_UNSUPPORTED", "candidate_space.topology_options must be non-empty")
    return space


def _topology_variants(
    space: Mapping[str, Any],
    fragments: Mapping[str, Mapping[str, Any]],
    *,
    evidence: Mapping[str, Mapping[str, Any]],
    decisions: Mapping[str, Mapping[str, Any]],
    limits: Mapping[str, int],
    authorized_evidence_ids: set[str],
) -> list[dict[str, Any]]:
    options = space["topology_options"]
    if len(options) > limits["max_topology_options"]:
        raise CandidateGenerationError("CANDIDATE_LIMIT_EXCEEDED", "topology option count exceeds max_topology_options")
    variants: list[dict[str, Any]] = []
    option_ids: set[str] = set()
    for option in options:
        if not isinstance(option, Mapping):
            raise CandidateGenerationError("TOPOLOGY_UNSUPPORTED", "topology option must be a mapping")
        option_id = _text(option.get("option_id"), "topology option_id")
        if option_id in option_ids:
            raise CandidateGenerationError("TOPOLOGY_UNSUPPORTED", f"duplicate topology option_id {option_id!r}")
        option_ids.add(option_id)
        option_prov = _provenance(option.get("provenance"), evidence=evidence, decisions=decisions, label=f"topology option {option_id}")
        if not set(option_prov["evidence_ref_ids"]).issubset(authorized_evidence_ids):
            raise CandidateGenerationError(
                "TOPOLOGY_PROVENANCE_NOT_AUTHORIZED",
                f"topology option {option_id} uses EvidenceRefs not bound to a ComponentPlan topology constraint",
            )
        slots = option.get("edge_slots", option.get("coordination_edges"))
        if not isinstance(slots, list) or not slots:
            raise CandidateGenerationError("TOPOLOGY_UNSUPPORTED", f"{option_id} has no explicit edge_slots")
        choices: list[list[str]] = []
        normalized_slots: list[dict[str, Any]] = []
        for index, slot in enumerate(slots):
            if not isinstance(slot, Mapping):
                raise CandidateGenerationError("TOPOLOGY_UNSUPPORTED", f"{option_id}.edge_slots[{index}] must be a mapping")
            slot_id = _text(slot.get("slot_id", slot.get("edge_id")), f"{option_id}.slot_id")
            metal_id = _text(slot.get("metal_fragment_id"), f"{slot_id}.metal_fragment_id")
            ligand_id = _text(slot.get("ligand_fragment_id"), f"{slot_id}.ligand_fragment_id")
            metal = fragments.get(metal_id)
            ligand = fragments.get(ligand_id)
            if metal is None or metal["role"] != "metal" or ligand is None or ligand["role"] != "ligand":
                raise CandidateGenerationError("TOPOLOGY_UNSUPPORTED", f"{slot_id} must connect known metal and ligand fragments")
            metal_atom = _text(slot.get("metal_atom_id"), f"{slot_id}.metal_atom_id")
            if metal_atom != metal["metal_anchor_atom_id"]:
                raise CandidateGenerationError("TOPOLOGY_UNSUPPORTED", f"{slot_id} does not use its explicit metal anchor")
            donor_ids = slot.get("allowed_donor_atom_ids")
            if donor_ids is None and slot.get("donor_atom_id") is not None:
                donor_ids = [slot["donor_atom_id"]]
            if not isinstance(donor_ids, list) or not donor_ids:
                raise CandidateGenerationError("DONOR_MAPPING_UNRESOLVED", f"{slot_id} must enumerate allowed donor_atom_ids")
            donors = sorted({_text(item, f"{slot_id}.donor_atom_id") for item in donor_ids})
            if any(item not in ligand["donor_atom_ids"] for item in donors):
                raise CandidateGenerationError("DONOR_MAPPING_UNRESOLVED", f"{slot_id} references a donor absent from its FragmentRecord")
            slot_prov = (
                _provenance(slot.get("provenance"), evidence=evidence, decisions=decisions, label=f"topology slot {slot_id}")
                if slot.get("provenance") is not None else option_prov
            )
            if not set(slot_prov["evidence_ref_ids"]).issubset(authorized_evidence_ids):
                raise CandidateGenerationError(
                    "TOPOLOGY_PROVENANCE_NOT_AUTHORIZED",
                    f"topology slot {slot_id} uses EvidenceRefs not bound to a ComponentPlan topology constraint",
                )
            choices.append(donors)
            normalized_slots.append({
                "slot_id": slot_id,
                "metal_fragment_id": metal_id,
                "metal_atom_id": metal_atom,
                "ligand_fragment_id": ligand_id,
                "provenance": slot_prov,
            })
        for selection in product(*choices):
            selected_edges = []
            used: set[tuple[str, str]] = set()
            duplicate = False
            for slot, donor in zip(normalized_slots, selection):
                key = (slot["ligand_fragment_id"], donor)
                if key in used:
                    duplicate = True
                    break
                used.add(key)
                selected_edges.append({
                    "edge_id": slot["slot_id"],
                    "metal_fragment_id": slot["metal_fragment_id"],
                    "metal_atom_id": slot["metal_atom_id"],
                    "ligand_fragment_id": slot["ligand_fragment_id"],
                    "donor_atom_id": donor,
                    "provenance": slot["provenance"],
                })
            if not duplicate:
                selected_edges.sort(key=lambda row: row["edge_id"])
                variants.append({
                    "topology_option_id": option_id,
                    "coordination_mode": option.get("coordination_mode"),
                    "provenance": option_prov,
                    "coordination_edges": selected_edges,
                })
    if not variants:
        raise CandidateGenerationError("DONOR_MAPPING_UNRESOLVED", "all explicit donor combinations duplicate donor assignments")
    return variants


def _electronic_options(
    space: Mapping[str, Any],
    *,
    evidence: Mapping[str, Mapping[str, Any]],
    decisions: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    rows = space.get("electronic_state_options", [])
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise CandidateGenerationError("INVALID_ELECTRONIC_STATE", "electronic_state_options must be a list")
    if not rows:
        return [{
            "option_id": "electronic-state-unknown",
            "formal_charge": None,
            "multiplicity": None,
            "oxidation_states": {},
            "protonation_states": {},
            "provenance": {"evidence_ref_ids": [], "decision_record_ids": []},
        }]
    result = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            raise CandidateGenerationError("INVALID_ELECTRONIC_STATE", "electronic state option must be a mapping")
        option_id = _text(row.get("option_id"), "electronic_state_option_id")
        if option_id in seen:
            raise CandidateGenerationError("INVALID_ELECTRONIC_STATE", f"duplicate electronic state option {option_id}")
        seen.add(option_id)
        charge = row.get("formal_charge", row.get("total_formal_charge"))
        multiplicity = row.get("multiplicity")
        if charge is not None and (isinstance(charge, bool) or not isinstance(charge, int)):
            raise CandidateGenerationError("INVALID_ELECTRONIC_STATE", f"{option_id}.formal_charge must be integer or null")
        if multiplicity is not None and (
            isinstance(multiplicity, bool) or not isinstance(multiplicity, int) or multiplicity < 1
        ):
            raise CandidateGenerationError("INVALID_ELECTRONIC_STATE", f"{option_id}.multiplicity must be positive integer or null")
        oxidation = row.get("oxidation_states", {})
        protonation = row.get("protonation_states", {})
        if not isinstance(oxidation, Mapping) or not isinstance(protonation, Mapping):
            raise CandidateGenerationError("INVALID_ELECTRONIC_STATE", f"{option_id} oxidation/protonation states must be mappings")
        has_values = charge is not None or multiplicity is not None or bool(oxidation) or bool(protonation)
        provenance = (
            _provenance(row.get("provenance"), evidence=evidence, decisions=decisions, label=f"electronic state {option_id}")
            if has_values else {"evidence_ref_ids": [], "decision_record_ids": []}
        )
        result.append({
            "option_id": option_id,
            "formal_charge": charge,
            "multiplicity": multiplicity,
            "oxidation_states": dict(oxidation),
            "protonation_states": dict(protonation),
            "provenance": provenance,
        })
    return result


def _atom_id(fragment_id: str, source_atom_id: str) -> str:
    token = sha256(f"{fragment_id}\0{source_atom_id}".encode("utf-8")).hexdigest()[:20]
    return f"atom-{token}"


def _build_atom_mapping(
    fragments: Mapping[str, Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[tuple[str, str], str]]:
    atoms: list[dict[str, Any]] = []
    bonds: list[dict[str, Any]] = []
    mapping: dict[tuple[str, str], str] = {}
    for fragment_id in sorted(fragments):
        fragment = fragments[fragment_id]
        for atom in fragment["atoms"]:
            identifier = _atom_id(fragment_id, atom["source_atom_id"])
            mapping[(fragment_id, atom["source_atom_id"])] = identifier
            atoms.append({
                "atom_id": identifier,
                "element": atom["element"],
                "fragment_id": fragment_id,
                "source_artifact_id": fragment["source"]["artifact_id"],
                "source_atom_id": atom["source_atom_id"],
                "formal_charge": atom["formal_charge"],
                "formal_charge_provenance": atom["formal_charge_provenance"],
            })
        for bond in fragment["bonds"]:
            bonds.append({
                "atom1_id": mapping[(fragment_id, bond["atom1_source_atom_id"])],
                "atom2_id": mapping[(fragment_id, bond["atom2_source_atom_id"])],
                "fragment_id": fragment_id,
                "kind": "fragment_internal",
                "bond_order": bond["bond_order"],
                "bond_order_status": bond["bond_order_status"],
                "provenance": bond["provenance"],
            })
    return atoms, bonds, mapping


def _merge_provenance(*items: Mapping[str, Sequence[str]]) -> dict[str, list[str]]:
    evidence_ids: set[str] = set()
    decision_ids: set[str] = set()
    for item in items:
        evidence_ids.update(str(value) for value in item.get("evidence_ref_ids", []))
        decision_ids.update(str(value) for value in item.get("decision_record_ids", []))
    return {"evidence_ref_ids": sorted(evidence_ids), "decision_record_ids": sorted(decision_ids)}


def _builder_request(
    candidate: Mapping[str, Any],
    fragments: Mapping[str, Mapping[str, Any]],
    *,
    evidence: Mapping[str, Mapping[str, Any]],
    decisions: Mapping[str, Mapping[str, Any]],
    context: Mapping[str, Any] | None,
) -> dict[str, Any]:
    base = {
        "operation_id": "build_explicit_coordination_complex",
        "provider_id": "stk_coordination_complex_builder",
        "contract": {
            "schema_version": "1.0.0",
            "schema_path": "schemas/coordination_complex_recipe.schema.json",
            "reviewed_source": "PR #84",
            "reviewed_head": "e39e746d2c4d6eabc89408fdb88e97a19c521bff",
            "schema_blob_sha256": "ef1b919507e72dc77cccdc91758388faec6f9755",
        },
        "status": "BLOCKED",
        "arguments": None,
        "unresolved_inputs": [],
    }
    missing: list[dict[str, str]] = []
    if not isinstance(context, Mapping):
        base["unresolved_inputs"] = [{"code": "BUILDER_CONTEXT_REQUIRED", "field": "builder_context"}]
        return base

    geometry = context.get("geometry_seed")
    state = candidate["electronic_state"]
    charge = state["formal_charge"]["value"]
    multiplicity = state["multiplicity"]["value"]
    if not isinstance(geometry, Mapping):
        missing.append({"code": "GEOMETRY_SEED_REQUIRED", "field": "builder_context.geometry_seed"})
    if charge is None:
        missing.append({"code": "FORMAL_CHARGE_UNKNOWN", "field": "electronic_state.formal_charge"})
    if multiplicity is None:
        missing.append({"code": "MULTIPLICITY_UNKNOWN", "field": "electronic_state.multiplicity"})
    if missing:
        base["unresolved_inputs"] = missing
        return base

    seed_path, seed_sha = _verify_source_file(geometry, "builder_context.geometry_seed")
    geometry_prov = _provenance(
        geometry.get("provenance"), evidence=evidence, decisions=decisions,
        label="Builder geometry seed",
    )
    seed_map = geometry.get("seed_atom_ids_by_fragment")
    if not isinstance(seed_map, Mapping):
        base["unresolved_inputs"] = [{"code": "SEED_ATOM_MAP_MISSING", "field": "geometry_seed.seed_atom_ids_by_fragment"}]
        return base

    metal_ids = sorted(key for key, value in fragments.items() if value["role"] == "metal")
    ligand_ids = sorted(key for key, value in fragments.items() if value["role"] == "ligand")
    if len(metal_ids) < 2 or not ligand_ids:
        base["unresolved_inputs"] = [{
            "code": "BUILDER_TOPOLOGY_UNSUPPORTED",
            "field": "fragments",
            "message": "PR #84 requires at least two metal placements and one ligand placement",
        }]
        return base

    seed_ids_by_fragment: dict[str, list[str]] = {}
    used_seed_ids: set[str] = set()
    for fragment_id in sorted(fragments):
        fragment = fragments[fragment_id]
        raw_map = seed_map.get(fragment_id)
        ordered = (
            [raw_map.get(atom_id) for atom_id in fragment["atom_ids"]]
            if isinstance(raw_map, Mapping) else list(raw_map) if isinstance(raw_map, list) else None
        )
        if (
            ordered is None or len(ordered) != len(fragment["atom_ids"])
            or any(not isinstance(value, str) or not value.strip() for value in ordered)
            or len(ordered) != len(set(ordered))
            or any(value in used_seed_ids for value in ordered)
        ):
            missing.append({"code": "SEED_ATOM_MAP_INCOMPLETE", "field": f"geometry_seed.seed_atom_ids_by_fragment.{fragment_id}"})
            continue
        seed_ids_by_fragment[fragment_id] = ordered
        used_seed_ids.update(ordered)
    if missing:
        base["unresolved_inputs"] = missing
        return base

    metal_vertices = {identifier: index for index, identifier in enumerate(metal_ids)}
    ligand_vertices = {identifier: index for index, identifier in enumerate(ligand_ids)}
    edge_rows = candidate["coordination_edges"]
    edges_by_ligand = {identifier: [] for identifier in ligand_ids}
    for edge in edge_rows:
        edges_by_ligand[edge["ligand_fragment_id"]].append(edge)

    source_refs = [dict(evidence[key]) for key in sorted(evidence)]
    decision_rows = [
        dict(value) for _, value in sorted(decisions.items())
        if value.get("status") == "APPROVED_BY_USER" and value.get("approval_ref") and value.get("selected_value") is not None
    ]
    all_binding = dict(candidate["provenance"])
    metals: list[dict[str, Any]] = []
    ligands: list[dict[str, Any]] = []
    topology_edges: list[dict[str, Any]] = []
    element_counts: dict[str, int] = {}
    total_atom_charge = 0

    for fragment_id in metal_ids:
        fragment = fragments[fragment_id]
        rows = fragment["atoms"]
        builder = fragment["builder"]
        if len(rows) != 1 or rows[0]["formal_charge"] is None:
            missing.append({"code": "METAL_BUILDER_BLOCK_UNRESOLVED", "field": f"fragments.{fragment_id}.atoms"})
            continue
        smiles = builder.get("smiles")
        if not isinstance(smiles, str) or not smiles.strip():
            missing.append({"code": "SOURCE_SMILES_REQUIRED", "field": f"fragments.{fragment_id}.builder.smiles"})
            continue
        atom = rows[0]
        total_atom_charge += atom["formal_charge"]
        element_counts[atom["element"]] = element_counts.get(atom["element"], 0) + 1
        metals.append({
            "placement_id": f"placement-{fragment_id}",
            "vertex_id": metal_vertices[fragment_id],
            "element": atom["element"],
            "metal_atom_local_id": 0,
            "building_block": {
                "building_block_id": f"block-{fragment_id}",
                "smiles": smiles,
                "formal_charge": atom["formal_charge"],
                "atoms": [{
                    "local_atom_id": 0, "source_atom_id": atom["source_atom_id"],
                    "element": atom["element"], "formal_charge": atom["formal_charge"],
                }],
            },
            "seed_atom_ids": seed_ids_by_fragment[fragment_id],
            "evidence_binding": dict(fragment["provenance"]),
        })

    for fragment_id in ligand_ids:
        fragment = fragments[fragment_id]
        rows = fragment["atoms"]
        builder = fragment["builder"]
        if any(atom["formal_charge"] is None for atom in rows):
            missing.append({"code": "ATOM_FORMAL_CHARGE_UNKNOWN", "field": f"fragments.{fragment_id}.atoms"})
            continue
        smiles = builder.get("smiles")
        protonation = builder.get("protonation_state")
        role = builder.get("role")
        denticity = builder.get("denticity")
        if not isinstance(smiles, str) or not smiles.strip():
            missing.append({"code": "SOURCE_SMILES_REQUIRED", "field": f"fragments.{fragment_id}.builder.smiles"})
            continue
        protonation_record = fragment["protonation_state"]
        if (
            not isinstance(protonation, str) or not protonation.strip()
            or protonation_record.get("status") != "SOURCE_OR_APPROVED_INPUT"
            or protonation_record.get("value") != protonation
        ):
            missing.append({"code": "PROTONATION_STATE_UNRESOLVED", "field": f"fragments.{fragment_id}.builder.protonation_state"})
            continue
        donor_edges = edges_by_ligand[fragment_id]
        source_donor_ids = [edge["source_donor_atom_id"] for edge in donor_edges]
        local_ids = [fragment["atom_ids"].index(item) for item in source_donor_ids]
        if (
            role not in {"equatorial", "axial"} or denticity not in {1, 2}
            or denticity != len(local_ids)
            or (role == "equatorial" and denticity != 2)
            or (role == "axial" and denticity != 1)
        ):
            missing.append({
                "code": "BUILDER_TOPOLOGY_UNSUPPORTED",
                "field": f"fragments.{fragment_id}.builder.role/denticity",
                "message": "PR #84 supports equatorial bidentate or axial monodentate placements",
            })
            continue
        total_atom_charge += sum(atom["formal_charge"] for atom in rows)
        for atom in rows:
            element_counts[atom["element"]] = element_counts.get(atom["element"], 0) + 1
        ligand = {
            "placement_id": f"placement-{fragment_id}",
            "vertex_id": ligand_vertices[fragment_id],
            "role": role,
            "denticity": denticity,
            "building_block": {
                "building_block_id": f"block-{fragment_id}",
                "smiles": smiles,
                "formal_charge": sum(atom["formal_charge"] for atom in rows),
                "atoms": [{
                    "local_atom_id": index, "source_atom_id": atom["source_atom_id"],
                    "element": atom["element"], "formal_charge": atom["formal_charge"],
                } for index, atom in enumerate(rows)],
            },
            "donor_atom_local_ids": sorted(local_ids),
            "protonation_state": protonation,
            "seed_atom_ids": seed_ids_by_fragment[fragment_id],
            "evidence_binding": dict(fragment["provenance"]),
        }
        target = builder.get("target_metal_fragment_id")
        if role == "axial":
            if target not in metal_vertices:
                missing.append({"code": "AXIAL_TARGET_UNRESOLVED", "field": f"fragments.{fragment_id}.builder.target_metal_fragment_id"})
            else:
                ligand["target_metal_vertex_id"] = metal_vertices[target]
        ligands.append(ligand)
        for edge in donor_edges:
            topology_edges.append({
                "edge_id": edge["edge_id"],
                "metal_vertex_id": metal_vertices[edge["metal_fragment_id"]],
                "ligand_vertex_id": ligand_vertices[fragment_id],
                "donor_atom_local_id": fragment["atom_ids"].index(edge["source_donor_atom_id"]),
            })

    if missing:
        base["unresolved_inputs"] = missing
        return base
    if total_atom_charge != charge:
        base["unresolved_inputs"] = [{
            "code": "ELECTRONIC_STATE_CONFLICT",
            "field": "electronic_state.formal_charge",
            "message": f"candidate charge {charge} differs from explicit source atom charge sum {total_atom_charge}",
        }]
        return base
    for metal_id in metal_ids:
        if not any(edge["metal_fragment_id"] == metal_id for edge in edge_rows):
            base["unresolved_inputs"] = [{"code": "UNCONNECTED_METAL_VERTEX", "field": f"fragments.{metal_id}"}]
            return base

    topology_prov = _merge_provenance(all_binding, *[edge["provenance"] for edge in edge_rows])
    atom_prov = _merge_provenance(*[
        atom["formal_charge_provenance"] for fragment in fragments.values() for atom in fragment["atoms"]
    ])
    recipe_prov = _merge_provenance(all_binding, geometry_prov, topology_prov, atom_prov)
    recipe = {
        "schema_version": "1.0.0",
        "recipe_id": candidate["candidate_id"],
        "metals": metals,
        "ligands": ligands,
        "topology": {
            "edges": sorted(topology_edges, key=lambda item: item["edge_id"]),
            "evidence_binding": topology_prov,
        },
        "geometry": {
            "coordinate_unit": "angstrom",
            "geometry_source": "FRAGMENT_ASSEMBLY_SEED",
            "seed_structure": {"path": seed_path, "sha256": seed_sha},
            "evidence_binding": geometry_prov,
        },
        "atom_inventory": {
            "atom_count": sum(element_counts.values()),
            "element_counts": dict(sorted(element_counts.items())),
            "evidence_binding": atom_prov,
        },
        "electronic_state": {
            "total_formal_charge": int(charge),
            "multiplicity": int(multiplicity),
            "evidence_binding": dict(state["provenance"]),
        },
        "evidence_binding": recipe_prov,
    }
    base["status"] = "READY_FOR_EXISTING_BUILDER"
    base["arguments"] = {
        "coordination_recipe": recipe,
        "source_evidence_refs": source_refs,
        "decision_records": decision_rows,
        "model_electronic_state": {"charge": int(charge), "multiplicity": int(multiplicity)},
        "model_composition": dict(sorted(element_counts.items())),
    }
    return base


def generate_structure_candidates(
    component_plan: Mapping[str, Any],
    fragment_records: Sequence[Mapping[str, Any]],
    *,
    candidate_space: Mapping[str, Any] | None = None,
    limits: Mapping[str, Any] | None = None,
    builder_context: Mapping[str, Any] | None = None,
    approved_decision_records: Sequence[Mapping[str, Any]] = (),
) -> StructureCandidateSet:
    """Generate bounded, deterministic, unapproved atom-topology candidates.

    ComponentPlan is owned by Issue #96. This module checks its published
    version token and identity/reference surface, but does not redefine its
    schema. candidate_space/1.0.0 is an explicit caller-authorized enumeration
    of connectivity and donor alternatives; free text is never compiled here.
    """
    plan_id = ""
    target_id = ""
    plan_sha = ""
    try:
        if not isinstance(component_plan, Mapping):
            raise CandidateGenerationError("COMPONENT_PLAN_INVALID", "ComponentPlan must be a mapping")
        plan_id, target_id, plan_sha = _plan_identity(component_plan)
        evidence, artifacts, decisions = _reference_indexes(component_plan, approved_decision_records)
        fragments = _normalise_fragments(
            fragment_records, evidence=evidence, artifacts=artifacts, decisions=decisions,
        )
        normalized_limits = _normalise_limits(limits)
        atom_count = sum(len(fragment["atoms"]) for fragment in fragments.values())
        if atom_count > normalized_limits["max_total_atoms"]:
            raise CandidateGenerationError("CANDIDATE_LIMIT_EXCEEDED", "atom count exceeds max_total_atoms")
        space = _candidate_space(candidate_space, plan_id=plan_id, plan_sha=plan_sha)
        candidate_space_sha = _json_sha256(dict(space))
        authorized_topology_evidence_ids = _topology_authority_evidence_ids(component_plan, evidence)
        topologies = _topology_variants(
            space, fragments, evidence=evidence, decisions=decisions,
            limits=normalized_limits,
            authorized_evidence_ids=authorized_topology_evidence_ids,
        )
        electronic_options = _electronic_options(space, evidence=evidence, decisions=decisions)
        if len(topologies) * len(electronic_options) > normalized_limits["max_expanded_candidates"]:
            truncated = True
        else:
            truncated = False

        atoms, bonds, atom_mapping = _build_atom_mapping(fragments)
        if len(atoms) != atom_count or len({atom["atom_id"] for atom in atoms}) != atom_count:
            raise CandidateGenerationError("ATOM_LINEAGE_INVALID", "candidate atom IDs are duplicated or lost")
        composition: dict[str, int] = {}
        for atom in atoms:
            composition[atom["element"]] = composition.get(atom["element"], 0) + 1

        evidence_refs = [dict(evidence[key]) for key in sorted(evidence)]
        artifact_refs = [dict(artifacts[key]) for key in sorted(artifacts)]
        candidates: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        seen_signatures: set[str] = set()
        expanded = 0
        stop = False

        for topology in topologies:
            for electronic in electronic_options:
                if expanded >= normalized_limits["max_expanded_candidates"] or len(candidates) >= normalized_limits["max_candidates"]:
                    stop = True
                    break
                expanded += 1
                edges = [{
                    "edge_id": edge["edge_id"],
                    "metal_fragment_id": edge["metal_fragment_id"],
                    "metal_atom_id": atom_mapping[(edge["metal_fragment_id"], edge["metal_atom_id"])],
                    "ligand_fragment_id": edge["ligand_fragment_id"],
                    "donor_atom_id": atom_mapping[(edge["ligand_fragment_id"], edge["donor_atom_id"])],
                    "source_metal_atom_id": edge["metal_atom_id"],
                    "source_donor_atom_id": edge["donor_atom_id"],
                    "coordination_mode": topology["coordination_mode"],
                    "provenance": edge["provenance"],
                } for edge in topology["coordination_edges"]]
                oxidation_state_records = {
                    fragment_id: {
                        "value": electronic["oxidation_states"].get(fragment_id),
                        "status": "SOURCE_OR_APPROVED_INPUT" if fragment_id in electronic["oxidation_states"] else "UNKNOWN",
                    }
                    for fragment_id in sorted(key for key, value in fragments.items() if value["role"] == "metal")
                }
                protonation_state_records = {
                    fragment_id: (
                        {
                            "value": electronic["protonation_states"][fragment_id],
                            "status": "SOURCE_OR_APPROVED_INPUT",
                        }
                        if fragment_id in electronic["protonation_states"] else
                        {
                            "value": fragments[fragment_id]["protonation_state"]["value"],
                            "status": fragments[fragment_id]["protonation_state"]["status"],
                        }
                    )
                    for fragment_id in sorted(key for key, value in fragments.items() if value["role"] == "ligand")
                }
                electronic_provenance = _merge_provenance(
                    electronic["provenance"],
                    *[
                        fragments[key]["protonation_state"]["provenance"]
                        for key in protonation_state_records
                    ],
                )
                electronic_record = {
                    "formal_charge": {"value": electronic["formal_charge"], "status": "UNKNOWN" if electronic["formal_charge"] is None else "SOURCE_OR_APPROVED_INPUT"},
                    "multiplicity": {"value": electronic["multiplicity"], "status": "UNKNOWN" if electronic["multiplicity"] is None else "SOURCE_OR_APPROVED_INPUT"},
                    "oxidation_states": oxidation_state_records,
                    "protonation_states": protonation_state_records,
                    "provenance": electronic_provenance,
                }
                signature = _json_sha256({
                    "atoms": [(item["atom_id"], item["element"], item["fragment_id"], item["source_atom_id"]) for item in atoms],
                    "internal_bonds": [(item["atom1_id"], item["atom2_id"], item["bond_order"], item["bond_order_status"]) for item in bonds],
                    "coordination_edges": [(item["metal_atom_id"], item["ligand_fragment_id"], item["donor_atom_id"]) for item in edges],
                    "electronic_state": electronic_record,
                })
                if signature in seen_signatures:
                    rejected.append({
                        "topology_option_id": topology["topology_option_id"],
                        "electronic_state_option_id": electronic["option_id"],
                        "reason_code": "DUPLICATE_GRAPH_ATOM_MAP_AND_ELECTRONIC_STATE",
                    })
                    continue
                seen_signatures.add(signature)
                provenance = _merge_provenance(
                    topology["provenance"], electronic["provenance"],
                    *[fragment["provenance"] for fragment in fragments.values()],
                    *[edge["provenance"] for edge in topology["coordination_edges"]],
                )
                fragment_records = [{
                    "fragment_id": fragment_id,
                    "role": fragment["role"],
                    "source": dict(fragment["source"]),
                    "evidence_ref_id": fragment["evidence_ref"]["evidence_id"],
                    "parser": dict(fragment["parser"]),
                    "extraction": dict(fragment["extraction"]),
                    "source_atom_ids": list(fragment["atom_ids"]),
                    "donor_atom_ids": list(fragment["donor_atom_ids"]),
                    "metal_anchor_atom_id": fragment["metal_anchor_atom_id"],
                    "internal_bond_count": len(fragment["bonds"]),
                    "protonation_state": dict(fragment["protonation_state"]),
                    "provenance": dict(fragment["provenance"]),
                } for fragment_id, fragment in sorted(fragments.items())]
                component_plan_context = {
                    "status": component_plan["status"],
                    "model_family": component_plan.get("model_family"),
                    "scientific_role": component_plan.get("scientific_role"),
                    "composition": component_plan.get("composition"),
                    "component_roles": component_plan.get("component_roles", []),
                    "topology_intent": component_plan.get("topology_intent"),
                    "allowed_operation_intents": component_plan.get("allowed_operation_intents", []),
                    "candidate_requests": component_plan.get("candidate_requests", []),
                    "source_facts": component_plan.get("source_facts", []),
                    "policy_choices": component_plan.get("policy_choices", []),
                    "constraints": component_plan.get("constraints", []),
                    "parameter_sources": component_plan.get("parameter_sources", []),
                    "uncertainty_slots": component_plan.get("uncertainty_slots", []),
                    "decision_record_refs": component_plan.get("decision_record_refs", []),
                    "provenance": component_plan.get("provenance", {}),
                }
                candidate_content = {
                    "parent_component_plan_id": plan_id,
                    "parent_component_plan_sha256": plan_sha,
                    "component_plan_schema_blob_sha": COMPONENT_PLAN_SCHEMA_BLOB_SHA,
                    "candidate_space_sha256": candidate_space_sha,
                    "candidate_space_schema_blob_sha": CANDIDATE_SPACE_SCHEMA_BLOB_SHA,
                    "fragment_record_schema_blob_sha": FRAGMENT_RECORD_SCHEMA_BLOB_SHA,
                    "target_id": target_id,
                    "component_plan_context": component_plan_context,
                    "source_artifact_refs": artifact_refs,
                    "source_evidence_refs": evidence_refs,
                    "topology_option_id": topology["topology_option_id"],
                    "electronic_state_option_id": electronic["option_id"],
                    "fragments": fragment_records,
                    "atoms": atoms,
                    "internal_bonds": bonds,
                    "coordination_edges": edges,
                    "composition": dict(sorted(composition.items())),
                    "electronic_state": electronic_record,
                    "geometry": {"status": "NOT_GENERATED", "coordinate_source": "NOT_APPLICABLE_TOPOLOGY_ONLY"},
                    "provenance": provenance,
                }
                digest = _json_sha256(candidate_content)
                candidate_id = f"candidate-{digest[:20]}"
                candidate = {
                    "candidate_id": candidate_id,
                    "candidate_sha256": digest,
                    "status": "UNAPPROVED_TOPOLOGY_ONLY",
                    **candidate_content,
                    "approval": {"scientific_approval": False, "approval_status": "NOT_APPROVED"},
                }
                candidate["builder_request"] = _builder_request(
                    candidate, fragments, evidence=evidence, decisions=decisions, context=builder_context,
                )
                candidates.append(candidate)
            if stop:
                break

        truncated = truncated or stop
        if not candidates:
            raise CandidateGenerationError("TOPOLOGY_UNSUPPORTED", "no unique candidate topology could be generated")
        candidate_set_digest = _json_sha256({
            "parent_component_plan_id": plan_id,
            "parent_component_plan_sha256": plan_sha,
            "candidate_space_sha256": candidate_space_sha,
            "component_plan_schema_blob_sha": COMPONENT_PLAN_SCHEMA_BLOB_SHA,
            "candidate_space_schema_blob_sha": CANDIDATE_SPACE_SCHEMA_BLOB_SHA,
            "source_artifact_refs": artifact_refs,
            "generator": f"{GENERATOR_ID}/{GENERATOR_VERSION}",
            "limits": normalized_limits,
        })
        candidate_set_id = f"candidate-set-{candidate_set_digest[:20]}"
        unresolved = component_plan.get("uncertainty_slots", [])
        if unresolved is None:
            unresolved = []
        if not isinstance(unresolved, list):
            unresolved = [{"field": "uncertainty_slots", "value": unresolved}]
        if truncated:
            unresolved = list(unresolved) + [{
                "code": "CANDIDATE_SPACE_TRUNCATED",
                "message": "Configured expansion limits were reached; unenumerated combinations are not asserted absent.",
            }]
        result: dict[str, Any] = {
            "schema_version": STRUCTURE_CANDIDATE_SET_SCHEMA_VERSION,
            "candidate_set_id": candidate_set_id,
            "candidate_set_sha256": "",
            "parent_component_plan_id": plan_id,
            "parent_component_plan_sha256": plan_sha,
            "component_plan_schema_blob_sha": COMPONENT_PLAN_SCHEMA_BLOB_SHA,
            "candidate_space_sha256": candidate_space_sha,
            "candidate_space_schema_blob_sha": CANDIDATE_SPACE_SCHEMA_BLOB_SHA,
            "fragment_record_schema_blob_sha": FRAGMENT_RECORD_SCHEMA_BLOB_SHA,
            "target_id": target_id,
            "status": "PARTIAL_CANDIDATES_READY" if truncated else "CANDIDATES_READY",
            "candidates": candidates,
            "source_evidence_refs": evidence_refs,
            "source_artifact_refs": artifact_refs,
            "generation": {
                "generator_id": GENERATOR_ID,
                "generator_version": GENERATOR_VERSION,
                "method": "explicit_topology_option_and_donor_site_enumeration",
                "deterministic": True,
                "deterministic_seed": None,
                "seed_status": "NOT_APPLICABLE_NO_RANDOMNESS",
                "limits": normalized_limits,
                "expanded_combination_count": expanded,
                "candidate_count": len(candidates),
                "truncated": truncated,
            },
            "rejected_candidates": rejected,
            "unresolved_slots": unresolved,
            "approval": {"scientific_approval": False, "approval_status": "NOT_APPROVED"},
        }
        hash_input = json.loads(_canonical_json(result))
        # The local materialization path is required by the Builder but is not
        # scientific content. Exclude it from the portable candidate-set hash.
        for candidate in hash_input.get("candidates", []):
            request = candidate.get("builder_request", {})
            arguments = request.get("arguments") if isinstance(request, Mapping) else None
            recipe = arguments.get("coordination_recipe") if isinstance(arguments, Mapping) else None
            geometry = recipe.get("geometry") if isinstance(recipe, Mapping) else None
            seed = geometry.get("seed_structure") if isinstance(geometry, Mapping) else None
            if isinstance(seed, dict) and "path" in seed:
                seed["path"] = "<LOCAL_MATERIALIZATION>"
        hash_input["candidate_set_sha256"] = ""
        result["candidate_set_sha256"] = _json_sha256(hash_input)
        return result  # type: ignore[return-value]
    except CandidateGenerationError as exc:
        return {
            "schema_version": STRUCTURE_CANDIDATE_SET_SCHEMA_VERSION,
            "candidate_set_id": "",
            "candidate_set_sha256": "",
            "parent_component_plan_id": plan_id,
            "parent_component_plan_sha256": plan_sha,
            "component_plan_schema_blob_sha": COMPONENT_PLAN_SCHEMA_BLOB_SHA,
            "candidate_space_sha256": None,
            "candidate_space_schema_blob_sha": CANDIDATE_SPACE_SCHEMA_BLOB_SHA,
            "fragment_record_schema_blob_sha": FRAGMENT_RECORD_SCHEMA_BLOB_SHA,
            "target_id": target_id,
            "status": exc.code,
            "candidates": [],
            "source_evidence_refs": [],
            "source_artifact_refs": [],
            "generation": {
                "generator_id": GENERATOR_ID,
                "generator_version": GENERATOR_VERSION,
                "method": "explicit_topology_option_and_donor_site_enumeration",
                "deterministic": True,
                "deterministic_seed": None,
                "seed_status": "NOT_APPLICABLE_NO_RANDOMNESS",
            },
            "rejected_candidates": [{"reason_code": exc.code, "message": exc.message}],
            "unresolved_slots": [{"code": exc.code, "message": exc.message}],
        }  # type: ignore[return-value]


__all__ = [
    "CANDIDATE_SPACE_SCHEMA_VERSION",
    "CANDIDATE_SPACE_SCHEMA_BLOB_SHA",
    "COMPONENT_PLAN_SCHEMA_VERSION",
    "COMPONENT_PLAN_SCHEMA_BLOB_SHA",
    "FRAGMENT_RECORD_SCHEMA_BLOB_SHA",
    "FRAGMENT_RECORD_SCHEMA_VERSION",
    "DEFAULT_LIMITS",
    "STRUCTURE_CANDIDATE_SET_SCHEMA_VERSION",
    "CandidateGenerationError",
    "CandidateAtom",
    "CandidateBond",
    "CoordinationEdge",
    "Provenance",
    "StructureCandidate",
    "StructureCandidateSet",
    "StructureCandidateSetModel",
    "generate_structure_candidates",
]
