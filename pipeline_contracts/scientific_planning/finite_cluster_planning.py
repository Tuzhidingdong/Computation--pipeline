"""Planner integration adapter for the isolated finite-cluster candidate engine.

This module only binds source-scoped Manifest claims to the deterministic
candidate engine. It does not select a geometry, assign alloy ordering, resolve
a scientific decision, build a structure, or approve a candidate.
"""
from __future__ import annotations

from collections.abc import Mapping
import re
from copy import deepcopy
from typing import Any

from .finite_cluster_candidates import (
    build_planning_handoff,
    enumerate_ase_cluster_candidates,
    parse_source_formula_claim,
)
from .semantic_component_plan import canonical_sha256
from .structure_inventory import (
    validate_selection_record,
    validate_structure_inventory,
)


_FORMULA_LEAVES = {"formula", "cluster_formula", "composition_formula"}
_SHAPE_LEAVES = {"shape", "cluster_shape"}
_LATTICE_STRUCTURE_LEAVES = {"lattice_structure", "crystal_structure"}
_LATTICE_PHASE_LEAVES = {"phase", "crystal_phase"}
_TEMPERATURE_LEAVES = {"temperature_kelvin"}
_CONFIRMED = {
    "CONFIRMED", "USER_CONFIRMED", "APPROVED", "SOURCE_CONFIRMED",
    "CONFIRMED_BY_USER", "USER_APPROVED", "OWNER_CONFIRMED",
}
_INTAKE_LITERAL_STATUSES = {"REQUIRES_CONFIRMATION", "UNCONFIRMED"}



def _path_tokens(value: Any) -> list[str]:
    if not isinstance(value, str):
        return []
    return [
        token.strip().casefold().replace("-", "_")
        for token in value.replace("/", ".").split(".")
        if token.strip()
    ]


def _claim_value(record: Mapping[str, Any], raw_claim: Mapping[str, Any]) -> Any:
    if "value" in raw_claim:
        return raw_claim.get("value")
    return record.get("raw_value")


