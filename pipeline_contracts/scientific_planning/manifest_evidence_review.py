"""Read-only Manifest evidence review planning and Dossier handoff.

This module classifies existing source records and reuses the existing
ModelRecipe Planner. It does not create approvals, Dossiers, Artifacts,
CalculationPlans, Workflow Runs, or structures.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
import json
from pathlib import Path
import re
from typing import Any

from .bundle import canonical_sha256
from .contracts import validate_object
from .model_recipe_planner import plan_model_recipe_from_context


SCHEMA_VERSION = "manifest-evidence-review/v1"
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_CONFIRMED = {
    "CONFIRMED", "USER_CONFIRMED", "APPROVED", "SOURCE_CONFIRMED",
    "CONFIRMED_BY_USER", "USER_APPROVED",
}
_OWNER_APPROVAL_STATES = {
    "APPROVED", "OWNER_APPROVED", "APPROVED_BY_OWNER",
    "APPROVED_BY_USER", "USER_CONFIRMED",
}
_OWNER_FIELD_TOKENS = {
    "file", "filename", "source_document", "version", "budget",
    "baseline", "profile", "orientation_scope", "project_scope",
    "fragment_spin_count_resolution", "selected_fragment_spin_candidates",
    "isolated_fragment_spin_candidate_count",
}
_SCIENCE_FIELD_TOKENS = {
    "model", "model_type", "model_family", "geometry", "shape",
    "coordination", "topology", "connectivity", "bond", "spin",
    "multiplicity", "charge", "electronic_state", "composition",
    "termination", "adsorption", "site", "functional", "basis",
    "pseudopotential", "solvent", "cell", "lattice", "orientation",
    "method", "reaction_path",
}
_COLLECTIONS = (
    "claims", "unresolved_definitions", "unresolved_structured_fields",
    "systems", "models", "tasks", "scientific_constraints",
    "task_count_claims", "diagnostics",
)


def _plain(value: Any, path: str = "$") -> Any:
    """Copy JSON-compatible input and reject opaque runtime objects."""
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{path} contains a non-string mapping key")
            result[key] = _plain(item, f"{path}.{key}")
        return result
    if isinstance(value, (list, tuple)):
        return [_plain(item, f"{path}[{index}]") for index, item in enumerate(value)]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"{path} contains a non-JSON value: {type(value).__name__}")


def _sha256(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"{name} must be a 64-character SHA-256 hex digest")
    return value.lower()


def _ids(value: Any, one: Any = None) -> list[str]:
    values = value if isinstance(value, list) else []
    if not values and isinstance(one, str) and one:
        values = [one]
    result: list[str] = []
    for item in values:
        if isinstance(item, str) and item and item not in result:
            result.append(item)
    return result


# Paths that describe project/global source custody, method, profile or
# selection scope. They are never scoped out by a single-target selection.
_GLOBAL_EVIDENCE_REVIEW_PATHS = (
    "source_document", "intake_source", "evidence_sources", "project",
    "method", "profile", "scientific_goals", "task_intents",
    "scientific_constraints", "unresolved_or_unmapped", "model_targets",
    "configuration", "version", "manifest",
)


def _explicit_target_ids(value: Any) -> set[str]:
    """Collect explicit target identities from a record or review state."""
    result: set[str] = set()
    if not isinstance(value, Mapping):
        return result
    for key in ("target_id", "target_ids", "model_id", "system_id"):
        raw = value.get(key)
        if isinstance(raw, str) and raw.strip():
            result.add(raw.strip())
        elif isinstance(raw, (list, tuple)):
            result.update(
                item.strip() for item in raw
                if isinstance(item, str) and item.strip()
            )
    return result


def _target_evidence_owners(manifest: Mapping[str, Any]) -> dict[str, set[str]]:
    """Map each EvidenceRef ID to the explicit Manifest targets that own it."""
    owners: dict[str, set[str]] = {}
    rows = manifest.get("model_targets")
    if isinstance(rows, Mapping):
        rows = [rows]
    if not isinstance(rows, list):
        rows = []
    else:
        rows = list(rows)
    systems = manifest.get("systems")
    if isinstance(systems, list):
        for system in systems:
            if not isinstance(system, Mapping):
                continue
            if system.get("target_id") or system.get("model_id") or system.get("system_id"):
                rows.append(system)
            clusters = system.get("clusters")
            if isinstance(clusters, list):
                rows.extend(clusters)
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        target_ids = _explicit_target_ids(raw)
        if not target_ids:
            continue
        for evidence_id in _ids(raw.get("evidence_ids"), raw.get("evidence_id")):
            owners.setdefault(evidence_id, set()).update(target_ids)
    return owners


def _claim_target_owners(manifest: Mapping[str, Any]) -> dict[str, set[str]]:
    """Map claim_id to explicit target ownership declared in the Manifest."""
    owners: dict[str, set[str]] = {}
    claims = manifest.get("claims")
    if not isinstance(claims, list):
        return owners
    for raw in claims:
        if not isinstance(raw, Mapping):
            continue
        claim_id = str(raw.get("claim_id") or "").strip()
        if claim_id:
            owners.setdefault(claim_id, set()).update(_explicit_target_ids(raw))
    return owners


def _out_of_selected_target_scope(
    item: Mapping[str, Any],
    *,
    selected_target_id: str,
    selected_target_evidence_ids: set[str],
    evidence_owners: Mapping[str, set[str]],
    claim_owners: Mapping[str, set[str]],
) -> bool:
    """Return True only when an item is provably owned by other targets.

    Absence of attribution information is deliberately treated as global, so
    source custody, method/profile and other project-wide gates can never be
    relaxed by a single-target selection.
    """
    category = str(item.get("category") or "")
    if category == "SOURCE_CONFLICT" or category.startswith("MENTION_ONLY"):
        return False
    path = str(item.get("field_path") or "")
    if path.startswith(_GLOBAL_EVIDENCE_REVIEW_PATHS):
        return False
    current_status = item.get("target_scope_status")
    if current_status in {"TARGET_REFERENCED", "AWAITING_SELECTION", "OUT_OF_SELECTED_TARGET_SCOPE"}:
        return False

    explicit = _explicit_target_ids(item)
    explicit.update(_explicit_target_ids(item.get("current_state")))
    explicit.update(_explicit_target_ids(item.get("raw_value")))
    explicit.update(_explicit_target_ids(item.get("raw_record")))
    claim_id = str(item.get("claim_id") or "").strip()
    if claim_id:
        explicit.update(claim_owners.get(claim_id, set()))

    evidence_ids = {
        str(value).strip() for value in (item.get("evidence_ref_ids") or [])
        if isinstance(value, str) and value.strip()
    }
    if selected_target_id in explicit:
        return False
    if evidence_ids.intersection(selected_target_evidence_ids):
        return False
    if any(selected_target_id in evidence_owners.get(evidence_id, set()) for evidence_id in evidence_ids):
        return False
    if not explicit and not evidence_ids:
        return False
    if explicit and selected_target_id not in explicit:
        return True
    if evidence_ids and all(
        evidence_owners.get(evidence_id) and selected_target_id not in evidence_owners[evidence_id]
        for evidence_id in evidence_ids
    ):
        return True
    return False


def _manifest_locator(evidence: Mapping[str, Any]) -> dict[str, str] | None:
    """Mirror the canonical Manifest adapter's source-specific locator semantics."""
    source = evidence.get("source")
    source = source if isinstance(source, Mapping) else {}
    if evidence.get("source_type") == "owner_intake":
        field_path = evidence.get("field_path", evidence.get("field"))
        line = source.get("line", evidence.get("line"))
        if (
            isinstance(field_path, str) and field_path.strip()
            and isinstance(line, int) and not isinstance(line, bool) and line > 0
        ):
            return {"kind": "field", "value": f"{field_path.strip()}@line={line}"}
        return None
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

    for key in ("page", "section", "figure", "record", "uri", "fixture"):
        value = source.get(key, evidence.get(key))
        if isinstance(value, (str, int)) and str(value).strip():
            return {"kind": key, "value": str(value).strip()}

    file_value = source.get("file") or source.get("file_name")
    if isinstance(file_value, str) and file_value.strip():
        return {"kind": "file", "value": file_value.strip()}
    return None


