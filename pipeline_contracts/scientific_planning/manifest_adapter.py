"""Lossless, fail-closed adapter from a frozen Project Manifest to planning input.

This module normalizes existing Manifest records only. It does not infer chemistry,
select model structures, promote unconfirmed claims, or create a second evidence store.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import re
from typing import Any

SCHEMA_VERSION = "manifest-planning-input/v1"
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

# Exact goal labels only: ordinary prose/headings are never reinterpreted as goals.
_GOAL_FIELDS = {
    "aim", "goal", "objective", "purpose", "research_goal",
    "research_objective", "scientific_goal", "scientific_objective",
    "research_question", "target_conclusion",
}
_SYSTEM_FIELDS = {"system", "system_id", "catalyst", "model_id"}
_METHOD_TERMS = (
    "engine", "code", "cp2k", "functional", "exchange_correlation", "xc",
    "dispersion", "cutoff", "added_mos", "basis", "pseudopotential",
    "periodicity", "poisson", "cell", "smearing", "temperature", "eps_scf",
    "scf", "hessian", "force_threshold", "vibrat", "frequency", "thermo",
    "ase", "mace", "solvation", "dielectric", "sccs", "che",
    "optimization", "optimisation", "multipole", "spin", "potential",
    "displacement", "frozen_support",
)
_MODEL_TERMS = (
    "formula", "composition", "atom_count", "number_of_atoms", "charge",
    "multiplicity", "spin", "motif", "geometry", "coordination",
    "valence_electrons", "cluster_atom_count", "cluster_formula",
    "support_atom_count", "complete_atom_count", "support_motif",
    "complete_formula", "donor", "bond", "topology", "structure",
)
_TASK_COUNT_TERMS = ("count", "number", "total", "candidate", "orientation", "structure_count")
_CONSTRAINT_TERMS = ("constraint", "prohibited", "forbidden", "must_not", "excluded")

_KNOWN_MANIFEST_KEYS = {
    "schema_version", "project", "sections", "systems", "models", "method",
    "tasks", "task_count_claims", "dependencies", "input_outputs", "resources",
    "scientific_constraints", "claims", "unresolved_definitions",
    "unresolved_structured_fields", "field_provenance", "profile_overlay",
    "profile_field_provenance", "profile_reconciliation", "evidence",
    "diagnostics", "compilation_status", "source_document", "confirmations",
    "intake_source", "intake_decision_records", "confirmed_resolutions",
    "project_decision_records", "wp1_plan",
}


def _nonempty_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _sha256(value: Any, name: str, *, required: bool) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        if required:
            raise ValueError(f"{name} must be a 64-character SHA-256 hex digest")
        return None
    return value.lower()


def _ids(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value:
        if isinstance(item, str) and item and item not in result:
            result.append(item)
    return result


def _claim_evidence_ids(claim: Mapping[str, Any]) -> list[str]:
    values = _ids(claim.get("evidence_ids"))
    if values:
        return values
    evidence_id = claim.get("evidence_id")
    return [evidence_id] if isinstance(evidence_id, str) and evidence_id else []


def _locator(evidence: Mapping[str, Any]) -> dict[str, str] | None:
    """Build an existing-schema locator only from explicit Manifest source fields."""
    source = evidence.get("source")
    source = source if isinstance(source, Mapping) else {}
    part = source.get("part")
    part_text = part.strip() if isinstance(part, str) and part.strip() else None

    paragraph = source.get("paragraph")
    if isinstance(paragraph, int) and not isinstance(paragraph, bool) and paragraph > 0:
        prefix = f"{part_text}#" if part_text else ""
        return {"kind": "paragraph", "value": f"{prefix}paragraph={paragraph}"}

    table = source.get("table")
    if isinstance(table, int) and not isinstance(table, bool) and table > 0:
        pieces = [f"table={table}"]
        for key in ("row", "column"):
            number = source.get(key)
            if isinstance(number, int) and not isinstance(number, bool) and number > 0:
                pieces.append(f"{key}={number}")
        prefix = f"{part_text}#" if part_text else ""
        return {"kind": "table", "value": prefix + ";".join(pieces)}

    # Owner Intake TOML already publishes a stable record locator containing
    # both source line and field path (e.g. "line=12;field=systems.Cu-20.cluster.formula").
    record_value = source.get("record", evidence.get("record"))
    if isinstance(record_value, (str, int)) and not isinstance(record_value, bool) and str(record_value).strip():
        return {"kind": "record", "value": str(record_value).strip()}

    # Preserve the explicit TOML field/line pair when a producer has not emitted
    # the combined record locator.
    field_path = (
        source.get("field_path") or source.get("field")
        or evidence.get("field_path") or evidence.get("field")
    )
    line = source.get("line", evidence.get("line"))
    if isinstance(field_path, str) and field_path.strip():
        value = field_path.strip()
        if isinstance(line, int) and not isinstance(line, bool) and line > 0:
            value = f"{value}@line={line}"
        return {"kind": "field", "value": value}

    for key in ("line", "page", "section", "figure", "uri", "fixture"):
        value = source.get(key, evidence.get(key))
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return {"kind": key, "value": str(value).strip()}

    file_value = source.get("file") or source.get("file_name")
    if isinstance(file_value, str) and file_value.strip():
        return {"kind": "file", "value": file_value.strip()}
    return None


def _build_evidence_refs(
    manifest: Mapping[str, Any],
    source_type: str,
    source_sha256: str | None,
) -> tuple[list[dict], dict[str, dict], list[dict]]:
    """Build EvidenceRefs using the actual source kind and exact source bytes."""
    refs: list[dict] = []
    refs_by_id: dict[str, dict] = {}
    ambiguous_ids: set[str] = set()
    unresolved: list[dict] = []
    raw_evidence = manifest.get("evidence")
    evidence_items = raw_evidence if isinstance(raw_evidence, list) else []
    intake_source = manifest.get("intake_source")
    intake_source = intake_source if isinstance(intake_source, Mapping) else {}
    source_document = manifest.get("source_document")
    source_document = source_document if isinstance(source_document, Mapping) else {}
    source_uri = (
        intake_source.get("file_name") if source_type == "owner_intake"
        else source_document.get("file_name")
    )
    source_uri = source_uri if isinstance(source_uri, str) and source_uri.strip() else None

    for index, raw in enumerate(evidence_items):
        path = f"evidence[{index}]"
        if not isinstance(raw, Mapping):
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(raw),
                "reason": "Evidence entry is not a mapping; no schema-valid EvidenceRef can be constructed.",
                "evidence_ids": [],
            })
            continue
        evidence_id = raw.get("evidence_id")
        if not isinstance(evidence_id, str) or not evidence_id:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": "Evidence entry has no explicit evidence_id.",
                "evidence_ids": [],
            })
            continue
        if evidence_id in ambiguous_ids:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": "Evidence ID is ambiguous because duplicate entries had conflicting locators.",
                "evidence_ids": [evidence_id],
            })
            continue
        if source_sha256 is None:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": f"{'Frozen DOCX SHA-256' if source_type == 'document' else 'Owner Intake TOML SHA-256'} is missing or invalid; EvidenceRef source_sha256 cannot be asserted.",
                "evidence_ids": [evidence_id],
            })
            continue
        declared_type = raw.get("source_type")
        if declared_type is not None and declared_type != source_type:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": "Evidence source_type does not match the Manifest's retained source document.",
                "evidence_ids": [evidence_id],
            })
            continue
        declared_sha = raw.get("source_sha256")
        if declared_sha is not None and str(declared_sha).lower() != source_sha256.lower():
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": "Evidence source SHA-256 does not match the retained source bytes.",
                "evidence_ids": [evidence_id],
            })
            continue
        locator = _locator(raw)
        if locator is None:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(raw)),
                "reason": ("No verifiable DOCX paragraph/table or explicit locator is present; no locator was fabricated." if source_type == "document" else "No verifiable Owner Intake TOML field locator is present; no locator was fabricated."),
                "evidence_ids": [evidence_id],
            })
            continue

        ref = {
            "evidence_id": evidence_id,
            "source_type": source_type,
            "source_sha256": source_sha256.lower(),
            "locator": locator,
        }
        if source_uri:
            ref["source_uri"] = source_uri
        block_kind = raw.get("block_kind")
        if isinstance(block_kind, str) and block_kind:
            ref["scope"] = (
                "Owner TOML Intake field" if source_type == "owner_intake"
                else "Frozen DOCX source block"
            )
            ref["notes"] = f"Manifest evidence block kind: {block_kind}"
        existing = refs_by_id.get(evidence_id)
        if existing is not None:
            if existing != ref:
                refs_by_id.pop(evidence_id, None)
                refs[:] = [item for item in refs if item.get("evidence_id") != evidence_id]
                ambiguous_ids.add(evidence_id)
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(dict(raw)),
                    "reason": "Duplicate evidence_id has conflicting source locators; ambiguous EvidenceRef omitted.",
                    "evidence_ids": [evidence_id],
                })
            continue
        refs_by_id[evidence_id] = ref
        refs.append(ref)

    return refs, refs_by_id, unresolved

def _record(
    path: str,
    raw_value: Any,
    *,
    evidence_ids: list[str] | None,
    evidence_by_id: Mapping[str, Mapping[str, Any]],
    claim: Mapping[str, Any] | None = None,
    record_kind: str = "manifest_record",
) -> dict:
    ids = list(evidence_ids or [])
    locators = [
        {"evidence_id": evidence_id, "locator": deepcopy(evidence_by_id[evidence_id]["locator"])}
        for evidence_id in ids if evidence_id in evidence_by_id
    ]
    result = {
        "record_kind": record_kind,
        "source_manifest_path": path,
        "raw_value": deepcopy(raw_value),
        "claim_id": claim.get("claim_id") if claim is not None else None,
        "claim_status": claim.get("status") if claim is not None else None,
        "evidence_ids": ids,
        "docx_locators": locators,
    }
    if claim is not None:
        result["source_field"] = deepcopy(claim.get("field"))
        result["source_label"] = deepcopy(claim.get("label"))
        result["source_context"] = deepcopy(claim.get("context"))
        result["raw_claim"] = deepcopy(dict(claim))
    return result


def _claim_key(claim: Mapping[str, Any]) -> tuple:
    return (
        str(claim.get("field") or ""),
        tuple(_claim_evidence_ids(claim)),
        repr(claim.get("value")),
        str(claim.get("claim_id") or ""),
    )


def _field_category(field: Any) -> str | None:
    if not isinstance(field, str) or not field.strip():
        return None
    raw = field.strip().replace("-", "_")
    parts = [part.casefold() for part in raw.split(".") if part]
    if len(parts) > 1:
        root = parts[0]
        leaf = parts[-1]
        if root == "tasks":
            return "task_intents"
        if root == "method":
            return "method_requirements"
        if root == "scientific_scope":
            return "scientific_constraints"
        if root == "topology_requirements" or root == "model_recipe":
            return "model_requirements"
        if root == "systems":
            return "systems" if leaf in _SYSTEM_FIELDS else "model_requirements"
        if root == "project":
            if leaf in _GOAL_FIELDS:
                return "scientific_goals"
            if leaf in {"scientific_role", "model_type", "model_family"}:
                return "model_requirements"
            if leaf in _MODEL_TERMS:
                return "model_requirements"
    key = re.sub(
        r"_+", "_",
        re.sub(r"[^a-z0-9_]+", "", raw.casefold().replace(" ", "_")),
    ).strip("_")
    if key in _GOAL_FIELDS:
        return "scientific_goals"
    if key in _SYSTEM_FIELDS:
        return "systems"
    if any(term in key for term in _METHOD_TERMS):
        return "method_requirements"
    if any(term in key for term in _MODEL_TERMS):
        return "model_requirements"
    if any(term in key for term in _TASK_COUNT_TERMS):
        return "task_intents"
    if any(term in key for term in _CONSTRAINT_TERMS):
        return "scientific_constraints"
    return None


def _append_missing_evidence(
    unresolved: list[dict], path: str, raw: Any, ids: list[str],
    evidence_by_id: Mapping[str, Mapping[str, Any]],
) -> None:
    missing = [evidence_id for evidence_id in ids if evidence_id not in evidence_by_id]
    if missing:
        unresolved.append({
            "source_manifest_path": path,
            "raw_value": deepcopy(raw),
            "reason": "Record references Evidence IDs that do not resolve to verifiable EvidenceRefs.",
            "evidence_ids": missing,
        })


def adapt_manifest_for_scientific_planning(
    manifest: Mapping[str, Any],
    *,
    project_id: str,
    project_run_id: str,
    manifest_sha256: str,
) -> dict:
    """Normalize a Frozen DOCX Manifest while preserving every source boundary.

    Claim statuses are copied verbatim. The adapter never treats the existence of
    a Claim, System, Work Package, or model-related field as scientific approval.
    """
    if not isinstance(manifest, Mapping):
        raise TypeError("manifest must be a Mapping")
    project_id = _nonempty_string(project_id, "project_id")
    project_run_id = _nonempty_string(project_run_id, "project_run_id")
    manifest_sha256 = _sha256(manifest_sha256, "manifest_sha256", required=True)

    manifest_project = manifest.get("project")
    manifest_project = manifest_project if isinstance(manifest_project, Mapping) else {}
    manifest_project_id = manifest_project.get("project_id")
    if isinstance(manifest_project_id, str) and manifest_project_id and manifest_project_id != project_id:
        raise ValueError("project_id does not match manifest.project.project_id")

    source_document = manifest.get("source_document")
    source_document = source_document if isinstance(source_document, Mapping) else {}
    intake_source = manifest.get("intake_source")
    intake_source = intake_source if isinstance(intake_source, Mapping) else {}
    source_type = (
        str(intake_source.get("source_type") or "owner_intake")
        if intake_source else "document"
    )
    source_sha256 = _sha256(
        intake_source.get("sha256") if intake_source else source_document.get("sha256"),
        "intake_source.sha256" if intake_source else "source_document.sha256",
        required=False,
    )
    if source_type == "owner_intake" and not intake_source:
        raise ValueError("owner_intake source_type requires a retained intake_source record")
    if source_type not in {"document", "owner_intake"}:
        raise ValueError(f"unsupported retained Manifest source_type: {source_type}")
    frozen_docx_sha256 = source_sha256 if source_type == "document" else None
    evidence_refs, evidence_by_id, unresolved = _build_evidence_refs(
        manifest, source_type, source_sha256
    )

    groups: dict[str, list[dict]] = {
        "scientific_goals": [],
        "systems": [],
        "task_intents": [],
        "model_requirements": [],
        "scientific_constraints": [],
        "method_requirements": [],
    }

    # Preserve Manifest structured grouping records as explicitly labelled summaries.
    group_keys = (
        ("systems", "systems", "system_summary"),
        ("models", "model_requirements", "model_summary"),
        ("tasks", "task_intents", "source_work_package"),
    )
    for source_key, category, record_kind in group_keys:
        raw_items = manifest.get(source_key)
        if not isinstance(raw_items, list):
            continue
        for index, raw in enumerate(raw_items):
            path = f"{source_key}[{index}]"
            if not isinstance(raw, Mapping):
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(raw),
                    "reason": f"{source_key} entry is not a mapping.",
                    "evidence_ids": [],
                })
                continue
            ids = _ids(raw.get("evidence_ids"))
            groups[category].append(_record(
                path, raw, evidence_ids=ids, evidence_by_id=evidence_by_id,
                record_kind=record_kind,
            ))
            _append_missing_evidence(unresolved, path, raw, ids, evidence_by_id)

    # A field-level Claim is routed only by its explicit Manifest field label.
    # Its status/value/path/context are copied verbatim and are never upgraded.
    mapped_method_claim_keys: set[tuple] = set()
    claims = manifest.get("claims")
    claims = claims if isinstance(claims, list) else []
    for index, claim in enumerate(claims):
        path = f"claims[{index}]"
        if not isinstance(claim, Mapping):
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(claim),
                "reason": "Claim entry is not a mapping.",
                "evidence_ids": [],
            })
            continue
        field_category = _field_category(claim.get("field"))
        ids = _claim_evidence_ids(claim)
        if field_category is None:
            unresolved.append({
                "source_manifest_path": path,
                "raw_value": deepcopy(dict(claim)),
                "reason": "Claim field has no explicit, lossless mapping to a planning input category.",
                "evidence_ids": ids,
            })
            continue
        groups[field_category].append(_record(
            path, claim.get("value"), evidence_ids=ids,
            evidence_by_id=evidence_by_id, claim=claim, record_kind="field_claim",
        ))
        if field_category == "method_requirements":
            mapped_method_claim_keys.add(_claim_key(claim))
        _append_missing_evidence(unresolved, path, claim, ids, evidence_by_id)

    # Owner Intake confirmations are separate owner-authored decisions, not
    # mutations of the original Claims. Map only explicit, evidence-bound
    # "confirmed" records into the Planner's existing claim-record contract.
    # The original Claim status remains verbatim (usually requires_confirmation).
    if source_type == "owner_intake":
        raw_decisions = manifest.get("intake_decision_records")
        if isinstance(raw_decisions, list):
            for index, raw in enumerate(raw_decisions):
                path = f"intake_decision_records[{index}]"
                if not isinstance(raw, Mapping):
                    unresolved.append({
                        "source_manifest_path": path,
                        "raw_value": deepcopy(raw),
                        "reason": "Owner Intake decision record is not a mapping.",
                        "evidence_ids": [],
                    })
                    continue
                if str(raw.get("status") or "").strip().casefold() != "confirmed":
                    continue
                field_path = raw.get("decision")
                evidence_ids = _ids(raw.get("evidence_refs"))
                confirmed_by = raw.get("confirmed_by")
                rationale = raw.get("rationale")
                value_present = "value" in raw
                category = _field_category(field_path)
                valid_evidence = bool(evidence_ids) and all(
                    evidence_id in evidence_by_id
                    and evidence_by_id[evidence_id].get("source_type") == "owner_intake"
                    and evidence_by_id[evidence_id].get("source_sha256") == source_sha256
                    for evidence_id in evidence_ids
                )
                if (
                    not isinstance(field_path, str) or not field_path.strip()
                    or category is None
                    or not value_present
                    or not isinstance(confirmed_by, str) or not confirmed_by.strip()
                    or not isinstance(rationale, str) or not rationale.strip()
                    or not valid_evidence
                ):
                    unresolved.append({
                        "source_manifest_path": path,
                        "raw_value": deepcopy(dict(raw)),
                        "reason": "Confirmed Owner Intake decision lacks a losslessly mapped field, explicit value, confirmer, rationale, or verifiable same-source EvidenceRefs; it was not passed to the Planner as confirmed.",
                        "evidence_ids": evidence_ids,
                    })
                    continue
                locators = [
                    {
                        "evidence_id": evidence_id,
                        "locator": deepcopy(evidence_by_id[evidence_id]["locator"]),
                    }
                    for evidence_id in evidence_ids
                ]
                groups[category].append({
                    "record_kind": "owner_decision_record",
                    "source_manifest_path": path,
                    "field_path": field_path,
                    "raw_value": deepcopy(raw.get("value")),
                    "claim_id": raw.get("decision_id"),
                    "claim_status": "confirmed",
                    "evidence_ids": evidence_ids,
                    "docx_locators": locators,
                    "source_field": field_path,
                    "source_context": {
                        "confirmed_by": confirmed_by,
                        "rationale": rationale,
                        "decision_id": raw.get("decision_id"),
                    },
                })

    # Preserve structured constraints and task-count entries in their categories.
    for source_key, category, record_kind in (
        ("scientific_constraints", "scientific_constraints", "constraint_record"),
        ("task_count_claims", "task_intents", "task_count_claim"),
    ):
        raw_items = manifest.get(source_key)
        if not isinstance(raw_items, list):
            continue
        for index, raw in enumerate(raw_items):
            path = f"{source_key}[{index}]"
            ids = _ids(raw.get("evidence_ids")) if isinstance(raw, Mapping) else []
            groups[category].append(_record(
                path, raw, evidence_ids=ids, evidence_by_id=evidence_by_id,
                record_kind=record_kind,
            ))
            _append_missing_evidence(unresolved, path, raw, ids, evidence_by_id)

    method = manifest.get("method")
    if isinstance(method, Mapping):
        for field, field_record in method.items():
            path = f"method.{field}"
            if isinstance(field_record, Mapping):
                nested_claims = field_record.get("claims")
                if isinstance(nested_claims, list) and nested_claims:
                    for index, claim in enumerate(nested_claims):
                        claim_path = f"{path}.claims[{index}]"
                        if not isinstance(claim, Mapping):
                            unresolved.append({
                                "source_manifest_path": claim_path,
                                "raw_value": deepcopy(claim),
                                "reason": "Method Claim entry is not a mapping.",
                                "evidence_ids": [],
                            })
                            continue
                        if _claim_key(claim) in mapped_method_claim_keys:
                            continue
                        ids = _claim_evidence_ids(claim)
                        groups["method_requirements"].append(_record(
                            claim_path, claim.get("value"), evidence_ids=ids,
                            evidence_by_id=evidence_by_id, claim=claim,
                            record_kind="method_claim",
                        ))
                        _append_missing_evidence(unresolved, claim_path, claim, ids, evidence_by_id)
                elif isinstance(field_record.get("values"), list):
                    values = field_record["values"]
                    ids = _ids(field_record.get("evidence_ids"))
                    for index, value in enumerate(values):
                        groups["method_requirements"].append(_record(
                            f"{path}.values[{index}]", value, evidence_ids=ids,
                            evidence_by_id=evidence_by_id, record_kind="method_value",
                        ))
                    _append_missing_evidence(unresolved, path, field_record, ids, evidence_by_id)
            else:
                groups["method_requirements"].append(_record(
                    path, field_record, evidence_ids=[], evidence_by_id=evidence_by_id,
                    record_kind="method_field",
                ))

    # Accept explicit goal keys from future Manifest versions; never derive goals
    # from general prose, titles or headings.
    for key in ("scientific_goals", "scientific_goal", "research_goal", "research_question"):
        if key not in manifest:
            continue
        raw = manifest[key]
        values = raw if isinstance(raw, list) else [raw]
        for index, value in enumerate(values):
            path = f"{key}[{index}]" if isinstance(raw, list) else key
            ids = _ids(value.get("evidence_ids")) if isinstance(value, Mapping) else []
            groups["scientific_goals"].append(_record(
                path, value, evidence_ids=ids, evidence_by_id=evidence_by_id,
                record_kind="explicit_goal_field",
            ))
            _append_missing_evidence(unresolved, path, value, ids, evidence_by_id)

    # Section headings remain source context, not asserted goals or executable tasks.
    source_context = []
    sections = manifest.get("sections")
    if isinstance(sections, list):
        for index, section in enumerate(sections):
            path = f"sections[{index}]"
            if isinstance(section, Mapping):
                evidence_id = section.get("evidence_id")
                ids = [evidence_id] if isinstance(evidence_id, str) and evidence_id else []
                source_context.append(_record(
                    path, section, evidence_ids=ids, evidence_by_id=evidence_by_id,
                    record_kind="source_section",
                ))
                _append_missing_evidence(unresolved, path, section, ids, evidence_by_id)
            else:
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(section),
                    "reason": "Section entry is not a mapping.",
                    "evidence_ids": [],
                })

    # These Manifest collections do not have a lossless slot in v1; retain them.
    for key in ("dependencies", "input_outputs", "resources"):
        raw = manifest.get(key)
        if raw not in (None, {}, []):
            unresolved.append({
                "source_manifest_path": key,
                "raw_value": deepcopy(raw),
                "reason": "Manifest section is preserved but has no direct field in manifest-planning-input/v1; downstream mapping is required.",
                "evidence_ids": [],
            })

    # Keep unresolved parser output and diagnostics available for explicit review.
    for key in ("unresolved_definitions", "unresolved_structured_fields", "diagnostics"):
        raw_items = manifest.get(key)
        if isinstance(raw_items, list):
            for index, raw in enumerate(raw_items):
                path = f"{key}[{index}]"
                ids = _ids(raw.get("evidence_ids")) if isinstance(raw, Mapping) else []
                unresolved.append({
                    "source_manifest_path": path,
                    "raw_value": deepcopy(raw),
                    "reason": f"Preserved from Manifest.{key}; requires downstream review and is not treated as a confirmed planning fact.",
                    "evidence_ids": ids,
                    "docx_locators": [
                        {"evidence_id": evidence_id, "locator": deepcopy(evidence_by_id[evidence_id]["locator"])}
                        for evidence_id in ids if evidence_id in evidence_by_id
                    ],
                })
                _append_missing_evidence(unresolved, path, raw, ids, evidence_by_id)

    # A Profile overlay is deliberately not confused with source-DOCX evidence.
    for key in ("profile_overlay", "profile_field_provenance", "profile_reconciliation"):
        raw = manifest.get(key)
        if raw not in (None, {}, []):
            unresolved.append({
                "source_manifest_path": key,
                "raw_value": deepcopy(raw),
                "reason": "Profile-derived data is not consumed as DOCX-derived scientific intent by this adapter; retained for explicit reconciliation.",
                "evidence_ids": [],
            })

    for key, raw in manifest.items():
        if key not in _KNOWN_MANIFEST_KEYS and key not in {
            "scientific_goals", "scientific_goal", "research_goal", "research_question"
        }:
            unresolved.append({
                "source_manifest_path": str(key),
                "raw_value": deepcopy(raw),
                "reason": "Unknown Manifest top-level field; retained without assigning scientific meaning.",
                "evidence_ids": [],
            })

    if not groups["scientific_goals"]:
        unresolved.append({
            "source_manifest_path": "claims",
            "raw_value": None,
            "reason": "No explicit goal/question Claim or Manifest field was available; goals were not inferred from headings or general prose.",
            "evidence_ids": [],
        })
    if not groups["task_intents"]:
        unresolved.append({
            "source_manifest_path": "tasks",
            "raw_value": deepcopy(manifest.get("tasks")),
            "reason": "No explicit work-package/task record was available in the Manifest.",
            "evidence_ids": [],
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "project": {
            "project_id": project_id,
            "project_run_id": project_run_id,
            "manifest_project_id": manifest_project_id,
        },
        "provenance": {
            "manifest_sha256": manifest_sha256,
            "frozen_docx_sha256": frozen_docx_sha256,
            "source_document_sha256": source_sha256,
            "source_type": source_type,
            "source_document": deepcopy(dict(source_document)),
            "intake_source": deepcopy(dict(intake_source)),
            "manifest_schema_version": deepcopy(manifest.get("schema_version")),
            "compilation_status": deepcopy(manifest.get("compilation_status")),
            "confirmations": deepcopy(manifest.get("confirmations")),
            "field_provenance": deepcopy(manifest.get("field_provenance")),
        },
        "scientific_goals": groups["scientific_goals"],
        "systems": groups["systems"],
        "task_intents": groups["task_intents"],
        "model_requirements": groups["model_requirements"],
        "scientific_constraints": groups["scientific_constraints"],
        "method_requirements": groups["method_requirements"],
        "evidence_refs": evidence_refs,
        "source_context": source_context,
        "owner_decision_records": {
            "intake": deepcopy(manifest.get("intake_decision_records", [])),
            "resolved": deepcopy(manifest.get("project_decision_records", [])),
        },
        "unresolved_or_unmapped": unresolved,
    }


__all__ = ["SCHEMA_VERSION", "adapt_manifest_for_scientific_planning"]