def _record_claims(planning_input: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for group in ("systems", "model_requirements"):
        records = planning_input.get(group)
        if not isinstance(records, list):
            continue
        for record in records:
            if not isinstance(record, Mapping):
                continue
            raw_claim = record.get("raw_claim")
            if isinstance(raw_claim, Mapping):
                field_path = raw_claim.get("field") or record.get("source_field")
                value = _claim_value(record, raw_claim)
                status = raw_claim.get("status") or record.get("claim_status")
                evidence_ids = raw_claim.get("evidence_ids")
                if not isinstance(evidence_ids, list):
                    evidence_ids = record.get("evidence_ids")
            else:
                field_path = record.get("source_field") or record.get("field_path")
                value = record.get("raw_value")
                status = record.get("claim_status") or record.get("status")
                evidence_ids = record.get("evidence_ids")
            if not isinstance(evidence_ids, list):
                evidence_ids = []
            rows.append({
                "group": group,
                "field_path": field_path,
                "value": deepcopy(value),
                "status": str(status or "").upper(),
                "evidence_ids": [str(item) for item in evidence_ids if isinstance(item, str) and item],
                "source_manifest_path": record.get("source_manifest_path"),
                "record": deepcopy(dict(record)),
                "raw_claim": deepcopy(dict(raw_claim)) if isinstance(raw_claim, Mapping) else None,
            })
    return rows


def _is_cluster_path(field_path: Any, source_path: Any) -> bool:
    tokens = _path_tokens(field_path)
    source_tokens = _path_tokens(source_path)
    tokens.extend(token for token in source_tokens if token not in tokens)
    return "cluster" in tokens or any(token in {"cluster_formula", "cluster_shape"} for token in tokens)


def _leaf_is(tokens: list[str], allowed: set[str]) -> bool:
    if not tokens:
        return False
    leaf = tokens[-1].split("[", 1)[0]
    return leaf in allowed


def _evidence_index(planning_input: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    refs = planning_input.get("evidence_refs")
    result: dict[str, dict[str, Any]] = {}
    ambiguous_ids: set[str] = set()
    if isinstance(refs, list):
        for item in refs:
            if not isinstance(item, Mapping):
                continue
            evidence_id = item.get("evidence_id")
            if not isinstance(evidence_id, str) or not evidence_id:
                continue
            if evidence_id in ambiguous_ids:
                continue
            if evidence_id in result and result[evidence_id] != dict(item):
                result.pop(evidence_id, None)
                ambiguous_ids.add(evidence_id)
                continue
            if evidence_id not in result:
                result[evidence_id] = deepcopy(dict(item))
    return result


def _selected_target(
    semantic_context: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, list[str]]:
    inventory = semantic_context.get("structure_inventory")
    selection = semantic_context.get("structure_selection")
    if not isinstance(inventory, Mapping) or not isinstance(selection, Mapping):
        return None, ["A same-Run Structure Inventory and explicit Selection are required."]
    try:
        validate_structure_inventory(inventory)
        validate_selection_record(
            selection,
            inventory,
            current_manifest_sha256=str(inventory.get("provenance", {}).get("manifest_sha256") or ""),
        )
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        return None, [f"Structure Inventory/Selection could not be revalidated: {type(exc).__name__}: {exc}"]
    selected_ids = selection.get("selected_target_ids")
    if not isinstance(selected_ids, list) or len(selected_ids) != 1:
        return None, ["Finite-cluster component planning requires exactly one explicitly selected Inventory target."]
    target = next(
        (item for item in inventory.get("targets", [])
         if isinstance(item, Mapping) and item.get("target_id") == selected_ids[0]),
        None,
    )
    if not isinstance(target, Mapping):
        return None, ["The selected target is not present in the retained Structure Inventory."]
    if str(target.get("model_family") or "").upper() not in {"FINITE_CLUSTER", "FINITE_METAL_CLUSTER", "CLUSTER"}:
        return None, ["The selected Inventory target is not a finite-cluster component."]
    return deepcopy(dict(target)), []


_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SECONDARY_ARTIFACT_PARSE_STATUSES = {
    "not_attempted", "parsed", "partial", "failed", "unsupported", "ambiguous",
}
_SECONDARY_ARTIFACT_QUALITY_STATUSES = {
    "not_assessed", "acceptable", "acceptable_with_caveat", "suspect",
    "failed_qc", "unreadable",
}
_SECONDARY_ARTIFACT_ELIGIBILITY_STATUSES = {
    "not_assessed", "eligible", "eligible_with_caveat", "ineligible",
    "pending_author_decision",
}
_SECONDARY_ARTIFACT_USE_STATUSES = {
    "undecided", "candidate", "used", "not_used", "pending_author_decision",
}


def _valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and _SHA256_RE.fullmatch(value) is not None


def _verified_evidence_sources(
    planning_input: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Return only source identities sealed by this Run's existing Manifest adapter.

    The adapter's primary record is the retained Project Run source. A secondary
    Document is admitted only when the adapter's Data_analysis Artifact custody
    summary carries the Artifact ID, schema, original-as-received class, and its
    registered parse/quality/eligibility/use states.
    """
    project = planning_input.get("project")
    project = project if isinstance(project, Mapping) else {}
    provenance = planning_input.get("provenance")
    provenance = provenance if isinstance(provenance, Mapping) else {}
    raw_sources = provenance.get("evidence_sources")
    if not isinstance(raw_sources, list):
        return []

    primary_type = provenance.get("source_type") or project.get("source_type")
    if project.get("source_type") and provenance.get("source_type") and (
        project.get("source_type") != provenance.get("source_type")
    ):
        return []
    primary_sha = (
        provenance.get("source_document_sha256")
        or project.get("source_document_sha256")
        or provenance.get("frozen_docx_sha256")
        or project.get("frozen_docx_sha256")
    )
    intake_source = provenance.get("intake_source")
    intake_source = intake_source if isinstance(intake_source, Mapping) else {}
    source_document = provenance.get("source_document")
    source_document = source_document if isinstance(source_document, Mapping) else {}
    primary_record = intake_source if primary_type == "owner_intake" else source_document
    primary_uri = primary_record.get("file_name")
    if (
        primary_type not in {"owner_intake", "document"}
        or not _valid_sha256(primary_sha)
        or not isinstance(primary_uri, str)
        or not primary_uri.strip()
    ):
        return []

    intake_sha = intake_source.get("sha256")
    if primary_type == "owner_intake" and (
        not _valid_sha256(intake_sha) or intake_sha.lower() != primary_sha.lower()
    ):
        return []

    primary_rows = [
        item for item in raw_sources
        if isinstance(item, Mapping) and item.get("source_id") == "manifest-primary"
    ]
    if len(primary_rows) != 1:
        return []
    primary = dict(primary_rows[0])
    if (
        primary.get("custody") != "project_run_primary_source"
        or primary.get("source_type") != primary_type
        or not _valid_sha256(primary.get("source_sha256"))
        or primary.get("source_sha256").lower() != primary_sha.lower()
        or primary.get("source_uri") != primary_uri
    ):
        return []
    verified = [primary]

    secondary_source_id_counts: dict[str, int] = {}
    for raw in raw_sources:
        if isinstance(raw, Mapping):
            source_id_value = raw.get("source_id")
            if isinstance(source_id_value, str) and source_id_value.strip() and source_id_value != "manifest-primary":
                secondary_source_id_counts[source_id_value] = secondary_source_id_counts.get(source_id_value, 0) + 1

    for raw in raw_sources:
        if not isinstance(raw, Mapping) or raw.get("source_id") == "manifest-primary":
            continue
        item = dict(raw)
        source_id = item.get("source_id")
        artifact_id = item.get("artifact_id")
        file_name = item.get("file_name")
        source_uri = item.get("source_uri")
        source_sha = item.get("source_sha256")
        if (
            not isinstance(source_id, str) or not source_id.strip()
            or secondary_source_id_counts.get(source_id) != 1
            or item.get("source_type") != "document"
            or not isinstance(artifact_id, str) or not artifact_id.strip()
            or source_uri != f"data-analysis://artifact/{artifact_id}"
            or not _valid_sha256(source_sha)
            or not isinstance(file_name, str) or not file_name.strip()
            or "/" in file_name or "\\" in file_name
            or not isinstance(item.get("artifact_schema_version"), str)
            or not item.get("artifact_schema_version", "").strip()
            or item.get("custody_class") != "original_as_received"
            or item.get("custody") != "data_analysis_artifact_registry_record"
            or not isinstance(item.get("size_bytes"), int)
            or isinstance(item.get("size_bytes"), bool)
            or item.get("size_bytes") <= 0
            or item.get("source_class") not in {
                "instrument_raw", "instrument_export", "author_processed",
                "computational_output", "ml_output", "published_dataset",
                "literature_document", "manuscript_asset", "other", "unknown",
            }
            or item.get("artifact_parse_status") not in _SECONDARY_ARTIFACT_PARSE_STATUSES
            or item.get("artifact_quality_status") not in _SECONDARY_ARTIFACT_QUALITY_STATUSES
            or item.get("artifact_analysis_eligibility") not in _SECONDARY_ARTIFACT_ELIGIBILITY_STATUSES
            or item.get("artifact_use_status") not in _SECONDARY_ARTIFACT_USE_STATUSES
        ):
            continue
        verified.append(item)
    return verified


def _valid_evidence_ref(ref: Mapping[str, Any]) -> bool:
    evidence_id = ref.get("evidence_id")
    source_type = ref.get("source_type")
    source_uri = ref.get("source_uri")
    source_sha = ref.get("source_sha256")
    locator = ref.get("locator")
    if (
        not isinstance(evidence_id, str) or not evidence_id.strip()
        or source_type not in {"owner_intake", "document"}
        or not isinstance(source_uri, str) or not source_uri.strip()
        or not _valid_sha256(source_sha)
        or not isinstance(locator, Mapping)
        or not isinstance(locator.get("kind"), str) or not locator.get("kind", "").strip()
        or not isinstance(locator.get("value"), (str, int))
        or isinstance(locator.get("value"), bool)
        or not str(locator.get("value")).strip()
    ):
        return False
    try:
        from .contracts import validate_object
        validate_object(dict(ref), "EvidenceRef")
    except Exception:
        return False
    return True


def _same_project_run(
    planning_input: Mapping[str, Any],
    semantic_context: Mapping[str, Any],
) -> tuple[bool, str | None]:
    """Require the planning input, Inventory, and Selection context to bind one Run."""
    project = planning_input.get("project")
    project = project if isinstance(project, Mapping) else {}
    provenance = planning_input.get("provenance")
    provenance = provenance if isinstance(provenance, Mapping) else {}
    inventory = semantic_context.get("structure_inventory")
    inventory = inventory if isinstance(inventory, Mapping) else {}
    inventory_provenance = inventory.get("provenance")
    inventory_provenance = inventory_provenance if isinstance(inventory_provenance, Mapping) else {}

    # The production semantic context intentionally contains only the
    # validated Inventory/Selection and Profile; Project ID/Run ID live on
    # those retained records and the Task 1 planning input. Treat optional
    # context-level IDs as corroboration, never as required duplicate fields.
    identities = (project.get("project_id"), inventory.get("project_id"))
    run_ids = (project.get("project_run_id"), inventory.get("project_run_id"))
    optional_context_identity = semantic_context.get("project_id")
    optional_context_run = semantic_context.get("project_run_id")
    manifest_shas = (
        provenance.get("manifest_sha256"),
        inventory_provenance.get("manifest_sha256"),
    )
    optional_project_manifest_sha = project.get("manifest_sha256")
    if (
        not all(isinstance(value, str) and value.strip() for value in identities)
        or len(set(identities)) != 1
        or not all(isinstance(value, str) and value.strip() for value in run_ids)
        or len(set(run_ids)) != 1
        or (
            optional_context_identity is not None
            and optional_context_identity != identities[0]
        )
        or (
            optional_context_run is not None
            and optional_context_run != run_ids[0]
        )
        or not all(_valid_sha256(value) for value in manifest_shas)
        or manifest_shas[0].lower() != manifest_shas[1].lower()
        or (
            optional_project_manifest_sha is not None
            and (
                not _valid_sha256(optional_project_manifest_sha)
                or optional_project_manifest_sha.lower() != manifest_shas[0].lower()
            )
        )
    ):
        return False, (
            "Planning input, Structure Inventory, and Selection are not bound to the same "
            "Project ID, Project Run ID, and Manifest SHA-256."
        )

    selection = semantic_context.get("structure_selection")
    if not isinstance(selection, Mapping):
        return False, "A validated same-Run Structure Selection is required."
    if (
        selection.get("project_id") != inventory.get("project_id")
        or selection.get("project_run_id") != inventory.get("project_run_id")
        or str(selection.get("manifest_sha256") or "").lower()
        != str(inventory_provenance.get("manifest_sha256") or "").lower()
        or selection.get("inventory_sha256") != inventory.get("inventory_sha256")
    ):
        return False, "Structure Selection is not bound to this Project Run and Inventory."

    primary_type = provenance.get("source_type")
    inventory_type = inventory_provenance.get("source_type")
    primary_sha = provenance.get("source_document_sha256")
    inventory_sha = inventory_provenance.get("source_document_sha256")
    if (
        primary_type != inventory_type
        or not _valid_sha256(primary_sha)
        or not _valid_sha256(inventory_sha)
        or primary_sha.lower() != inventory_sha.lower()
    ):
        return False, "Planning input and Structure Inventory primary-source identities do not match."
    return True, None


def _claims_for_target(
    planning_input: Mapping[str, Any],
    target: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    evidence_by_id = _evidence_index(planning_input)
    target_ids = target.get("source_evidence_ids")
    target_refs = target.get("source_evidence_refs")
    if not isinstance(target_ids, list) or not isinstance(target_refs, list):
        return [], evidence_by_id
    if (
        any(not isinstance(item, str) or not item for item in target_ids)
        or len(target_ids) != len(set(target_ids))
    ):
        return [], evidence_by_id

    target_refs_by_id: dict[str, dict[str, Any]] = {}
    for item in target_refs:
        if not isinstance(item, Mapping):
            return [], evidence_by_id
        evidence_id = item.get("evidence_id")
        if (
            not isinstance(evidence_id, str) or not evidence_id
            or evidence_id in target_refs_by_id
        ):
            return [], evidence_by_id
        target_refs_by_id[evidence_id] = deepcopy(dict(item))
    if set(target_ids) != set(target_refs_by_id):
        return [], evidence_by_id

    verified_sources = _verified_evidence_sources(planning_input)
    verified_target_refs: dict[str, dict[str, Any]] = {}
    for evidence_id, target_ref in target_refs_by_id.items():
        current_ref = evidence_by_id.get(evidence_id)
        if (
            not isinstance(current_ref, Mapping)
            or dict(current_ref) != target_ref
            or not _valid_evidence_ref(current_ref)
        ):
            continue
        matching_sources = [
            source for source in verified_sources
            if source.get("source_type") == current_ref.get("source_type")
            and source.get("source_uri") == current_ref.get("source_uri")
            and isinstance(source.get("source_sha256"), str)
            and source.get("source_sha256").lower() == current_ref.get("source_sha256").lower()
        ]
        # No source_id exists in the public EvidenceRef schema; its complete
        # type/URI/SHA identity must resolve to exactly one current-Run custody row.
        if len(matching_sources) == 1:
            verified_target_refs[evidence_id] = deepcopy(dict(current_ref))

    claims = []
    source_provenance = planning_input.get("provenance")
    source_provenance = source_provenance if isinstance(source_provenance, Mapping) else {}
    project_provenance = planning_input.get("project")
    project_provenance = project_provenance if isinstance(project_provenance, Mapping) else {}
    expected_source_type = str(
        source_provenance.get("source_type")
        or project_provenance.get("source_type")
        or "document"
    )
    for row in _record_claims(planning_input):
        if row["status"] not in _CONFIRMED:
            # An explicit TOML field is source evidence for a draft candidate
            # pool even before it becomes a confirmed scientific decision.
            # It remains UNAPPROVED and is never promoted to a DecisionRecord.
            is_unconfirmed_owner_literal = (
                row["status"] in _INTAKE_LITERAL_STATUSES
                and expected_source_type == "owner_intake"
            )
            if not is_unconfirmed_owner_literal:
                continue
        if isinstance(row.get("raw_claim"), Mapping):
            record_ids = row["record"].get("evidence_ids")
            raw_ids = row["raw_claim"].get("evidence_ids")
            if isinstance(record_ids, list) and isinstance(raw_ids, list):
                if (
                    len(record_ids) != len(set(record_ids))
                    or len(raw_ids) != len(set(raw_ids))
                    or set(record_ids) != set(raw_ids)
                ):
                    continue
        if not _is_cluster_path(row["field_path"], row["source_manifest_path"]):
            continue
        evidence_ids = row["evidence_ids"]
        scoped_ids = [
            evidence_id for evidence_id in evidence_ids
            if evidence_id in verified_target_refs and evidence_id in evidence_by_id
        ]
        if len(scoped_ids) != 1:
            continue
        evidence = evidence_by_id[scoped_ids[0]]
        row["tokens"] = _path_tokens(row["field_path"]) or _path_tokens(row["source_manifest_path"])
        row["evidence_ref"] = deepcopy(evidence)
        row["evidence_id"] = scoped_ids[0]
        claims.append(row)
    return claims, evidence_by_id

def build_finite_cluster_planning_context(
    planning_input: Mapping[str, Any],
    semantic_context: Mapping[str, Any],
    *,
    limits: Mapping[str, Any] | None = None,
    lattice_project_references: list[Mapping[str, Any]] | None = None,
    cod_lattice_records: list[Any] | None = None,
    cod_cache_dir: str | None = None,
    include_ase_reference_state: bool = True,
) -> dict[str, Any]:
    """Build an unselected, source-bound geometry candidate-set handoff."""
    target, target_blockers = _selected_target(semantic_context)
    if target is None:
        return {
            "status": "PENDING_SELECTED_TARGET",
            "composition_record": None,
            "candidate_set": None,
            "handoff": build_planning_handoff({}, None),
            "blockers": target_blockers,
            "scientific_approval": False,
        }

    same_run, run_blocker = _same_project_run(planning_input, semantic_context)
    if not same_run:
        return {
            "status": "PENDING_SELECTED_TARGET",
            "composition_record": None,
            "candidate_set": None,
            "handoff": build_planning_handoff({}, None),
            "blockers": [run_blocker or "Planning input is not bound to the selected Project Run."],
            "scientific_approval": False,
        }

    scoped_claims, evidence_by_id = _claims_for_target(planning_input, target)
    formula_rows = [
        row for row in scoped_claims
        if _leaf_is(row["tokens"], _FORMULA_LEAVES)
        and isinstance(row["value"], str)
    ]
    shape_rows = [
        row for row in scoped_claims
        if _leaf_is(row["tokens"], _SHAPE_LEAVES)
        and isinstance(row["value"], str)
    ]
    lattice_structure_rows = [
        row for row in scoped_claims
        if _leaf_is(row["tokens"], _LATTICE_STRUCTURE_LEAVES)
        and isinstance(row["value"], str)
    ]
    lattice_phase_rows = [
        row for row in scoped_claims
        if _leaf_is(row["tokens"], _LATTICE_PHASE_LEAVES)
        and isinstance(row["value"], str)
    ]
    temperature_rows = [
        row for row in scoped_claims
        if _leaf_is(row["tokens"], _TEMPERATURE_LEAVES)
        and isinstance(row["value"], (int, float))
        and not isinstance(row["value"], bool)
    ]

    composition_record: dict[str, Any] | None = None
    blockers: list[str] = []
    if len(formula_rows) == 1:
        row = formula_rows[0]
        composition_record = parse_source_formula_claim({
            "formula": row["value"],
            "scope": "cluster",
            "evidence_ref": row["evidence_ref"],
            "source_field": str(row["field_path"] or "cluster_formula"),
        })
        if composition_record.get("status") != "PARSED":
            blockers.append(
                f"Source-backed cluster formula is {composition_record.get('status')}: "
                f"{composition_record.get('reason') or composition_record.get('code')}"
            )
    elif not formula_rows:
        blockers.append("No explicit, selected-target-scoped cluster formula claim with one valid EvidenceRef was found.")
    else:
        blockers.append("Multiple confirmed cluster formula claims are in scope; no formula was selected.")

    shape_constraint = None
    if len(shape_rows) == 1:
        row = shape_rows[0]
        shape_constraint = {
            "value": row["value"],
            "evidence_ref": row["evidence_ref"],
        }
    elif len(shape_rows) > 1:
        blockers.append("Multiple confirmed cluster shape claims are in scope; the candidate engine will retain the unconstrained geometry set.")

    lattice_reference_result: dict[str, Any] | None = None
    lattice_reference_input: dict[str, Any] | None = None
    lattice_blockers: list[str] = []
    if composition_record and composition_record.get("status") == "PARSED" and composition_record.get("element"):
        try:
            from .structure_sources import (
                LatticeReferenceRequest,
                resolve_lattice_reference,
                validate_lattice_reference_result,
            )

            if len(lattice_structure_rows) > 1 or len(lattice_phase_rows) > 1 or len(temperature_rows) > 1:
                lattice_blockers.append(
                    "Multiple explicit lattice context claims are in scope; the lattice resolver was not given a guessed phase or structure."
                )
            else:
                crystal_structure = lattice_structure_rows[0]["value"] if lattice_structure_rows else None
                phase = lattice_phase_rows[0]["value"] if lattice_phase_rows else None
                temperature = temperature_rows[0]["value"] if temperature_rows else None
                shape_value = shape_rows[0]["value"].strip().casefold() if len(shape_rows) == 1 else None
                constructor_by_shape = {
                    "octahedron": "ase.cluster.Octahedron",
                    "octahedral": "ase.cluster.Octahedron",
                    "cuboctahedron": "ase.cluster.Octahedron",
                    "truncated_octahedron": "ase.cluster.Octahedron",
                    "regular_truncated_octahedron": "ase.cluster.Octahedron",
                    "regular_octahedron": "ase.cluster.Octahedron",
                    "wulff": "ase.cluster.wulff.wulff_construction",
                    "icosahedron": "ase.cluster.Icosahedron",
                    "icosahedral": "ase.cluster.Icosahedron",
                    "decahedron": "ase.cluster.Decahedron",
                    "decahedral": "ase.cluster.Decahedron",
                }
                request = LatticeReferenceRequest(
                    element=str(composition_record["element"]),
                    crystal_structure=crystal_structure,
                    phase=phase,
                    temperature_kelvin=float(temperature) if temperature is not None else None,
                    target_constructor=constructor_by_shape.get(shape_value) if shape_value else None,
                    requires_single_lattice=True,
                )
                lattice_reference_result = resolve_lattice_reference(
                    request,
                    project_references=lattice_project_references or (),
                    cod_records=cod_lattice_records or (),
                    cod_cache_dir=cod_cache_dir,
                    include_ase_reference_state=include_ase_reference_state,
                )
                validate_lattice_reference_result(lattice_reference_result)
                selected = lattice_reference_result.get("selected_reference")
                if lattice_reference_result.get("status") == "RESOLVED" and isinstance(selected, Mapping):
                    source = selected.get("source") if isinstance(selected.get("source"), Mapping) else {}
                    source_sha = str(source.get("source_sha256") or "").lower()
                    source_uri = source.get("source_uri")
                    record_id = str(source.get("record_id") or "")
                    raw_evidence = source.get("evidence_ref")
                    evidence = deepcopy(dict(raw_evidence)) if isinstance(raw_evidence, Mapping) else {}
                    locator = evidence.get("locator")
                    if not isinstance(locator, Mapping) or not locator.get("kind") or locator.get("value") in (None, ""):
                        locator = {"kind": "record", "value": record_id} if record_id else None
                    evidence_id = (
                        str(evidence.get("evidence_id") or "")
                        or ("lattice-reference-" + str(selected.get("candidate_id") or "")[:24])
                    )
                    if (
                        len(source_sha) == 64
                        and source_uri
                        and record_id
                        and isinstance(locator, Mapping)
                        and locator.get("kind") == "record"
                        and locator.get("value") == record_id
                        and selected.get("lattice_constant_angstrom") is not None
                    ):
                        lattice_reference_input = {
                            "value_angstrom": float(selected["lattice_constant_angstrom"]),
                            "evidence_ref": {
                                "evidence_id": evidence_id,
                                "source_type": evidence.get("source_type") or (
                                    "software_registry"
                                    if selected.get("source_type") == "ASE_REFERENCE_STATE_DEFAULT"
                                    else "database"
                                ),
                                "source_uri": evidence.get("source_uri") or source_uri,
                                "source_sha256": source_sha,
                                "locator": {"kind": "record", "value": record_id},
                                "scope": "Resolved finite-cluster element lattice reference",
                            },
                        }
                    else:
                        lattice_blockers.append(
                            "Resolved lattice reference is missing a grounded source URI/SHA, record identifier, or cubic scalar; no numeric lattice value was forwarded."
                        )
                else:
                    lattice_blockers.extend(lattice_reference_result.get("pending_reasons") or [
                        "Lattice reference is ambiguous or pending; geometry candidates remain count-only."
                    ])
        except (ImportError, TypeError, ValueError, RuntimeError) as exc:
            lattice_blockers.append(
                f"Lattice reference resolver is unavailable or rejected the explicit context: {type(exc).__name__}: {exc}"
            )

    engine_result: dict[str, Any] = {
        "status": "PENDING_SOURCE_COMPOSITION",
        "candidate_set": None,
        "errors": list(blockers),
    }
    if composition_record and composition_record.get("status") == "PARSED":
        try:
            engine_result = enumerate_ase_cluster_candidates(
                composition_record,
                shape_constraint=shape_constraint,
                limits=limits,
                lattice_reference=lattice_reference_input,
            )
        except (ImportError, TypeError, ValueError, RuntimeError) as exc:
            engine_result = {
                "status": "CANDIDATE_ENUMERATION_UNAVAILABLE",
                "candidate_set": None,
                "errors": [f"{type(exc).__name__}: {exc}"],
            }

    candidate_set = engine_result.get("candidate_set")
    handoff = build_planning_handoff(composition_record or {}, candidate_set)
    return {
        "status": str(engine_result.get("status") or "PENDING"),
        "composition_record": deepcopy(composition_record),
        "candidate_set": deepcopy(candidate_set) if isinstance(candidate_set, Mapping) else None,
        "handoff": handoff,
        "blockers": blockers + lattice_blockers + list(engine_result.get("errors") or []),
        "lattice_reference_result": deepcopy(lattice_reference_result),
        "lattice_reference_input": deepcopy(lattice_reference_input),
        "selected_target_id": target["target_id"],
        "project_id": semantic_context.get("project_id") or semantic_context.get("project", {}).get("project_id"),
        "project_run_id": semantic_context.get("project_run_id") or semantic_context.get("project", {}).get("project_run_id"),
        "scientific_approval": False,
        "candidate_selection": "NOT_SELECTED",
    }


def apply_finite_cluster_component_plan_handoff(
    component_plan: Mapping[str, Any],
    handoff: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply strict formula evidence to ComponentPlan without touching topology space."""
    from .semantic_component_plan import validate_component_plan

    plan = deepcopy(dict(component_plan))
    patch = handoff.get("component_plan_patch")
    if not isinstance(patch, Mapping):
        return plan

    patch_facts = patch.get("source_facts") if isinstance(patch.get("source_facts"), list) else []
    for fact in patch_facts:
        if not isinstance(fact, Mapping) or fact.get("field_path") != "composition":
            continue
        value = fact.get("value")
        existing = plan.get("composition")
        if existing is not None and existing != value:
            plan.setdefault("uncertainty_slots", []).append({
                "field_path": "composition",
                "status": "CONFLICTING",
                "reason": "Inventory composition conflicts with the strict, source-scoped finite-cluster formula; neither value was selected.",
                "evidence_ids": list(fact.get("evidence_ids") or []),
                "required_to_proceed": True,
            })
            plan["status"] = "BLOCKED"
            continue
        plan["composition"] = deepcopy(value)
        facts = plan.setdefault("source_facts", [])
        if not any(
            isinstance(item, Mapping) and item.get("field_path") == "composition"
            and item.get("value") == value
            and set(item.get("evidence_ids") or []) == set(fact.get("evidence_ids") or [])
            for item in facts
        ):
            facts.append(deepcopy(dict(fact)))

    for source in patch.get("parameter_sources", []):
        if not isinstance(source, Mapping):
            continue
        if not any(
            isinstance(item, Mapping)
            and item.get("parameter_path") == source.get("parameter_path")
            and item.get("source_kind") == "EVIDENCE_REF"
            and item.get("source_ref") == source.get("source_ref")
            and item.get("value_sha256") == source.get("value_sha256")
            for item in plan.setdefault("parameter_sources", [])
        ):
            plan["parameter_sources"].append(deepcopy(dict(source)))

    for slot in patch.get("uncertainty_slots", []):
        if not isinstance(slot, Mapping):
            continue
        if not any(
            isinstance(item, Mapping)
            and item.get("field_path") == slot.get("field_path")
            and item.get("reason") == slot.get("reason")
            for item in plan.setdefault("uncertainty_slots", [])
        ):
            plan["uncertainty_slots"].append(deepcopy(dict(slot)))

    if any(
        isinstance(item, Mapping) and item.get("required_to_proceed")
        for item in plan.get("uncertainty_slots", [])
    ):
        plan["status"] = "BLOCKED"
    else:
        plan["status"] = "PLANNED_UNAPPROVED"
    plan["plan_sha256"] = canonical_sha256({
        key: value for key, value in plan.items() if key != "plan_sha256"
    })
    validate_component_plan(plan)
    return plan


__all__ = [
    "build_finite_cluster_planning_context",
    "apply_finite_cluster_component_plan_handoff",
]