def _field_path(record: Mapping[str, Any], fallback: str) -> str:
    for key in ("field_path", "field", "path", "name"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return fallback


def _normal_field_tokens(value: str) -> list[str]:
    tokens = [
        item for item in re.split(r"[^a-z0-9]+", value.casefold())
        if item
    ]
    return [
        item for item in tokens
        if item not in {"tasks", "confirmed", "resolutions"}
        and not re.fullmatch(r"wp\d+", item)
    ]


def _fields_match(left: str, right: str) -> bool:
    a = _normal_field_tokens(left)
    b = _normal_field_tokens(right)
    if not a or not b:
        return False
    return a == b or (len(a) <= len(b) and b[-len(a):] == a) or (
        len(b) <= len(a) and a[-len(b):] == b
    )


def _is_owner_field(path: str, record: Mapping[str, Any] | None = None) -> bool:
    if isinstance(record, Mapping) and (
        record.get("owner_confirmation_required") is True
        or record.get("approval_required") == "OWNER"
    ):
        return True
    normalized = path.casefold().replace("-", "_")
    return any(token in normalized for token in _OWNER_FIELD_TOKENS)


def _is_science_field(path: str) -> bool:
    normalized = path.casefold().replace("-", "_")
    return any(token in normalized for token in _SCIENCE_FIELD_TOKENS)


def _source_context(
    evidence_ids: list[str],
    evidence_by_id: Mapping[str, Mapping[str, Any]],
    refs_by_id: Mapping[str, Mapping[str, Any]],
) -> tuple[list[dict], list[dict]]:
    locators = []
    excerpts = []
    for evidence_id in evidence_ids:
        raw = evidence_by_id.get(evidence_id)
        ref = refs_by_id.get(evidence_id)
        if raw is None:
            continue
        locator = ref.get("locator") if isinstance(ref, Mapping) else _manifest_locator(raw)
        if locator is not None:
            entry = {"evidence_id": evidence_id, "locator": deepcopy(dict(locator))}
            source_uri = ref.get("source_uri") if isinstance(ref, Mapping) else None
            if source_uri:
                entry["source_uri"] = source_uri
            locators.append(entry)
        excerpt = raw.get("text")
        if not isinstance(excerpt, str):
            excerpt = raw.get("source_text")
        if isinstance(excerpt, str) and excerpt:
            excerpts.append({"evidence_id": evidence_id, "text": excerpt})
    return locators, excerpts


def _new_item(
    *,
    category: str,
    field_path: str,
    raw_value: Any,
    evidence_ids: list[str],
    current_state: Mapping[str, Any] | None,
    why: str,
    automatic_checks: list[str],
    evidence_by_id: Mapping[str, Mapping[str, Any]],
    refs_by_id: Mapping[str, Mapping[str, Any]],
    blocking: bool = True,
    downstream_blocking: bool = False,
    execution_critical: bool = True,
    required_decision: Any = None,
    required_capability: Any = None,
    extra: Mapping[str, Any] | None = None,
) -> dict:
    locators, excerpts = _source_context(evidence_ids, evidence_by_id, refs_by_id)
    identity = {
        "category": category,
        "field_path": field_path,
        "raw_value": raw_value,
        "evidence_ids": evidence_ids,
        "current_state": dict(current_state or {}),
        "why": why,
    }
    if required_decision is None and category == "OWNER_CONFIRMATION_REQUIRED":
        required_decision = {"type": "OWNER_APPROVAL", "field_path": field_path}
    item = {
        "item_id": "review-" + canonical_sha256(identity)[:20],
        "category": category,
        "field_path": field_path,
        "raw_value": deepcopy(raw_value),
        "evidence_ref_ids": list(evidence_ids),
        "source_locators": locators,
        "source_text_excerpts": excerpts,
        "current_state": dict(current_state or {}),
        "why_unresolved": why,
        "automatic_checks": list(automatic_checks),
        "required_decision": deepcopy(required_decision),
        "required_software_capability": deepcopy(required_capability),
        "execution_critical": bool(execution_critical),
        "blocks_evidence_review": bool(blocking),
        "blocks_downstream_execution": bool(downstream_blocking),
    }
    if extra:
        item.update(_plain(extra))
    return item


def _validate_project_manifest_schema(manifest: Mapping[str, Any]) -> list[dict]:
    """Validate the existing Manifest contract without changing or normalizing it."""
    schema_path = Path(__file__).resolve().parents[2] / "schemas" / "project_manifest.schema.json"
    if not schema_path.is_file():
        return [{
            "category": "IMPLEMENTATION_GAP",
            "field_path": "schemas/project_manifest.schema.json",
            "raw_value": str(schema_path),
            "evidence_ids": [],
            "reason": "The existing Project Manifest JSON Schema is unavailable; schema validation cannot be skipped.",
        }]
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return [{
            "category": "IMPLEMENTATION_GAP",
            "field_path": "jsonschema",
            "raw_value": None,
            "evidence_ids": [],
            "reason": "The jsonschema dependency is unavailable; Project Manifest validation cannot be skipped.",
        }]
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        errors = sorted(
            Draft202012Validator(schema).iter_errors(manifest),
            key=lambda err: (list(err.absolute_path), err.message),
        )
    except Exception as exc:
        return [{
            "category": "IMPLEMENTATION_GAP",
            "field_path": "schemas/project_manifest.schema.json",
            "raw_value": None,
            "evidence_ids": [],
            "reason": f"Existing Project Manifest schema could not be loaded or applied: {type(exc).__name__}: {exc}",
        }]
    return [
        {
            "category": "SOURCE_EVIDENCE_MISSING",
            "field_path": "manifest." + ".".join(str(part) for part in error.absolute_path),
            "raw_value": None,
            "evidence_ids": [],
            "reason": "Manifest does not satisfy the existing project_manifest.schema.json: " + error.message,
        }
        for error in errors
    ]


def _validate_evidence_lineage(
    manifest: Mapping[str, Any],
    planning_input: Mapping[str, Any],
    expected_source_sha256: str,
    source_type: str,
) -> tuple[dict[str, dict], dict[str, dict], list[dict], bool]:
    """Re-derive each EvidenceRef from the one canonical, custody-aware adapter.

    The Project Run's retained source is the primary source only. Any secondary
    source must resolve through the adapter's Data_analysis Artifact custody
    validation. The supplied PlanningInput must exactly match the derivation.
    """
    evidence_by_id: dict[str, dict] = {}
    refs_by_id: dict[str, dict] = {}
    issues: list[dict] = []
    fatal = False

    raw_evidence = manifest.get("evidence", [])
    if raw_evidence is not None and not isinstance(raw_evidence, list):
        return evidence_by_id, refs_by_id, [{
            "category": "SOURCE_EVIDENCE_MISSING",
            "field_path": "evidence",
            "raw_value": deepcopy(raw_evidence),
            "evidence_ids": [],
            "reason": "Manifest.evidence must be an array; no evidence entries were interpreted.",
        }], True

    manifest_project = manifest.get("project")
    manifest_project = manifest_project if isinstance(manifest_project, Mapping) else {}
    project_id = manifest_project.get("project_id")
    input_project = planning_input.get("project")
    input_project = input_project if isinstance(input_project, Mapping) else {}
    project_run_id = input_project.get("project_run_id")
    if (
        not isinstance(project_id, str) or not project_id.strip()
        or not isinstance(project_run_id, str) or not project_run_id.strip()
    ):
        return evidence_by_id, refs_by_id, [{
            "category": "SOURCE_EVIDENCE_MISSING",
            "field_path": "planning_input.project",
            "raw_value": deepcopy(dict(input_project)),
            "evidence_ids": [],
            "reason": "Exact Project and Project Run identities are required to re-derive source-bound EvidenceRefs.",
        }], True

    manifest_run_id = manifest_project.get("project_run_id")
    if manifest_run_id and manifest_run_id != project_run_id:
        issues.append({
            "category": "SOURCE_CONFLICT",
            "field_path": "manifest.project.project_run_id",
            "raw_value": {"manifest": manifest_run_id, "planning_input": project_run_id},
            "evidence_ids": [],
            "reason": "Manifest belongs to a different Project Run.",
        })
        fatal = True

    try:
        from .manifest_adapter import adapt_manifest_for_scientific_planning
        derived = adapt_manifest_for_scientific_planning(
            manifest,
            project_id=project_id,
            project_run_id=project_run_id,
            manifest_sha256=str(
                (planning_input.get("provenance") or {}).get("manifest_sha256")
                or input_project.get("manifest_sha256")
                or planning_input.get("manifest_sha256")
                or ""
            ),
        )
    except (TypeError, ValueError, RuntimeError) as exc:
        issues.append({
            "category": "SOURCE_EVIDENCE_MISSING",
            "field_path": "manifest.evidence_sources",
            "raw_value": deepcopy(manifest.get("evidence_sources")),
            "evidence_ids": [],
            "reason": f"Canonical Manifest source adapter could not verify the source registry: {type(exc).__name__}: {exc}",
        })
        return evidence_by_id, refs_by_id, issues, True

    derived_provenance = derived.get("provenance")
    derived_provenance = derived_provenance if isinstance(derived_provenance, Mapping) else {}
    derived_type = derived_provenance.get("source_type")
    derived_primary_sha = str(derived_provenance.get("source_document_sha256") or "").lower()
    if derived_type != source_type or derived_primary_sha != expected_source_sha256.lower():
        issues.append({
            "category": "SOURCE_CONFLICT",
            "field_path": "manifest.primary_source",
            "raw_value": {
                "derived_source_type": derived_type,
                "derived_source_sha256": derived_primary_sha,
                "expected_source_type": source_type,
                "expected_source_sha256": expected_source_sha256,
            },
            "evidence_ids": [],
            "reason": "Canonical Manifest adapter primary source does not match the retained Project Run source identity.",
        })
        fatal = True

    supplied_provenance = planning_input.get("provenance")
    supplied_provenance = supplied_provenance if isinstance(supplied_provenance, Mapping) else {}
    derived_sources = derived_provenance.get("evidence_sources")
    supplied_sources = supplied_provenance.get("evidence_sources")
    if (
        not isinstance(derived_sources, list)
        or not isinstance(supplied_sources, list)
        or canonical_sha256(derived_sources) != canonical_sha256(supplied_sources)
    ):
        issues.append({
            "category": "SOURCE_CONFLICT",
            "field_path": "planning_input.provenance.evidence_sources",
            "raw_value": deepcopy(supplied_sources),
            "evidence_ids": [],
            "reason": "PlanningInput source registry does not exactly match the Manifest's custody-verified source declarations.",
        })
        fatal = True

    sources_by_id: dict[str, dict] = {}
    for index, raw_source in enumerate(derived_sources if isinstance(derived_sources, list) else []):
        if not isinstance(raw_source, Mapping):
            issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": f"manifest.evidence_sources[{index}]",
                "raw_value": deepcopy(raw_source),
                "evidence_ids": [],
                "reason": "Derived source registry contains a malformed source record.",
            })
            fatal = True
            continue
        source_id = raw_source.get("source_id")
        source_sha = str(raw_source.get("source_sha256") or "").lower()
        source_type_value = raw_source.get("source_type")
        source_uri = raw_source.get("source_uri")
        if not isinstance(source_id, str) or not source_id.strip() or source_id in sources_by_id:
            issues.append({
                "category": "SOURCE_CONFLICT",
                "field_path": f"manifest.evidence_sources[{index}].source_id",
                "raw_value": deepcopy(dict(raw_source)),
                "evidence_ids": [],
                "reason": "Source registry IDs must be explicit and unique.",
            })
            fatal = True
            continue
        if (
            not re.fullmatch(r"[0-9a-f]{64}", source_sha)
            or not isinstance(source_type_value, str) or not source_type_value
            or not isinstance(source_uri, str) or not source_uri.strip()
        ):
            issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": f"manifest.evidence_sources[{index}]",
                "raw_value": deepcopy(dict(raw_source)),
                "evidence_ids": [],
                "reason": "Source registry entry is missing a valid source type, SHA-256 or URI.",
            })
            fatal = True
            continue
        sources_by_id[source_id] = dict(raw_source)

    primary = sources_by_id.get("manifest-primary")
    if (
        not isinstance(primary, Mapping)
        or primary.get("source_type") != source_type
        or str(primary.get("source_sha256") or "").lower() != expected_source_sha256.lower()
        or primary.get("custody") != "project_run_primary_source"
    ):
        issues.append({
            "category": "SOURCE_CONFLICT",
            "field_path": "manifest.evidence_sources.manifest-primary",
            "raw_value": deepcopy(primary),
            "evidence_ids": [],
            "reason": "Primary source registry entry is not bound to the retained Project Run source.",
        })
        fatal = True

    raw_by_id: dict[str, dict] = {}
    ambiguous_ids: set[str] = set()
    for index, raw in enumerate(raw_evidence or []):
        path = f"evidence[{index}]"
        if not isinstance(raw, Mapping):
            issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": path,
                "raw_value": deepcopy(raw),
                "evidence_ids": [],
                "reason": "Evidence entry is not an object.",
            })
            fatal = True
            continue
        evidence_id = raw.get("evidence_id")
        if not isinstance(evidence_id, str) or not evidence_id.strip():
            issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": path,
                "raw_value": deepcopy(dict(raw)),
                "evidence_ids": [],
                "reason": "Evidence entry has no explicit evidence_id.",
            })
            fatal = True
            continue
        evidence_id = evidence_id.strip()
        prior = raw_by_id.get(evidence_id)
        if prior is not None:
            if canonical_sha256(prior) != canonical_sha256(raw):
                raw_by_id.pop(evidence_id, None)
                evidence_by_id.pop(evidence_id, None)
                ambiguous_ids.add(evidence_id)
                issues.append({
                    "category": "SOURCE_CONFLICT",
                    "field_path": path,
                    "raw_value": deepcopy(dict(raw)),
                    "evidence_ids": [evidence_id],
                    "reason": "Duplicate evidence_id has conflicting source identity, locator or source content.",
                })
                fatal = True
            continue
        if evidence_id not in ambiguous_ids:
            raw_by_id[evidence_id] = dict(raw)
            evidence_by_id[evidence_id] = dict(raw)

    raw_derived_refs = derived.get("evidence_refs")
    if not isinstance(raw_derived_refs, list):
        raw_derived_refs = []
        issues.append({
            "category": "SOURCE_EVIDENCE_MISSING",
            "field_path": "manifest.evidence",
            "raw_value": deepcopy(raw_evidence),
            "evidence_ids": [],
            "reason": "Canonical Manifest adapter did not return an EvidenceRef array.",
        })
        fatal = True
    derived_by_id: dict[str, dict] = {}
    for ref in raw_derived_refs:
        if not isinstance(ref, Mapping) or not isinstance(ref.get("evidence_id"), str):
            issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": "manifest.evidence_refs",
                "raw_value": deepcopy(ref),
                "evidence_ids": [],
                "reason": "Canonical Manifest adapter emitted a malformed EvidenceRef.",
            })
            fatal = True
            continue
        evidence_id = str(ref["evidence_id"])
        if evidence_id in derived_by_id and canonical_sha256(derived_by_id[evidence_id]) != canonical_sha256(ref):
            issues.append({
                "category": "SOURCE_CONFLICT",
                "field_path": f"manifest.evidence_refs.{evidence_id}",
                "raw_value": deepcopy(dict(ref)),
                "evidence_ids": [evidence_id],
                "reason": "Canonical adapter emitted conflicting EvidenceRefs for one ID.",
            })
            fatal = True
            continue
        derived_by_id[evidence_id] = dict(ref)

    adapter_unresolved = derived.get("unresolved_or_unmapped")
    adapter_unresolved = adapter_unresolved if isinstance(adapter_unresolved, list) else []
    unresolved_by_id: dict[str, list[str]] = {}
    for item in adapter_unresolved:
        if not isinstance(item, Mapping):
            continue
        reason = str(item.get("reason") or "No custody-verified source EvidenceRef could be constructed.")
        for evidence_id in item.get("evidence_ids", []) if isinstance(item.get("evidence_ids"), list) else []:
            unresolved_by_id.setdefault(str(evidence_id), []).append(reason)

    for evidence_id, raw in raw_by_id.items():
        if evidence_id not in derived_by_id:
            reasons = unresolved_by_id.get(evidence_id) or [
                "Manifest evidence entry has no unambiguous custody-verified source identity and locator."
            ]
            reason = "; ".join(dict.fromkeys(reasons))
            lower = reason.casefold()
            category = (
                "SOURCE_CONFLICT"
                if any(token in lower for token in (
                    "sha-256", "source sha", "source uri", "source_id",
                    "conflicting", "ambiguous", "does not match",
                ))
                else "SOURCE_EVIDENCE_MISSING"
            )
            issues.append({
                "category": category,
                "field_path": f"evidence.{evidence_id}",
                "raw_value": deepcopy(raw),
                "evidence_ids": [evidence_id],
                "reason": reason,
            })
            fatal = True

    supplied_refs = planning_input.get("evidence_refs", [])
    if supplied_refs is not None and not isinstance(supplied_refs, list):
        issues.append({
            "category": "SOURCE_EVIDENCE_MISSING",
            "field_path": "planning_input.evidence_refs",
            "raw_value": deepcopy(supplied_refs),
            "evidence_ids": [],
            "reason": "planning_input.evidence_refs must be an array.",
        })
        return evidence_by_id, refs_by_id, issues, True

    supplied_by_id: dict[str, dict] = {}
    for index, raw_ref in enumerate(supplied_refs or []):
        path = f"planning_input.evidence_refs[{index}]"
        if not isinstance(raw_ref, Mapping):
            issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": path,
                "raw_value": deepcopy(raw_ref),
                "evidence_ids": [],
                "reason": "EvidenceRef is not an object.",
            })
            fatal = True
            continue
        evidence_id = raw_ref.get("evidence_id")
        if not isinstance(evidence_id, str) or not evidence_id.strip():
            issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": path,
                "raw_value": deepcopy(dict(raw_ref)),
                "evidence_ids": [],
                "reason": "EvidenceRef has no evidence_id.",
            })
            fatal = True
            continue
        evidence_id = evidence_id.strip()
        try:
            validate_object(raw_ref, "EvidenceRef")
        except (TypeError, ValueError) as exc:
            issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": path,
                "raw_value": deepcopy(dict(raw_ref)),
                "evidence_ids": [evidence_id],
                "reason": f"EvidenceRef does not satisfy the existing schema: {exc}",
            })
            fatal = True
            continue
        prior = supplied_by_id.get(evidence_id)
        if prior is not None:
            if canonical_sha256(prior) != canonical_sha256(raw_ref):
                issues.append({
                    "category": "SOURCE_CONFLICT",
                    "field_path": path,
                    "raw_value": deepcopy(dict(raw_ref)),
                    "evidence_ids": [evidence_id],
                    "reason": "Duplicate EvidenceRef ID has conflicting source identities or locators.",
                })
                fatal = True
            continue
        supplied_by_id[evidence_id] = dict(raw_ref)

    for evidence_id, expected_ref in derived_by_id.items():
        source_id = expected_ref.get("source_id")
        source = sources_by_id.get(str(source_id or ""))
        if not isinstance(source, Mapping):
            issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": f"evidence.{evidence_id}.source_id",
                "raw_value": source_id,
                "evidence_ids": [evidence_id],
                "reason": "EvidenceRef source_id does not resolve to a registered primary or custody-verified secondary source.",
            })
            fatal = True
            continue
        if (
            expected_ref.get("source_type") != source.get("source_type")
            or str(expected_ref.get("source_sha256") or "").lower() != str(source.get("source_sha256") or "").lower()
            or expected_ref.get("source_uri") != source.get("source_uri")
        ):
            issues.append({
                "category": "SOURCE_CONFLICT",
                "field_path": f"evidence.{evidence_id}.source_identity",
                "raw_value": deepcopy(expected_ref),
                "evidence_ids": [evidence_id],
                "reason": "EvidenceRef source_id, source type, SHA-256 and URI do not match the verified source registry entry.",
            })
            fatal = True
            continue
        try:
            validate_object(expected_ref, "EvidenceRef")
        except (TypeError, ValueError) as exc:
            issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": f"manifest.evidence_refs.{evidence_id}",
                "raw_value": deepcopy(expected_ref),
                "evidence_ids": [evidence_id],
                "reason": f"Canonical EvidenceRef does not satisfy the schema: {exc}",
            })
            fatal = True
            continue
        supplied_ref = supplied_by_id.get(evidence_id)
        if supplied_ref is None:
            issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": f"planning_input.evidence_refs.{evidence_id}",
                "raw_value": None,
                "evidence_ids": [evidence_id],
                "reason": "Canonical Manifest EvidenceRef is missing from PlanningInput.",
            })
            fatal = True
            continue
        if canonical_sha256(supplied_ref) != canonical_sha256(expected_ref):
            issues.append({
                "category": "SOURCE_CONFLICT",
                "field_path": f"planning_input.evidence_refs.{evidence_id}",
                "raw_value": deepcopy(supplied_ref),
                "evidence_ids": [evidence_id],
                "reason": "PlanningInput EvidenceRef does not exactly match the Manifest's custody-verified source identity and locator.",
            })
            fatal = True
            continue
        refs_by_id[evidence_id] = dict(expected_ref)

    for evidence_id, supplied_ref in supplied_by_id.items():
        if evidence_id not in derived_by_id:
            issues.append({
                "category": "SOURCE_CONFLICT",
                "field_path": f"planning_input.evidence_refs.{evidence_id}",
                "raw_value": deepcopy(supplied_ref),
                "evidence_ids": [evidence_id],
                "reason": "PlanningInput contains an EvidenceRef that is not produced by this exact Manifest and source registry.",
            })
            fatal = True

    return evidence_by_id, refs_by_id, issues, fatal

def _owner_approvals(
    manifest: Mapping[str, Any],
    planning_input: Mapping[str, Any],
    expected_manifest_sha256: str,
    expected_source_sha256: str,
    source_type: str,
    refs_by_id: Mapping[str, Mapping[str, Any]],
) -> tuple[list[dict], list[dict]]:
    approvals: list[dict] = []
    issues: list[dict] = []
    seen: set[str] = set()

    def add_approval(
        raw: Mapping[str, Any],
        *,
        field_path: str,
        selected_value: Any,
        approval_id: str,
        approved_by: str,
        rationale: str,
        evidence_ids: list[str],
        source_kind: str,
    ) -> None:
        identity = canonical_sha256({
            "field_path": field_path, "selected_value": selected_value,
            "approval_id": approval_id,
        })
        if identity in seen:
            return
        seen.add(identity)
        approvals.append({
            "approval_id": approval_id,
            "field_path": field_path,
            "selected_value": deepcopy(selected_value),
            "status": "OWNER_APPROVED",
            "approved_by": approved_by,
            "rationale": rationale,
            "evidence_ids": evidence_ids,
            "source_kind": source_kind,
            "manifest_sha256": expected_manifest_sha256,
            "source_type": source_type,
            "source_sha256": expected_source_sha256,
        })
        if source_type == "document":
            approvals[-1]["frozen_docx_sha256"] = expected_source_sha256

    explicit = planning_input.get("owner_approvals", [])
    if explicit is not None and not isinstance(explicit, list):
        issues.append({
            "category": "OWNER_CONFIRMATION_REQUIRED",
            "field_path": "planning_input.owner_approvals",
            "raw_value": deepcopy(explicit), "evidence_ids": [],
            "reason": "owner_approvals must be an array of explicit, source-bound owner approval records.",
        })
        explicit = []
    for index, raw in enumerate(explicit or []):
        path = f"planning_input.owner_approvals[{index}]"
        if not isinstance(raw, Mapping):
            issues.append({
                "category": "OWNER_CONFIRMATION_REQUIRED", "field_path": path,
                "raw_value": deepcopy(raw), "evidence_ids": [],
                "reason": "Owner approval record is not an object.",
            })
            continue
        field_path = raw.get("field_path")
        approval_id = raw.get("approval_id")
        approved_by = raw.get("approved_by")
        rationale = raw.get("rationale")
        status = str(raw.get("status") or "").upper()
        manifest_sha = raw.get("manifest_sha256")
        raw_source_sha = raw.get("source_sha256") or raw.get("frozen_docx_sha256")
        raw_source_type = raw.get("source_type") or ("document" if raw.get("frozen_docx_sha256") else None)
        ids = _ids(raw.get("evidence_ids"))
        selected_value = raw.get("selected_value", raw.get("value"))
        if (
            not isinstance(field_path, str) or not field_path.strip()
            or not isinstance(approval_id, str) or not approval_id.strip()
            or not isinstance(approved_by, str) or not approved_by.strip()
            or not isinstance(rationale, str) or not rationale.strip()
            or status not in _OWNER_APPROVAL_STATES
            or selected_value is None
        ):
            issues.append({
                "category": "OWNER_CONFIRMATION_REQUIRED", "field_path": path,
                "raw_value": deepcopy(dict(raw)), "evidence_ids": ids,
                "reason": "Owner approval is incomplete; an explicit status, field, value, approver, rationale and stable approval_id are required.",
            })
            continue
        if (
            not isinstance(manifest_sha, str) or manifest_sha.lower() != expected_manifest_sha256
            or not isinstance(raw_source_sha, str) or raw_source_sha.lower() != expected_source_sha256
            or raw_source_type != source_type
        ):
            issues.append({
                "category": "SOURCE_CONFLICT", "field_path": field_path,
                "raw_value": deepcopy(dict(raw)), "evidence_ids": ids,
                "reason": "Owner approval is stale or is not bound to the exact Manifest and retained source type/SHA-256.",
            })
            continue
        missing_ids = [item for item in ids if item not in refs_by_id]
        if missing_ids:
            issues.append({
                "category": "SOURCE_CONFLICT", "field_path": field_path,
                "raw_value": deepcopy(dict(raw)), "evidence_ids": missing_ids,
                "reason": "Owner approval references missing, stale or unverified EvidenceRef IDs.",
            })
            continue
        add_approval(
            raw, field_path=field_path.strip(), selected_value=selected_value,
            approval_id=approval_id.strip(), approved_by=approved_by.strip(),
            rationale=rationale.strip(), evidence_ids=ids, source_kind="planning_input.owner_approvals",
        )

    # The established Project Manifest resolution contract records approvals as
    # confirmed_resolutions plus a project_decision_records entry that repeats
    # the exact resolution map. A bare resolution map is not an approval.
    resolutions = manifest.get("confirmed_resolutions")
    project_records = manifest.get("project_decision_records", [])
    if project_records is not None and not isinstance(project_records, list):
        issues.append({
            "category": "OWNER_CONFIRMATION_REQUIRED",
            "field_path": "project_decision_records",
            "raw_value": deepcopy(project_records), "evidence_ids": [],
            "reason": "project_decision_records must be an array.",
        })
        project_records = []
    if isinstance(resolutions, Mapping) and resolutions:
        matching = []
        for record in project_records or []:
            if not isinstance(record, Mapping):
                continue
            record_resolutions = record.get("resolutions")
            if (
                isinstance(record_resolutions, Mapping)
                and canonical_sha256(record_resolutions) == canonical_sha256(resolutions)
                and isinstance(record.get("confirmed_by"), str) and record.get("confirmed_by").strip()
                and isinstance(record.get("rationale"), str) and record.get("rationale").strip()
            ):
                matching.append(record)
        if matching:
            # Any exact matching record is sufficient; identity is bound by the
            # exact Manifest SHA validated by the caller.
            for record in matching:
                for key, value in sorted(resolutions.items()):
                    field_path = f"confirmed_resolutions.{key}"
                    approval_id = "manifest-decision-" + canonical_sha256({
                        "field_path": field_path, "value": value,
                        "confirmed_by": record["confirmed_by"],
                        "rationale": record["rationale"],
                    })[:20]
                    add_approval(
                        record, field_path=field_path, selected_value=value,
                        approval_id=approval_id, approved_by=record["confirmed_by"].strip(),
                        rationale=record["rationale"].strip(), evidence_ids=[],
                        source_kind="Manifest.project_decision_records",
                    )
        else:
            for key, value in sorted(resolutions.items()):
                issues.append({
                    "category": "OWNER_CONFIRMATION_REQUIRED",
                    "field_path": f"confirmed_resolutions.{key}",
                    "raw_value": deepcopy(value), "evidence_ids": [],
                    "reason": "A confirmed_resolutions value has no matching project_decision_records entry with approver and rationale; it is not treated as an approval.",
                })

    return approvals, issues


def _decision_record_is_current(
    raw: Mapping[str, Any],
    refs_by_id: Mapping[str, Mapping[str, Any]],
    project_run_id: str,
) -> tuple[bool, str | None]:
    decision = raw.get("decision_record") if isinstance(raw.get("decision_record"), Mapping) else raw
    try:
        validate_object(decision, "DecisionRecord")
    except (TypeError, ValueError) as exc:
        return False, f"DecisionRecord schema validation failed: {exc}"
    if (
        decision.get("status") != "APPROVED_BY_USER"
        or not decision.get("approval_ref")
        or decision.get("selected_value") is None
    ):
        return False, "DecisionRecord is not a final APPROVED_BY_USER record with approval_ref and selected_value."
    if decision.get("applicable_scope") != f"Project Run {project_run_id}":
        return False, "DecisionRecord is scoped to a different or unspecified Project Run."
    refs = decision.get("source_evidence_refs")
    if not isinstance(refs, list):
        return False, "DecisionRecord.source_evidence_refs is not an array."
    for ref in refs:
        if not isinstance(ref, Mapping):
            return False, "DecisionRecord contains a malformed EvidenceRef."
        evidence_id = ref.get("evidence_id")
        current = refs_by_id.get(str(evidence_id))
        if current is None or canonical_sha256(ref) != canonical_sha256(current):
            return False, "DecisionRecord contains an EvidenceRef ID, locator or source SHA that is missing or stale."
    return True, None


def _proposal_from_planner(proposal: Mapping[str, Any], refs_by_id: Mapping[str, Mapping[str, Any]]) -> dict:
    subject = str(proposal.get("subject") or "unknown")
    decision_id = str(proposal.get("decision_id") or "")
    source_refs = proposal.get("source_evidence_refs")
    source_refs = source_refs if isinstance(source_refs, list) else []
    evidence_ids = []
    for ref in source_refs:
        if isinstance(ref, Mapping):
            evidence_id = str(ref.get("evidence_id") or "")
            if evidence_id and evidence_id not in evidence_ids:
                evidence_ids.append(evidence_id)
    options = []
    for option in proposal.get("options", []) if isinstance(proposal.get("options"), list) else []:
        if not isinstance(option, Mapping):
            continue
        option_refs = option.get("evidence_refs")
        option_refs = option_refs if isinstance(option_refs, list) else []
        option_ids = [
            str(ref.get("evidence_id")) for ref in option_refs
            if isinstance(ref, Mapping) and ref.get("evidence_id")
        ]
        options.append({
            "option_id": str(option.get("candidate_id") or ""),
            "value": deepcopy(option.get("value")),
            "supporting_evidence_ids": option_ids,
            "supporting_evidence_refs": [
                deepcopy(dict(ref)) for ref in option_refs
                if isinstance(ref, Mapping) and ref.get("evidence_id") in refs_by_id
                and canonical_sha256(ref) == canonical_sha256(refs_by_id[str(ref.get("evidence_id"))])
            ],
            "evidence_for": deepcopy(option.get("advantages") or []),
            "evidence_against": deepcopy(option.get("disadvantages") or []),
            "key_uncertainties": deepcopy(option.get("impact") or []),
            "impact_scope": subject,
            "assessment_status": option.get("assessment_status", "NOT_ASSESSED"),
            "recommendation_rationale": option.get("recommendation_rationale"),
        })
    question = str(proposal.get("question") or f"Resolve the evidence-backed alternatives for {subject}.")
    issue_id = str(proposal.get("issue_id") or (
        "evidence-issue-" + canonical_sha256({
            "decision_id": decision_id, "subject": subject, "options": options,
        })[:20]
    ))
    return {
        "issue_id": issue_id,
        "source": {"kind": "model_recipe_planner", "decision_id": decision_id},
        "affected_fields": [subject],
        "related_planning_objects": ["ModelRecipe"],
        "description": question,
        "classification": "GENUINE_SCIENTIFIC_DECISION",
        "classification_basis": "The existing ModelRecipe Planner returned an explicit multi-option DecisionRecord; no option is selected here.",
        "current_status": "AWAITING_USER_APPROVAL",
        "evidence_ids": evidence_ids,
        "options": options,
        "option_enumeration_status": "DECLARED" if options else "OPTIONS_NOT_ENUMERATED",
        "minimum_question": question,
        "recommended_option_id": proposal.get("recommended_option_id"),
        "requires_user_approval": True,
        "decision_record": deepcopy(proposal.get("decision_record")),
    }


def _proposal_from_candidates(
    field_path: str,
    candidates: list[dict],
    *,
    refs_by_id: Mapping[str, Mapping[str, Any]],
    question: str | None = None,
) -> dict:
    options = []
    all_ids: list[str] = []
    for index, candidate in enumerate(candidates, 1):
        ids = candidate.get("evidence_ids", [])
        for evidence_id in ids:
            if evidence_id not in all_ids:
                all_ids.append(evidence_id)
        options.append({
            "option_id": "source-option-" + canonical_sha256({
                "field_path": field_path, "value": candidate.get("value"),
            })[:12],
            "value": deepcopy(candidate.get("value")),
            "supporting_evidence_ids": ids,
            "supporting_evidence_refs": [
                deepcopy(refs_by_id[item]) for item in ids if item in refs_by_id
            ],
            "evidence_for": [],
            "evidence_against": [],
            "key_uncertainties": ["The supplied source excerpts do not establish a comparative preference."],
            "impact_scope": field_path,
            "assessment_status": "SOURCE_DETAILS_ONLY",
        })
    minimum_question = question or (
        f"Which source-backed value applies to {field_path}, and what evidence supports that choice?"
        if options else
        f"What source or approved decision resolves {field_path}? Its value remains UNKNOWN."
    )
    issue_id = "evidence-issue-" + canonical_sha256({
        "field_path": field_path, "options": options,
    })[:20]
    return {
        "issue_id": issue_id,
        "source": {"kind": "Manifest", "field_path": field_path},
        "affected_fields": [field_path],
        "related_planning_objects": ["ModelRecipe"] if _is_science_field(field_path) else [],
        "description": minimum_question,
        "classification": "GENUINE_SCIENTIFIC_DECISION",
        "classification_basis": (
            "Multiple source-backed values exist for one field; the planner preserves each candidate and does not select one."
            if options else
            "A scientific field is unresolved and the available evidence does not justify enumerating candidates; the value is UNKNOWN."
        ),
        "current_status": "AWAITING_USER_APPROVAL",
        "evidence_ids": all_ids,
        "options": options,
        "option_enumeration_status": "DECLARED" if options else "OPTIONS_NOT_ENUMERATED",
        "minimum_question": minimum_question,
        "recommended_option_id": None,
        "requires_user_approval": True,
    }


def _markdown_summary(
    project_id: str,
    project_run_id: str,
    gate: Mapping[str, Any],
    items: list[dict],
    proposals: list[dict],
    planner: Mapping[str, Any],
    source_lineage: Mapping[str, Any],
) -> str:
    counts: dict[str, int] = {}
    for item in items:
        category = str(item.get("category") or "UNKNOWN")
        counts[category] = counts.get(category, 0) + 1
    lines = [
        "# Manifest Evidence Review",
        "",
        f"- Project: {project_id}",
        f"- Project Run: {project_run_id}",
        f"- Manifest SHA-256: {source_lineage.get('manifest_sha256')}",
        f"- {('Frozen DOCX' if source_lineage.get('source_type') == 'document' else 'Owner Intake TOML')} SHA-256: {source_lineage.get('source_sha256') or source_lineage.get('frozen_docx_sha256')}",
        f"- Gate: {gate.get('status')}",
        f"- ModelRecipe Planner status: {planner.get('status')}",
        "",
        "## Classification counts",
        "",
    ]
    for category in sorted(counts):
        lines.append(f"- {category}: {counts[category]}")
    lines.extend(["", "## Blocking review items", ""])
    blockers = [item for item in items if item.get("blocks_evidence_review")]
    if not blockers:
        lines.append("- None.")
    else:
        for item in blockers:
            lines.append(
                f"- [{item['category']}] {item['field_path']}: {item['why_unresolved']}"
            )
    lines.extend(["", "## Owner-approved records", ""])
    approved = [
        item for item in items
        if item.get("category") == "OWNER_CONFIRMATION_REQUIRED"
        and item.get("current_state", {}).get("owner_approval_status") == "OWNER_APPROVED"
    ]
    if not approved:
        lines.append("- None.")
    else:
        for item in approved:
            state = item.get("current_state", {})
            lines.append(
                f"- {item['field_path']}: {item.get('raw_value')!r} "
                f"(approved by {state.get('approved_by')})"
            )
    lines.extend(["", "## Decision Dossier proposal inputs", ""])
    if not proposals:
        lines.append("- None.")
    else:
        for proposal in proposals:
            lines.append(
                f"- {proposal['issue_id']}: {proposal['affected_fields'][0]} "
                f"({len(proposal['options'])} enumerated option(s); "
                f"{proposal['option_enumeration_status']})"
            )
    lines.extend([
        "",
        "## Software capability gaps",
        "",
    ])
    gaps = [
        item for item in items
        if item.get("category") in {"IMPLEMENTATION_GAP", "TOOL_UNAVAILABLE"}
    ]
    if not gaps:
        lines.append("- None.")
    else:
        for item in gaps:
            lines.append(f"- [{item['category']}] {item['field_path']}: {item['why_unresolved']}")
    lines.extend([
        "",
        "> Read-only review package. It does not approve claims, create a Dossier or DecisionRecord, change ProjectLifecycle state, call a Builder, register an Artifact, or generate a structure.",
    ])
    return "\n".join(lines) + "\n"


def build_manifest_evidence_review(
    manifest: Mapping[str, Any],
    planning_input: Mapping[str, Any],
    *,
    expected_manifest_sha256: str,
    expected_frozen_docx_sha256: str | None = None,
    expected_source_sha256: str | None = None,
    source_type: str = "document",
    capability_routes: Mapping[str, Any] | None = None,
    selected_target_id: str | None = None,
    selected_target_evidence_ids: Sequence[str] = (),
    target_owner_reviews: Sequence[Mapping[str, Any]] = (),
) -> dict:
    """Build a deterministic, read-only EvidenceReviewPackage.

    expected_manifest_sha256 is the exact byte digest computed by the caller
    while loading the Manifest file. Since this API receives a Mapping rather
    than the original file bytes, it cross-checks that digest against the
    Manifest planning adapter's recorded provenance and separately emits a
    canonical digest of the supplied Mapping.
    """
    if not isinstance(manifest, Mapping):
        raise TypeError("manifest must be a Mapping")
    if not isinstance(planning_input, Mapping):
        raise TypeError("planning_input must be a Mapping")
    expected_manifest_sha256 = _sha256(expected_manifest_sha256, "expected_manifest_sha256")
    expected_source_sha256 = _sha256(
        expected_source_sha256 or expected_frozen_docx_sha256,
        "expected_source_sha256",
    )
    if source_type not in {"document", "owner_intake"}:
        raise ValueError("source_type must be document or owner_intake")
    manifest_data = _plain(manifest, "manifest")
    planning_data = _plain(planning_input, "planning_input")
    selected_target_id = (
        str(selected_target_id).strip()
        if isinstance(selected_target_id, str) and selected_target_id.strip()
        else None
    )
    selected_target_evidence_ids = sorted({
        str(item).strip() for item in selected_target_evidence_ids
        if isinstance(item, str) and item.strip()
    })
    review_records = [
        _plain(item, "target_owner_review")
        for item in target_owner_reviews if isinstance(item, Mapping)
    ]
    manifest_mapping_sha256 = canonical_sha256(manifest_data)

    integrity_issues: list[dict] = []
    fatal_integrity = False
    manifest_project = manifest_data.get("project")
    manifest_project = manifest_project if isinstance(manifest_project, Mapping) else {}
    input_project = planning_data.get("project")
    input_project = input_project if isinstance(input_project, Mapping) else {}
    input_provenance = planning_data.get("provenance")
    input_provenance = input_provenance if isinstance(input_provenance, Mapping) else {}

    manifest_project_id = manifest_project.get("project_id")
    input_project_id = input_project.get("project_id", planning_data.get("project_id"))
    project_run_id = input_project.get("project_run_id", planning_data.get("project_run_id"))
    if not isinstance(manifest_project_id, str) or not manifest_project_id.strip():
        integrity_issues.append({
            "category": "SOURCE_EVIDENCE_MISSING", "field_path": "manifest.project.project_id",
            "raw_value": deepcopy(manifest_project_id), "evidence_ids": [],
            "reason": "Manifest project identity is missing.",
        })
        fatal_integrity = True
    if not isinstance(input_project_id, str) or not input_project_id.strip():
        integrity_issues.append({
            "category": "SOURCE_EVIDENCE_MISSING", "field_path": "planning_input.project.project_id",
            "raw_value": deepcopy(input_project_id), "evidence_ids": [],
            "reason": "Planning input project identity is missing.",
        })
        fatal_integrity = True
    elif isinstance(manifest_project_id, str) and manifest_project_id != input_project_id:
        integrity_issues.append({
            "category": "SOURCE_CONFLICT", "field_path": "project.project_id",
            "raw_value": {"manifest": manifest_project_id, "planning_input": input_project_id},
            "evidence_ids": [],
            "reason": "Manifest and planning input Project IDs do not match.",
        })
        fatal_integrity = True
    if not isinstance(project_run_id, str) or not project_run_id.strip():
        integrity_issues.append({
            "category": "SOURCE_EVIDENCE_MISSING", "field_path": "planning_input.project.project_run_id",
            "raw_value": deepcopy(project_run_id), "evidence_ids": [],
            "reason": "Planning input Project Run identity is missing.",
        })
        fatal_integrity = True
    manifest_run_id = manifest_project.get("project_run_id")
    if manifest_run_id and manifest_run_id != project_run_id:
        integrity_issues.append({
            "category": "SOURCE_CONFLICT", "field_path": "project.project_run_id",
            "raw_value": {"manifest": manifest_run_id, "planning_input": project_run_id},
            "evidence_ids": [],
            "reason": "Manifest and planning input Project Run IDs do not match.",
        })
        fatal_integrity = True

    recorded_manifest_sha = (
        input_project.get("manifest_sha256")
        or planning_data.get("manifest_sha256")
        or input_provenance.get("manifest_sha256")
    )
    if not isinstance(recorded_manifest_sha, str) or recorded_manifest_sha.lower() != expected_manifest_sha256:
        integrity_issues.append({
            "category": "SOURCE_CONFLICT", "field_path": "planning_input.provenance.manifest_sha256",
            "raw_value": deepcopy(recorded_manifest_sha), "evidence_ids": [],
            "reason": "The adapter's recorded Manifest SHA-256 does not match the caller's exact Manifest file SHA-256.",
        })
        fatal_integrity = True
    embedded_manifest_sha = manifest_data.get("manifest_sha256")
    if embedded_manifest_sha is not None and str(embedded_manifest_sha).lower() != expected_manifest_sha256:
        integrity_issues.append({
            "category": "SOURCE_CONFLICT", "field_path": "manifest.manifest_sha256",
            "raw_value": deepcopy(embedded_manifest_sha), "evidence_ids": [],
            "reason": "Manifest's own declared SHA-256 does not match the expected file SHA-256.",
        })
        fatal_integrity = True

    source_record_key = "intake_source" if source_type == "owner_intake" else "source_document"
    source_record = manifest_data.get(source_record_key)
    source_record = source_record if isinstance(source_record, Mapping) else {}
    manifest_source_sha = source_record.get("sha256")
    input_source_sha = (
        input_project.get("source_document_sha256")
        or planning_data.get("source_document_sha256")
        or input_provenance.get("source_document_sha256")
        or (input_project.get("frozen_docx_sha256")
            or planning_data.get("frozen_docx_sha256")
            or input_provenance.get("frozen_docx_sha256"))
    )
    input_source_type = (
        input_project.get("source_type")
        or planning_data.get("source_type")
        or input_provenance.get("source_type")
    )
    if not isinstance(manifest_source_sha, str) or manifest_source_sha.lower() != expected_source_sha256:
        integrity_issues.append({
            "category": "SOURCE_CONFLICT", "field_path": f"manifest.{source_record_key}.sha256",
            "raw_value": deepcopy(manifest_source_sha), "evidence_ids": [],
            "reason": "Manifest retained source SHA-256 does not match the exact source bytes.",
        })
        fatal_integrity = True
    if not isinstance(input_source_sha, str) or input_source_sha.lower() != expected_source_sha256:
        integrity_issues.append({
            "category": "SOURCE_CONFLICT", "field_path": "planning_input.provenance.source_document_sha256",
            "raw_value": deepcopy(input_source_sha), "evidence_ids": [],
            "reason": "Planning input retained source SHA-256 does not match the exact source bytes.",
        })
        fatal_integrity = True
    if input_source_type != source_type:
        integrity_issues.append({
            "category": "SOURCE_CONFLICT", "field_path": "planning_input.provenance.source_type",
            "raw_value": deepcopy(input_source_type), "evidence_ids": [],
            "reason": "Planning input source type does not match the retained Project Run source.",
        })
        fatal_integrity = True

    manifest_schema_issues = _validate_project_manifest_schema(manifest_data)
    integrity_issues.extend(manifest_schema_issues)
    fatal_integrity = fatal_integrity or bool(manifest_schema_issues)

    # Reject malformed collection shapes but retain absent collections for
    # partial-manifest review; a missing source never becomes an empty approval.
    for key in _COLLECTIONS:
        value = manifest_data.get(key)
        if value is not None and not isinstance(value, list):
            integrity_issues.append({
                "category": "SOURCE_EVIDENCE_MISSING", "field_path": key,
                "raw_value": deepcopy(value), "evidence_ids": [],
                "reason": f"Manifest.{key} must be an array when present.",
            })
            fatal_integrity = True
    for key in ("field_provenance", "profile_field_provenance"):
        value = manifest_data.get(key)
        if value is not None and not isinstance(value, Mapping):
            integrity_issues.append({
                "category": "SOURCE_EVIDENCE_MISSING", "field_path": key,
                "raw_value": deepcopy(value), "evidence_ids": [],
                "reason": f"Manifest.{key} must be an object when present.",
            })
            fatal_integrity = True
    if manifest_data.get("method") is not None and not isinstance(manifest_data.get("method"), Mapping):
        integrity_issues.append({
            "category": "SOURCE_EVIDENCE_MISSING", "field_path": "method",
            "raw_value": deepcopy(manifest_data.get("method")), "evidence_ids": [],
            "reason": "Manifest.method must be an object when present.",
        })
        fatal_integrity = True

    evidence_by_id, refs_by_id, evidence_issues, evidence_fatal = _validate_evidence_lineage(
        manifest_data, planning_data, expected_source_sha256, source_type
    )
    integrity_issues.extend(evidence_issues)
    fatal_integrity = fatal_integrity or evidence_fatal

    owner_approvals, owner_approval_issues = _owner_approvals(
        manifest_data, planning_data, expected_manifest_sha256,
        expected_source_sha256, source_type, refs_by_id,
    )

    # Literature EvidenceRefs attached to an already validated Lifecycle
    # DecisionRecord are a separate lineage class from Manifest/DOCX EvidenceRefs.
    # They must never be merged into refs_by_id above, which is deliberately
    # Frozen-DOCX-SHA-bound. This auxiliary view is used only to validate the
    # DecisionRecord's own source refs.
    decision_refs_by_id = dict(refs_by_id)
    raw_decision_refs = planning_data.get("decision_evidence_refs", [])
    if raw_decision_refs is not None and not isinstance(raw_decision_refs, list):
        integrity_issues.append({
            "category": "SOURCE_EVIDENCE_MISSING",
            "field_path": "planning_input.decision_evidence_refs",
            "raw_value": deepcopy(raw_decision_refs),
            "evidence_ids": [],
            "reason": "decision_evidence_refs must be an array of schema-valid EvidenceRefs.",
        })
        raw_decision_refs = []
        fatal_integrity = True
    for index, raw_ref in enumerate(raw_decision_refs or []):
        if not isinstance(raw_ref, Mapping):
            integrity_issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": f"planning_input.decision_evidence_refs[{index}]",
                "raw_value": deepcopy(raw_ref),
                "evidence_ids": [],
                "reason": "Decision EvidenceRef must be an object.",
            })
            fatal_integrity = True
            continue
        evidence_id = str(raw_ref.get("evidence_id") or "").strip()
        try:
            validate_object(raw_ref, "EvidenceRef")
        except (TypeError, ValueError) as exc:
            integrity_issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": f"planning_input.decision_evidence_refs[{index}]",
                "raw_value": deepcopy(dict(raw_ref)),
                "evidence_ids": [evidence_id] if evidence_id else [],
                "reason": f"Decision EvidenceRef does not satisfy the existing schema: {exc}",
            })
            fatal_integrity = True
            continue
        if not evidence_id:
            integrity_issues.append({
                "category": "SOURCE_EVIDENCE_MISSING",
                "field_path": f"planning_input.decision_evidence_refs[{index}]",
                "raw_value": deepcopy(dict(raw_ref)),
                "evidence_ids": [],
                "reason": "Decision EvidenceRef is missing evidence_id.",
            })
            fatal_integrity = True
            continue
        existing = decision_refs_by_id.get(evidence_id)
        if existing is not None and canonical_sha256(existing) != canonical_sha256(raw_ref):
            integrity_issues.append({
                "category": "SOURCE_CONFLICT",
                "field_path": f"planning_input.decision_evidence_refs[{index}]",
                "raw_value": deepcopy(dict(raw_ref)),
                "evidence_ids": [evidence_id],
                "reason": "Decision EvidenceRef conflicts with another current Project Run EvidenceRef.",
            })
            fatal_integrity = True
            continue
        decision_refs_by_id[evidence_id] = dict(raw_ref)

    # Only schema-valid, final approvals bound to the current exact EvidenceRefs
    # are supplied to ModelRecipe Planner. Stale approvals are rejected.
    approved_decisions: list[dict] = []
    rejected_decisions: list[dict] = []
    raw_approved = planning_data.get("approved_decisions", [])
    if raw_approved is not None and not isinstance(raw_approved, list):
        owner_approval_issues.append({
            "category": "SCIENTIFIC_DECISION_REQUIRED",
            "field_path": "planning_input.approved_decisions",
            "raw_value": deepcopy(raw_approved), "evidence_ids": [],
            "reason": "approved_decisions must be an array of existing DecisionRecord objects.",
        })
        raw_approved = []
    for index, raw in enumerate(raw_approved or []):
        if not isinstance(raw, Mapping):
            rejected_decisions.append({"field_path": f"approved_decisions[{index}]", "reason": "DecisionRecord is not an object."})
            continue
        valid, reason = _decision_record_is_current(raw, decision_refs_by_id, str(project_run_id or ""))
        if valid:
            decision = raw.get("decision_record") if isinstance(raw.get("decision_record"), Mapping) else raw
            approved_decisions.append(deepcopy(dict(decision)))
        else:
            decision = raw.get("decision_record") if isinstance(raw.get("decision_record"), Mapping) else raw
            rejected_decisions.append({
                "field_path": str(decision.get("subject") or f"approved_decisions[{index}]"),
                "decision_id": decision.get("decision_id"),
                "reason": reason or "DecisionRecord is not current.",
            })
            reason_text = str(reason or "").casefold()
            invalid_lineage = any(token in reason_text for token in (
                "evidenceref", "stale", "scoped", "different or unspecified project run",
                "dossier", "source sha", "lineage", "revision", "parent run",
            ))
            # A pending scientific choice is not a source conflict. But an attached
            # Lifecycle approval that claims to be final and fails its scope,
            # Dossier, revision or EvidenceRef checks is an integrity conflict;
            # it must not qualify for the read-only scientific-decision exception.
            category = "SOURCE_CONFLICT" if invalid_lineage else "SCIENTIFIC_DECISION_REQUIRED"
            owner_approval_issues.append({
                "category": category,
                "field_path": str(decision.get("subject") or f"approved_decisions[{index}]"),
                "raw_value": deepcopy(dict(decision)),
                "evidence_ids": [
                    str(ref.get("evidence_id")) for ref in decision.get("source_evidence_refs", [])
                    if isinstance(ref, Mapping) and ref.get("evidence_id")
                ],
                "reason": reason or "DecisionRecord is not a valid final approval.",
            })

    planner_result: dict
    if fatal_integrity:
        planner_result = {
            "status": "BLOCKED",
            "model_recipe": None,
            "decision_records": [],
            "decision_proposals": [],
            "evidence_gaps": [{
                "code": "SOURCE_LINEAGE_INVALID",
                "field_path": "source_lineage",
                "why_decisive": "Manifest, retained source, Project identity or EvidenceRef lineage did not validate.",
                "minimum_question": "Repair the immutable source lineage before planning can continue.",
            }],
            "implementation_gaps": [],
            "required_capabilities": [],
            "provenance": {"planner": "NOT_RUN_SOURCE_LINEAGE_BLOCKED"},
        }
    else:
        try:
            planner_result = plan_model_recipe_from_context(
                planning_data,
                capability_routes=capability_routes,
                approved_decisions=approved_decisions,
            )
            if not isinstance(planner_result, Mapping):
                raise TypeError("ModelRecipe Planner returned a non-mapping result")
            planner_result = _plain(planner_result, "model_recipe_planner_result")
        except Exception as exc:
            planner_result = {
                "status": "IMPLEMENTATION_GAP",
                "model_recipe": None,
                "decision_records": [],
                "decision_proposals": [],
                "evidence_gaps": [],
                "implementation_gaps": [{
                    "code": "MODEL_RECIPE_PLANNER_UNAVAILABLE",
                    "field_path": "model_recipe_planner",
                    "reason": f"{type(exc).__name__}: {exc}",
                }],
                "required_capabilities": [],
                "provenance": {"planner": "NOT_AVAILABLE"},
            }

    review_items: list[dict] = []
    proposals: list[dict] = []
    item_ids: set[str] = set()

    def append_item(item: dict) -> None:
        if item["item_id"] not in item_ids:
            item_ids.add(item["item_id"])
            review_items.append(item)

    def make_item(
        category: str,
        path: str,
        value: Any,
        ids: list[str],
        state: Mapping[str, Any] | None,
        why: str,
        *,
        blocking: bool = True,
        downstream: bool = False,
        critical: bool = True,
        required_decision: Any = None,
        required_capability: Any = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict:
        checks = []
        if recorded_manifest_sha and recorded_manifest_sha.lower() == expected_manifest_sha256:
            checks.append("MANIFEST_FILE_SHA_MATCHED_ADAPTER_PROVENANCE")
        if isinstance(manifest_source_sha, str) and manifest_source_sha.lower() == expected_source_sha256:
            checks.append("RETAINED_SOURCE_SHA_MATCHED")
            checks.append(
                "FROZEN_DOCX_SHA_MATCHED" if source_type == "document"
                else "OWNER_INTAKE_TOML_SHA_MATCHED"
            )
        if ids and all(item in refs_by_id for item in ids):
            checks.append("EVIDENCE_IDS_LOCATORS_AND_SOURCE_SHA_VERIFIED")
        return _new_item(
            category=category, field_path=path, raw_value=value,
            evidence_ids=ids, current_state=state, why=why,
            automatic_checks=checks, evidence_by_id=evidence_by_id,
            refs_by_id=refs_by_id, blocking=blocking,
            downstream_blocking=downstream, execution_critical=critical,
            required_decision=required_decision,
            required_capability=required_capability, extra=extra,
        )

    # Manifest byte/source integrity and owner acceptance are separate checks:
    # verifying a digest proves which bytes were read, not that the project owner
    # selected this document/version as the authoritative baseline.
    identity_path = "intake_source.identity" if source_type == "owner_intake" else "source_document.identity"
    identity_source_key = "intake_source" if source_type == "owner_intake" else "source_document"
    identity_source = manifest_data.get(identity_source_key)
    identity_source = identity_source if isinstance(identity_source, Mapping) else {}
    identity_value = {"file_name": identity_source.get("file_name"), "sha256": identity_source.get("sha256")}
    if source_type == "owner_intake":
        identity_value["source_type"] = "owner_intake"
    identity_approval = next((
        approval for approval in owner_approvals
        if _fields_match(approval["field_path"], identity_path)
        and canonical_sha256(approval["selected_value"]) == canonical_sha256(identity_value)
    ), None)
    append_item(make_item(
        "OWNER_CONFIRMATION_REQUIRED", identity_path, identity_value, [],
        {
            "owner_approval_status": "OWNER_APPROVED" if identity_approval else "PENDING",
            "approval_id": identity_approval.get("approval_id") if identity_approval else None,
            "approved_by": identity_approval.get("approved_by") if identity_approval else None,
        },
        (
            f"The exact {('Owner Intake TOML' if source_type == 'owner_intake' else 'Frozen DOCX')} filename and SHA are covered by a current owner approval bound to this Manifest."
            if identity_approval else
            f"The {('Owner Intake TOML' if source_type == 'owner_intake' else 'Frozen DOCX')} bytes and SHA are verified, but the project owner has not explicitly approved this source identity as the project baseline."
        ),
        blocking=identity_approval is None,
        extra={"source_manifest_path": identity_source_key, "resolution_status": "OWNER_APPROVED" if identity_approval else "OWNER_APPROVAL_PENDING"},
    ))
    plan_version = manifest_project.get("plan_version")
    if plan_version is not None:
        version_approval = next((
            approval for approval in owner_approvals
            if _fields_match(approval["field_path"], "project.plan_version")
            and canonical_sha256(approval["selected_value"]) == canonical_sha256(plan_version)
        ), None)
        append_item(make_item(
            "OWNER_CONFIRMATION_REQUIRED",
            "project.plan_version",
            plan_version,
            [],
            {
                "owner_approval_status": "OWNER_APPROVED" if version_approval else "PENDING",
                "approval_id": version_approval.get("approval_id") if version_approval else None,
            },
            (
                "The declared project plan version has a current owner approval."
                if version_approval else
                "The Manifest declares a project plan version, but no current owner approval record confirms it as the governing baseline."
            ),
            blocking=version_approval is None,
            extra={"source_manifest_path": "project.plan_version", "resolution_status": "OWNER_APPROVED" if version_approval else "OWNER_APPROVAL_PENDING"},
        ))
    source_document_record = manifest_data.get("source_document")
    source_document_record = source_document_record if isinstance(source_document_record, Mapping) else {}
    for version_key in ("version", "document_version", "revision"):
        version_value = source_document_record.get(version_key)
        if version_value is None:
            continue
        field_path = f"source_document.{version_key}"
        version_approval = next((
            approval for approval in owner_approvals
            if _fields_match(approval["field_path"], field_path)
            and canonical_sha256(approval["selected_value"]) == canonical_sha256(version_value)
        ), None)
        append_item(make_item(
            "OWNER_CONFIRMATION_REQUIRED", field_path, version_value, [],
            {"owner_approval_status": "OWNER_APPROVED" if version_approval else "PENDING",
             "approval_id": version_approval.get("approval_id") if version_approval else None},
            "A declared source-document version requires an explicit owner approval."
            if version_approval is None else
            "The declared source-document version has a current owner approval.",
            blocking=version_approval is None,
            extra={"source_manifest_path": f"source_document.{version_key}",
                   "resolution_status": "OWNER_APPROVED" if version_approval else "OWNER_APPROVAL_PENDING"},
        ))

    # Report all source/identity validation issues first. These are hard blockers.
    for issue in integrity_issues:
        append_item(make_item(
            issue["category"], issue["field_path"], issue.get("raw_value"),
            _ids(issue.get("evidence_ids")), {"status": "INVALID_SOURCE_LINEAGE"},
            issue["reason"],
        ))

    # Keep a visible, source-bound record for every accepted owner approval.
    for approval in owner_approvals:
        append_item(make_item(
            "OWNER_CONFIRMATION_REQUIRED", approval["field_path"],
            approval["selected_value"], approval["evidence_ids"],
            {
                "owner_approval_status": "OWNER_APPROVED",
                "approved_by": approval["approved_by"],
                "approval_id": approval["approval_id"],
                "source_kind": approval["source_kind"],
            },
            "This owner-baseline item has an explicit approval record bound to the current Manifest and Frozen DOCX; it is presented for audit and is not asked again.",
            blocking=False, critical=True,
            extra={"owner_approval": deepcopy(approval), "resolution_status": "OWNER_APPROVED"},
        ))
    for issue in owner_approval_issues:
        issue_state = {"status": "APPROVAL_NOT_ACCEPTED"}
        issue_extra = {}
        if issue["category"] == "OWNER_CONFIRMATION_REQUIRED":
            issue_state.update({
                "owner_approval_status": "PENDING",
                "resolution_status": "OWNER_APPROVAL_PENDING",
            })
            issue_extra["resolution_status"] = "OWNER_APPROVAL_PENDING"
        append_item(make_item(
            issue["category"], issue["field_path"], issue.get("raw_value"),
            _ids(issue.get("evidence_ids")), issue_state,
            issue["reason"], extra=issue_extra,
        ))

    claims = manifest_data.get("claims", [])
    claims = claims if isinstance(claims, list) else []
    claim_records: list[dict] = []
    grouped_claims: dict[str, list[dict]] = {}
    for index, raw in enumerate(claims):
        path = f"claims[{index}]"
        if not isinstance(raw, Mapping):
            append_item(make_item(
                "SOURCE_EVIDENCE_MISSING", path, raw, [],
                {"manifest_status": "MALFORMED"},
                "Claim entry is not an object; it cannot be assigned a field or verified against EvidenceRefs.",
            ))
            continue
        field_path = _field_path(raw, path)
        ids = _ids(raw.get("evidence_ids"), raw.get("evidence_id"))
        value = deepcopy(raw.get("value"))
        state = {"manifest_status": raw.get("status", "UNCONFIRMED"), "claim_id": raw.get("claim_id")}
        entry = {
            "field_path": field_path, "value": value, "evidence_ids": ids,
            "raw": deepcopy(dict(raw)), "state": state, "source_manifest_path": path,
        }
        claim_status = str(raw.get("status") or raw.get("claim_status") or "").strip().casefold()
        if claim_status == "mention_only":
            explicit_targets = []
            explicit_target = raw.get("target_id")
            if isinstance(explicit_target, str) and explicit_target.strip():
                explicit_targets = [explicit_target.strip()]
            elif isinstance(raw.get("target_ids"), list):
                explicit_targets = [
                    str(item).strip() for item in raw["target_ids"]
                    if isinstance(item, str) and item.strip()
                ]
            explicitly_other_target = bool(
                selected_target_id and explicit_targets
                and selected_target_id not in explicit_targets
            )
            target_referenced = bool(
                selected_target_id and not explicitly_other_target and (
                    selected_target_id in explicit_targets
                    or bool(set(ids).intersection(selected_target_evidence_ids))
                )
            )
            if not selected_target_id:
                append_item(make_item(
                    "MENTION_ONLY_AWAITING_TARGET_SELECTION", field_path, value, ids,
                    state,
                    "The source labels this record mention_only. It is not a confirmed scientific fact; target relevance will be evaluated after an exact Structure Selection exists.",
                    blocking=False, downstream=False, critical=False,
                    extra={
                        "claim_id": raw.get("claim_id"),
                        "claim_status": raw.get("status"),
                        "source_manifest_path": path,
                        "target_scope_status": "AWAITING_SELECTION",
                    },
                ))
            elif not target_referenced:
                append_item(make_item(
                    "MENTION_ONLY_OUT_OF_SCOPE", field_path, value, ids,
                    {**state, "selected_target_id": selected_target_id},
                    "This mention_only record is not explicitly assigned to or referenced by the currently selected target. It is retained for audit and is not promoted into the target's modeling facts.",
                    blocking=False, downstream=False, critical=False,
                    extra={
                        "claim_id": raw.get("claim_id"),
                        "claim_status": raw.get("status"),
                        "source_manifest_path": path,
                        "target_scope_status": "NOT_REFERENCED_BY_SELECTED_TARGET",
                        "selected_target_id": selected_target_id,
                    },
                ))
            else:
                evidence_refs_verified = bool(ids) and all(
                    item in refs_by_id for item in ids
                )
                review_identity = {
                    "selected_target_id": selected_target_id,
                    "claim_id": raw.get("claim_id"),
                    "field_path": field_path,
                    "raw_value": value,
                    "evidence_ref_ids": ids,
                    "source_manifest_path": path,
                }
                review_item_sha256 = canonical_sha256(review_identity)
                review_item = make_item(
                    "MENTION_ONLY_REQUIRES_OWNER_REVIEW", field_path, value, ids,
                    {
                        "manifest_status": "mention_only",
                        "claim_id": raw.get("claim_id"),
                        "selected_target_id": selected_target_id,
                    },
                    (
                        "This source record is mention_only and is explicitly referenced by the selected target. "
                        "Its EvidenceRefs are current and verifiable, but the fact is not source-confirmed; "
                        "an exact, payload-bound Owner decision is required before downstream use."
                        if evidence_refs_verified else
                        "This source record is mention_only and is explicitly referenced by the selected target, "
                        "but it has no complete, verifiable EvidenceRef set. It remains blocked until the Owner "
                        "explicitly approves this exact fact through the payload-bound review channel; this "
                        "approval does not create or repair an EvidenceRef."
                    ),
                    blocking=True, downstream=True, critical=True,
                    required_decision={
                        "type": "EXPLICIT_OWNER_REVIEW",
                        "target_id": selected_target_id,
                        "item_id": None,
                    },
                    extra={
                        "claim_id": raw.get("claim_id"),
                        "claim_status": raw.get("status"),
                        "source_manifest_path": path,
                        "selected_target_id": selected_target_id,
                        "target_scope_status": "TARGET_REFERENCED",
                        "source_evidence_status": (
                            "VERIFIED_EVIDENCE_REFS" if evidence_refs_verified
                            else "NO_COMPLETE_VERIFIABLE_EVIDENCE_REFS"
                        ),
                        "target_review_item_sha256": review_item_sha256,
                        "target_owner_review_status": "PENDING_OWNER_REVIEW",
                    },
                )
                review_item["required_decision"]["item_id"] = review_item["item_id"]
                matching_reviews = []
                for review in review_records:
                    payload = review.get("payload")
                    authorization = review.get("authorization")
                    if not isinstance(payload, Mapping) or not isinstance(authorization, Mapping):
                        continue
                    payload_sha = str(review.get("decision_payload_sha256") or "").lower()
                    if (
                        canonical_sha256(payload) != payload_sha
                        or payload.get("project_id") != str(input_project_id or "")
                        or payload.get("project_run_id") != str(project_run_id or "")
                        or payload.get("target_id") != selected_target_id
                        or payload.get("manifest_sha256") != expected_manifest_sha256
                        or payload.get("source_sha256") != expected_source_sha256
                        or authorization.get("authorized") is not True
                        or authorization.get("explicit_confirmation") is not True
                        or authorization.get("project_id") != payload.get("project_id")
                        or authorization.get("project_run_id") != payload.get("project_run_id")
                        or authorization.get("target_id") != selected_target_id
                        or authorization.get("decision_payload_sha256") != payload_sha
                        or authorization.get("principal") != payload.get("owner_identity")
                        or authorization.get("authority") != payload.get("owner_authority")
                        or authorization.get("decision_key") != payload.get("decision_key")
                        or not str(authorization.get("authorization_id") or "").strip()
                        or not str(authorization.get("provider") or "").strip()
                        or not str(authorization.get("confirmation_method") or "").strip()
                        or not str(authorization.get("actor_trust") or "").strip()
                        or not str(authorization.get("verified_at") or "").strip()
                        or payload.get("disposition") not in {"APPROVE", "REJECT"}
                    ):
                        continue
                    entries = payload.get("items")
                    if not isinstance(entries, list):
                        continue
                    if any(
                        isinstance(item, Mapping)
                        and item.get("item_id") == review_item["item_id"]
                        and item.get("review_item_sha256") == review_item_sha256
                        for item in entries
                    ):
                        matching_reviews.append(review)
                if len(matching_reviews) > 1:
                    raise ValueError("multiple target-scoped Owner reviews claim the same mention_only item")
                if matching_reviews:
                    action = matching_reviews[0]
                    disposition = str((action.get("payload") or {}).get("disposition") or "")
                    review_item["target_owner_review_status"] = (
                        "OWNER_APPROVED_FOR_TARGET" if disposition == "APPROVE"
                        else "OWNER_REJECTED_FOR_TARGET" if disposition == "REJECT"
                        else "INVALID_OWNER_REVIEW_DISPOSITION"
                    )
                    review_item["target_owner_review_record_id"] = action.get("review_record_id")
                    review_item["target_owner_identity"] = (action.get("payload") or {}).get("owner_identity")
                    review_item["target_owner_authorization_id"] = (
                        (action.get("authorization") or {}).get("authorization_id")
                    )
                    if disposition == "APPROVE":
                        review_item["blocks_evidence_review"] = False
                        review_item["blocks_downstream_execution"] = False
                append_item(review_item)
            continue
        claim_records.append(entry)
        grouped_claims.setdefault(field_path, []).append(entry)

    confirmed_claim_count = 0
    for field_path, records in sorted(grouped_claims.items()):
        distinct: dict[str, dict] = {}
        for record in records:
            distinct.setdefault(canonical_sha256(record["value"]), record)
        multi = len(distinct) > 1
        all_source_valid = all(
            record["evidence_ids"]
            and all(item in refs_by_id for item in record["evidence_ids"])
            for record in records
        )
        owner_match = any(
            _fields_match(approval["field_path"], field_path)
            and canonical_sha256(approval["selected_value"]) in distinct
            for approval in owner_approvals
        )
        approved = next((
            record for record in approved_decisions
            if _fields_match(str(record.get("subject") or ""), field_path)
            and canonical_sha256(record.get("selected_value")) in distinct
        ), None)
        owner_resolution = next((
            approval for approval in owner_approvals
            if _is_owner_field(field_path)
            and _fields_match(approval["field_path"], field_path)
            and canonical_sha256(approval["selected_value"]) in distinct
        ), None)
        if multi and all_source_valid:
            if owner_resolution is not None:
                category = "OWNER_CONFIRMATION_REQUIRED"
                resolution_status = "OWNER_APPROVED"
                blocking = False
                reason = "Multiple source-backed baseline values exist, and the current owner record explicitly selects one of them."
            else:
                category = "SCIENTIFIC_DECISION_REQUIRED"
                resolution_status = "APPROVED_BY_USER" if approved else "AWAITING_USER_APPROVAL"
                # A genuine scientific choice remains a downstream execution
                # blocker, but it does not invalidate the underlying source evidence
                # package. The exact alternative still requires an approved DecisionRecord.
                blocking = False
                downstream = approved is None
                reason = (
                    "Multiple source-backed values exist for this field. An applicable schema-valid approved DecisionRecord must select the current alternative before downstream execution."
                    if downstream else
                    "Multiple source-backed values were compared; the existing APPROVED_BY_USER DecisionRecord selects one current candidate."
                )
            candidate_list = [
                {"value": item["value"], "evidence_ids": item["evidence_ids"]}
                for item in records
            ]
            append_item(make_item(
                category, field_path, [item["value"] for item in records],
                list(dict.fromkeys(eid for item in records for eid in item["evidence_ids"])),
                {"manifest_statuses": [item["state"]["manifest_status"] for item in records],
                 "decision_status": resolution_status,
                 "resolution_status": resolution_status,
                 "owner_approval_id": owner_resolution.get("approval_id") if owner_resolution else None},
                reason, blocking=blocking, downstream=downstream if multi and all_source_valid else False,
                required_decision=(
                    {"type": "APPROVED_BY_USER DecisionRecord", "field_path": field_path}
                    if category == "SCIENTIFIC_DECISION_REQUIRED" else None
                ),
                extra={"source_backed_candidates": candidate_list, "resolution_status": resolution_status},
            ))
            if owner_resolution is None and approved is None and not any(
                _fields_match(str(proposal.get("subject") or ""), field_path)
                for proposal in planner_result.get("decision_proposals", [])
            ):
                proposals.append(_proposal_from_candidates(field_path, [
                    {"value": item["value"], "evidence_ids": item["evidence_ids"]}
                    for item in records
                ], refs_by_id=refs_by_id))
            continue

        for record in records:
            ids = record["evidence_ids"]
            source_valid = bool(ids) and all(item in refs_by_id for item in ids)
            status = str(record["state"].get("manifest_status") or "").upper()
            is_confirmed = status in _CONFIRMED and source_valid
            if not source_valid:
                category = "SOURCE_EVIDENCE_MISSING"
                resolution_status = "SOURCE_NOT_VERIFIABLE"
                blocking = True
                why = "Claim has no complete, current EvidenceRef set with exact source SHA and locator; source text alone cannot confirm it."
            elif owner_match:
                category = "OWNER_CONFIRMATION_REQUIRED"
                resolution_status = "OWNER_APPROVED"
                blocking = False
                why = "The exact field/value is covered by an owner approval record bound to this Manifest and Frozen DOCX."
            else:
                category = "SOURCE_BACKED_FACT"
                resolution_status = "SOURCE_CONFIRMED" if is_confirmed else "SOURCE_BACKED_UNCONFIRMED"
                blocking = not is_confirmed
                why = (
                    "The claim is confirmed against its exact source EvidenceRefs. This confirms what the source says, not that the scientific proposition is inherently correct."
                    if is_confirmed else
                    "The source explicitly contains this value, but the Manifest claim is not formally confirmed; the extracted excerpt does not itself grant approval."
                )
            if is_confirmed:
                confirmed_claim_count += 1
            append_item(make_item(
                category, field_path, record["value"], ids,
                {**record["state"], "resolution_status": resolution_status},
                why, blocking=blocking, critical=True,
                required_decision=(
                    {"type": "owner approval", "field_path": field_path}
                    if category == "OWNER_CONFIRMATION_REQUIRED" else None
                ),
                extra={
                    "claim_id": record["raw"].get("claim_id"),
                    "claim_status": record["raw"].get("status"),
                    "source_manifest_path": record["source_manifest_path"],
                    "resolution_status": resolution_status,
                },
            ))

    explicit_goal_count = 0
    for key in ("scientific_goals", "scientific_goal", "research_goal", "research_question"):
        if key not in manifest_data:
            continue
        raw = manifest_data[key]
        values = raw if isinstance(raw, list) else [raw]
        for index, entry in enumerate(values):
            path = f"{key}[{index}]" if isinstance(raw, list) else key
            if isinstance(entry, Mapping):
                field_path = _field_path(entry, path)
                value = deepcopy(entry.get("value", entry.get("raw_value")))
                ids = _ids(entry.get("evidence_ids"), entry.get("evidence_id"))
                status = str(entry.get("status") or entry.get("claim_status") or "").upper()
            else:
                field_path, value, ids, status = path, deepcopy(entry), [], ""
            valid = bool(ids) and all(item in refs_by_id for item in ids)
            confirmed = valid and status in _CONFIRMED
            append_item(make_item(
                "SOURCE_BACKED_FACT" if valid else "SOURCE_EVIDENCE_MISSING",
                field_path, value, ids,
                {"manifest_status": status or "UNCONFIRMED",
                 "resolution_status": "SOURCE_CONFIRMED" if confirmed else
                 "SOURCE_BACKED_UNCONFIRMED" if valid else "SOURCE_NOT_VERIFIABLE"},
                "Explicit top-level goal is confirmed against exact source EvidenceRefs."
                if confirmed else
                "Explicit top-level goal is retained but is not a formally confirmed, source-bound Claim."
                if valid else
                "Explicit top-level goal has no complete EvidenceRef set; goals are not inferred from headings or general prose.",
                blocking=not confirmed,
                extra={"source_manifest_path": path},
            ))
            explicit_goal_count += 1
            confirmed_claim_count += int(confirmed)

    # Structured source records and unresolved parser output are retained as
    # individual review items. A missing field is never silently discarded.
    seen_paths = {f"claims[{index}]" for index in range(len(claims))}
    for collection in (
        "unresolved_definitions", "unresolved_structured_fields",
        "systems", "models", "tasks", "scientific_constraints", "task_count_claims",
    ):
        raw_items = manifest_data.get(collection, [])
        if not isinstance(raw_items, list):
            continue
        for index, raw in enumerate(raw_items):
            path = f"{collection}[{index}]"
            if path in seen_paths:
                continue
            seen_paths.add(path)
            if not isinstance(raw, Mapping):
                append_item(make_item(
                    "SOURCE_EVIDENCE_MISSING", path, raw, [],
                    {"manifest_status": "MALFORMED"},
                    f"{collection} entry is not an object and cannot be reviewed as a structured record.",
                ))
                continue
            field_path = _field_path(raw, path)
            ids = _ids(raw.get("evidence_ids"), raw.get("evidence_id"))
            value = raw.get("value", raw)
            source_valid = bool(ids) and all(item in refs_by_id for item in ids)
            owner_match = any(
                _fields_match(approval["field_path"], field_path)
                and canonical_sha256(approval["selected_value"]) == canonical_sha256(value)
                for approval in owner_approvals
            )
            accepted_decision = next((
                item for item in approved_decisions
                if _fields_match(str(item.get("subject") or ""), field_path)
            ), None)
            unresolved_science_definition = (
                collection == "unresolved_definitions" and _is_science_field(field_path)
            )
            if unresolved_science_definition and accepted_decision is not None:
                category = "SCIENTIFIC_DECISION_REQUIRED"
                state = {
                    "manifest_status": raw.get("status", "UNRESOLVED"),
                    "decision_status": "APPROVED_BY_USER",
                    "decision_record_id": accepted_decision.get("decision_id"),
                    "resolution_status": "APPROVED_BY_USER",
                }
                why = (
                    "This unresolved scientific definition is resolved by the exact child-Run "
                    "APPROVED_BY_USER DecisionRecord. Its immutable Dossier, selected option, "
                    "direct parent lineage and source EvidenceRefs were validated before review."
                )
                blocking = False
            elif unresolved_science_definition:
                category = "SCIENTIFIC_DECISION_REQUIRED"
                state = {
                    "manifest_status": raw.get("status", "UNRESOLVED"),
                    "decision_status": "PENDING",
                    "resolution_status": "SCIENTIFIC_DECISION_PENDING",
                }
                why = (
                    "This is an unresolved scientific definition, not a source-backed fact. "
                    "It requires literature/evidence comparison and an explicit Decision Dossier "
                    "approval; no value is inferred from the missing field."
                )
                blocking = True
            elif not source_valid:
                category = "SOURCE_EVIDENCE_MISSING"
                state = {"manifest_status": raw.get("status", "UNRESOLVED")}
                why = "Structured record lacks a complete, current EvidenceRef set; its meaning and source cannot be confirmed."
                blocking = True
            elif owner_match or _is_owner_field(field_path, raw):
                category = "OWNER_CONFIRMATION_REQUIRED"
                state = {"manifest_status": raw.get("status", "UNRESOLVED"),
                         "owner_approval_status": "OWNER_APPROVED" if owner_match else "PENDING"}
                why = "This project-baseline/profile field requires an explicit owner approval record; source text or a profile value alone is not approval."
                blocking = not owner_match
            else:
                category = "SOURCE_BACKED_FACT"
                structured_status = str(raw.get("status") or "").upper()
                is_confirmed = structured_status in _CONFIRMED
                state = {
                    "manifest_status": raw.get("status", "UNCONFIRMED"),
                    "resolution_status": "SOURCE_CONFIRMED" if is_confirmed else "SOURCE_BACKED_UNCONFIRMED",
                }
                why = (
                    "Structured record is explicitly source-confirmed against its exact EvidenceRefs; this confirms the source statement, not scientific correctness."
                    if is_confirmed else
                    "Structured record is source-backed, but the source record does not itself establish confirmation or scientific correctness."
                )
                blocking = not is_confirmed
            append_item(make_item(
                category, field_path, value, ids, state, why, blocking=blocking,
                extra={"source_manifest_path": path, "raw_record": deepcopy(dict(raw))},
            ))
            seen_paths.add(path)
            if category in {"SOURCE_EVIDENCE_MISSING", "SCIENTIFIC_DECISION_REQUIRED"} and _is_science_field(field_path):
                proposal = _proposal_from_candidates(field_path, [], refs_by_id=refs_by_id)
                proposal["evidence_ids"] = list(ids)
                proposal["source_evidence_refs"] = [
                    deepcopy(refs_by_id[item]) for item in ids if item in refs_by_id
                ]
                proposals.append(proposal)

    # Preserve nested Method claims and values without inventing semantic mappings.
    method = manifest_data.get("method")
    if isinstance(method, Mapping):
        for field, raw in sorted(method.items(), key=lambda item: str(item[0])):
            path = f"method.{field}"
            if isinstance(raw, Mapping) and isinstance(raw.get("claims"), list):
                for index, claim in enumerate(raw["claims"]):
                    claim_path = f"{path}.claims[{index}]"
                    if not isinstance(claim, Mapping):
                        append_item(make_item(
                            "SOURCE_EVIDENCE_MISSING", claim_path, claim, [],
                            {"manifest_status": "MALFORMED"},
                            "Nested method claim is not an object.",
                        ))
                        continue
                    value = claim.get("value")
                    ids = _ids(claim.get("evidence_ids"), claim.get("evidence_id"))
                    valid = bool(ids) and all(item in refs_by_id for item in ids)
                    status = str(claim.get("status") or "").upper()
                    confirmed = valid and status in _CONFIRMED
                    owner_match = any(
                        _fields_match(approval["field_path"], claim_path)
                        and canonical_sha256(approval["selected_value"]) == canonical_sha256(value)
                        for approval in owner_approvals
                    )
                    category = (
                        "SOURCE_EVIDENCE_MISSING" if not valid else
                        "OWNER_CONFIRMATION_REQUIRED" if _is_owner_field(claim_path, claim) else
                        "SOURCE_BACKED_FACT"
                    )
                    blocking = not valid or (not confirmed and not owner_match)
                    if owner_match:
                        category = "OWNER_CONFIRMATION_REQUIRED"
                    append_item(make_item(
                        category, claim_path, value, ids,
                        {"manifest_status": claim.get("status", "UNCONFIRMED"),
                         "resolution_status": "OWNER_APPROVED" if owner_match else
                         "SOURCE_CONFIRMED" if confirmed else "SOURCE_BACKED_UNCONFIRMED"},
                        "Nested method claim is not confirmed by source lineage or an applicable owner approval."
                        if blocking else
                        "Nested method claim is confirmed against the exact source lineage.",
                        blocking=blocking,
                        extra={"claim_id": claim.get("claim_id"), "source_manifest_path": claim_path},
                    ))
            elif isinstance(raw, Mapping) and isinstance(raw.get("values"), list):
                for index, value in enumerate(raw["values"]):
                    path_value = f"{path}.values[{index}]"
                    ids = _ids(raw.get("evidence_ids"))
                    valid = bool(ids) and all(item in refs_by_id for item in ids)
                    append_item(make_item(
                        "SOURCE_BACKED_FACT" if valid else "SOURCE_EVIDENCE_MISSING",
                        path_value, value, ids, {"manifest_status": "UNCONFIRMED"},
                        "Method values are preserved but require explicit source confirmation."
                        if valid else
                        "Method value has no verified source EvidenceRef.",
                        blocking=True,
                    ))
            else:
                ids = _ids(raw.get("evidence_ids")) if isinstance(raw, Mapping) else []
                append_item(make_item(
                    "SOURCE_BACKED_FACT" if ids and all(item in refs_by_id for item in ids) else "SOURCE_EVIDENCE_MISSING",
                    path, raw, ids, {"manifest_status": "UNCONFIRMED"},
                    "Method field is retained verbatim; no scientific interpretation or default is inferred.",
                    blocking=True,
                ))

    # Preserve the profile overlay and field-level provenance as separate
    # owner/source records. A Profile value is not DOCX evidence by itself.
    profile_overlay = manifest_data.get("profile_overlay")
    if isinstance(profile_overlay, Mapping):
        overlay_values = profile_overlay.get("values")
        if isinstance(overlay_values, Mapping):
            for field, value in sorted(overlay_values.items(), key=lambda item: str(item[0])):
                field_path = f"profile_overlay.values.{field}"
                owner_match = any(
                    _fields_match(item["field_path"], field_path)
                    and canonical_sha256(item["selected_value"]) == canonical_sha256(value)
                    for item in owner_approvals
                )
                append_item(make_item(
                    "OWNER_CONFIRMATION_REQUIRED", field_path, value, [],
                    {"owner_approval_status": "OWNER_APPROVED" if owner_match else "PENDING",
                     "profile_version": profile_overlay.get("profile_version")},
                    "Profile-derived baseline value requires an explicit owner approval bound to the current source lineage; a profile value alone is not approval.",
                    blocking=not owner_match,
                    extra={"source_manifest_path": field_path, "profile_source": profile_overlay.get("profile_source")},
                ))

    profile_provenance = manifest_data.get("profile_field_provenance")
    if isinstance(profile_provenance, Mapping):
        for field, raw in sorted(profile_provenance.items(), key=lambda item: str(item[0])):
            field_path = str(field)
            if not isinstance(raw, Mapping):
                append_item(make_item(
                    "OWNER_CONFIRMATION_REQUIRED", f"profile_field_provenance.{field}",
                    raw, [], {"owner_approval_status": "PENDING"},
                    "Profile field provenance is malformed and cannot establish approval.",
                ))
                continue
            ids = _ids(raw.get("evidence_ids"))
            status = str(raw.get("status") or raw.get("source_kind") or "").casefold()
            owner_match = any(_fields_match(item["field_path"], field_path) for item in owner_approvals)
            if status == "docx_evidence":
                source_valid = bool(ids) and all(item in refs_by_id for item in ids)
                already_confirmed = any(
                    _fields_match(item["field_path"], field_path)
                    and item["category"] == "SOURCE_BACKED_FACT"
                    and item["current_state"].get("resolution_status") == "SOURCE_CONFIRMED"
                    for item in review_items
                )
                category = "SOURCE_BACKED_FACT" if source_valid else "SOURCE_EVIDENCE_MISSING"
                blocking = not (source_valid and already_confirmed)
                why = (
                    "Profile provenance points to DOCX evidence already confirmed by the corresponding source Claim."
                    if source_valid and already_confirmed else
                    "Profile field provenance points to DOCX evidence; it remains subject to an explicit, confirmed Claim."
                    if source_valid else
                    "Profile field provenance references missing or unverified DOCX EvidenceRefs."
                )
            elif status == "profile":
                category = "OWNER_CONFIRMATION_REQUIRED"
                blocking = not owner_match
                why = "Profile-only field requires an explicit owner approval."
            elif status == "unresolved":
                category = "SOURCE_EVIDENCE_MISSING"
                blocking = True
                why = "Profile field provenance is explicitly unresolved."
            else:
                category = "OWNER_CONFIRMATION_REQUIRED"
                blocking = not owner_match
                why = "Absent or unknown profile provenance cannot be promoted to an approved baseline."
            append_item(make_item(
                category, field_path, deepcopy(dict(raw)), ids,
                {"profile_provenance_status": status,
                 "owner_approval_status": "OWNER_APPROVED" if owner_match else "PENDING"},
                why, blocking=blocking,
                extra={"source_manifest_path": f"profile_field_provenance.{field}"},
            ))

    # Manifest diagnostics are classified by their explicit code/field rather
    # than silently flattened into generic parser output.
    diagnostics = manifest_data.get("diagnostics", [])
    if isinstance(diagnostics, list):
        for index, raw in enumerate(diagnostics):
            path = f"diagnostics[{index}]"
            if not isinstance(raw, Mapping):
                append_item(make_item(
                    "SOURCE_EVIDENCE_MISSING", path, raw, [],
                    {"status": "MALFORMED"},
                    "Manifest diagnostic is not an object.",
                ))
                seen_paths.add(path)
                continue
            code = str(raw.get("code") or "").upper()
            field_path = _field_path(raw, str(raw.get("field") or path))
            ids = _ids(raw.get("evidence_ids"))
            if not ids and isinstance(raw.get("evidence"), list):
                ids = [
                    str(entry.get("evidence_id"))
                    for entry in raw["evidence"]
                    if isinstance(entry, Mapping) and entry.get("evidence_id")
                ]
            owner_match = any(_fields_match(item["field_path"], field_path) for item in owner_approvals)
            approved_diagnostic_decision = next((
                item for item in approved_decisions
                if _fields_match(str(item.get("subject") or ""), field_path)
            ), None)
            if code == "WP1_FRAGMENT_SPIN_COUNT_MISMATCH":
                mode_approval = next((
                    item for item in owner_approvals
                    if item["field_path"].endswith("wp1_fragment_spin_count_resolution")
                ), None)
                selected_approval = next((
                    item for item in owner_approvals
                    if item["field_path"].endswith("wp1_selected_fragment_spin_candidates")
                ), None)
                mode = mode_approval.get("selected_value") if mode_approval else None
                selected = selected_approval.get("selected_value") if selected_approval else None
                candidate_ids = raw.get("candidate_ids")
                candidate_ids = candidate_ids if isinstance(candidate_ids, list) else []
                if mode == "retain_all_six":
                    spin_resolution_valid = (
                        len(candidate_ids) == 6
                        and isinstance(selected, list)
                        and selected == candidate_ids
                    )
                elif mode == "select_four_explicitly":
                    spin_resolution_valid = (
                        isinstance(selected, list)
                        and len(selected) == 4
                        and len(set(selected)) == 4
                        and set(selected).issubset(set(candidate_ids))
                    )
                else:
                    spin_resolution_valid = False
                owner_match = bool(
                    mode_approval and selected_approval and spin_resolution_valid
                )
            if any(token in code for token in ("BUILDER", "TOOL_UNAVAILABLE", "DEPENDENCY_UNAVAILABLE")):
                category = "TOOL_UNAVAILABLE" if "UNAVAILABLE" in code else "IMPLEMENTATION_GAP"
                blocking = False
                downstream = True
                why = str(raw.get("message") or raw.get("reason") or "Manifest diagnostic identifies an unavailable software capability.")
            elif any(token in code for token in ("SOURCE_CONFLICT", "EVIDENCE_CONFLICT", "SHA_MISMATCH", "LOCATOR_INVALID")):
                category = "SOURCE_CONFLICT"
                blocking = True
                downstream = False
                why = str(raw.get("message") or raw.get("reason") or "Manifest diagnostic reports conflicting or unverifiable source lineage.")
            elif owner_match or _is_owner_field(field_path):
                category = "OWNER_CONFIRMATION_REQUIRED"
                blocking = not owner_match
                downstream = False
                why = (
                    "The diagnostic's owner-baseline field is covered by a current owner approval."
                    if owner_match else
                    str(raw.get("message") or "This baseline/scope diagnostic requires a recorded owner approval.")
                )
            elif _is_science_field(field_path) and approved_diagnostic_decision is not None:
                category = "SCIENTIFIC_DECISION_REQUIRED"
                blocking = False
                downstream = False
                why = (
                    "The exact field's scientific diagnostic is resolved by the current child-Run "
                    "APPROVED_BY_USER DecisionRecord, whose Dossier, selected option, direct parent "
                    "revision and source EvidenceRefs were validated before this package was built."
                )
            elif _is_science_field(field_path):
                category = "SCIENTIFIC_DECISION_REQUIRED"
                blocking = True
                downstream = False
                why = str(raw.get("message") or raw.get("reason") or "A scientific planning diagnostic requires evidence comparison or a formal DecisionRecord.")
            else:
                category = "SOURCE_EVIDENCE_MISSING"
                blocking = bool(raw.get("blocks_execution", True))
                downstream = False
                why = str(raw.get("message") or raw.get("reason") or "Manifest diagnostic requires source or planning review.")
            append_item(make_item(
                category, field_path, dict(raw), ids,
                {"diagnostic_code": code, "severity": raw.get("severity"),
                 "owner_approval_status": "OWNER_APPROVED" if owner_match else "PENDING",
                 "decision_record_id": (
                     approved_diagnostic_decision.get("decision_id")
                     if approved_diagnostic_decision else None
                 ),
                 "decision_status": (
                     "APPROVED_BY_USER" if approved_diagnostic_decision else "PENDING"
                 ),
                 "resolution_status": (
                     "OWNER_APPROVED" if owner_match else
                     "APPROVED_BY_USER" if approved_diagnostic_decision else
                     "OWNER_APPROVAL_PENDING"
                 )},
                why, blocking=blocking, downstream=downstream,
                required_decision={"type": "APPROVED_BY_USER DecisionRecord", "field_path": field_path}
                if category == "SCIENTIFIC_DECISION_REQUIRED" else None,
                required_capability={"diagnostic_code": code}
                if category in {"IMPLEMENTATION_GAP", "TOOL_UNAVAILABLE"} else None,
                extra={"source_manifest_path": path},
            ))
            seen_paths.add(path)
            if category == "SCIENTIFIC_DECISION_REQUIRED":
                proposals.append(_proposal_from_candidates(
                    field_path, [], refs_by_id=refs_by_id,
                    question=str(raw.get("message") or f"Resolve the scientific decision for {field_path}."),
                ))

    # Profile reconciliation is a provenance stream, not an approval. DOCX and
    # Owner Intake use different evidence/status fields and are interpreted separately.
    reconciliations = manifest_data.get("profile_reconciliation", [])
    if isinstance(reconciliations, list):
        for index, raw in enumerate(reconciliations):
            path = f"profile_reconciliation[{index}]"
            if not isinstance(raw, Mapping):
                append_item(make_item(
                    "SOURCE_EVIDENCE_MISSING", path, raw, [],
                    {"status": "MALFORMED"},
                    "Profile reconciliation entry is not an object.",
                ))
                continue
            field_path = _field_path(raw, path)
            owner_intake_reconciliation = source_type == "owner_intake"
            ids = _ids(
                raw.get("intake_evidence_ids") if owner_intake_reconciliation
                else raw.get("docx_evidence_ids")
            )
            status = str(raw.get("status") or "not_compared").casefold()
            owner_match = any(
                _fields_match(approval["field_path"], field_path)
                and canonical_sha256(approval["selected_value"]) == canonical_sha256(raw.get("profile_value"))
                for approval in owner_approvals
            )
            valid = bool(ids) and all(item in refs_by_id for item in ids)
            if status == "conflict":
                category = "SOURCE_CONFLICT"
                blocking = True
                why = (
                    "Manifest explicitly reports an Owner Intake/Profile conflict; neither value is selected by this review layer."
                    if owner_intake_reconciliation else
                    "Manifest explicitly reports a DOCX/Profile conflict; neither value is selected by this review layer."
                )
            elif owner_match:
                category = "OWNER_CONFIRMATION_REQUIRED"
                blocking = False
                why = "The profile value is covered by a source-bound owner approval record."
            elif owner_intake_reconciliation and status in {
                "profile_only", "both_missing", "owner_decision_pending"
            }:
                category = "OWNER_CONFIRMATION_REQUIRED"
                blocking = True
                why = {
                    "profile_only": "The value exists only in the Project Profile; it is not Owner Intake evidence and needs explicit owner confirmation.",
                    "both_missing": "Neither Owner Intake nor the Project Profile supplies this field; it remains an owner decision.",
                    "owner_decision_pending": "Owner Intake marks this field as requiring an explicit owner decision; Profile agreement does not approve it.",
                }[status]
            elif not owner_intake_reconciliation and (
                status in {"profile_only", "needs_review", "not_compared"}
                or raw.get("docx_status") in {"absent", "unresolved"}
            ):
                category = "OWNER_CONFIRMATION_REQUIRED"
                blocking = True
                why = "Profile-derived baseline value has no resolved DOCX comparison or explicit owner approval."
            elif valid:
                already_confirmed = any(
                    _fields_match(item["field_path"], field_path)
                    and item["category"] == "SOURCE_BACKED_FACT"
                    and item["current_state"].get("resolution_status") == "SOURCE_CONFIRMED"
                    for item in review_items
                )
                category = "SOURCE_BACKED_FACT"
                blocking = not already_confirmed
                why = (
                    "Owner Intake evidence is present, but reconciliation does not itself confirm the underlying Claim."
                    if owner_intake_reconciliation and not already_confirmed else
                    "Owner Intake/Profile values are consistent and the corresponding Claim is already source-confirmed."
                    if owner_intake_reconciliation else
                    "DOCX/Profile values are consistent and the corresponding Claim is already source-confirmed."
                    if already_confirmed else
                    "DOCX/Profile values are recorded as consistent, but reconciliation does not itself confirm the underlying execution-critical Claim."
                )
            elif owner_intake_reconciliation and status == "intake_only":
                category = "SOURCE_EVIDENCE_MISSING"
                blocking = True
                why = "The Owner Intake value is explicit, but its field EvidenceRef is missing or unverified."
            else:
                category = "SOURCE_EVIDENCE_MISSING"
                blocking = True
                why = "Profile reconciliation cites missing or unverified source EvidenceRefs."
            append_item(make_item(
                category, field_path, {
                    "profile_value": deepcopy(raw.get("profile_value")),
                    "profile_source": raw.get("profile_source"),
                    "docx_status": raw.get("docx_status"),
                    "intake_status": raw.get("intake_status"),
                    "reconciliation_status": raw.get("status"),
                }, ids,
                {"reconciliation_status": raw.get("status"),
                 "reconciliation_source_type": source_type,
                 "owner_approval_status": "OWNER_APPROVED" if owner_match else "PENDING"},
                why, blocking=blocking,
                extra={"source_manifest_path": path, "raw_reconciliation": deepcopy(dict(raw))},
            ))

    # PR #52's model_targets collection is a source-cited requested scope,
    # not a generic unknown scientific field. Validate its current EvidenceRefs
    # here, but leave actual target selection to the existing StructureSelection
    # lifecycle. A verified target is visible as a downstream Owner action; it
    # neither blocks Evidence Review nor authorizes Builder execution.
    raw_model_targets = manifest_data.get("model_targets")
    target_entries: list[tuple[str, Any]] = []
    if isinstance(raw_model_targets, list):
        target_entries = [
            (f"model_targets[{index}]", raw)
            for index, raw in enumerate(raw_model_targets)
        ]
    elif isinstance(raw_model_targets, Mapping):
        descriptor_keys = {"target_id", "model_id", "system_id", "name", "model_type"}
        if descriptor_keys.intersection(raw_model_targets):
            target_entries = [("model_targets", raw_model_targets)]
        else:
            target_entries = [
                (f"model_targets.{key}", raw)
                for key, raw in sorted(raw_model_targets.items(), key=lambda item: str(item[0]))
            ]
    elif raw_model_targets is not None:
        append_item(make_item(
            "SOURCE_EVIDENCE_MISSING", "model_targets", raw_model_targets, [],
            {"target_scope_status": "INVALID"},
            "Manifest.model_targets must be an array or a target-id keyed object; target records cannot be inferred.",
        ))

    # PR #52 represents many requested targets in Manifest.systems, including
    # nested systems[].clusters[]. Treat only explicitly target-shaped records as
    # scope candidates; ordinary project/system summaries remain Planner input.
    raw_systems = manifest_data.get("systems")
    if isinstance(raw_systems, list):
        for index, raw_system in enumerate(raw_systems):
            if not isinstance(raw_system, Mapping):
                continue
            system_path = f"systems[{index}]"
            if raw_system.get("target_id"):
                target_entries.append((system_path, raw_system))
                continue
            clusters = raw_system.get("clusters")
            if isinstance(clusters, list):
                for cluster_index, cluster in enumerate(clusters):
                    target_entries.append((f"{system_path}.clusters[{cluster_index}]", cluster))

    seen_target_ids: set[str] = set()
    for source_path, raw_target in target_entries:
        if not isinstance(raw_target, Mapping):
            append_item(make_item(
                "SOURCE_EVIDENCE_MISSING", source_path, raw_target, [],
                {"target_scope_status": "INVALID"},
                "A model target must be an object with a stable target identity and current EvidenceRef IDs.",
            ))
            continue
        target_id_value = (
            raw_target.get("target_id")
            or raw_target.get("model_id")
            or raw_target.get("system_id")
            or raw_target.get("name")
            or source_path.rsplit(".", 1)[-1]
        )
        target_id = str(target_id_value or "").strip()
        ids = _ids(raw_target.get("evidence_ids"), raw_target.get("evidence_id"))
        if not target_id or target_id in seen_target_ids:
            append_item(make_item(
                "SOURCE_CONFLICT", source_path, deepcopy(dict(raw_target)), ids,
                {"target_scope_status": "DUPLICATE_OR_UNIDENTIFIED"},
                "Model target identity is missing or duplicated; a target-specific SelectionRecord cannot be bound safely.",
            ))
            continue
        seen_target_ids.add(target_id)
        missing_ids = [evidence_id for evidence_id in ids if evidence_id not in refs_by_id]
        if not ids or missing_ids:
            append_item(make_item(
                "SOURCE_EVIDENCE_MISSING", f"model_targets.{target_id}", deepcopy(dict(raw_target)), ids,
                {"target_scope_status": "EVIDENCE_UNVERIFIABLE", "missing_evidence_ids": missing_ids},
                "Model target must cite at least one current Frozen-DOCX EvidenceRef; missing or stale references block review.",
                extra={"source_manifest_path": source_path, "missing_evidence_ids": missing_ids},
            ))
            continue
        selection_path = (
            f"model_targets.{target_id}.selection"
            if source_path.startswith("model_targets")
            else f"{source_path}.selection"
        )
        append_item(make_item(
            "OWNER_CONFIRMATION_REQUIRED",
            selection_path,
            deepcopy(dict(raw_target)),
            ids,
            {"target_id": target_id, "source_evidence_status": "VERIFIED", "selection_status": "PENDING"},
            "This requested model target has current source EvidenceRefs. It is not selected or approved by Evidence Review; the existing Structure Inventory and explicit StructureSelectionRecord must decide whether it is in scope before any Builder call.",
            blocking=False,
            downstream=True,
            critical=False,
            required_decision={"type": "StructureSelectionRecord", "target_id": target_id},
            extra={"source_manifest_path": source_path, "target_id": target_id},
        ))

    # Project-scoped owner decisions are recognized above. Keep all other
    # adapter-preserved unresolved paths and future fields visible.
    adapter_unresolved = planning_data.get("unresolved_or_unmapped", [])
    if isinstance(adapter_unresolved, list):
        for index, raw in enumerate(adapter_unresolved):
            if not isinstance(raw, Mapping):
                continue
            source_path = str(raw.get("source_manifest_path") or f"unresolved_or_unmapped[{index}]")
            if source_path in {
                "confirmed_resolutions", "project_decision_records",
                "profile_overlay", "profile_field_provenance", "profile_reconciliation",
                # model_targets is validated above as a requested-scope collection:
                # source EvidenceRefs are checked here, while final selection is
                # owned by the separate StructureSelection lifecycle.
                "model_targets",
            } or source_path.startswith("model_targets.") or source_path.startswith("model_targets["):
                continue
            if source_path in seen_paths:
                continue
            raw_value = raw.get("raw_value")
            raw_record = raw_value if isinstance(raw_value, Mapping) else {}
            field_path = _field_path(raw_record, _field_path(raw, source_path))
            value = raw_record.get("value", raw_record.get("raw_value", raw_value))
            ids = _ids(raw.get("evidence_ids"), raw_record.get("evidence_id"))
            if not ids:
                ids = _ids(raw_record.get("evidence_ids"))
            source_valid = bool(ids) and all(item in refs_by_id for item in ids)
            owner_match = any(
                _fields_match(item["field_path"], field_path)
                and (
                    "value" not in raw_record
                    or canonical_sha256(item["selected_value"]) == canonical_sha256(value)
                )
                for item in owner_approvals
            )
            if _is_owner_field(field_path, raw_record):
                category = "OWNER_CONFIRMATION_REQUIRED"
                blocking = not owner_match
                why = (
                    "Preserved owner/profile/baseline field is covered by a matching current owner approval."
                    if owner_match else
                    "Preserved owner/profile/baseline field requires an explicit owner approval; it is not inferred from prose."
                )
            elif _is_science_field(field_path):
                category = "SCIENTIFIC_DECISION_REQUIRED"
                blocking = True
                why = "Unmapped scientific field is preserved as UNKNOWN until evidence comparison or a formal DecisionRecord resolves it."
            elif source_valid:
                category = "SOURCE_BACKED_FACT"
                status = str(raw_record.get("status") or raw_record.get("claim_status") or "").upper()
                confirmed = status in _CONFIRMED
                blocking = not confirmed
                why = (
                    "Unmapped field is source-confirmed against current EvidenceRefs; its meaning is preserved without assigning new semantics."
                    if confirmed else
                    "Unmapped field has current source evidence but no formal confirmation or lossless planning mapping."
                )
            else:
                category = "SOURCE_EVIDENCE_MISSING"
                blocking = True
                why = str(raw.get("reason") or "Manifest field is unmapped and has no complete, current EvidenceRef set.")
            append_item(make_item(
                category, field_path, value, ids,
                {"manifest_status": str(raw_record.get("status") or "UNMAPPED"),
                 "owner_approval_status": "OWNER_APPROVED" if owner_match else "PENDING",
                 "resolution_status": "OWNER_APPROVED" if owner_match else
                 "SOURCE_CONFIRMED" if category == "SOURCE_BACKED_FACT" and not blocking else "UNRESOLVED"},
                why, blocking=blocking,
                required_decision={"type": "DecisionRecord or source reconciliation"} if category == "SCIENTIFIC_DECISION_REQUIRED" else None,
                extra={"source_manifest_path": source_path, "adapter_reason": raw.get("reason")},
            ))
            if category == "SCIENTIFIC_DECISION_REQUIRED":
                proposal = _proposal_from_candidates(field_path, [], refs_by_id=refs_by_id)
                proposal["evidence_ids"] = list(ids)
                proposal["source_evidence_refs"] = [
                    deepcopy(refs_by_id[item]) for item in ids if item in refs_by_id
                ]
                proposals.append(proposal)

    # Bare confirmed_resolutions entries are already surfaced by
    # _owner_approvals as per-field pending owner-approval issues. Do not gate
    # them on the unrelated presence of another owner approval (e.g. source identity).

    # ModelRecipe Planner v1 expects one project-wide model recipe. When a
    # Manifest explicitly declares independent target records, their identities
    # and source EvidenceRefs are reviewed above, while the actual recipe is
    # deferred until a user selects a target and PR #52 creates its target-local
    # child Run. Do not turn two independently selectable targets into one
    # fabricated global composition/model-family decision.
    if len(target_entries) > 1:
        planner_result = {
            "status": "IMPLEMENTATION_GAP",
            "model_recipe": None,
            "decision_records": [],
            "decision_proposals": [],
            "evidence_gaps": [],
            "implementation_gaps": [{
                "code": "TARGET_SCOPED_MODEL_RECIPE_DEFERRED",
                "field_path": "model_recipe",
                "reason": "Independent Manifest targets are reviewed as a scope inventory; their recipe is compiled only inside the selected target's child Project Run.",
            }],
            "required_capabilities": [],
            "provenance": {"planner": "DEFERRED_TO_TARGET_CHILD_RUN"},
        }

    # Convert existing ModelRecipe Planner decisions and gaps into Dossier
    # proposal inputs / review items without changing any status or selection.
    planner_records = planner_result.get("decision_records", [])
    valid_planner_records = []
    if isinstance(planner_records, list):
        for index, raw in enumerate(planner_records):
            if not isinstance(raw, Mapping):
                append_item(make_item(
                    "IMPLEMENTATION_GAP", f"model_recipe_planner.decision_records[{index}]",
                    raw, [], {"planner_status": planner_result.get("status")},
                    "ModelRecipe Planner emitted a non-object DecisionRecord.",
                    blocking=False, downstream=True,
                ))
                continue
            try:
                validate_object(raw, "DecisionRecord")
                valid_planner_records.append(deepcopy(dict(raw)))
            except (TypeError, ValueError) as exc:
                append_item(make_item(
                    "IMPLEMENTATION_GAP", str(raw.get("subject") or f"model_recipe_planner.decision_records[{index}]"),
                    dict(raw), [], {"planner_status": planner_result.get("status")},
                    f"ModelRecipe Planner emitted a schema-invalid DecisionRecord: {exc}",
                    blocking=False, downstream=True,
                ))
    planner_proposals = planner_result.get("decision_proposals", [])
    if isinstance(planner_proposals, list):
        for proposal in planner_proposals:
            if not isinstance(proposal, Mapping):
                continue
            proposal_input = _proposal_from_planner(proposal, refs_by_id)
            proposals.append(proposal_input)
            decision = proposal.get("decision_record")
            ids = [
                str(ref.get("evidence_id")) for ref in proposal.get("source_evidence_refs", [])
                if isinstance(ref, Mapping) and ref.get("evidence_id")
            ]
            append_item(make_item(
                "SCIENTIFIC_DECISION_REQUIRED", proposal_input["affected_fields"][0],
                None, ids,
                {"planner_status": planner_result.get("status"),
                 "decision_status": decision.get("status") if isinstance(decision, Mapping) else "PENDING"},
                "Existing ModelRecipe Planner identified a scientific choice requiring an approved DecisionRecord; this package does not select an option.",
                blocking=False, downstream=True,
                required_decision={"type": "APPROVED_BY_USER DecisionRecord", "decision_id": proposal_input["issue_id"]},
                extra={"dossier_proposal_issue_id": proposal_input["issue_id"]},
            ))

    for key in ("evidence_gaps", "implementation_gaps"):
        gaps = planner_result.get(key, [])
        if not isinstance(gaps, list):
            continue
        for index, gap in enumerate(gaps):
            if not isinstance(gap, Mapping):
                continue
            code = str(gap.get("code") or key.upper())
            path = str(gap.get("field_path") or f"model_recipe_planner.{key}[{index}]")
            if key == "implementation_gaps":
                category = "TOOL_UNAVAILABLE" if "UNAVAILABLE" in code.upper() else "IMPLEMENTATION_GAP"
                blocking = False
                downstream = True
                why = str(gap.get("reason") or gap.get("why_decisive") or "Required Pipeline software capability is unavailable or not implemented.")
            elif code in {"MODEL_FAMILY_UNRESOLVED", "MODEL_SCIENTIFIC_ROLE_MISSING"}:
                category = "SCIENTIFIC_DECISION_REQUIRED"
                blocking = False
                downstream = True
                why = str(gap.get("why_decisive") or gap.get("minimum_question") or "A decisive scientific interpretation remains unresolved.")
                proposals.append(_proposal_from_candidates(path, [], refs_by_id=refs_by_id, question=str(gap.get("minimum_question") or why)))
            elif "APPROVED_DECISION" in code.upper() and "MISMATCH" in code.upper():
                category = "SOURCE_CONFLICT"
                blocking = True
                downstream = False
                why = str(gap.get("why_decisive") or "Approved decision no longer matches the current source-backed alternatives.")
            else:
                category = "SOURCE_EVIDENCE_MISSING"
                blocking = True
                downstream = False
                why = str(gap.get("why_decisive") or gap.get("minimum_question") or "Planner reports a missing decisive source field.")
            ids = []
            for ref in gap.get("related_evidence_refs", []) if isinstance(gap.get("related_evidence_refs"), list) else []:
                if isinstance(ref, Mapping) and ref.get("evidence_id"):
                    ids.append(str(ref["evidence_id"]))
            append_item(make_item(
                category, path, deepcopy(dict(gap)), ids,
                {"planner_status": planner_result.get("status"), "planner_gap_code": code},
                why, blocking=blocking, downstream=downstream,
                required_decision={"minimum_question": gap.get("minimum_question")} if category == "SCIENTIFIC_DECISION_REQUIRED" else None,
                required_capability={"code": code, "provider": gap.get("provider")} if category in {"IMPLEMENTATION_GAP", "TOOL_UNAVAILABLE"} else None,
            ))

    for index, rejected in enumerate(rejected_decisions):
        if not any(
            item.get("field_path") == rejected["field_path"]
            and item.get("category") in {"SOURCE_CONFLICT", "SCIENTIFIC_DECISION_REQUIRED"}
            for item in review_items
        ):
            append_item(make_item(
                "SCIENTIFIC_DECISION_REQUIRED", rejected["field_path"], rejected,
                [], {"decision_status": "REJECTED_STALE_OR_INVALID"},
                rejected["reason"],
            ))

    if not claim_records and explicit_goal_count == 0:
        append_item(make_item(
            "SOURCE_EVIDENCE_MISSING", "claims",
            manifest_data.get("claims"), [], {"manifest_status": "EMPTY"},
            "Manifest contains no execution-critical source claims; an empty or partial claim list cannot establish Evidence Review readiness.",
        ))

    # Deduplicate proposal inputs by their deterministic issue_id, preserving
    # the ModelRecipe Planner's original proposals as the first-class entries.
    proposal_index = {}
    for proposal in proposals:
        if isinstance(proposal, Mapping) and proposal.get("issue_id"):
            proposal_index.setdefault(str(proposal["issue_id"]), _plain(proposal))
    proposals = [proposal_index[key] for key in sorted(proposal_index)]

    # Single-target scope isolation and the explicit Source-backed fact
    # confirmation contract are applied uniformly to every retained item. The
    # full-review path (no selected target) is intentionally untouched.
    if selected_target_id:
        evidence_owners = _target_evidence_owners(manifest_data)
        claim_owners = _claim_target_owners(manifest_data)
        selected_evidence_ids = set(selected_target_evidence_ids)
        for item in review_items:
            if _out_of_selected_target_scope(
                item,
                selected_target_id=selected_target_id,
                selected_target_evidence_ids=selected_evidence_ids,
                evidence_owners=evidence_owners,
                claim_owners=claim_owners,
            ):
                previous = item.get("target_scope_status")
                if previous and previous != "OUT_OF_SELECTED_TARGET_SCOPE":
                    item["prior_target_scope_status"] = previous
                item["target_scope_status"] = "OUT_OF_SELECTED_TARGET_SCOPE"
                item["selected_target_id"] = selected_target_id
                item["blocks_evidence_review"] = False
                continue
            item_state = item.get("current_state") if isinstance(item.get("current_state"), Mapping) else {}
            fact_resolution = str(item_state.get("resolution_status") or "")
            # Project-global source facts can be evidence-backed and blocking without
            # carrying an explicit resolution_status (for example reconciled DOCX
            # method facts). They are confirmable through the same Owner fact channel
            # as target-referenced unconfirmed facts, never by weakening the gate.
            global_reconciled_fact = (
                fact_resolution == ""
                and str(item_state.get("owner_approval_status") or "") == "PENDING"
                and str(item_state.get("reconciliation_status") or "") in {"consistent", ""}
                and bool(item.get("evidence_ref_ids"))
            )
            if (
                item.get("category") == "SOURCE_BACKED_FACT"
                and (fact_resolution == "SOURCE_BACKED_UNCONFIRMED" or global_reconciled_fact)
                and item.get("blocks_evidence_review")
            ):
                if global_reconciled_fact:
                    normalized_state = dict(item_state)
                    normalized_state["resolution_status"] = "SOURCE_BACKED_UNCONFIRMED"
                    item["current_state"] = normalized_state
                fact_identity = {
                    "item_id": item["item_id"],
                    "category": "SOURCE_BACKED_FACT",
                    "field_path": item.get("field_path"),
                    "raw_value": item.get("raw_value"),
                    "evidence_ref_ids": item.get("evidence_ref_ids"),
                    "source_manifest_path": item.get("source_manifest_path"),
                    "selected_target_id": selected_target_id,
                }
                fact_item_sha = canonical_sha256(fact_identity)
                item["fact_review_item_sha256"] = fact_item_sha
                item["selected_target_id"] = selected_target_id
                item["target_scope_status"] = "TARGET_REFERENCED"
                item["fact_confirmation_status"] = "PENDING_OWNER_CONFIRMATION"
                item["required_decision"] = {
                    "type": "EXPLICIT_OWNER_FACT_CONFIRMATION",
                    "item_id": item["item_id"],
                    "field_path": item.get("field_path"),
                    "evidence_review_sha256": fact_item_sha,
                    "confirmation_type": "SOURCE_BACKED_FACT_CONFIRMATION",
                }
                matching_confirmations = []
                for review in review_records:
                    payload = review.get("payload")
                    authorization = review.get("authorization")
                    if not isinstance(payload, Mapping) or not isinstance(authorization, Mapping):
                        continue
                    payload_sha = str(review.get("decision_payload_sha256") or "").lower()
                    if (
                        canonical_sha256(payload) != payload_sha
                        or payload.get("decision_key") != "evidence_review.fact_confirmation"
                        or payload.get("disposition") != "CONFIRM_FACT"
                        or str(payload.get("evidence_review_sha256") or "").lower() != fact_item_sha
                        or payload.get("project_id") != str(input_project_id or "")
                        or payload.get("project_run_id") != str(project_run_id or "")
                        or payload.get("target_id") != selected_target_id
                        or payload.get("manifest_sha256") != expected_manifest_sha256
                        or payload.get("source_sha256") != expected_source_sha256
                        or authorization.get("authorized") is not True
                        or authorization.get("explicit_confirmation") is not True
                        or authorization.get("project_id") != payload.get("project_id")
                        or authorization.get("project_run_id") != payload.get("project_run_id")
                        or authorization.get("target_id") != selected_target_id
                        or authorization.get("decision_payload_sha256") != payload_sha
                        or authorization.get("principal") != payload.get("owner_identity")
                        or authorization.get("authority") != payload.get("owner_authority")
                        or authorization.get("decision_key") != payload.get("decision_key")
                        or not str(authorization.get("authorization_id") or "").strip()
                        or not str(authorization.get("provider") or "").strip()
                        or not str(authorization.get("confirmation_method") or "").strip()
                        or not str(authorization.get("actor_trust") or "").strip()
                        or not str(authorization.get("verified_at") or "").strip()
                    ):
                        continue
                    entries = payload.get("items")
                    if not isinstance(entries, list):
                        continue
                    if any(
                        isinstance(entry, Mapping)
                        and entry.get("item_id") == item["item_id"]
                        and entry.get("review_item_sha256") == fact_item_sha
                        for entry in entries
                    ):
                        matching_confirmations.append(review)
                if len(matching_confirmations) > 1:
                    raise ValueError("multiple Owner fact confirmations claim the same Source-backed item")
                if matching_confirmations:
                    action = matching_confirmations[0]
                    item["fact_confirmation_status"] = "OWNER_CONFIRMED_FACT"
                    item["fact_confirmation_record_id"] = action.get("review_record_id")
                    item["fact_confirmation_owner_identity"] = (
                        (action.get("payload") or {}).get("owner_identity")
                    )
                    item["blocks_evidence_review"] = False
                    item["blocks_downstream_execution"] = False
                    current_state = dict(item.get("current_state") or {})
                    current_state["resolution_status"] = "SOURCE_CONFIRMED_BY_OWNER"
                    item["current_state"] = current_state

    # Evidence Review readiness is intentionally separate from implementation
    # readiness: missing Builder routes remain visible downstream blockers.
    blockers = [
        {
            "item_id": item["item_id"],
            "category": item["category"],
            "field_path": item["field_path"],
            "reason": item["why_unresolved"],
        }
        for item in review_items if item.get("blocks_evidence_review")
    ]
    downstream_blockers = [
        {
            "item_id": item["item_id"],
            "category": item["category"],
            "field_path": item["field_path"],
            "reason": item["why_unresolved"],
        }
        for item in review_items if item.get("blocks_downstream_execution")
    ]
    pending_decisions = [
        item for item in review_items
        if item.get("category") == "SCIENTIFIC_DECISION_REQUIRED"
        and item.get("blocks_downstream_execution")
    ]
    blocking_source_conflicts = [
        item for item in review_items
        if item.get("category") == "SOURCE_CONFLICT" and item.get("blocks_evidence_review")
    ]
    gate_status = "EVIDENCE_REVIEW_READY" if not blockers else "EVIDENCE_REVIEW_BLOCKED"
    gate = {
        "status": gate_status,
        "ready": gate_status == "EVIDENCE_REVIEW_READY",
        "blockers": blockers,
        "downstream_implementation_blockers": downstream_blockers,
        "execution_critical_source_claims": len(claim_records) + explicit_goal_count,
        "source_confirmed_claims": confirmed_claim_count,
        "pending_scientific_decisions": len(pending_decisions),
        "blocking_source_conflicts": len(blocking_source_conflicts),
        "approved_decision_record_ids": [
            str(item.get("decision_id")) for item in approved_decisions
        ],
        "rejected_decisions": rejected_decisions,
        "note": "Readiness is a read-only Evidence Review judgement; it does not mutate ProjectLifecycle or authorize Builder/execution.",
    }

    source_lineage = {
        "manifest_sha256": expected_manifest_sha256,
        "selected_target_id": selected_target_id,
        "selected_target_evidence_ids": selected_target_evidence_ids,
        "manifest_mapping_canonical_sha256": manifest_mapping_sha256,
        "source_type": source_type,
        "source_sha256": expected_source_sha256,
        "project_id": str(input_project_id or ""),
        "project_run_id": str(project_run_id or ""),
        "primary_source_record": deepcopy(
            manifest_data.get("intake_source" if source_type == "owner_intake" else "source_document") or {}
        ),
        "evidence_sources": deepcopy(
            input_provenance.get("evidence_sources")
            if isinstance(input_provenance.get("evidence_sources"), list) else []
        ),
    }
    if source_type == "document":
        source_lineage["frozen_docx_sha256"] = expected_source_sha256
    planner_view = {
        "status": str(planner_result.get("status") or "BLOCKED"),
        "model_recipe": deepcopy(planner_result.get("model_recipe")),
        "decision_records": valid_planner_records,
        "decision_proposals": deepcopy(planner_result.get("decision_proposals") or []),
        "evidence_gaps": deepcopy(planner_result.get("evidence_gaps") or []),
        "implementation_gaps": deepcopy(planner_result.get("implementation_gaps") or []),
        "required_capabilities": deepcopy(planner_result.get("required_capabilities") or []),
        "provenance": deepcopy(planner_result.get("provenance") or {}),
    }
    review_items.sort(key=lambda item: (item["field_path"], item["category"], item["item_id"]))
    markdown_summary = _markdown_summary(
        str(input_project_id or ""), str(project_run_id or ""),
        gate, review_items, proposals, planner_view, source_lineage,
    )
    package = {
        "schema_version": SCHEMA_VERSION,
        "project": {
            "project_id": str(input_project_id or ""),
            "project_run_id": str(project_run_id or ""),
        },
        "target_scope": {
            "selected_target_id": selected_target_id,
            "selected_target_evidence_ids": selected_target_evidence_ids,
            "selection_bound": selected_target_id is not None,
        },
        "source_lineage": source_lineage,
        "evidence_refs": [
            deepcopy(refs_by_id[key]) for key in sorted(refs_by_id)
        ],
        "owner_approvals": sorted(owner_approvals, key=lambda item: (item["field_path"], item["approval_id"])),
        "review_items": review_items,
        "decision_dossier_proposal_inputs": proposals,
        "model_recipe_planner": planner_view,
        "gate": gate,
        "markdown_summary": markdown_summary,
    }
    package_id = "evidence-review-" + canonical_sha256(package)[:20]
    package["package_id"] = package_id
    package["evidence_review_package_sha256"] = canonical_sha256(package)
    return package


__all__ = ["SCHEMA_VERSION", "build_manifest_evidence_review"]
