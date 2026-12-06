"""Build evidence-backed ModelRecipe proposals from high-level planning input.

This module deliberately plans construction; it does not generate coordinates,
guess topology, invoke a structure builder, or create Data_analysis Artifacts.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
import re
from typing import Any

from .bundle import canonical_sha256, seal_object
from .contracts import PLANNING_SCHEMA_VERSION, validate_object
from .decision_policy import evidence_gap
from .model_recipe_dag import (
    MODEL_RECIPE_DAG_VERSION,
    build_fragment_first_steps,
    build_coordination_complex_steps,
    validate_model_recipe_dag,
)


_INPUT_SCHEMA = "manifest-planning-input/v1"
_CONFIRMED = {
    "CONFIRMED", "USER_CONFIRMED", "APPROVED", "SOURCE_CONFIRMED",
    "CONFIRMED_BY_USER", "USER_APPROVED",
}
_MODEL_TYPE_ALIASES = {
    "MOLECULAR": "MOLECULE", "FINITE_MOLECULE": "MOLECULE",
    "CONFORMER_GENERATION": "CONFORMER", "BULK_CRYSTAL": "CRYSTAL",
    "PERIODIC_SURFACE": "SURFACE", "CATALYST_SLAB": "SLAB",
    "ADSORBATE": "ADSORPTION", "ADSORBATE_ON_SURFACE": "ADSORPTION",
    "SOLVENT_BOX": "EXPLICIT_SOLVENT", "IMPLICIT_SOLVATION": "IMPLICIT_SOLVATION_CONTEXT",
    "NEB": "TRANSITION_STATE_PATH", "REACTION_PATH": "TRANSITION_STATE_PATH",
    "CLUSTER": "FINITE_CLUSTER", "METAL_CLUSTER": "FINITE_CLUSTER",
    "FINITE_METAL_CLUSTER": "FINITE_CLUSTER", "ATOM_CLUSTER": "FINITE_CLUSTER",
    "FINITE_ATOM_CLUSTER": "FINITE_CLUSTER",
    "COORDINATION": "COORDINATION_COMPLEX",
    "COORDINATION_COMPLEX_MODEL": "COORDINATION_COMPLEX",
    "METAL_COMPLEX": "COORDINATION_COMPLEX",
}
_CONTAINER_VALUE_FIELDS = {
    "composition", "chemical_composition", "formula", "topology", "connectivity",
    "bonding", "coordination_topology", "metal_core_topology", "metal_site_assignment",
    "ligand_identity", "ligand_identities", "ligand_protonation", "protonation_state",
    "ligand_denticity", "donor_atom_ids", "donor_atoms", "coordination_mode", "oxidation_state",
    "geometry_type", "method_fingerprint",
    "box", "endpoint_context", "idpp", "validation",
    "coordination_complex_recipe", "coordination_recipe", "fragment_records", "source_fragment_records",
    "source_artifact_ref", "slab_artifact_ref", "solute_artifact_ref",
    "initial_artifact_ref", "final_artifact_ref", "adsorbate", "solvents",
}
_SCIENTIFIC_FIELD_ALIASES = {
    "model_type": {"model_type", "model_family", "model_class", "structure_type", "structure"},
    "scientific_role": {
        "scientific_role", "model_role", "target_role", "purpose",
        "research_goal", "research_question", "scientific_goal",
        "scientific_objective", "research_objective", "objective", "aim", "goal",
    },
    "model_origin": {"model_origin", "origin"},
    "composition": {"composition", "chemical_composition", "formula"},
    "atom_count": {"atom_count", "total_atom_count"},
    "topology": {"topology", "connectivity", "bonding", "coordination_topology"},
    "charge": {"charge", "total_charge"},
    "multiplicity": {"multiplicity", "spin_multiplicity"},
    "spin_label": {"spin_label", "spin_state"},
    "constraints": {"constraint", "constraints", "model_constraints"},
    "metal_site_assignment": {"metal_site_assignment", "metal_sites", "metal_site_ids"},
    "metal_core_topology": {"metal_core_topology", "core_topology", "metal_topology"},
    "ligand_identity": {"ligand_identity", "ligand_identities", "ligand_ids"},
    "ligand_protonation": {"ligand_protonation", "protonation", "protonation_state"},
    "ligand_denticity": {"ligand_denticity", "denticity"},
    "donor_atom_ids": {"donor_atom_ids", "donor_atoms", "donor_atom_selection"},
    "coordination_mode": {"coordination_mode", "bridging_or_terminal", "bridging_terminal"},
    "oxidation_state": {"oxidation_state", "metal_oxidation_state"},
    "geometry_type": {"geometry_type", "coordination_geometry", "molecular_geometry"},
    "method_fingerprint": {"method_fingerprint", "calculation_method_fingerprint"},
    "coordination_complex_recipe": {"coordination_complex_recipe", "coordination_recipe"},
    "fragment_records": {"fragment_records", "source_fragment_records"},
}


def _status(record: Mapping[str, Any]) -> str:
    raw = record.get("claim_status", record.get("status", record.get("confirmation_status", "")))
    return str(raw or "").strip().upper().replace("-", "_").replace(" ", "_")


def _value(record: Mapping[str, Any]) -> Any:
    for key in ("normalized_value", "value", "raw_value"):
        if key in record:
            return record[key]
    return None


def _record_path(record: Mapping[str, Any]) -> str:
    return str(record.get("field_path") or record.get("field") or record.get("source_field") or record.get("key") or "").strip()


def _all_records(
    planning_input: Mapping[str, Any], *, target_id: str | None = None,
) -> list[tuple[str, Mapping[str, Any]]]:
    result: list[tuple[str, Mapping[str, Any]]] = []
    target_scope = planning_input.get("target_scope")
    scoped_target_id = str(target_scope.get("target_id") or "") if isinstance(target_scope, Mapping) else ""
    if target_id and isinstance(target_scope, Mapping) and scoped_target_id != str(target_id):
        raise ValueError("ModelRecipe Planner target_id differs from the source-bound PlanningInput target_scope")
    source_paths = set(
        str(value) for value in (target_scope.get("source_paths") or [])
        if isinstance(value, str) and value
    ) if isinstance(target_scope, Mapping) else set()
    source_ids = set(
        str(value) for value in (target_scope.get("source_evidence_ids") or [])
        if isinstance(value, str) and value
    ) if isinstance(target_scope, Mapping) else set()
    evidence_owners = target_scope.get("evidence_owners") if isinstance(target_scope, Mapping) else {}
    evidence_owners = evidence_owners if isinstance(evidence_owners, Mapping) else {}

    def belongs_to_scope(group: str, item: Mapping[str, Any]) -> bool:
        if not target_id or not isinstance(target_scope, Mapping):
            return True
        path = str(
            item.get("source_manifest_path") or item.get("source_path")
            or item.get("source_field") or ""
        ).strip()
        path_match = bool(path) and any(
            path == source_path or source_path.startswith(path + ".")
            for source_path in source_paths
        )
        raw_ids = item.get("evidence_ids")
        if not isinstance(raw_ids, list):
            raw_ids = [item.get("evidence_id")] if item.get("evidence_id") else []
        evidence_ids = [str(value) for value in raw_ids if str(value)]
        owned_by_other = [
            evidence_id for evidence_id in evidence_ids
            if isinstance(evidence_owners.get(evidence_id), list)
            and evidence_owners[evidence_id]
            and str(target_id) not in {str(owner) for owner in evidence_owners[evidence_id]}
        ]
        if owned_by_other:
            return False
        owned_by_target = bool(set(evidence_ids).intersection(source_ids))
        if path_match or owned_by_target:
            return True
        # Explicitly global research goals and work-package instructions continue
        # to apply to each selected model; target-bearing system/model rows do not.
        if group in {"scientific_goals", "task_intents", "scientific_constraints", "method_requirements"}:
            return True
        # Owner Intake may explicitly adjudicate the project-level model family.
        # This one field is global by contract, and is admitted only as the
        # source-bound, confirmed owner_decision_record emitted by Task 1.
        # Target-specific parameters remain governed by Inventory target custody.
        if (
            group == "model_requirements"
            and item.get("record_kind") == "owner_decision_record"
            and str(item.get("field_path") or "").strip().casefold() == "model_recipe.model_type"
            and evidence_ids
        ):
            return True
        if not evidence_ids:
            return False
        return False

    if target_id and isinstance(target_scope, Mapping):
        for target_record in target_scope.get("target_manifest_records") or []:
            if not isinstance(target_record, Mapping) or not isinstance(target_record.get("raw_record"), Mapping):
                continue
            result.append(("model_requirements", {
                "record_kind": "selected_manifest_target",
                "source_manifest_path": str(target_record.get("source_path") or ""),
                "raw_value": deepcopy(dict(target_record["raw_record"])),
                "claim_status": target_record["raw_record"].get(
                    "claim_status", target_record["raw_record"].get("confirmation_status")
                ),
                "evidence_ids": deepcopy(target_record.get("evidence_ids") or []),
            }))

    for group in (
        "scientific_goals", "systems", "task_intents", "model_requirements",
        "scientific_constraints", "method_requirements",
    ):
        raw = planning_input.get(group, [])
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
            continue
        for item in raw:
            if isinstance(item, Mapping) and belongs_to_scope(group, item):
                result.append((group, item))

    # Preserve only selected-target unclassified source fields when an explicit
    # target scope is active. No sibling target's evidence-backed Claim is copied.
    unmapped = planning_input.get("unresolved_or_unmapped", [])
    if isinstance(unmapped, Sequence) and not isinstance(unmapped, (str, bytes)):
        for item in unmapped:
            if not isinstance(item, Mapping) or not belongs_to_scope("model_requirements", item):
                continue
            raw_claim = item.get("raw_value")
            if not isinstance(raw_claim, Mapping) or "field" not in raw_claim or "value" not in raw_claim:
                continue
            field_name = str(raw_claim.get("field") or "").rsplit(".", 1)[-1].strip()
            if not field_name:
                continue
            ids = item.get("evidence_ids")
            if not isinstance(ids, list):
                ids = raw_claim.get("evidence_ids") if isinstance(raw_claim.get("evidence_ids"), list) else []
            result.append(("model_requirements", {
                "field_path": field_name,
                "value": deepcopy(raw_claim.get("value")),
                "claim_id": raw_claim.get("claim_id"),
                "claim_status": raw_claim.get("status"),
                "evidence_ids": deepcopy(ids),
                "source_id": item.get("source_id") or raw_claim.get("source_id"),
            }))
    return result


def _flatten_record(record: Mapping[str, Any], group: str) -> list[tuple[str, Any, Mapping[str, Any]]]:
    """Expose structured requirement leaves without losing the parent claim provenance."""
    path = _record_path(record)
    raw_value = _value(record)
    if not path:
        path = str(record.get("requirement_type") or record.get("kind") or group).strip()
    leaves: list[tuple[str, Any, Mapping[str, Any]]] = []
    if isinstance(raw_value, Mapping):
        if _field_token(path) in _CONTAINER_VALUE_FIELDS:
            leaves.append((path, raw_value, record))
            return leaves

        def walk(value: Mapping[str, Any], prefix: str) -> None:
            for key, child in value.items():
                token = str(key)
                child_path = f"{prefix}.{token}" if prefix else token
                if isinstance(child, Mapping):
                    # Nested value records are flattened only as data; parent
                    # provenance remains the source record.
                    if any(k in child for k in ("value", "normalized_value", "raw_value")):
                        leaves.append((child_path, _value(child), record))
                    else:
                        walk(child, child_path)
                elif isinstance(child, list):
                    leaves.append((child_path, child, record))
                else:
                    leaves.append((child_path, child, record))
        walk(raw_value, path)
    else:
        leaves.append((path, raw_value, record))
    return leaves


def _field_token(path: str) -> str:
    token = path.rsplit(".", 1)[-1].split("[", 1)[0].strip().casefold()
    return token.replace("-", "_").replace(" ", "_")


def _matching_refs(record: Mapping[str, Any], evidence_by_id: Mapping[str, dict]) -> list[dict]:
    identifiers = record.get("evidence_ids")
    direct = record.get("evidence_refs")
    if isinstance(direct, list):
        direct_ids = [str(item.get("evidence_id")) for item in direct if isinstance(item, Mapping) and item.get("evidence_id")]
        if not isinstance(identifiers, list):
            identifiers = direct_ids
        else:
            identifiers = [item for item in identifiers if str(item) in direct_ids]
    if not isinstance(identifiers, list):
        one = record.get("evidence_id")
        identifiers = [one] if one else []
    # Return only the canonical, top-level EvidenceRefs that have already
    # passed the existing schema validator. Nested claim payloads cannot
    # introduce a new/unregistered source reference.
    return [deepcopy(evidence_by_id[str(item)]) for item in identifiers if str(item) in evidence_by_id]


def _confirmed_value(record: Mapping[str, Any], evidence_by_id: Mapping[str, dict]) -> bool:
    if _status(record) not in _CONFIRMED:
        return False
    raw_ids = record.get("evidence_ids")
    if not isinstance(raw_ids, list):
        one = record.get("evidence_id")
        direct = record.get("evidence_refs")
        if one:
            raw_ids = [one]
        elif isinstance(direct, list):
            raw_ids = [item.get("evidence_id") for item in direct if isinstance(item, Mapping)]
        else:
            raw_ids = []
    if not raw_ids or any(not isinstance(item, str) or item not in evidence_by_id for item in raw_ids):
        return False
    direct_refs = record.get("evidence_refs")
    if isinstance(direct_refs, list):
        direct_ids = [item.get("evidence_id") for item in direct_refs if isinstance(item, Mapping)]
        if set(direct_ids) != set(raw_ids):
            return False
    refs = _matching_refs(record, evidence_by_id)
    if len({item["evidence_id"] for item in refs}) != len(set(raw_ids)):
        return False
    return bool(refs) and all(
        isinstance(ref.get("source_sha256"), str)
        and len(ref["source_sha256"]) == 64
        and isinstance(ref.get("locator"), Mapping)
        and bool(ref["locator"].get("kind") and ref["locator"].get("value"))
        for ref in refs
    )


def _normalise_model_type(
    value: Any, capability_routes: Mapping[str, Any] | None = None,
    structure_plugin_registry: Any = None,
) -> str | None:
    """Accept only model families backed by a registered capability route."""
    token = str(value or "").strip().upper().replace("-", "_").replace(" ", "_")
    token = _MODEL_TYPE_ALIASES.get(token, token)
    if not token:
        return None

    injected = None
    if isinstance(capability_routes, Mapping):
        injected = capability_routes.get(token)
        if injected is None:
            injected = capability_routes.get(token.casefold())
        if injected is None:
            injected = capability_routes.get(token.casefold().replace("_", " "))
    if isinstance(injected, Mapping) or (isinstance(injected, str) and injected.strip()):
        return token

    if structure_plugin_registry is not None:
        try:
            from .structure_builder_runtime import builder_model_descriptors
            if builder_model_descriptors(structure_plugin_registry, token):
                return token
        except Exception:
            # The planner reports registry failures through its normal capability-gap path.
            pass

    try:
        from .plugin_registry import MODEL_PLUGIN_REGISTRY
        route = MODEL_PLUGIN_REGISTRY.route(token)
    except Exception:
        return None
    if not isinstance(route, Mapping):
        return None
    # A registered but currently unavailable family remains a recognized model
    # type so the Planner can return a software capability blocker, not mislabel
    # it as an invalid scientific choice. Unknown route fallbacks have no plugin_id.
    if route.get("plugin_id") or route.get("capability_id") or route.get("builder_operation_id"):
        return token
    return None


def _equivalent(a: Any, b: Any) -> bool:
    return canonical_sha256(a) == canonical_sha256(b)


def _collect_fields(
    records: list[tuple[str, Mapping[str, Any]]],
    evidence_by_id: Mapping[str, dict],
) -> dict[str, list[dict[str, Any]]]:
    collected: dict[str, list[dict[str, Any]]] = {}
    for group, record in records:
        for path, value, parent in _flatten_record(record, group):
            token = _field_token(path)
            for canonical, aliases in _SCIENTIFIC_FIELD_ALIASES.items():
                if token not in aliases:
                    continue
                collected.setdefault(canonical, []).append({
                    "value": deepcopy(value),
                    "confirmed": _confirmed_value(parent, evidence_by_id),
                    "evidence_refs": _matching_refs(parent, evidence_by_id),
                    "field_path": _record_path(parent) or path,
                    "claim_id": parent.get("claim_id"),
                    "claim_status": _status(parent),
                    "raw_record": deepcopy(dict(parent)),
                })
    return collected


def _normalise_molecule_composition(
    formula: Any, atom_count: Any, evidence_refs: list[dict[str, Any]],
) -> tuple[dict[str, int] | None, dict[str, str] | None]:
    """Normalize an explicit source formula to its exact elemental inventory.

    Only element counts are derived. This never infers connectivity, isomer
    identity, or a structure; the formula and its separately stated atom count
    must agree before the mapping is returned.
    """
    if not isinstance(formula, str) or not formula.strip():
        return None, None
    if isinstance(atom_count, bool) or not isinstance(atom_count, int) or atom_count < 1:
        return None, None
    if not evidence_refs:
        return None, {
            "code": "MOLECULE_COMPOSITION_EVIDENCE_MISSING",
            "message": "The source formula has no linked EvidenceRef for atom-inventory normalization.",
            "action": "Link the exact source statement that names the formula and total atom count.",
        }
    literal = formula.strip()
    # Molecular formulas such as H2CCO may repeat an element group; unlike the
    # finite-cluster source parser, element counts here never choose an isomer.
    # Require a strict Element/count literal, validate every symbol against the
    # periodic table, and require every count to be a positive integer.
    if not re.fullmatch(r"(?:[A-Z][a-z]?\d*)+", literal):
        return None, {
            "code": "MOLECULE_COMPOSITION_NOT_NORMALIZED",
            "message": f"The source formula {formula!r} is not a strict element/count literal.",
            "action": "Correct the source formula literal or provide an explicit element -> atom-count inventory.",
        }
    try:
        from pymatgen.core import Composition, Element
        parsed = Composition(literal, strict=True)
        normalized: dict[str, int] = {}
        for species, amount in parsed.items():
            symbol = species.symbol if hasattr(species, "symbol") else str(species)
            Element(symbol)
            numeric = float(amount)
            if not numeric.is_integer() or numeric <= 0:
                raise ValueError(f"{symbol} count must be a positive integer")
            normalized[symbol] = int(numeric)
        if not normalized:
            raise ValueError("formula has no elements")
    except ImportError:
        return None, {
            "code": "MOLECULE_COMPOSITION_NOT_NORMALIZED",
            "message": "pymatgen is required for strict molecular formula normalization.",
            "action": "Restore the existing validated pymatgen dependency; do not guess element counts.",
        }
    except Exception as exc:
        return None, {
            "code": "MOLECULE_COMPOSITION_NOT_NORMALIZED",
            "message": f"The source formula {formula!r} could not be normalized: {type(exc).__name__}: {exc}.",
            "action": "Correct the source formula literal or provide an explicit element -> atom-count inventory.",
        }
    total = sum(normalized.values())
    if total != atom_count:
        return None, {
            "code": "MOLECULE_COMPOSITION_ATOM_COUNT_MISMATCH",
            "message": (
                f"The source formula {formula!r} totals {total!r} atoms, "
                f"but the source declares {atom_count!r}."
            ),
            "action": "Resolve the conflicting formula/atom-count statements; do not silently prefer one.",
        }
    return dict(sorted(normalized.items())), None


def _dedupe_formula_and_inventory_options(
    options: list[dict[str, Any]], atom_count: Any,
) -> list[dict[str, Any]]:
    """Drop a formula literal that is exactly the same inventory as another option.

    A source formula and its strict element-count projection are one fact at two
    normalization stages, not two scientific compositions to choose between.
    """
    inventories = [item for item in options if isinstance(item.get("value"), Mapping)]
    kept = []
    for item in options:
        value = item.get("value")
        if isinstance(value, str) and value.strip():
            normalized, issue = _normalise_molecule_composition(
                value, atom_count, item.get("evidence_refs") or [],
            )
            if (
                issue is None and normalized is not None
                and any(_equivalent(normalized, inventory["value"]) for inventory in inventories)
            ):
                continue
        kept.append(item)
    return kept


def _unique_confirmed(
    fields: Mapping[str, list[dict[str, Any]]], field: str,
) -> tuple[Any | None, list[dict[str, Any]], list[dict[str, Any]]]:
    entries = list(fields.get(field, []))
    confirmed = [item for item in entries if item["confirmed"]]
    distinct: list[dict[str, Any]] = []
    for item in confirmed:
        if item["value"] is None:
            continue
        existing = next((x for x in distinct if _equivalent(x["value"], item["value"])), None)
        if existing is None:
            distinct.append({
                "value": deepcopy(item["value"]),
                "evidence_refs": deepcopy(item["evidence_refs"]),
                "field_path": item["field_path"],
            })
        else:
            known = {ref["evidence_id"] for ref in existing["evidence_refs"]}
            existing["evidence_refs"].extend(
                deepcopy(ref) for ref in item["evidence_refs"]
                if ref["evidence_id"] not in known
            )
    return (distinct[0]["value"] if len(distinct) == 1 else None), distinct, entries


def _is_sha256(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return True


def _safe_refs(value: Any, name: str) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    result = []
    for item in value:
        if not isinstance(item, Mapping):
            raise ValueError(f"{name} entries must be objects")
        result.append(dict(item))
    return result


def _decision_proposal(
    *,
    field_path: str,
    options: list[dict[str, Any]],
    project_run_id: str,
    question: str,
    target_id: str,
) -> tuple[dict, dict]:
    """Return a schema-compatible DecisionRecord and a richer Dossier proposal view."""
    evidence: list[dict] = []
    candidates = []
    option_views = []
    for index, option in enumerate(options, 1):
        refs = list(option.get("evidence_refs") or [])
        for ref in refs:
            if ref.get("evidence_id") not in {x.get("evidence_id") for x in evidence}:
                evidence.append(deepcopy(ref))
        value = deepcopy(option.get("value"))
        candidate_id = f"option-{index:02d}-{canonical_sha256(value)[:8]}"
        candidates.append({
            "candidate_id": candidate_id,
            "value": value,
            "evidence_refs": refs,
            "compatibility_status": "NOT_ASSESSED",
        })
        details = option.get("details") if isinstance(option.get("details"), Mapping) else {}
        option_views.append({
            "candidate_id": candidate_id,
            "value": value,
            "evidence_refs": refs,
            "advantages": deepcopy(details.get("advantages") or []),
            "disadvantages": deepcopy(details.get("disadvantages") or details.get("cons") or []),
            "impact": deepcopy(details.get("impact") or ["Impact is not established by the supplied evidence."]),
            "recommendation_rationale": str(
                details.get("recommendation_rationale")
                or "No option is recommended: this planner does not rank scientific alternatives without comparative evidence."
            ),
            "assessment_status": "SOURCE_DETAILS_ONLY" if details else "NOT_ASSESSED",
        })
    decision_id = "model-recipe-choice-" + canonical_sha256({
        "project_run_id": project_run_id, "field_path": field_path, "options": [x["value"] for x in options],
    })[:16]
    record = {
        "decision_id": decision_id,
        "target_id": target_id,
        "subject": field_path,
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "status": "AWAITING_USER_APPROVAL",
        "selected_value": None,
        "source_evidence_refs": evidence,
        "policy_ref": None,
        "applicable_scope": f"Project Run {project_run_id}",
        "candidates": candidates,
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": ["Multiple evidence-backed alternatives remain; the planner has not selected one."],
        "requires_user_approval": True,
        "approval_ref": None,
        "missing_information": [field_path],
        "minimum_questions": [{
            "question_id": decision_id + "-question",
            "question": question,
            "field_path": field_path,
            "answer_type": "user_scientific_decision",
        }],
    }
    proposal = {
        "classification": "GENUINE_SCIENTIFIC_DECISION",
        "decision_id": decision_id,
        "subject": field_path,
        "question": question,
        "options": option_views,
        "source_evidence_refs": evidence,
        "recommended_option_id": None,
        "recommendation_rationale": "No evidence-supported ranking is available; approval is required without a fabricated recommendation.",
        "decision_record": record,
    }
    return record, proposal


def _route_for(model_type: str, capability_routes: Mapping[str, Any] | None) -> dict:
    supplied: Any = capability_routes.get(model_type) if isinstance(capability_routes, Mapping) else None
    if supplied is None and isinstance(capability_routes, Mapping):
        supplied = capability_routes.get(str(model_type).casefold().replace("_", " "))
    if isinstance(supplied, str):
        supplied = {"status": supplied}
    if supplied is not None and not isinstance(supplied, Mapping):
        return {"status": "IMPLEMENTATION_GAP", "reason": "Registered model capability must be a mapping or status token."}

    try:
        from .plugin_registry import MODEL_PLUGIN_REGISTRY
        registered = MODEL_PLUGIN_REGISTRY.route(model_type)
    except Exception as exc:
        registered = None
        registry_error = f"{type(exc).__name__}: {exc}"
    else:
        registry_error = None

    if supplied is None:
        if isinstance(registered, Mapping):
            return dict(registered)
        return {
            "status": "IMPLEMENTATION_GAP",
            "reason": f"Pipeline capability registry unavailable: {registry_error or 'no registered route'}",
        }

    # Explicit caller identity is authoritative.  A compatible route inherits
    # the registry's parameter/operation contract even when its dependencies are
    # unavailable in this environment; availability and contract identity are
    # separate facts.  An unrelated Builder must never inherit that contract.
    route = dict(supplied)
    if isinstance(registered, Mapping):
        supplied_plugin = route.get("plugin_id") or route.get("provider_id")
        registered_plugin = registered.get("plugin_id") or registered.get("provider_id")
        supplied_operation = route.get("builder_operation_id") or route.get("entrypoint")
        registered_operation = registered.get("builder_operation_id") or registered.get("entrypoint")
        has_registered_identity = bool(registered_plugin or registered_operation)
        same_plugin = (
            not supplied_plugin or not registered_plugin
            or str(supplied_plugin) == str(registered_plugin)
        )
        same_operation = (
            not supplied_operation or not registered_operation
            or str(supplied_operation).split(" / ") == str(registered_operation).split(" / ")
        )
        if not has_registered_identity:
            route["_registered_identity_compatible"] = True
        elif same_plugin and same_operation:
            # The caller's explicit model-family key is sufficient when it
            # omits provider/operation identity; any identity it does provide
            # must still agree before registry metadata is inherited.
            enriched = dict(registered)
            enriched.update(route)
            enriched["_registered_identity_compatible"] = True
            route = enriched
        else:
            route["_registered_identity_compatible"] = False
            # Keep model-family fields available for source-backed option
            # discovery and owner decisions, without treating them as the
            # mismatched caller Builder's executable parameter contract.
            route["_planning_parameter_fields"] = deepcopy(
                registered.get("parameter_fields") or []
            )
    return route


def _required_parameter_gaps(
    model_type: str, parameters: Mapping[str, Any], refs: list[dict],
    capability: Mapping[str, Any],
) -> list[dict]:
    """Validate only the requirements declared by the selected Builder capability."""
    required = capability.get("required_parameters")
    if required is None:
        parameter_schema = capability.get("parameter_schema")
        required = parameter_schema.get("required", []) if isinstance(parameter_schema, Mapping) else []
    if not isinstance(required, Sequence) or isinstance(required, (str, bytes)):
        return [evidence_gap(
            "MODEL_BUILDER_CAPABILITY_INVALID", "model_recipe.plugin_id",
            "The registered capability has an invalid required-parameter declaration.",
            "Repair the versioned capability descriptor; the Planner will not substitute global defaults.",
            refs,
        )]
    names = [str(name) for name in required if isinstance(name, str) and name.strip()]
    conditional = capability.get("conditional_required_parameters") or capability.get("required_parameters_by_value") or {}
    if isinstance(conditional, Mapping):
        for selector, choices in conditional.items():
            selected = parameters.get(str(selector))
            if selected is None or not isinstance(choices, Mapping):
                continue
            extra = choices.get(str(selected).strip().casefold(), choices.get(str(selected), []))
            if isinstance(extra, Sequence) and not isinstance(extra, (str, bytes)):
                names.extend(str(name) for name in extra if isinstance(name, str) and name.strip())
    gaps = []
    capability_id = str(capability.get("capability_id") or capability.get("plugin_id") or model_type)
    for name in dict.fromkeys(names):
        if name not in parameters or parameters[name] is None or parameters[name] == "":
            gaps.append(evidence_gap(
                "MODEL_CONSTRUCTION_INPUT_MISSING",
                f"model_recipe.construction_steps.parameters.{name}",
                f"Registered capability {capability_id} requires an explicit {name}; the Planner does not infer it.",
                f"Provide {name} from an accepted source or select a compatible registered capability that does not require it.",
                refs,
            ))
    return gaps


def _matches_declared_operation_scope(
    descriptor: Mapping[str, Any],
    composition: Any,
    parameters: Mapping[str, Any],
) -> bool:
    """Match only a descriptor's explicitly declared composition/geometry scope."""
    scope = descriptor.get("scoped_execution_contract")
    if not isinstance(scope, Mapping):
        return True

    declared_composition = scope.get("composition")
    if isinstance(declared_composition, Mapping):
        if not isinstance(composition, Mapping) or dict(composition) != dict(declared_composition):
            return False
    elif declared_composition is not None:
        return False

    declared_geometry = scope.get("geometry")
    if declared_geometry is not None:
        requested_geometry = parameters.get("shape")
        if (
            not isinstance(requested_geometry, str)
            or requested_geometry.strip().casefold() != str(declared_geometry).strip().casefold()
        ):
            return False
    return True


def _parameter_source_row(
    name: str, value: Any, refs: Sequence[Mapping[str, Any]],
    decision: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Retain source category without fabricating Literature Evidence for Owner values."""
    row: dict[str, Any] = {"parameter_path": name, "value_sha256": canonical_sha256(value)}
    if isinstance(decision, Mapping) and decision.get("status") == "APPROVED_BY_USER":
        row.update({"source_kind": "APPROVED_DECISION", "decision_id": str(decision.get("decision_id") or "")})
        return row
    safe_refs = [dict(item) for item in refs if isinstance(item, Mapping) and item.get("evidence_id")]
    kinds = {str(item.get("source_type") or "").casefold() for item in safe_refs}
    evidence_ids = list(dict.fromkeys(str(item["evidence_id"]) for item in safe_refs))
    if "project_profile" in kinds:
        row.update({"source_kind": "PROJECT_PROFILE", "evidence_ids": evidence_ids})
    elif "artifact" in kinds:
        row.update({"source_kind": "ARTIFACT_METADATA", "evidence_ids": evidence_ids})
        artifact_ids = list(dict.fromkeys(
            str(item["source_id"]) for item in safe_refs
            if item.get("source_type") == "artifact" and item.get("source_id")
        ))
        if len(artifact_ids) == 1:
            row["artifact_id"] = artifact_ids[0]
    elif safe_refs:
        row.update({"source_kind": "MANIFEST_EVIDENCE", "evidence_ids": evidence_ids})
    else:
        row["source_kind"] = "UNRESOLVED"
    return row


def plan_model_recipe_from_context(
    planning_input: Mapping[str, Any],
    *,
    capability_routes: Mapping[str, Any] | None = None,
    approved_decisions: Sequence[Mapping[str, Any]] = (),
    target_id: str | None = None,
    user_answer_context: Mapping[str, Any] | None = None,
    semantic_intent: Mapping[str, Any] | None = None,
    semantic_context: Mapping[str, Any] | None = None,
    semantic_transport=None,
    fragment_records: Sequence[Mapping[str, Any]] | None = None,
    candidate_space: Mapping[str, Any] | None = None,
    candidate_limits: Mapping[str, Any] | None = None,
    builder_context: Mapping[str, Any] | None = None,
    resolver_policy: Mapping[str, Any] | None = None,
    ranking_provider=None,
    builder_output_dir: str | None = None,
    structure_plugin_registry: Any = None,
) -> dict:
    """Create a schema-valid ModelRecipe plan from normalized high-level context.

    The function consumes only source-backed high-level fields and capability
    metadata. It never requires user-supplied coordinates, atom graphs, bonds,
    or a complete ModelSpec. It does not execute any builder.
    """
    if not isinstance(planning_input, Mapping):
        raise TypeError("planning_input must be a Mapping")

    schema_token = planning_input.get("schema_version") or planning_input.get("schema")
    if schema_token != _INPUT_SCHEMA:
        return {
            "status": "BLOCKED", "model_recipe": None, "decision_proposals": [],
            "evidence_gaps": [evidence_gap(
                "PLANNING_INPUT_SCHEMA_UNSUPPORTED", "planning_input.schema_version",
                f"Expected {_INPUT_SCHEMA}; received {schema_token!r}.",
                "Pass the output of the manifest-planning-input/v1 adapter.", [],
            )],
            "implementation_gaps": [], "required_capabilities": [],
            "provenance": {"input_schema": schema_token, "planner": "pipeline.model_recipe_planner/1.0.0"},
        }

    project = planning_input.get("project") if isinstance(planning_input.get("project"), Mapping) else {}
    input_provenance = planning_input.get("provenance") if isinstance(planning_input.get("provenance"), Mapping) else {}
    project_id = str(project.get("project_id") or planning_input.get("project_id") or "")
    project_run_id = str(project.get("project_run_id") or planning_input.get("project_run_id") or "")
    target_scope = planning_input.get("target_scope") if isinstance(planning_input.get("target_scope"), Mapping) else {}
    recipe_target_id = str(
        target_id or project.get("target_id") or target_scope.get("target_id") or "run-level"
    )
    manifest_sha256 = str(
        project.get("manifest_sha256") or planning_input.get("manifest_sha256")
        or input_provenance.get("manifest_sha256") or ""
    )
    frozen_docx_sha256 = str(
        project.get("frozen_docx_sha256") or planning_input.get("frozen_docx_sha256")
        or input_provenance.get("frozen_docx_sha256") or ""
    )
    source_document_sha256 = str(
        project.get("source_document_sha256") or planning_input.get("source_document_sha256")
        or input_provenance.get("source_document_sha256") or frozen_docx_sha256
    )
    source_type = str(
        project.get("source_type") or planning_input.get("source_type")
        or input_provenance.get("source_type") or "document"
    )
    if (not project_id or not project_run_id or not _is_sha256(manifest_sha256)
            or not _is_sha256(source_document_sha256)
            or source_type not in {"document", "owner_intake", "user_statement"}):
        return {
            "status": "BLOCKED", "model_recipe": None, "decision_proposals": [],
            "evidence_gaps": [evidence_gap(
                "PLANNING_INPUT_IDENTITY_INCOMPLETE", "planning_input.project",
                "Project ID, Project Run ID, Manifest SHA-256, source type and exact source-document SHA-256 are required.",
                "Provide the complete identity emitted by the Manifest planning adapter without substituting a different source format.", [],
            )],
            "implementation_gaps": [], "required_capabilities": [],
            "provenance": {"planner": "pipeline.model_recipe_planner/1.0.0"},
        }

    validated_semantic_intent = None
    embedded_semantic_intent = planning_input.get("semantic_intent")
    candidate_semantic_intent = semantic_intent if semantic_intent is not None else embedded_semantic_intent
    if semantic_intent is not None and isinstance(embedded_semantic_intent, Mapping):
        if canonical_sha256(semantic_intent) != canonical_sha256(embedded_semantic_intent):
            return {
                "status": "BLOCKED",
                "model_recipe": None,
                "decision_proposals": [],
                "evidence_gaps": [evidence_gap(
                    "SEMANTIC_INTENT_PROVENANCE_MISMATCH",
                    "semantic_intent",
                    "The supplied SemanticIntent keyword differs from the exact sidecar attached to this Planning Input.",
                    "Pass the validated SemanticIntent that is bound to this exact Project Run Planning Input; do not substitute a second interpretation.",
                    [],
                )],
                "implementation_gaps": [],
                "required_capabilities": [],
                "provenance": {
                    "project_id": project_id,
                    "project_run_id": project_run_id,
                    "manifest_sha256": manifest_sha256,
                    "source_type": source_type,
                    "planning_input_sha256": canonical_sha256(planning_input),
                    "planner": "pipeline.model_recipe_planner/1.0.0",
                },
            }
    if candidate_semantic_intent is not None:
        try:
            if not isinstance(candidate_semantic_intent, Mapping):
                raise ValueError("SemanticIntent sidecar must be a Mapping")
            from .semantic_intent_frontend import validate_semantic_intent
            validate_semantic_intent(candidate_semantic_intent)
            available_evidence = {
                str(item.get("evidence_id")): item
                for item in planning_input.get("evidence_refs", [])
                if isinstance(item, Mapping) and item.get("evidence_id")
            }
            for source_ref in candidate_semantic_intent.get("source_evidence_refs", []):
                if not isinstance(source_ref, Mapping):
                    raise ValueError("SemanticIntent contains a malformed source EvidenceRef")
                evidence_id = str(source_ref.get("evidence_id") or "")
                if (
                    evidence_id not in available_evidence
                    or canonical_sha256(available_evidence[evidence_id]) != canonical_sha256(dict(source_ref))
                ):
                    raise ValueError("SemanticIntent source EvidenceRef is not bound unchanged to this Planning Input")
            validated_semantic_intent = deepcopy(dict(candidate_semantic_intent))
        except (TypeError, ValueError) as exc:
            return {
                "status": "BLOCKED",
                "model_recipe": None,
                "decision_proposals": [],
                "evidence_gaps": [evidence_gap(
                    "SEMANTIC_INTENT_INVALID",
                    "semantic_intent",
                    f"The typed SemanticIntent failed schema or source binding validation: {exc}",
                    "Recompile or reload the SemanticIntent bound to the exact source EvidenceRefs for this Run.",
                    [],
                )],
                "implementation_gaps": [],
                "required_capabilities": [],
                "provenance": {
                    "project_id": project_id,
                    "project_run_id": project_run_id,
                    "manifest_sha256": manifest_sha256,
                    "source_type": source_type,
                    "planning_input_sha256": canonical_sha256(planning_input),
                    "planner": "pipeline.model_recipe_planner/1.0.0",
                },
            }

    verified_user_answer_context = None
    if user_answer_context is not None:
        try:
            from .user_answer_context import validate_user_answer_context
            verified_user_answer_context = validate_user_answer_context(
                user_answer_context, planning_input, target_id=target_id,
            )
        except (TypeError, ValueError) as exc:
            return {
                "status": "BLOCKED",
                "model_recipe": None,
                "decision_proposals": [],
                "evidence_gaps": [evidence_gap(
                    "USER_ANSWER_CONTEXT_INVALID",
                    "user_answer_context",
                    f"The separately supplied USER_ANSWER context failed validation: {exc}",
                    "Re-read exact active Context Store records for this Project/Run/target and current Manifest/Planning Input; do not copy answers into Manifest Evidence.",
                    [],
                )],
                "implementation_gaps": [],
                "required_capabilities": [],
                "provenance": {
                    "project_id": project_id,
                    "project_run_id": project_run_id,
                    "manifest_sha256": manifest_sha256,
                    "planning_input_sha256": canonical_sha256(planning_input),
                    "planner": "pipeline.model_recipe_planner/1.0.0",
                    "user_answer_context_status": "INVALID",
                },
            }

    try:
        evidence_refs = _safe_refs(planning_input.get("evidence_refs", []), "evidence_refs")
        from .contracts import validate_object as _validate
        accepted_refs = []
        for ref in evidence_refs:
            _validate(ref, "EvidenceRef")
            accepted_refs.append(ref)
        evidence_refs = accepted_refs
    except (TypeError, ValueError) as exc:
        return {
            "status": "BLOCKED", "model_recipe": None, "decision_proposals": [],
            "evidence_gaps": [evidence_gap(
                "PLANNING_INPUT_EVIDENCE_INVALID", "planning_input.evidence_refs",
                str(exc), "Repair the Manifest adapter EvidenceRef mapping; do not fabricate locators.", [],
            )],
            "implementation_gaps": [], "required_capabilities": [],
            "provenance": {"planner": "pipeline.model_recipe_planner/1.0.0"},
        }
    evidence_by_id = {str(item["evidence_id"]): item for item in evidence_refs}
    records = _all_records(planning_input, target_id=target_id)
    fields = _collect_fields(records, evidence_by_id)
    source_ref_ids = {ref["evidence_id"] for ref in evidence_refs}
    approved = [dict(item) for item in approved_decisions if isinstance(item, Mapping)]
    evidence_gaps: list[dict] = []
    implementation_gaps: list[dict] = []
    approved_by_subject: dict[str, dict] = {}
    approved_decision_records: list[dict] = []
    owner_decision_requirements: list[dict] = []
    for raw_decision in approved:
        decision = raw_decision.get("decision_record") if isinstance(raw_decision.get("decision_record"), Mapping) else raw_decision
        try:
            validate_object(decision, "DecisionRecord")
        except (TypeError, ValueError):
            evidence_gaps.append(evidence_gap(
                "APPROVED_DECISION_INVALID", "approved_decisions",
                "An approved decision does not match the existing DecisionRecord schema.",
                "Pass a schema-valid DecisionRecord created by the existing approval flow.", evidence_refs,
            ))
            continue
        if decision.get("status") != "APPROVED_BY_USER" or not decision.get("approval_ref") or decision.get("selected_value") is None:
            evidence_gaps.append(evidence_gap(
                "APPROVED_DECISION_NOT_FINAL", f"approved_decisions.{decision.get('decision_id', 'unknown')}",
                "A pending proposal cannot be used as an approved model selection.",
                "Use only an APPROVED_BY_USER DecisionRecord with its verified approval_ref and selected_value.", evidence_refs,
            ))
            continue
        approval_ref = decision.get("approval_ref")
        is_owner_record = (
            isinstance(approval_ref, Mapping)
            and approval_ref.get("object_type") == "LifecycleOwnerDecisionRecord"
        )
        if is_owner_record and (
            not target_id or str(decision.get("target_id") or "") != str(target_id)
        ):
            evidence_gaps.append(evidence_gap(
                "OWNER_DECISION_TARGET_MISMATCH",
                f"approved_decisions.{decision.get('decision_id', 'unknown')}.target_id",
                "An Owner DecisionRecord is not bound to the exact selected target for this planning call.",
                "Submit a decision for the selected target; records are never borrowed across targets.", evidence_refs,
            ))
            continue
        if is_owner_record:
            owner_refs = decision.get("source_evidence_refs") or []
            if not owner_refs and (
                str(decision.get("project_id") or "") != project_id
                or str(decision.get("project_run_id") or "") != project_run_id
            ):
                evidence_gaps.append(evidence_gap(
                    "OWNER_DECISION_RUN_BINDING_MISSING",
                    f"approved_decisions.{decision.get('decision_id', 'unknown')}",
                    "An Owner parameter decision without source EvidenceRefs must explicitly bind its immutable Project and Project Run.",
                    "Read back a LifecycleOwnerDecisionRecord whose project_id and project_run_id match this exact planning input.",
                    evidence_refs,
                ))
                continue
            if owner_refs and (
                (decision.get("project_id") is not None and str(decision.get("project_id")) != project_id)
                or (decision.get("project_run_id") is not None and str(decision.get("project_run_id")) != project_run_id)
            ):
                evidence_gaps.append(evidence_gap(
                    "OWNER_DECISION_RUN_BINDING_MISMATCH",
                    f"approved_decisions.{decision.get('decision_id', 'unknown')}",
                    "The Owner DecisionRecord is bound to a different Project or Project Run.",
                    "Submit a decision read back from this exact Project Run; records are never borrowed across runs.",
                    evidence_refs,
                ))
                continue
            known_refs = {str(item.get("evidence_id")): item for item in evidence_refs}
            if any(
                not isinstance(ref, Mapping)
                or str(ref.get("evidence_id") or "") not in known_refs
                or canonical_sha256(known_refs[str(ref.get("evidence_id"))]) != canonical_sha256(dict(ref))
                for ref in owner_refs
            ):
                evidence_gaps.append(evidence_gap(
                    "OWNER_DECISION_SOURCE_REF_MISMATCH",
                    f"approved_decisions.{decision.get('decision_id', 'unknown')}.source_evidence_refs",
                    "Owner DecisionRecord source EvidenceRefs do not match this exact Manifest planning input.",
                    "Re-submit only with EvidenceRefs read from the same Project Run.", evidence_refs,
                ))
                continue
        subject = str(decision.get("subject") or "")
        existing = approved_by_subject.get(subject)
        if existing is not None and canonical_sha256(existing) != canonical_sha256(dict(decision)):
            evidence_gaps.append(evidence_gap(
                "APPROVED_DECISION_CONFLICT",
                f"approved_decisions.{subject}",
                "Multiple active formal DecisionRecords disagree for this exact field and target scope.",
                "Reconcile or revoke the conflicting record; the Planner will not choose between Owner approvals.",
                decision.get("source_evidence_refs") or evidence_refs,
            ))
            continue
        approved_by_subject[subject] = dict(decision)
        approved_decision_records.append(dict(decision))

    def apply_approval(field_path: str, options: list[dict[str, Any]]) -> tuple[Any | None, list[dict[str, Any]]]:
        decision = approved_by_subject.get(field_path)
        if decision is None:
            return None, options
        selected = decision.get("selected_value")
        approval_ref = decision.get("approval_ref") or {}
        if (
            approval_ref.get("object_type") == "LifecycleOwnerDecisionRecord"
            and str(decision.get("target_id") or "") == str(target_id or "")
        ):
            # The verified Lifecycle record is an explicit Owner choice, not an
            # LLM or source-derived selection. It may resolve a previously missing field.
            return deepcopy(selected), [{
                "value": deepcopy(selected),
                "evidence_refs": deepcopy(decision.get("source_evidence_refs") or []),
            }]
        match = next((item for item in options if _equivalent(item["value"], selected)), None)
        if match is None:
            evidence_gaps.append(evidence_gap(
                "APPROVED_DECISION_OPTION_MISMATCH", field_path,
                "The approved selected_value is not one of the source-backed candidates supplied to this planning input.",
                "Reconcile the DecisionRecord with the current source-backed alternatives; do not silently apply a stale approval.",
                decision.get("source_evidence_refs") or evidence_refs,
            ))
            return None, options
        return deepcopy(match["value"]), [match]

    model_type_value, model_type_options, _ = _unique_confirmed(fields, "model_type")
    approved_model_type, model_type_options = apply_approval("model_recipe.model_type", model_type_options)
    if approved_model_type is not None:
        model_type_value = approved_model_type
    model_type = _normalise_model_type(model_type_value, capability_routes, structure_plugin_registry)
    if (
        (approved_by_subject.get("model_recipe.model_type", {}).get("approval_ref") or {}).get("object_type")
        == "LifecycleOwnerDecisionRecord"
        and model_type is None
    ):
        evidence_gaps.append(evidence_gap(
            "OWNER_MODEL_TYPE_INVALID", "model_recipe.model_type",
            "The explicit Owner model_type is not a recognized ModelRecipe family.",
            "Submit one of the registered ModelRecipe model_type values.", evidence_refs,
        ))
    goals = list(planning_input.get("scientific_goals") or [])
    role_value, role_options, _ = _unique_confirmed(fields, "scientific_role")
    if role_value is None:
        for goal in goals:
            if isinstance(goal, Mapping) and goal.get("claim_status", goal.get("status")) in _CONFIRMED:
                candidate = _value(goal) if _value(goal) is not None else goal.get("statement")
                if isinstance(candidate, str) and candidate.strip():
                    role_value = candidate.strip()
                    break
    approved_role, role_options = apply_approval(
        "model_recipe.target_definition.scientific_role", role_options,
    )
    if approved_role is not None:
        role_value = approved_role
    if role_value is None:
        evidence_gaps.append(evidence_gap(
            "MODEL_SCIENTIFIC_ROLE_MISSING", "model_recipe.target_definition.scientific_role",
            "The planning input does not contain a uniquely confirmed scientific role for this model.",
            "Specify the scientific role/objective that this model candidate must represent.",
            evidence_refs,
        ))
        role_value = "UNRESOLVED: scientific role required."
        owner_decision_requirements.append({
            "decision_key": "model_recipe.target_definition.scientific_role",
            "status": "NEEDS_OWNER_DECISION",
            "target_id": target_id,
            "required_fields": ["decision_value", "owner_identity", "owner_authority",
                                "authorization_ref", "rationale", "source_evidence_ids"],
            "question": "What scientific role must this exact target model represent?",
            "value_contract": "non-empty explicit string; no inferred default",
        })

    decision_records: list[dict] = list(approved_decision_records)
    decision_proposals: list[dict] = []
    if len(model_type_options) > 1:
        record, proposal = _decision_proposal(
            field_path="model_recipe.model_type",
            options=model_type_options,
            project_run_id=project_run_id,
            target_id=recipe_target_id,
            question="Which evidence-backed model family is the intended representation of the scientific system?",
        )
        decision_records.append(record)
        decision_proposals.append(proposal)
        model_type = None

    if model_type is None and not decision_proposals:
        evidence_gaps.append(evidence_gap(
            "MODEL_FAMILY_UNRESOLVED", "model_recipe.model_type",
            "The Manifest planning input does not contain one uniquely confirmed model family.",
            "Identify the intended system/model family (molecule, crystal, surface/slab, adsorption, solvent, or reaction path).",
            evidence_refs,
        ))
        owner_decision_requirements.append({
            "decision_key": "model_recipe.model_type",
            "status": "NEEDS_OWNER_DECISION",
            "target_id": target_id,
            "required_fields": ["decision_value", "owner_identity", "owner_authority",
                                "authorization_ref", "rationale", "source_evidence_ids"],
            "question": "Which registered model family should represent this exact target?",
            "value_contract": "one explicit non-empty model family identifier present in the registered capability registry; no inferred default",
            "allowed_values_source": "registered ModelPluginRegistry and caller-supplied capability_routes",
        })

    composition, composition_options, _ = _unique_confirmed(fields, "composition")
    atom_count_value, _, _ = _unique_confirmed(fields, "atom_count")
    if model_type == "MOLECULE" and len(composition_options) > 1:
        deduped = _dedupe_formula_and_inventory_options(composition_options, atom_count_value)
        if len(deduped) < len(composition_options):
            composition_options = deduped
            composition = composition_options[0]["value"] if len(composition_options) == 1 else None
    topology, topology_options, _ = _unique_confirmed(fields, "topology")
    charge, charge_options, _ = _unique_confirmed(fields, "charge")
    multiplicity, multiplicity_options, _ = _unique_confirmed(fields, "multiplicity")
    spin_label, spin_options, _ = _unique_confirmed(fields, "spin_label")
    selected_multiplicities, _ = apply_approval(
        "model_recipe.electronic_state.multiplicities", [],
    )
    if selected_multiplicities is not None and (
        not isinstance(selected_multiplicities, list)
        or len(selected_multiplicities) < 2
        or any(
            isinstance(value, bool) or not isinstance(value, int) or value < 1
            for value in selected_multiplicities
        )
        or len(set(selected_multiplicities)) != len(selected_multiplicities)
    ):
        evidence_gaps.append(evidence_gap(
            "OWNER_MULTIPLICITY_SET_INVALID",
            "model_recipe.electronic_state.multiplicities",
            "The approved multiplicity branch list must contain unique positive integers.",
            "Submit one explicit same-Run Owner decision containing at least two unique integer multiplicities.",
            evidence_refs,
        ))
        selected_multiplicities = None
    selected, composition_options = apply_approval("model_recipe.composition", composition_options)
    if selected is not None:
        composition = selected
    selected, topology_options = apply_approval("model_recipe.topology", topology_options)
    if selected is not None:
        topology = selected
    selected, charge_options = apply_approval("model_recipe.electronic_state.charge", charge_options)
    if selected is not None:
        charge = selected
    selected, multiplicity_options = apply_approval("model_recipe.electronic_state.multiplicity", multiplicity_options)
    if selected is not None:
        multiplicity = selected
    selected, spin_options = apply_approval("model_recipe.electronic_state.spin_label", spin_options)
    if selected is not None:
        spin_label = selected
    composition_refs = next(
        (x["evidence_refs"] for x in composition_options if _equivalent(x["value"], composition)), []
    )
    if model_type == "MOLECULE" and isinstance(composition, str) and composition.strip():
        normalized_composition, normalization_issue = _normalise_molecule_composition(
            composition, atom_count_value, composition_refs,
        )
        if normalization_issue is not None:
            evidence_gaps.append(evidence_gap(
                normalization_issue["code"], "model_recipe.composition",
                normalization_issue["message"], normalization_issue["action"],
                composition_refs or evidence_refs,
            ))
        elif normalized_composition is not None:
            composition = normalized_composition
    if len(composition_options) > 1:
        record, proposal = _decision_proposal(
            field_path="model_recipe.composition", options=composition_options,
            project_run_id=project_run_id,
            target_id=recipe_target_id,
            question="Which evidence-backed composition applies to the requested model?",
        )
        decision_records.append(record)
        decision_proposals.append(proposal)
    if len(topology_options) > 1:
        record, proposal = _decision_proposal(
            field_path="model_recipe.topology", options=topology_options,
            project_run_id=project_run_id,
            target_id=recipe_target_id,
            question="Which evidence-backed bonding/coordination topology represents the intended chemical state?",
        )
        decision_records.append(record)
        decision_proposals.append(proposal)

    for name, options, question in (
        ("charge", charge_options, "Which total charge is supported for this model state?"),
        ("multiplicity", multiplicity_options, "Which spin multiplicity applies to this model state?"),
        ("spin_label", spin_options, "Which spin-state label is intended?"),
    ):
        if len(options) > 1:
            record, proposal = _decision_proposal(
                field_path=f"model_recipe.electronic_state.{name}", options=options,
                project_run_id=project_run_id, target_id=recipe_target_id, question=question,
            )
            decision_records.append(record)
            decision_proposals.append(proposal)

    coordination_values: dict[str, Any] = {}
    coordination_value_sources: dict[str, list[dict]] = {}
    if model_type == "COORDINATION_COMPLEX":
        coordination_fields = (
            ("metal_site_assignment", "model_recipe.metal_site_assignment",
             "Which source-backed metal-site assignment represents the intended coordination core?"),
            ("metal_core_topology", "model_recipe.metal_core_topology",
             "Which source-backed metal-core topology is scientifically intended?"),
            ("ligand_identity", "model_recipe.ligand_identity",
             "Which ligand identity is intended for this coordination model?"),
            ("ligand_protonation", "model_recipe.ligand_protonation",
             "Which ligand protonation state is intended?"),
            ("ligand_denticity", "model_recipe.ligand_denticity",
             "Which ligand denticity is intended?"),
            ("donor_atom_ids", "model_recipe.donor_atom_ids",
             "Which source-identified donor atom IDs are intended?"),
            ("coordination_mode", "model_recipe.coordination_mode",
             "Which coordination mode (for example, bridging or terminal) is intended?"),
            ("oxidation_state", "model_recipe.oxidation_state",
             "Which metal oxidation-state assignment is intended?"),
            ("geometry_type", "model_recipe.geometry_type",
             "Which coordination geometry is intended?"),
            ("method_fingerprint", "model_recipe.method_fingerprint",
             "Which fully specified calculation-method fingerprint is intended for any physical energy evaluation?"),
        )
        for field_name, subject, question in coordination_fields:
            value, options, _ = _unique_confirmed(fields, field_name)
            approved_value, selected_options = apply_approval(subject, options)
            if approved_value is not None:
                value = approved_value
                approved_record = approved_by_subject.get(subject)
                source = [{
                    "parameter_path": field_name,
                    "source_kind": "APPROVED_DECISION",
                    "decision_id": str(approved_record["decision_id"]),
                    "evidence_ids": [
                        str(item["evidence_id"])
                        for item in (approved_record.get("source_evidence_refs") or [])
                        if item.get("evidence_id")
                    ],
                    "value_sha256": canonical_sha256(value),
                }]
                coordination_value_sources[field_name] = source
            elif len(options) == 1:
                selected = options[0]
                value = deepcopy(selected["value"])
                refs = selected.get("evidence_refs") or []
                coordination_value_sources[field_name] = [{
                    "parameter_path": field_name,
                    "source_kind": "MANIFEST_EVIDENCE",
                    "evidence_ids": [str(item["evidence_id"]) for item in refs],
                    "value_sha256": canonical_sha256(value),
                }]
            elif len(options) > 1:
                record, proposal = _decision_proposal(
                    field_path=subject,
                    options=options,
                    project_run_id=project_run_id,
            target_id=recipe_target_id,
                    question=question,
                )
                decision_records.append(record)
                decision_proposals.append(proposal)
                value = None
            if value is not None:
                coordination_values[field_name] = deepcopy(value)

    route: dict = _route_for(model_type, capability_routes) if model_type is not None else {}
    route_identity_compatible = route.get("_registered_identity_compatible") is not False
    if model_type is not None and not route_identity_compatible:
        evidence_gaps.append(evidence_gap(
            "MODEL_BUILDER_ROUTE_IDENTITY_MISMATCH",
            "model_recipe.plugin_id",
            "The caller-supplied Builder identity does not match the registered route for this model family.",
            "Use the registered Builder identity or register a separately scoped capability; parameter metadata from another Builder is not inherited.",
            evidence_refs,
        ))
    route_status = str(route.get("status") or "UNSUPPORTED").upper()
    plugin_id = str(route.get("plugin_id") or route.get("provider_id") or "unresolved")
    operation = route.get("builder_operation_id") or route.get("entrypoint")
    if isinstance(operation, str) and "/" in operation:
        operation = None

    model_origin_value, _, _ = _unique_confirmed(fields, "model_origin")
    model_origin = str(model_origin_value or "GENERATED").upper()
    if model_origin not in {"SUPPLIED", "REPRODUCED", "DATABASE_DERIVED", "DESIGNED", "RECONSTRUCTED", "GENERATED"}:
        model_origin = "GENERATED"

    input_artifact_refs = _safe_refs(planning_input.get("input_artifact_refs", []), "input_artifact_refs")
    source_artifact_refs = _safe_refs(planning_input.get("source_artifact_refs", []), "source_artifact_refs")
    for artifact_ref in input_artifact_refs + source_artifact_refs:
        if artifact_ref.get("object_type") != "DataAnalysisArtifact" or not artifact_ref.get("object_id"):
            evidence_gaps.append(evidence_gap(
                "MODEL_ARTIFACT_REFERENCE_INVALID", "model_recipe.input_artifact_refs",
                "Artifact references must use the existing DataAnalysisArtifact ObjectRef contract.",
                "Supply a registered Artifact ID and SHA-256 through the existing Data_analysis custody layer.",
                evidence_refs,
            ))

    existing_structure_input = model_origin == "SUPPLIED" and bool(input_artifact_refs or source_artifact_refs)
    structure_artifact_candidates = input_artifact_refs if input_artifact_refs else source_artifact_refs
    structure_artifact_ref = (
        structure_artifact_candidates[0]
        if existing_structure_input and len(structure_artifact_candidates) == 1
        else None
    )
    if model_origin == "SUPPLIED" and not existing_structure_input:
        evidence_gaps.append(evidence_gap(
            "MODEL_STRUCTURE_ARTIFACT_REQUIRED", "model_recipe.input_artifact_refs",
            "The model is declared as supplied, but no registered structure Artifact is bound to this Project Run.",
            "Register the exact structure bytes through Data_analysis and pass its DataAnalysisArtifact ObjectRef; do not fall back to a Builder.",
            evidence_refs,
        ))
    elif model_origin == "SUPPLIED" and structure_artifact_ref is None:
        evidence_gaps.append(evidence_gap(
            "MODEL_STRUCTURE_ARTIFACT_AMBIGUOUS", "model_recipe.input_artifact_refs",
            "More than one Artifact was supplied as the structure input; the Planner will not choose the first file.",
            "Bind exactly one primary structure Artifact in input_artifact_refs (or source_artifact_refs when no input Artifact is supplied).",
            evidence_refs,
        ))

    structure_geometry_value, structure_geometry_options, _ = _unique_confirmed(fields, "geometry_type")

    construction_mode_decision = approved_by_subject.get("model_recipe.construction_mode")
    construction_mode_approval_ref = (
        construction_mode_decision.get("approval_ref")
        if isinstance(construction_mode_decision, Mapping) else None
    )
    construction_approval_sha = (
        str(construction_mode_approval_ref.get("sha256") or "").lower()
        if isinstance(construction_mode_approval_ref, Mapping) else ""
    )
    owner_approved_builder_generation = bool(
        model_type == "FINITE_CLUSTER"
        and isinstance(construction_mode_decision, Mapping)
        and construction_mode_decision.get("status") == "APPROVED_BY_USER"
        and construction_mode_decision.get("selected_value") == "OWNER_APPROVED_BUILDER_GENERATION"
        and str(construction_mode_decision.get("project_id") or "") == str(project_id or "")
        and str(construction_mode_decision.get("project_run_id") or "") == str(project_run_id or "")
        and str(construction_mode_decision.get("target_id") or "") == str(target_id or "")
        and str(construction_mode_decision.get("decision_id") or "").strip()
        and str(construction_mode_decision.get("owner_identity") or "").strip()
        and construction_mode_decision.get("owner_authority") in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
        and construction_mode_decision.get("requires_user_approval") is False
        and isinstance(construction_mode_approval_ref, Mapping)
        and construction_mode_approval_ref.get("object_type") == "LifecycleOwnerDecisionRecord"
        and construction_mode_approval_ref.get("object_id") == construction_mode_decision.get("decision_id")
        and len(construction_approval_sha) == 64
        and all(char in "0123456789abcdef" for char in construction_approval_sha)
    )
    if model_type == "FINITE_CLUSTER" and not existing_structure_input and not owner_approved_builder_generation:
        evidence_gaps.append(evidence_gap(
            "OWNER_FINITE_CLUSTER_CONSTRUCTION_DECISION_REQUIRED",
            "model_recipe.construction_mode",
            "A finite-cluster Builder cannot supply missing source coordinates unless the exact target has an explicit Owner construction-mode DecisionRecord.",
            "Submit a same-Run Owner DecisionRecord with selected_value OWNER_APPROVED_BUILDER_GENERATION; do not infer geometry or coordinates from the missing-evidence state.",
            evidence_refs,
        ))
        owner_decision_requirements.append({
            "decision_key": "model_recipe.construction_mode",
            "status": "NEEDS_OWNER_DECISION",
            "target_id": target_id,
            "required_fields": ["decision_value", "owner_identity", "owner_authority", "authorization_ref", "rationale"],
            "question": "May the registered finite-cluster Builder generate an initial geometry for this exact target?",
            "value_contract": "OWNER_APPROVED_BUILDER_GENERATION",
        })

    # A Builder parameter decision may be the only normalized composition or
    # geometry declaration. Project those exact values into the registry query;
    # the parameter-level decision remains the provenance source in ModelRecipe.
    parameter_composition_decision = approved_by_subject.get(
        "model_recipe.construction_steps.parameters.composition"
    )
    if (
        model_type == "FINITE_CLUSTER" and not isinstance(composition, Mapping)
        and isinstance(parameter_composition_decision, Mapping)
        and parameter_composition_decision.get("status") == "APPROVED_BY_USER"
        and isinstance(parameter_composition_decision.get("selected_value"), Mapping)
    ):
        composition = deepcopy(dict(parameter_composition_decision["selected_value"]))
        composition_options = [{
            "value": deepcopy(composition),
            "evidence_refs": deepcopy(parameter_composition_decision.get("source_evidence_refs") or []),
        }]
    parameter_shape_decision = approved_by_subject.get(
        "model_recipe.construction_steps.parameters.shape"
    )
    if (
        model_type == "FINITE_CLUSTER"
        and (not isinstance(structure_geometry_value, str) or not structure_geometry_value.strip())
        and isinstance(parameter_shape_decision, Mapping)
        and parameter_shape_decision.get("status") == "APPROVED_BY_USER"
        and isinstance(parameter_shape_decision.get("selected_value"), str)
    ):
        structure_geometry_value = str(parameter_shape_decision["selected_value"])
        structure_geometry_options = [{
            "value": structure_geometry_value,
            "evidence_refs": deepcopy(parameter_shape_decision.get("source_evidence_refs") or []),
        }]

    structure_builder_model_descriptors: list[dict[str, Any]] = []
    structure_builder_scope_descriptors: list[dict[str, Any]] = []
    selected_structure_builder_descriptor: dict[str, Any] | None = None
    structure_builder_capability_ref: dict[str, str] | None = None
    # Builder capability discovery is independent of execution authorization.
    # FINITE_CLUSTER emits an executable construction step only after the exact
    # Owner construction-mode DecisionRecord; coordination complexes retain
    # their fragment-first DAG and all other families keep the same path.
    if (
        not existing_structure_input
        and model_type != "COORDINATION_COMPLEX"
        and structure_plugin_registry is not None
    ):
        try:
            from .structure_builder_runtime import builder_model_descriptors, builder_scope_candidates
            structure_builder_model_descriptors = builder_model_descriptors(
                structure_plugin_registry, model_type or "",
            )
            if structure_builder_model_descriptors:
                route = {
                    "status": "SUPPORTED",
                    "plugin_id": "structure_plugin_registry",
                    "provider": "StructurePluginRegistry",
                    "capability_id": "structure.builder.registry_dispatch",
                    "entrypoint": "invoke_registered_structure_builder",
                    "required_parameters": [],
                }
                route_status = "SUPPORTED"
                plugin_id = (
                    structure_builder_model_descriptors[0]["plugin_id"]
                    if len(structure_builder_model_descriptors) == 1 else "unresolved"
                )
                operation = "invoke_registered_structure_builder"
                if (
                    isinstance(composition, Mapping)
                    and len(structure_geometry_options) == 1
                    and isinstance(structure_geometry_value, str)
                ):
                    structure_builder_scope_descriptors = builder_scope_candidates(
                        structure_plugin_registry,
                        model_type or "",
                        composition,
                        structure_geometry_value,
                        platform=str(planning_input.get("execution_platform") or planning_input.get("platform") or "") or None,
                    )
        except Exception as exc:
            implementation_gaps.append(evidence_gap(
                "STRUCTURE_PLUGIN_REGISTRY_UNAVAILABLE",
                "model_recipe.plugin_id",
                f"The versioned StructurePluginRegistry could not be queried: {type(exc).__name__}: {exc}",
                "Restore the trusted Structure plugin catalogue; do not add a Manifest-supplied import path or fallback Builder.",
                evidence_refs,
            ))

    raw_parameter_fields = route.get("parameter_fields") or []
    if structure_builder_model_descriptors:
        parameter_names: set[str] = set()
        descriptors_for_fields = structure_builder_scope_descriptors or structure_builder_model_descriptors
        for descriptor in descriptors_for_fields:
            schema = descriptor.get("parameter_schema")
            if isinstance(schema, Mapping) and isinstance(schema.get("properties"), Mapping):
                parameter_names.update(
                    name for name in schema["properties"] if isinstance(name, str) and name.strip()
                )
        raw_parameter_fields = sorted(parameter_names)
    elif isinstance(raw_parameter_fields, Mapping):
        parameter_schema = route.get("parameter_schema")
        raw_parameter_fields = list(
            (parameter_schema.get("properties") or {}).keys()
            if isinstance(parameter_schema, Mapping) else raw_parameter_fields.keys()
        )
    if not isinstance(raw_parameter_fields, Sequence) or isinstance(raw_parameter_fields, (str, bytes)):
        raw_parameter_fields = []
    planning_parameter_fields = route.get("_planning_parameter_fields") or []
    if isinstance(planning_parameter_fields, Mapping):
        planning_parameter_fields = list(planning_parameter_fields.keys())
    if not isinstance(planning_parameter_fields, Sequence) or isinstance(planning_parameter_fields, (str, bytes)):
        planning_parameter_fields = []
    # Registry fields from an identity-mismatched route are used only to
    # recognise source-backed alternatives and surface decisions. The route
    # identity blocker below prevents those values reaching any Builder step.
    raw_parameter_fields = list(raw_parameter_fields) + list(planning_parameter_fields)
    parameter_fields = {
        _field_token(str(name)) for name in raw_parameter_fields
        if isinstance(name, str) and name.strip()
    }

    params: dict[str, Any] = {}
    parameter_sources: dict[str, list[dict]] = {}
    parameter_source_rows: dict[str, list[dict[str, Any]]] = {}
    parameter_options: dict[str, list[dict[str, Any]]] = {}
    user_answer_conflicts: list[dict[str, Any]] = []

    def add_parameter_option(
        name: str,
        value: Any,
        *,
        field_path: str,
        source_row: Mapping[str, Any],
        evidence_refs_for_value: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        options = parameter_options.setdefault(name, [])
        option = next((item for item in options if _equivalent(item["value"], value)), None)
        if option is None:
            option = {
                "value": deepcopy(value),
                "evidence_refs": [],
                "field_path": field_path,
                "source_rows": [],
            }
            options.append(option)
        if not any(
            _equivalent(existing, dict(source_row))
            for existing in option["source_rows"]
        ):
            option["source_rows"].append(deepcopy(dict(source_row)))
        known_evidence_ids = {
            str(item.get("evidence_id"))
            for item in option["evidence_refs"]
            if isinstance(item, Mapping) and item.get("evidence_id")
        }
        for evidence_ref in evidence_refs_for_value:
            if isinstance(evidence_ref, Mapping):
                evidence_id = str(evidence_ref.get("evidence_id") or "")
                if evidence_id and evidence_id not in known_evidence_ids:
                    option["evidence_refs"].append(deepcopy(dict(evidence_ref)))
                    known_evidence_ids.add(evidence_id)

    if not existing_structure_input:
        for group, record in records:
            for path, value, parent in _flatten_record(record, group):
                name = _field_token(path)
                if name not in parameter_fields or value is None or not _confirmed_value(parent, evidence_by_id):
                    continue
                selected_refs = parent.get("evidence_refs") or _matching_refs(parent, evidence_by_id)
                add_parameter_option(
                    name,
                    value,
                    field_path=_record_path(parent) or path,
                    source_row=_parameter_source_row(name, value, selected_refs),
                    evidence_refs_for_value=selected_refs,
                )

        # Identify the exact required-parameter gaps before admitting answers.
        # An answer cannot create a new optional parameter or replace a value
        # that was already resolved by an existing source/authorized decision.
        baseline_parameters: dict[str, Any] = {}
        for name in sorted(parameter_fields):
            subject = f"model_recipe.construction_steps.parameters.{name}"
            options = parameter_options.get(name, [])
            approved_value, _ = apply_approval(subject, options)
            if approved_value is not None:
                baseline_parameters[name] = deepcopy(approved_value)
            elif len(options) == 1:
                baseline_parameters[name] = deepcopy(options[0]["value"])
        pre_answer_missing = _required_parameter_gaps(
            model_type or "", baseline_parameters, evidence_refs, route,
        )
        required_missing_names = {
            str(item.get("field_path") or "").rsplit(".", 1)[-1]
            for item in pre_answer_missing
            if item.get("code") == "MODEL_CONSTRUCTION_INPUT_MISSING"
        }

        # Ordinary answers are accepted only for the exact Builder-parameter
        # question path. Leaf-name similarity, aliases and adjacent paths do
        # not authorize applying an answer to another field. A previously
        # resolved field is not changed; an inconsistent answer remains a
        # provenance-rich conflict rather than becoming a replacement.
        if isinstance(verified_user_answer_context, Mapping):
            parameter_prefix = "model_recipe.construction_steps.parameters."
            for answer in verified_user_answer_context.get("records", []):
                if not isinstance(answer, Mapping):
                    continue
                field_path = str(answer.get("field_path") or "")
                if not field_path.startswith(parameter_prefix):
                    continue
                parameter_path = field_path[len(parameter_prefix):]
                if not parameter_path or "." in parameter_path or parameter_path not in parameter_fields:
                    continue
                subject = f"model_recipe.construction_steps.parameters.{parameter_path}"
                if (
                    parameter_path not in required_missing_names
                    and not parameter_options.get(parameter_path)
                    and subject not in approved_by_subject
                ):
                    continue
                answer_value = (
                    answer.get("normalized_value")
                    if answer.get("normalized_value") is not None
                    else answer.get("value")
                )
                # Raw prose is preserved in the Context Store; the Planner
                # never parses or guesses a deterministic value from it.
                if answer_value is None:
                    continue
                source_row = {
                    "parameter_path": parameter_path,
                    "source_kind": "USER_ANSWER",
                    "value_sha256": canonical_sha256(answer_value),
                    "user_answer_record_id": str(answer["record_id"]),
                    "user_answer_record_sha256": str(answer["record_sha256"]),
                    "original_answer": deepcopy(answer.get("original_answer")),
                    "normalized_value": deepcopy(answer_value),
                    "unit": answer.get("unit"),
                    "responder_trust_level": str(answer.get("trust_level")),
                    "confirmation_status": str(answer.get("confirmation_status")),
                    "responder_id": answer.get("created_by"),
                    "source_refs": deepcopy(answer.get("source_refs") or []),
                    "dependencies": deepcopy(dict(answer.get("dependencies") or {})),
                }
                add_parameter_option(
                    parameter_path,
                    answer_value,
                    field_path=field_path,
                    source_row=source_row,
                )

        # Only the established formal approval resolver may supply an Owner value
        # without EvidenceRefs. USER_ANSWER remains a distinct ordinary source.
        for name in sorted(parameter_fields):
            options = parameter_options.get(name, [])
            subject = f"model_recipe.construction_steps.parameters.{name}"
            answer_rows = [
                row for option in options for row in option.get("source_rows", [])
                if isinstance(row, Mapping) and row.get("source_kind") == "USER_ANSWER"
            ]
            selected_value, selected_options = apply_approval(subject, options)
            decision = approved_by_subject.get(subject)

            selected_decision_conflict = (
                bool(answer_rows)
                and selected_value is not None
                and any(not _equivalent(option["value"], selected_value) for option in options)
            )
            distinct_conflict = bool(answer_rows) and len(options) > 1
            if distinct_conflict or selected_decision_conflict:
                conflict_sources = [
                    deepcopy(dict(row))
                    for option in options
                    for row in option.get("source_rows", [])
                    if isinstance(row, Mapping)
                ]
                if selected_decision_conflict and isinstance(decision, Mapping):
                    conflict_sources.append({
                        "parameter_path": name,
                        "source_kind": "APPROVED_DECISION",
                        "decision_id": str(decision.get("decision_id") or ""),
                        "value_sha256": canonical_sha256(selected_value),
                    })
                conflict = {
                    "status": "CONFLICT",
                    "parameter_path": subject,
                    "values": [
                        {
                            "value": deepcopy(option["value"]),
                            "source_provenance": deepcopy(option.get("source_rows") or []),
                        }
                        for option in options
                    ],
                    "sources": conflict_sources,
                }
                user_answer_conflicts.append(conflict)
                evidence_gaps.append(evidence_gap(
                    "USER_ANSWER_PARAMETER_CONFLICT",
                    subject,
                    "An ordinary answer conflicts with another active answer, source-backed value, or formal decision for this exact parameter. No source was selected.",
                    "Reconcile the exact field through the existing source/authorization workflow; the Planner will not choose by timestamp, priority or last write.",
                    [
                        ref
                        for option in options
                        for ref in option.get("evidence_refs", [])
                        if isinstance(ref, Mapping)
                    ],
                ))
                continue

            if selected_value is not None:
                selected_refs = selected_options[0].get("evidence_refs", []) if selected_options else []
                params[name] = deepcopy(selected_value)
                parameter_sources[name] = deepcopy(selected_refs)
                if selected_options:
                    parameter_source_rows[name] = deepcopy(selected_options[0].get("source_rows") or [])
                if not parameter_source_rows.get(name):
                    parameter_source_rows[name] = [
                        _parameter_source_row(name, selected_value, selected_refs, decision)
                    ]
            elif subject not in approved_by_subject and len(options) == 1:
                selected_value = options[0]["value"]
                selected_refs = options[0].get("evidence_refs") or []
                params[name] = deepcopy(selected_value)
                parameter_sources[name] = deepcopy(selected_refs)
                parameter_source_rows[name] = deepcopy(options[0].get("source_rows") or [])
                if not parameter_source_rows[name]:
                    parameter_source_rows[name] = [
                        _parameter_source_row(name, selected_value, selected_refs)
                    ]
            elif len(options) > 1:
                decision_record, proposal = _decision_proposal(
                    field_path=subject,
                    options=options,
                    project_run_id=project_run_id,
                    target_id=recipe_target_id,
                    question=(
                        f"Which source-backed {name} value should be used by the registered model capability? "
                        "The Planner will not select a first option or invent a default."
                    ),
                )
                decision_records.append(decision_record)
                decision_proposals.append(proposal)

    # RDKit ETKDG's seed is a versioned reproducibility default, not a
    # scientific identity claim. An explicit source/Owner/USER_ANSWER value wins.
    random_seed_was_declared = any(
        _field_token(path) == "random_seed"
        for group, record in records
        for path, _value, _parent in _flatten_record(record, group)
    )
    if (
        model_type in {"MOLECULE", "CONFORMER"}
        and operation == "build_molecule_conformer_from_smiles"
        and "random_seed" in parameter_fields
        and "random_seed" not in params
        and not parameter_options.get("random_seed")
        and not random_seed_was_declared
    ):
        default_seed = 0
        params["random_seed"] = default_seed
        parameter_sources["random_seed"] = []
        parameter_source_rows["random_seed"] = [{
            "parameter_path": "random_seed",
            "source_kind": "OPERATION_DEFAULT",
            "default_id": "rdkit_conformer.random_seed.v1",
            "value_sha256": canonical_sha256(default_seed),
        }]

    if existing_structure_input or structure_builder_model_descriptors:
        missing_parameters = []
    elif model_type == "FINITE_CLUSTER" and not (
        isinstance(params.get("shape"), str) and params.get("shape", "").strip()
    ):
        # A FINITE_CLUSTER with an unresolved geometry remains in the bounded
        # candidate-enumeration path. Direct ASE constructor parameters become
        # mandatory only after a source-backed/approved shape is selected.
        missing_parameters = []
    else:
        missing_parameters = _required_parameter_gaps(
            model_type or "", params, evidence_refs, route,
        )
    evidence_gaps.extend(missing_parameters)

    if model_type == "FINITE_CLUSTER":
        canonical_vacuum = params.get("vacuum_padding_per_side_angstrom")
        if canonical_vacuum is not None and params.get("vacuum_angstrom") is None:
            params["vacuum_angstrom"] = deepcopy(canonical_vacuum)
            parameter_sources["vacuum_angstrom"] = deepcopy(
                parameter_sources.get("vacuum_padding_per_side_angstrom", [])
            )
            parameter_source_rows["vacuum_angstrom"] = [
                {
                    **deepcopy(dict(row)),
                    "parameter_path": "vacuum_angstrom",
                    "value_sha256": canonical_sha256(canonical_vacuum),
                }
                for row in parameter_source_rows.get("vacuum_padding_per_side_angstrom", [])
                if isinstance(row, Mapping)
            ]

    composition_source_refs = next(
        (x["evidence_refs"] for x in composition_options if _equivalent(x["value"], composition)), []
    )
    if model_type == "FINITE_CLUSTER" and not existing_structure_input and not owner_approved_builder_generation:
        if not isinstance(composition, Mapping) or not composition:
            evidence_gaps.append(evidence_gap(
                "FINITE_CLUSTER_COMPOSITION_MISSING",
                "model_recipe.composition",
                "The selected capability requires an exact element -> positive atom-count mapping.",
                "Provide the target composition from an accepted source; a broader system formula is not a substitute.",
                composition_source_refs or evidence_refs,
            ))
        elif any(
            not isinstance(symbol, str) or not symbol.strip()
            or isinstance(count, bool) or not isinstance(count, int) or count < 1
            for symbol, count in composition.items()
        ):
            evidence_gaps.append(evidence_gap(
                "FINITE_CLUSTER_COMPOSITION_NOT_NORMALIZED",
                "model_recipe.composition",
                "Composition must be an exact element-symbol -> positive-integer-count mapping.",
                "Normalize the selected target's own composition from its source; do not guess missing counts.",
                evidence_refs,
            ))
        elif isinstance(composition, Mapping):
            requested_composition = dict(composition)
            existing_parameter_composition = params.get("composition")
            if existing_parameter_composition is not None and not _equivalent(existing_parameter_composition, requested_composition):
                evidence_gaps.append(evidence_gap(
                    "FINITE_CLUSTER_COMPOSITION_PARAMETER_CONFLICT",
                    "model_recipe.construction_steps.parameters.composition",
                    "The Builder composition parameter conflicts with the exact ModelRecipe target composition.",
                    "Resolve the composition through the same-Run Owner/source decision path; the Planner will not select one.",
                    evidence_refs,
                ))
            elif existing_parameter_composition is None and "composition" in parameter_fields:
                params["composition"] = deepcopy(requested_composition)
                owner_composition_parameter = approved_by_subject.get(
                    "model_recipe.construction_steps.parameters.composition"
                ) or approved_by_subject.get("model_recipe.composition")
                if isinstance(owner_composition_parameter, Mapping) and _equivalent(
                    owner_composition_parameter.get("selected_value"), requested_composition,
                ):
                    parameter_sources["composition"] = deepcopy(owner_composition_parameter.get("source_evidence_refs") or [])
                    parameter_source_rows["composition"] = [_parameter_source_row(
                        "composition", requested_composition, [], owner_composition_parameter,
                    )]
                else:
                    parameter_sources["composition"] = deepcopy(composition_source_refs)
                    parameter_source_rows["composition"] = [_parameter_source_row(
                        "composition", requested_composition, composition_source_refs,
                    )]

    finite_cluster_operation_descriptor_ref: dict[str, str] | None = None
    if (
        model_type == "FINITE_CLUSTER" and not existing_structure_input
        and owner_approved_builder_generation
    ):
        if not isinstance(composition, Mapping) or not composition:
            evidence_gaps.append(evidence_gap(
                "OWNER_BUILDER_COMPOSITION_REQUIRED",
                "model_recipe.composition",
                "The Owner-approved generic Builder route requires an exact normalized composition.",
                "Submit an exact composition decision or provide source-backed composition evidence before construction.",
                evidence_refs,
            ))
        else:
            requested_composition = deepcopy(dict(composition))
            if params.get("composition") is not None and not _equivalent(params["composition"], requested_composition):
                evidence_gaps.append(evidence_gap(
                    "FINITE_CLUSTER_COMPOSITION_PARAMETER_CONFLICT",
                    "model_recipe.construction_steps.parameters.composition",
                    "The construction parameter composition differs from the exact ModelRecipe composition.",
                    "Resolve the conflict through one same-Run Owner DecisionRecord or source evidence.",
                    evidence_refs,
                ))
            else:
                params["composition"] = requested_composition
                if not parameter_source_rows.get("composition"):
                    decision = (
                        approved_by_subject.get("model_recipe.construction_steps.parameters.composition")
                        or approved_by_subject.get("model_recipe.composition")
                    )
                    refs = composition_source_refs or evidence_refs
                    parameter_sources["composition"] = deepcopy(
                        decision.get("source_evidence_refs") or [] if isinstance(decision, Mapping) else refs
                    )
                    parameter_source_rows["composition"] = [
                        _parameter_source_row("composition", requested_composition, refs, decision)
                    ]
        if not isinstance(params.get("shape"), str) or not params["shape"].strip():
            if isinstance(structure_geometry_value, str) and structure_geometry_value.strip():
                params["shape"] = structure_geometry_value
                decision = approved_by_subject.get(
                    "model_recipe.construction_steps.parameters.shape"
                )
                refs = []
                if structure_geometry_options:
                    refs = list(structure_geometry_options[0].get("evidence_refs") or [])
                parameter_sources["shape"] = deepcopy(
                    decision.get("source_evidence_refs") or [] if isinstance(decision, Mapping) else refs
                )
                parameter_source_rows["shape"] = [
                    _parameter_source_row("shape", structure_geometry_value, refs, decision)
                ]
            else:
                evidence_gaps.append(evidence_gap(
                    "OWNER_BUILDER_GEOMETRY_REQUIRED",
                    "model_recipe.construction_steps.parameters.shape",
                    "The Owner-approved generic Builder route requires one explicit registered geometry.",
                    "Submit a shape/geometry Owner decision or source-backed shape value.",
                    evidence_refs,
                ))
        # Operational vacuum padding is a versioned OperationDescriptor
        # default, not an Owner scientific choice or source-document claim.
        if (
            "vacuum_padding_per_side_angstrom" in parameter_fields
            and "vacuum_padding_per_side_angstrom" not in params
        ):
            from pipeline_contracts.model_plugins.structure.operation_policy import (
                materialize_operation_parameters,
            )
            materialized = materialize_operation_parameters(
                "build_finite_metal_cluster", {}, {},
            )
            if materialized.get("status") != "READY":
                evidence_gaps.append(evidence_gap(
                    "FINITE_CLUSTER_OPERATION_DEFAULT_UNAVAILABLE",
                    "model_recipe.construction_steps.parameters.vacuum_padding_per_side_angstrom",
                    "The pinned finite-cluster OperationDescriptor did not materialize its operational vacuum default.",
                    "Restore the versioned operation descriptor; do not silently invent or substitute a padding value.",
                    evidence_refs,
                ))
            else:
                params["vacuum_padding_per_side_angstrom"] = deepcopy(
                    materialized["parameters"]["vacuum_padding_per_side_angstrom"]
                )
                default_rows = materialized["parameter_sources"].get(
                    "vacuum_padding_per_side_angstrom", []
                )
                if len(default_rows) != 1:
                    evidence_gaps.append(evidence_gap(
                        "FINITE_CLUSTER_OPERATION_DEFAULT_PROVENANCE_INVALID",
                        "model_recipe.construction_steps.parameters.vacuum_padding_per_side_angstrom",
                        "The operational vacuum default lacks one exact descriptor provenance row.",
                        "Restore the canonical OperationDescriptor provenance; do not infer this value from the source plan.",
                        evidence_refs,
                    ))
                else:
                    parameter_source_rows["vacuum_padding_per_side_angstrom"] = [
                        deepcopy(default_rows[0])
                    ]
                    parameter_sources["vacuum_padding_per_side_angstrom"] = []
                    finite_cluster_operation_descriptor_ref = deepcopy(
                        materialized["operation_descriptor_ref"]
                    )
        # Every parameter which reaches the registered capability must have a
        # source row. User-answer and unverified values remain non-executable.
        for parameter_name, parameter_value in params.items():
            if not parameter_source_rows.get(parameter_name):
                decision = approved_by_subject.get(
                    f"model_recipe.construction_steps.parameters.{parameter_name}"
                )
                refs = list(parameter_sources.get(parameter_name) or [])
                parameter_source_rows[parameter_name] = [
                    _parameter_source_row(parameter_name, parameter_value, refs, decision)
                ]

    if structure_builder_model_descriptors and not existing_structure_input:
        composition_is_normalized = (
            isinstance(composition, Mapping) and bool(composition)
            and all(
                isinstance(symbol, str) and symbol.strip()
                and isinstance(count, int) and not isinstance(count, bool) and count > 0
                for symbol, count in composition.items()
            )
        )
        if not composition_is_normalized:
            evidence_gaps.append(evidence_gap(
                "MODEL_BUILDER_COMPOSITION_REQUIRED",
                "model_recipe.composition",
                "The registered Structure Builder requires an exact source-backed element -> positive atom-count mapping.",
                "Provide the target model composition from accepted source evidence; a descriptive formula is not a normalized atom inventory.",
                composition_refs or evidence_refs,
            ))
        elif len(structure_geometry_options) != 1 or not isinstance(structure_geometry_value, str) or not structure_geometry_value.strip():
            evidence_gaps.append(evidence_gap(
                "MODEL_BUILDER_GEOMETRY_REQUIRED",
                "model_recipe.geometry_type",
                "No single confirmed geometry matches the registered Structure Builder scope.",
                "Specify the intended geometry from accepted source evidence or an Owner DecisionRecord; the Planner will not choose a default.",
                evidence_refs,
            ))
        else:
            from .structure_builder_runtime import builder_scope_candidates, select_structure_builder
            structure_builder_scope_descriptors = builder_scope_candidates(
                structure_plugin_registry,
                model_type or "",
                composition,
                structure_geometry_value,
                platform=str(planning_input.get("execution_platform") or planning_input.get("platform") or "") or None,
            )
            if not structure_builder_scope_descriptors:
                implementation_gaps.append(evidence_gap(
                    "MODEL_BUILDER_SCOPE_UNAVAILABLE",
                    "model_recipe.plugin_id",
                    "No available, verified registered Builder covers the exact model family, composition, geometry and execution platform.",
                    "Register or select a Builder whose declared scope covers this exact target; do not change its composition or geometry to force a match.",
                    evidence_refs,
                ))
            else:
                try:
                    selected_structure_builder_descriptor, structure_builder_capability_ref = select_structure_builder(
                        structure_plugin_registry,
                        model_type=model_type or "",
                        composition=composition,
                        geometry=structure_geometry_value,
                        parameters=params,
                        platform=str(planning_input.get("execution_platform") or planning_input.get("platform") or "") or None,
                    )
                    properties = selected_structure_builder_descriptor["parameter_schema"].get("properties") or {}
                    params = {key: deepcopy(value) for key, value in params.items() if key in properties}
                    parameter_sources = {key: deepcopy(value) for key, value in parameter_sources.items() if key in properties}
                    parameter_source_rows = {key: deepcopy(value) for key, value in parameter_source_rows.items() if key in properties}
                    plugin_id = str(selected_structure_builder_descriptor["plugin_id"])
                    route = {
                        "status": "SUPPORTED",
                        "plugin_id": plugin_id,
                        "provider": "StructurePluginRegistry",
                        "capability_id": str(selected_structure_builder_descriptor["capability_id"]),
                        "entrypoint": "invoke_registered_structure_builder",
                        "required_parameters": [],
                    }
                    route_status = "SUPPORTED"
                    operation = "invoke_registered_structure_builder"
                except ValueError as exc:
                    evidence_gaps.append(evidence_gap(
                        "MODEL_BUILDER_PARAMETERS_INCOMPLETE",
                        "model_recipe.construction_steps.parameters",
                        str(exc),
                        "Supply the missing or corrected values required by the selected capability's JSON Schema from accepted evidence or an explicit Owner DecisionRecord.",
                        evidence_refs,
                    ))
                except LookupError as exc:
                    implementation_gaps.append(evidence_gap(
                        "MODEL_BUILDER_CAPABILITY_AMBIGUOUS",
                        "model_recipe.plugin_id",
                        str(exc),
                        "Resolve the plugin catalogue ambiguity; the Planner will not choose a Builder by file order or name similarity.",
                        evidence_refs,
                    ))

    required_capabilities: list[dict] = []
    rejected_capabilities: list[dict] = []
    dag_plan_result: dict[str, Any] | None = None
    semantic_operation_descriptors: list[Mapping[str, Any]] = []
    semantic_component_plan_result: dict[str, Any] | None = None
    compiled_plan: Mapping[str, Any] | None = None
    candidate_pipeline_result: dict[str, Any] | None = None
    finite_cluster_parameter_pipeline_result: dict[str, Any] | None = None
    finite_cluster_dag_result: dict[str, Any] | None = None
    finite_cluster_builder_descriptor: Mapping[str, Any] | None = None
    finite_cluster_parameter_source_rows: list[dict[str, Any]] = []
    import_capability = None
    if existing_structure_input:
        import_capability = route.get("structure_import")
        if isinstance(import_capability, Mapping) and str(import_capability.get("status") or "").upper() in {
            "AVAILABLE", "SUPPORTED", "READY", "INTEGRATED",
        }:
            operation = str(import_capability.get("operation_id") or "load_structure_model")
            plugin_id = str(import_capability.get("provider_id") or "ase_structure_loader")
            route_status = "SUPPORTED"
        else:
            operation = None
            implementation_gaps.append(evidence_gap(
                "MODEL_STRUCTURE_IMPORT_UNAVAILABLE", "model_recipe.plugin_id",
                "The selected model capability has no available structure import/read-back operation.",
                "Register a SHA-verifying structure import capability; do not substitute a Builder for an existing structure.",
                input_artifact_refs + source_artifact_refs,
            ))
    elif model_origin == "SUPPLIED":
        operation = None
        route_status = "IMPLEMENTATION_GAP"

    if model_type is not None:
        if model_type == "COORDINATION_COMPLEX" and not existing_structure_input:
            if route_status in {"UNSUPPORTED", "NOT_SUPPORTED", "TOOL_UNAVAILABLE", "MISSING"}:
                implementation_gaps.append(evidence_gap(
                    "COORDINATION_FRAGMENT_WORKFLOW_UNAVAILABLE",
                    "model_recipe.plugin_id",
                    str(route.get("reason") or "The existing registry has no coordination-complex fragment workflow route."),
                    "Register the required operation descriptors through the existing structure plugin route; do not provide guessed coordinates.",
                    evidence_refs,
                ))
        else:
            required_capabilities.append({
                "capability_id": (
                    "structure_import.ase" if existing_structure_input
                    else str(route.get("capability_id") or f"structure_builder.{model_type.casefold()}")
                ),
                "model_type": model_type,
                "provider": (
                    import_capability.get("provider_id") if existing_structure_input and isinstance(import_capability, Mapping)
                    else route.get("provider")
                ),
                "entrypoint": operation,
                "route_status": route_status,
                "reason": route.get("reason"),
                **({
                    "plugin_id": str(selected_structure_builder_descriptor["plugin_id"]),
                    "capability_version": str(selected_structure_builder_descriptor["capability_version"]),
                    "implementation_sha256": structure_builder_capability_ref["implementation_sha256"],
                    "parameter_schema_sha256": structure_builder_capability_ref["parameter_schema_sha256"],
                } if selected_structure_builder_descriptor and structure_builder_capability_ref else {}),
            })
            if not existing_structure_input and route_status in {"UNSUPPORTED", "NOT_SUPPORTED", "TOOL_UNAVAILABLE", "MISSING"}:
                unavailable_code = "FINITE_CLUSTER_BUILDER_UNAVAILABLE" if model_type == "FINITE_CLUSTER" else "MODEL_BUILDER_UNAVAILABLE"
                implementation_gaps.append(evidence_gap(
                    unavailable_code, "model_recipe.plugin_id",
                    str(route.get("reason") or f"No registered Pipeline Builder is available for {model_type}."),
                    "This is a software capability gap; no scientific decision or manual coordinate entry is requested.",
                    evidence_refs,
                ))
            elif not existing_structure_input and route_status in {"NOT_INTEGRATED", "IMPLEMENTATION_GAP", "PLANNABLE_ONLY"}:
                implementation_gaps.append(evidence_gap(
                    "MODEL_BUILDER_NOT_INTEGRATED", "model_recipe.plugin_id",
                    str(route.get("reason") or f"The selected Builder route for {model_type} is not integrated into the Pipeline."),
                    "Integrate or select a licensed, compatible Builder; do not treat this as a scientific choice.",
                    evidence_refs,
                ))

    role_refs = next((x["evidence_refs"] for x in role_options if _equivalent(x["value"], role_value)), [])
    composition_refs = composition_refs or next(
        (x["evidence_refs"] for x in composition_options if _equivalent(x["value"], composition)), []
    )
    topology_refs = topology_refs or next((x["evidence_refs"] for x in topology_options if _equivalent(x["value"], topology)), [])
    if composition is not None and not isinstance(composition, Mapping):
        composition = {"declared_composition": deepcopy(composition), "normalized_element_counts": False}
    if topology is not None and not isinstance(topology, Mapping):
        topology = {"source_description": str(topology), "normalized_connectivity": False}
    electronic_refs: list[dict] = []
    for options, value in ((charge_options, charge), (multiplicity_options, multiplicity), (spin_options, spin_label)):
        if value is not None:
            found = next((x["evidence_refs"] for x in options if _equivalent(x["value"], value)), [])
            electronic_refs.extend(ref for ref in found if ref["evidence_id"] not in {r["evidence_id"] for r in electronic_refs})

    coordination_recipe_value = None
    coordination_recipe_options: list[dict[str, Any]] = []
    coordination_fragment_records: Sequence[Mapping[str, Any]] | None = fragment_records
    coordination_recipe_refs: list[dict[str, Any]] = []
    if model_type == "COORDINATION_COMPLEX":
        coordination_recipe_value, coordination_recipe_options, _ = _unique_confirmed(
            fields, "coordination_complex_recipe",
        )
        if coordination_recipe_options:
            coordination_recipe_refs = deepcopy(coordination_recipe_options[0].get("evidence_refs") or [])
        fragment_record_value, fragment_record_options, _ = _unique_confirmed(fields, "fragment_records")
        if coordination_fragment_records is None and fragment_record_value is not None:
            coordination_fragment_records = fragment_record_value
        if len(coordination_recipe_options) > 1:
            evidence_gaps.append(evidence_gap(
                "COORDINATION_RECIPE_AMBIGUOUS",
                "model_recipe.coordination_complex_recipe",
                "More than one distinct source-confirmed coordination-complex recipe is present.",
                "Resolve the recipe conflict through a same-Run source resolution; the Planner will not choose one.",
                [ref for item in coordination_recipe_options for ref in item.get("evidence_refs", [])],
            ))
        if len(fragment_record_options) > 1:
            evidence_gaps.append(evidence_gap(
                "COORDINATION_FRAGMENT_RECORDS_AMBIGUOUS",
                "model_recipe.fragment_records",
                "More than one distinct source-confirmed FragmentRecord collection is present.",
                "Provide one exact source-backed FragmentRecord collection for this target.",
                [ref for item in fragment_record_options for ref in item.get("evidence_refs", [])],
            ))
        if isinstance(coordination_recipe_value, Mapping):
            inventory = coordination_recipe_value.get("atom_inventory")
            inventory_binding = inventory.get("evidence_binding") if isinstance(inventory, Mapping) else None
            inventory_evidence_ids = (
                inventory_binding.get("evidence_ref_ids", [])
                if isinstance(inventory_binding, Mapping) else []
            )
            inventory_refs = [
                deepcopy(evidence_by_id[str(identifier)])
                for identifier in inventory_evidence_ids
                if str(identifier) in evidence_by_id
            ]
            recipe_composition = inventory.get("element_counts") if isinstance(inventory, Mapping) else None
            if composition is None and isinstance(recipe_composition, Mapping) and inventory_refs:
                composition = deepcopy(dict(recipe_composition))
                composition_refs = inventory_refs
            elif isinstance(recipe_composition, Mapping) and isinstance(composition, Mapping) and not _equivalent(
                recipe_composition, composition,
            ):
                evidence_gaps.append(evidence_gap(
                    "COORDINATION_COMPOSITION_CONFLICT",
                    "model_recipe.composition",
                    "The source-confirmed ModelRecipe composition differs from the explicit coordination recipe atom inventory.",
                    "Resolve both values to one same-Run, evidence-backed element/count mapping.",
                    composition_refs + inventory_refs,
                ))
            recipe_topology = coordination_recipe_value.get("topology")
            if topology is None and isinstance(recipe_topology, Mapping):
                recipe_edges = recipe_topology.get("edges")
                metals = coordination_recipe_value.get("metals")
                ligands = coordination_recipe_value.get("ligands")
                if (
                    isinstance(recipe_edges, list) and recipe_edges
                    and isinstance(metals, list) and metals
                    and isinstance(ligands, list) and ligands
                ):
                    topology = {
                        "vertices": [
                            {
                                "vertex_id": item.get("vertex_id"),
                                "placement_id": item.get("placement_id"),
                                "role": "metal" if item in metals else item.get("role", "ligand"),
                            }
                            for item in list(metals) + list(ligands)
                        ],
                        "edges": deepcopy(recipe_edges),
                        "evidence_binding": deepcopy(recipe_topology.get("evidence_binding") or {}),
                    }
                    topology_refs = [
                        deepcopy(evidence_by_id[str(identifier)])
                        for identifier in (recipe_topology.get("evidence_binding") or {}).get("evidence_ref_ids", [])
                        if str(identifier) in evidence_by_id
                    ]
            recipe_electronic = coordination_recipe_value.get("electronic_state")
            electronic_binding = (
                recipe_electronic.get("evidence_binding")
                if isinstance(recipe_electronic, Mapping) else None
            )
            electronic_ids = (
                electronic_binding.get("evidence_ref_ids", [])
                if isinstance(electronic_binding, Mapping) else []
            )
            recipe_electronic_refs = [
                deepcopy(evidence_by_id[str(identifier)])
                for identifier in electronic_ids if str(identifier) in evidence_by_id
            ]
            existing_electronic_ids = {str(item.get("evidence_id")) for item in electronic_refs if isinstance(item, Mapping)}
            electronic_refs.extend(
                deepcopy(item) for item in recipe_electronic_refs
                if str(item.get("evidence_id")) not in existing_electronic_ids
            )
            if isinstance(recipe_electronic, Mapping):
                recipe_charge = recipe_electronic.get("total_formal_charge")
                recipe_multiplicity = recipe_electronic.get("multiplicity")
                if charge is None and isinstance(recipe_charge, int) and not isinstance(recipe_charge, bool) and recipe_electronic_refs:
                    charge = recipe_charge
                    charge_options = [{"value": recipe_charge, "evidence_refs": recipe_electronic_refs}]
                elif charge is not None and recipe_charge != charge:
                    evidence_gaps.append(evidence_gap(
                        "COORDINATION_CHARGE_CONFLICT",
                        "model_recipe.electronic_state.charge",
                        "The source-confirmed ModelRecipe charge differs from the explicit coordination recipe electronic state.",
                        "Resolve the charge conflict through source evidence or an approved same-Run decision.",
                        electronic_refs + recipe_electronic_refs,
                    ))
                if multiplicity is None and isinstance(recipe_multiplicity, int) and not isinstance(recipe_multiplicity, bool) and recipe_electronic_refs:
                    multiplicity = recipe_multiplicity
                    multiplicity_options = [{"value": recipe_multiplicity, "evidence_refs": recipe_electronic_refs}]
                elif multiplicity is not None and recipe_multiplicity != multiplicity:
                    evidence_gaps.append(evidence_gap(
                        "COORDINATION_MULTIPLICITY_CONFLICT",
                        "model_recipe.electronic_state.multiplicity",
                        "The source-confirmed ModelRecipe multiplicity differs from the explicit coordination recipe electronic state.",
                        "Resolve the multiplicity conflict through source evidence or an approved same-Run decision.",
                        electronic_refs + recipe_electronic_refs,
                    ))

    if model_type == "COORDINATION_COMPLEX":
        composition_is_normalized = (
            isinstance(composition, Mapping) and bool(composition)
            and all(
                isinstance(symbol, str) and symbol.strip()
                and isinstance(count, int) and not isinstance(count, bool) and count > 0
                for symbol, count in composition.items()
            )
        )
        topology_has_vertices = (
            isinstance(topology, Mapping)
            and any(isinstance(topology.get(key), list) and bool(topology.get(key))
                    for key in ("vertices", "nodes", "atoms"))
        )
        topology_has_edges = (
            isinstance(topology, Mapping)
            and any(isinstance(topology.get(key), list) and bool(topology.get(key))
                    for key in ("edges", "coordination_edges", "bonds"))
        )
        topology_is_explicit = topology_has_vertices and topology_has_edges
        if not composition_is_normalized:
            evidence_gaps.append(evidence_gap(
                "COORDINATION_COMPOSITION_NOT_SOURCE_BACKED",
                "model_recipe.composition",
                "A normalized element -> positive-integer atom-count inventory is not uniquely confirmed by linked source EvidenceRefs.",
                "Attach the source-backed atom inventory or an approved existing DecisionRecord; a formula string is not a normalized atom inventory.",
                evidence_refs,
            ))
        if not topology_is_explicit:
            evidence_gaps.append(evidence_gap(
                "COORDINATION_TOPOLOGY_NOT_SOURCE_BACKED",
                "model_recipe.topology",
                "The source-backed topology does not contain both explicit vertex/atom identities and edge/bond connectivity.",
                "Attach a source-backed coordination graph or approve one of the evidence-backed graph alternatives; coordinates are not a substitute for topology.",
                evidence_refs,
            ))

        rejected_registry_routes: list[dict] = []
        try:
            from .plugin_registry import MODEL_PLUGIN_REGISTRY
            operation_descriptors = MODEL_PLUGIN_REGISTRY.operation_descriptors("COORDINATION_COMPLEX")
            if not isinstance(operation_descriptors, list):
                raise TypeError("ModelPluginRegistry.operation_descriptors did not return a list")
        except Exception as exc:
            operation_descriptors = []
            implementation_gaps.append(evidence_gap(
                "MODEL_RECIPE_OPERATION_REGISTRY_UNAVAILABLE",
                "model_recipe.construction_steps",
                f"The existing ModelPluginRegistry operation catalogue could not be queried: {type(exc).__name__}: {exc}",
                "Restore the existing registry facade; no manual coordinates or custom provider names are requested.",
                evidence_refs,
            ))
        rejected_capabilities.extend(rejected_registry_routes)
        semantic_operation_descriptors = [
            item for item in operation_descriptors if isinstance(item, Mapping)
        ] if isinstance(operation_descriptors, list) else []

        coordination_parameters: dict[str, Any] = {}
        coordination_parameter_sources: dict[str, list[dict]] = {}
        if isinstance(composition, Mapping) and composition:
            coordination_parameters["composition"] = deepcopy(dict(composition))
            decision = approved_by_subject.get("model_recipe.composition")
            if decision:
                coordination_parameter_sources["composition"] = [{
                    "parameter_path": "composition",
                    "source_kind": "APPROVED_DECISION",
                    "decision_id": str(decision["decision_id"]),
                    "evidence_ids": [
                        str(item["evidence_id"]) for item in (decision.get("source_evidence_refs") or [])
                        if item.get("evidence_id")
                    ],
                    "value_sha256": canonical_sha256(composition),
                }]
            elif composition_refs:
                coordination_parameter_sources["composition"] = [{
                    "parameter_path": "composition",
                    "source_kind": "MANIFEST_EVIDENCE",
                    "evidence_ids": [str(item["evidence_id"]) for item in composition_refs],
                    "value_sha256": canonical_sha256(composition),
                }]
        if isinstance(topology, Mapping) and topology:
            coordination_parameters["topology"] = deepcopy(dict(topology))
            decision = approved_by_subject.get("model_recipe.topology")
            if decision:
                coordination_parameter_sources["topology"] = [{
                    "parameter_path": "topology",
                    "source_kind": "APPROVED_DECISION",
                    "decision_id": str(decision["decision_id"]),
                    "evidence_ids": [
                        str(item["evidence_id"]) for item in (decision.get("source_evidence_refs") or [])
                        if item.get("evidence_id")
                    ],
                    "value_sha256": canonical_sha256(topology),
                }]
            elif topology_refs:
                coordination_parameter_sources["topology"] = [{
                    "parameter_path": "topology",
                    "source_kind": "MANIFEST_EVIDENCE",
                    "evidence_ids": [str(item["evidence_id"]) for item in topology_refs],
                    "value_sha256": canonical_sha256(topology),
                }]
        for field_name, value in coordination_values.items():
            if field_name == "method_fingerprint":
                continue
            coordination_parameters[field_name] = deepcopy(value)
            coordination_parameter_sources[field_name] = deepcopy(coordination_value_sources.get(field_name, []))

        include_source_discovery = not bool(input_artifact_refs or source_artifact_refs)
        operation_parameters = {"assemble_fragment_topology": coordination_parameters}
        operation_parameter_sources = {
            "assemble_fragment_topology": [
                item for rows in coordination_parameter_sources.values() for item in rows
            ]
        }
        method_fingerprint = coordination_values.get("method_fingerprint")
        if isinstance(method_fingerprint, Mapping):
            operation_parameters["evaluate_physical_energy"] = {
                "method_fingerprint": deepcopy(dict(method_fingerprint)),
            }
            operation_parameter_sources["evaluate_physical_energy"] = deepcopy(
                coordination_value_sources.get("method_fingerprint", [])
            )
        if include_source_discovery and composition_is_normalized:
            # Element filters are a lossless projection of the confirmed count
            # map. No ligand name, SMARTS, donor pattern or topology is invented.
            required_elements = sorted(str(symbol) for symbol in composition)
            operation_parameters["discover_standard_structure_sources"] = {
                "required_elements": required_elements,
            }
            operation_parameter_sources["discover_standard_structure_sources"] = [{
                "parameter_path": "required_elements",
                "source_kind": "MANIFEST_EVIDENCE",
                "evidence_ids": [str(item["evidence_id"]) for item in composition_refs],
                "value_sha256": canonical_sha256(required_elements),
            }]

        direct_coordination_recipe_ready = (
            isinstance(coordination_recipe_value, Mapping)
            and isinstance(coordination_fragment_records, Sequence)
            and not isinstance(coordination_fragment_records, (str, bytes))
            and bool(coordination_fragment_records)
            and composition_is_normalized
            and topology_is_explicit
            and not decision_proposals
        )
        if direct_coordination_recipe_ready:
            dag_plan_result = build_coordination_complex_steps(
                operation_descriptors=operation_descriptors,
                coordination_recipe=coordination_recipe_value,
                fragment_records=coordination_fragment_records,
                source_evidence_refs=evidence_refs,
                source_artifact_refs=input_artifact_refs + source_artifact_refs,
                composition=composition,
                electronic_state={"charge": charge, "multiplicity": multiplicity},
                platform=str(planning_input.get("execution_platform") or planning_input.get("platform") or ""),
            )
        else:
            dag_plan_result = build_fragment_first_steps(
                operation_descriptors=operation_descriptors,
                source_artifact_refs=input_artifact_refs + source_artifact_refs,
                source_evidence_refs=evidence_refs,
                parameter_values=operation_parameters,
                parameter_sources=operation_parameter_sources,
                decision_blocked=bool(decision_proposals),
                evidence_blocked=(
                    bool(evidence_gaps)
                    or not composition_is_normalized
                    or not topology_is_explicit
                ),
                include_discovery=include_source_discovery,
                requested_elements=list(composition) if composition_is_normalized else [],
                geometry_type=(
                    str(coordination_values["geometry_type"])
                    if isinstance(coordination_values.get("geometry_type"), str) else None
                ),
                platform=(
                    str(planning_input.get("execution_platform") or planning_input.get("platform"))
                    if planning_input.get("execution_platform") or planning_input.get("platform") else None
                ),
                method_context_confirmed=(
                    isinstance(method_fingerprint, Mapping)
                    and bool(coordination_value_sources.get("method_fingerprint"))
                    and isinstance(charge, int) and not isinstance(charge, bool)
                    and isinstance(multiplicity, int) and not isinstance(multiplicity, bool)
                    and multiplicity > 0 and bool(electronic_refs)
                ),
                method_evidence_ids=list(dict.fromkeys(
                    [
                        str(identifier)
                        for source in coordination_value_sources.get("method_fingerprint", [])
                        for identifier in source.get("evidence_ids", [])
                    ] + [str(item["evidence_id"]) for item in electronic_refs]
                )),
            )
        required_capabilities = list(dag_plan_result.get("required_capabilities") or [])
        rejected_capabilities.extend(dag_plan_result.get("rejected_capabilities") or [])
        implementation_gaps.extend(dag_plan_result.get("implementation_gaps") or [])
        if dag_plan_result.get("status") == "READY" and direct_coordination_recipe_ready:
            selected_direct = (dag_plan_result.get("required_capabilities") or [{}])[0]
            plugin_id = str(selected_direct.get("provider_id") or "stk_explicit_coordination_complex_builder")
            operation = "build_explicit_coordination_complex"
            route_status = "READY"
        else:
            route_status = "PLANNABLE_ONLY"

    if model_type == "FINITE_CLUSTER" and not existing_structure_input:
        # FINITE_CLUSTER uses the same registry facade as the other structure
        # operations. Missing descriptors remain an explicit integration gap.
        # Owner approval authorizes generation; it does not remove the need for
        # the registered, versioned candidate-enumeration and Builder contracts.
        try:
            from .plugin_registry import MODEL_PLUGIN_REGISTRY
            general_query = MODEL_PLUGIN_REGISTRY.query_operations("FINITE_CLUSTER")
            scope_query = MODEL_PLUGIN_REGISTRY.query_operations(
                "FINITE_CLUSTER",
                elements=list(composition) if isinstance(composition, Mapping) and composition else None,
                geometry=str(params.get("shape")) if params.get("shape") is not None else None,
                platform=str(planning_input.get("execution_platform") or planning_input.get("platform"))
                if planning_input.get("execution_platform") or planning_input.get("platform") else None,
                composition=composition if isinstance(composition, Mapping) else None,
            )
            enumerators = [
                item for item in (general_query.get("selected") or [])
                if isinstance(item, Mapping) and item.get("operation_type") == "geometry_candidate_enumeration"
            ]
            registered_scoped_builders = [
                item for item in (scope_query.get("selected") or [])
                if isinstance(item, Mapping) and item.get("operation_type") == "structure_construction"
                and item.get("operation_id") == "build_finite_metal_cluster"
            ]
            registered_general_builders = [
                item for item in (general_query.get("selected") or [])
                if isinstance(item, Mapping) and item.get("operation_type") == "structure_construction"
                and item.get("operation_id") == "build_finite_metal_cluster"
            ]
            # Some descriptors deliberately advertise only a narrow execution
            # scope. A registry query without confirmed composition/geometry is
            # planning visibility, not proof that this Builder matches the model.
            scoped_builders = [
                item for item in registered_scoped_builders
                if _matches_declared_operation_scope(item, composition, params)
            ]
            rejected_scope_builders = [
                item for item in registered_scoped_builders
                if not _matches_declared_operation_scope(item, composition, params)
            ]
            for item in rejected_scope_builders:
                rejected_capabilities.append({
                    "operation_id": item.get("operation_id"),
                    "capability_id": item.get("capability_id"),
                    "reason": "registered scoped_execution_contract does not match the confirmed composition and geometry",
                })
            scope_inputs_complete = (
                isinstance(composition, Mapping) and bool(composition)
                and isinstance(params.get("shape"), str) and bool(params.get("shape", "").strip())
            )
            # Preserve the registered Builder declaration for typed candidate
            # planning while composition/geometry scope is unresolved. It is
            # not promoted to the exact executable capability below: only
            # scoped_builders can populate finite_cluster_builder_descriptor
            # or the legacy direct Builder handoff.
            planning_builder_descriptors = scoped_builders
            if not scope_inputs_complete and not planning_builder_descriptors:
                planning_builder_descriptors = registered_scoped_builders or registered_general_builders
            semantic_operation_descriptors = enumerators + planning_builder_descriptors
            if scope_inputs_complete and len(scoped_builders) == 1:
                finite_cluster_builder_descriptor = dict(scoped_builders[0])
                required_capabilities = [
                    item for item in required_capabilities
                    if item.get("model_type") != "FINITE_CLUSTER"
                ]
                required_capabilities.append({
                    "capability_id": str(finite_cluster_builder_descriptor.get("capability_id") or ""),
                    "capability_version": str(finite_cluster_builder_descriptor.get("capability_version") or ""),
                    "operation_id": str(finite_cluster_builder_descriptor.get("operation_id") or ""),
                    "operation_version": str(finite_cluster_builder_descriptor.get("operation_version") or ""),
                    "provider_id": str(finite_cluster_builder_descriptor.get("provider_id") or ""),
                    "model_type": "FINITE_CLUSTER",
                    "route_status": route_status,
                })
            rejected_capabilities.extend(general_query.get("rejected") or [])
            rejected_capabilities.extend(scope_query.get("rejected") or [])
            if not enumerators:
                implementation_gaps.append(evidence_gap(
                    "MODEL_CANDIDATE_ENUMERATOR_UNAVAILABLE",
                    "model_recipe.construction_steps",
                    "No candidate-enumeration capability is registered for this model family.",
                    "Register a compatible, versioned candidate-enumeration capability; do not hardcode an algorithm in the Planner.",
                    evidence_refs,
                ))
            if not scoped_builders and scope_inputs_complete:
                implementation_gaps.append(evidence_gap(
                    "MODEL_BUILDER_SCOPE_UNAVAILABLE",
                    "model_recipe.construction_steps",
                    "No registered Builder capability declares support for the confirmed composition and construction scope.",
                    "Register or select a Builder whose versioned declaration covers the exact elements, composition, geometry and platform; do not infer site ordering or alter atom counts.",
                    evidence_refs,
                ))
            elif len(scoped_builders) > 1 and scope_inputs_complete:
                implementation_gaps.append(evidence_gap(
                    "MODEL_BUILDER_SCOPE_AMBIGUOUS",
                    "model_recipe.construction_steps",
                    "More than one registered Builder descriptor matches the confirmed construction scope.",
                    "Resolve the versioned Registry declarations so exactly one Builder contract matches; the Planner will not select by iteration order.",
                    evidence_refs,
                ))
        except Exception as exc:
            semantic_operation_descriptors = []
            implementation_gaps.append(evidence_gap(
                "FINITE_CLUSTER_OPERATION_REGISTRY_UNAVAILABLE",
                "model_recipe.construction_steps",
                f"The existing ModelPluginRegistry operation catalogue could not be queried: {type(exc).__name__}: {exc}",
                "Restore the FINITE_CLUSTER operation descriptor through the existing structure plugin registry; do not add a parallel registry.",
                evidence_refs,
            ))

    if (
        semantic_context is not None
        and model_type == "COORDINATION_COMPLEX"
        and direct_coordination_recipe_ready
        and isinstance(dag_plan_result, Mapping)
        and dag_plan_result.get("status") == "READY"
    ):
        semantic_component_plan_result = {
            "status": "EXPLICIT_SOURCE_BOUND_RECIPE_READY",
            "component_plan": None,
            "blockers": [],
            "provider": {"status": "NOT_REQUIRED_EXPLICIT_ATOM_MAPPED_RECIPE"},
        }
        candidate_pipeline_result = {
            "status": "COORDINATION_STRUCTURE_BUILD_SCHEDULED",
            "candidate_set": None,
            "candidate_resolution": None,
            "blockers": [],
            "candidate_selection": "NOT_SELECTED",
            "ranked_candidate_ids": [],
            "selected_candidate_ids": [],
            "execution_status": "SCHEDULED",
            "geometry_status": "NOT_GENERATED",
            "energy_status": "NOT_SCHEDULED_NO_VERIFIED_CALCULATOR",
            "scientific_approval": False,
            "artifact_registration": "NOT_PERFORMED",
        }
    elif semantic_context is not None and semantic_context.get("scope_status") == "NOT_SELECTED":
        # Preserve the established Task 1/Task 2 model-family decision path.
        # ComponentPlan is activated only after the user records an explicit
        # target scope; its lower-level compiler still fail-closes on missing
        # or stale Selection when invoked directly.
        semantic_component_plan_result = {
            "status": "WAITING_FOR_STRUCTURE_SELECTION",
            "component_plan": None,
            "blockers": [{
                "code": "STRUCTURE_SELECTION_REQUIRED",
                "message": "ComponentPlan compilation is deferred until the existing Project Run records an explicit target Selection.",
            }],
            "provider": {"status": "NOT_CALLED"},
        }
    elif semantic_context is not None and model_type not in {"COORDINATION_COMPLEX", "FINITE_CLUSTER"}:
        # The current strict operation whitelist is the existing fragment-first
        # coordination workflow. Other model families retain their established
        # Planner/approval routes until they expose their own registered
        # ComponentPlan-compatible operation descriptors.
        semantic_component_plan_result = {
            "status": "NOT_APPLICABLE_FOR_MODEL_FAMILY",
            "component_plan": None,
            "blockers": [],
            "provider": {"status": "NOT_CALLED"},
        }
    elif semantic_context is not None:
        from .semantic_component_plan import compile_component_plan

        semantic_component_plan_result = compile_component_plan(
            planning_input,
            semantic_context,
            approved_decisions=approved_decisions,
            operation_descriptors=semantic_operation_descriptors,
            transport=semantic_transport,
            require_topology=(model_type == "COORDINATION_COMPLEX"),
        )
        # ComponentPlan is a separately versioned semantic handoff. It must
        # not mutate or reseal the existing ModelRecipe / PlanningBundle after
        # the Task 2 lifecycle has already frozen those objects. Keep compiler
        # blockers in component_plan_result and its own immutable sidecar.
        compiled_plan = semantic_component_plan_result.get("component_plan")
        if isinstance(compiled_plan, Mapping):
            if (
                model_type == "FINITE_CLUSTER" and not existing_structure_input
                and str((semantic_component_plan_result.get("provider") or {}).get("status") or "").upper()
                == "UNAVAILABLE"
            ):
                # No semantic transport means no candidate engine: retain only
                # the deterministic formula/evidence facts already sealed into
                # ComponentPlan. Geometry planning remains NOT_RUN.
                source_refs_by_id = {
                    str(item.get("evidence_id")): deepcopy(dict(item))
                    for item in compiled_plan.get("source_evidence_refs", [])
                    if isinstance(item, Mapping) and item.get("evidence_id")
                }
                formula_fact = next((
                    item for item in compiled_plan.get("source_facts", [])
                    if isinstance(item, Mapping)
                    and str(item.get("field_path") or "").casefold().endswith(
                        (".cluster.formula", ".cluster.cluster_formula", ".cluster.composition_formula")
                    )
                    and isinstance(item.get("value"), str)
                ), None)
                formula_refs = [
                    deepcopy(source_refs_by_id[item])
                    for item in (formula_fact.get("evidence_ids") or [])
                    if item in source_refs_by_id
                ] if isinstance(formula_fact, Mapping) else []
                composition_record = None
                if (
                    isinstance(compiled_plan.get("composition"), Mapping)
                    and compiled_plan.get("composition")
                    and formula_refs
                ):
                    composition_record = {
                        "status": "PARSED",
                        "scope": "cluster",
                        "raw_formula": formula_fact["value"],
                        "normalized_composition": deepcopy(compiled_plan["composition"]),
                        "source_evidence_ref": deepcopy(formula_refs[0]),
                        "source_evidence_refs": deepcopy(formula_refs),
                        "source_sha256": formula_refs[0].get("source_sha256"),
                        "source_location": deepcopy(formula_refs[0].get("locator")),
                        "source_field": formula_fact.get("field_path"),
                    }
                    implementation_gaps.append(evidence_gap(
                        "MODEL_SEMANTIC_PROVIDER_UNAVAILABLE",
                        "model_recipe.component_plan.semantic_interpretation",
                        "The selected finite-cluster source facts were retained, but semantic interpretation is unavailable. Geometry candidate planning and Builder preparation were not run.",
                        "Configure the existing semantic provider to resolve semantic-only ComponentPlan slots; do not treat the partial ComponentPlan as READY or approved.",
                        formula_refs,
                    ))
                else:
                    implementation_gaps.append(evidence_gap(
                        "MODEL_SEMANTIC_PROVIDER_UNAVAILABLE",
                        "model_recipe.component_plan.semantic_interpretation",
                        "The semantic provider is unavailable and no complete source-backed finite-cluster formula projection was available.",
                        "Attach the exact selected-target formula EvidenceRef or configure the existing semantic provider; no composition was inferred from Inventory metadata.",
                        list(source_refs_by_id.values()),
                    ))
                candidate_pipeline_result = {
                    "status": "NOT_RUN_SEMANTIC_PROVIDER_UNAVAILABLE",
                    "candidate_set": None,
                    "candidate_resolution": None,
                    "composition_record": deepcopy(composition_record),
                    "lattice_reference_result": {"status": "PENDING"},
                    "lattice_reference_input": None,
                    "unresolved_component_plan_slots": deepcopy(compiled_plan.get("uncertainty_slots") or []),
                    "blockers": deepcopy(semantic_component_plan_result.get("blockers") or []),
                    "candidate_selection": "NOT_SELECTED",
                    "ranked_candidate_ids": [],
                    "selected_candidate_ids": [],
                    "execution_status": "NOT_EXECUTED",
                    "geometry_status": "NOT_GENERATED",
                    "energy_status": "NOT_SCHEDULED",
                    "scientific_approval": False,
                    "artifact_registration": "NOT_PERFORMED",
                }
            elif model_type == "FINITE_CLUSTER" and not existing_structure_input:
                try:
                    from .finite_cluster_planning import (
                        apply_finite_cluster_component_plan_handoff,
                        build_finite_cluster_planning_context,
                    )
                    finite_cluster_result = build_finite_cluster_planning_context(
                        planning_input,
                        semantic_context,
                    )
                    if isinstance(finite_cluster_result.get("candidate_set"), Mapping):
                        updated_plan = apply_finite_cluster_component_plan_handoff(
                            compiled_plan,
                            finite_cluster_result["handoff"],
                        )
                        semantic_component_plan_result["component_plan"] = updated_plan
                        semantic_component_plan_result["status"] = updated_plan.get("status")
                        compiled_plan = updated_plan
                    finite_candidate_set = finite_cluster_result.get("candidate_set")
                    finite_handoff = finite_cluster_result.get("handoff") or {}
                    candidate_pipeline_result = {
                        "status": finite_cluster_result.get("status"),
                        "candidate_set": deepcopy(finite_candidate_set),
                        "candidate_resolution": None,
                        "candidate_set_sidecar_ref": deepcopy(
                            finite_handoff.get("candidate_space_sidecar_ref")
                        ),
                        "model_recipe_dag_input": deepcopy(
                            finite_handoff.get("model_recipe_dag_input")
                        ),
                        "composition_record": deepcopy(
                            finite_cluster_result.get("composition_record")
                        ),
                        "lattice_reference_result": deepcopy(
                            finite_cluster_result.get("lattice_reference_result")
                        ),
                        "lattice_reference_input": deepcopy(
                            finite_cluster_result.get("lattice_reference_input")
                        ),
                        "unresolved_component_plan_slots": deepcopy(
                            (finite_handoff.get("component_plan_patch") or {}).get("uncertainty_slots") or []
                        ),
                        "blockers": deepcopy(finite_cluster_result.get("blockers") or []),
                        "candidate_selection": "NOT_SELECTED",
                        "ranked_candidate_ids": [],
                        "selected_candidate_ids": [],
                        "execution_status": "NOT_EXECUTED",
                        "geometry_status": "NOT_GENERATED",
                        "energy_status": "NOT_SCHEDULED",
                        "scientific_approval": False,
                        "artifact_registration": "NOT_PERFORMED",
                    }
                except Exception as exc:
                    candidate_pipeline_result = {
                        "status": "FINITE_CLUSTER_PLANNING_ADAPTER_UNAVAILABLE",
                        "candidate_set": None,
                        "candidate_resolution": None,
                        "blockers": [{
                            "code": "FINITE_CLUSTER_PLANNING_ADAPTER_FAILED",
                            "message": f"{type(exc).__name__}: {exc}",
                        }],
                        "scientific_approval": False,
                        "artifact_registration": "NOT_PERFORMED",
                    }
            elif fragment_records is None:
                candidate_pipeline_result = {
                    "status": "NOT_RUN",
                    "blockers": [{
                        "code": "VERIFIED_FRAGMENT_RECORDS_REQUIRED",
                        "message": "Manifest/Project Profile/Selection produced a ComponentPlan, but no source-artifact-backed FragmentRecords were supplied by the existing extraction boundary.",
                    }],
                    "scientific_approval": False,
                    "artifact_registration": "NOT_PERFORMED",
                }
            else:
                try:
                    from .semantic_candidate_bridge import build_and_resolve_candidates
                    candidate_pipeline_result = build_and_resolve_candidates(
                        compiled_plan,
                        fragment_records,
                        candidate_space=candidate_space,
                        limits=candidate_limits,
                        builder_context=builder_context,
                        approved_decision_records=approved_decisions,
                        resolver_policy=resolver_policy,
                        ranking_provider=ranking_provider,
                    )
                except Exception as exc:
                    candidate_pipeline_result = {
                        "status": "BLOCKED",
                        "candidate_set": None,
                        "candidate_resolution": None,
                        "blockers": [{
                            "code": "SEMANTIC_CANDIDATE_BRIDGE_FAILED",
                            "message": f"{type(exc).__name__}: {exc}",
                        }],
                        "scientific_approval": False,
                        "artifact_registration": "NOT_PERFORMED",
                    }
        else:
            candidate_pipeline_result = {
                "status": "NOT_RUN_COMPONENT_PLAN_UNAVAILABLE",
                "blockers": deepcopy(semantic_component_plan_result.get("blockers") or []),
                "scientific_approval": False,
                "artifact_registration": "NOT_PERFORMED",
            }


    # Owner approval authorizes construction; it does not make source-backed
    # candidate composition/element facts disappear. Project the exact parsed
    # candidate identity into the recipe in both the plan-only and the approved
    # routes, with the same conflict checks.
    if model_type == "FINITE_CLUSTER" and not existing_structure_input and isinstance(candidate_pipeline_result, Mapping):
        composition_record = candidate_pipeline_result.get("composition_record")
        if isinstance(composition_record, Mapping) and composition_record.get("status") == "PARSED":
            parsed_composition = deepcopy(dict(composition_record.get("normalized_composition") or {}))
            formula_evidence = composition_record.get("source_evidence_ref")
            raw_formula_refs = composition_record.get("source_evidence_refs")
            if not isinstance(raw_formula_refs, list):
                raw_formula_refs = [formula_evidence] if isinstance(formula_evidence, Mapping) else []
            formula_refs = []
            for raw_formula_ref in raw_formula_refs:
                if not isinstance(raw_formula_ref, Mapping) or not raw_formula_ref.get("evidence_id"):
                    continue
                formula_ref_item = deepcopy(dict(raw_formula_ref))
                formula_id = str(formula_ref_item["evidence_id"])
                if not any(item.get("evidence_id") == formula_id for item in evidence_refs):
                    evidence_refs.append(formula_ref_item)
                evidence_by_id[formula_id] = formula_ref_item
                if not any(item.get("evidence_id") == formula_id for item in formula_refs):
                    formula_refs.append(formula_ref_item)
            if formula_refs:
                formula_ref = formula_refs[0]
                if composition is None:
                    composition = parsed_composition
                    composition_source_refs = deepcopy(formula_refs)
                    composition_refs = deepcopy(formula_refs)
                    evidence_gaps = [
                        item for item in evidence_gaps
                        if item.get("code") != "FINITE_CLUSTER_COMPOSITION_MISSING"
                    ]
                elif not _equivalent(composition, parsed_composition):
                    evidence_gaps.append(evidence_gap(
                        "FINITE_CLUSTER_COMPOSITION_CONFLICT",
                        "model_recipe.composition",
                        "Confirmed Manifest composition conflicts with the selected component's explicit cluster formula. Neither value was selected.",
                        "Reconcile the cluster-only formula against its exact source record.",
                        formula_refs + list(composition_source_refs or []),
                    ))
                else:
                    composition_source_refs = list(composition_source_refs or []) + formula_refs
                    composition_refs = list(composition_refs or []) + formula_refs
                if len(parsed_composition) == 1:
                    parsed_element = next(iter(parsed_composition))
                    current_element = params.get("element")
                    if current_element is None:
                        params["element"] = parsed_element
                        parameter_sources["element"] = deepcopy(formula_refs)
                    elif current_element != parsed_element:
                        evidence_gaps.append(evidence_gap(
                            "FINITE_CLUSTER_ELEMENT_COMPOSITION_MISMATCH",
                            "model_recipe.construction_steps.parameters.element",
                            "Builder element conflicts with the explicit cluster formula.",
                            "Resolve the source-backed element/composition conflict; no value was chosen.",
                            formula_refs + list(parameter_sources.get("element") or []),
                        ))
            else:
                evidence_gaps.append(evidence_gap(
                    "FINITE_CLUSTER_FORMULA_EVIDENCE_MISSING",
                    "model_recipe.composition",
                    "The parsed finite-cluster formula has no source EvidenceRef.",
                    "Restore the exact Manifest EvidenceRef; do not use the normalized formula without source lineage.",
                    evidence_refs,
                ))

        candidate_set = candidate_pipeline_result.get("candidate_set")
        lattice_reference_input = candidate_pipeline_result.get("lattice_reference_input")
        unresolved_reasons: list[str] = []
        if isinstance(candidate_set, Mapping):
            shape_resolution = candidate_set.get("shape_resolution")
            if isinstance(shape_resolution, Mapping):
                explicit_shape = shape_resolution.get("explicit_shape")
                shape_ref = shape_resolution.get("evidence_ref")
                if isinstance(explicit_shape, str) and isinstance(shape_ref, Mapping):
                    shape_ref = deepcopy(dict(shape_ref))
                    shape_id = str(shape_ref.get("evidence_id") or "")
                    if shape_id and not any(item.get("evidence_id") == shape_id for item in evidence_refs):
                        evidence_refs.append(shape_ref)
                        evidence_by_id[shape_id] = shape_ref
                    if shape_id:
                        params["shape"] = explicit_shape
                        parameter_sources["shape"] = [shape_ref]
            selected_candidate_ids = (
                shape_resolution.get("selected_candidate_ids")
                if isinstance(shape_resolution, Mapping) else []
            )
            if not selected_candidate_ids:
                unresolved_reasons.append(
                    "No geometry candidate has been selected; the Planner retains the complete unranked candidate set."
                )
            if not candidate_set.get("geometry_candidates"):
                unresolved_reasons.append(
                    "The candidate engine has no exact-count geometry candidate for this component composition."
                )
        else:
            unresolved_reasons.append(
                "The source-backed finite-cluster composition is parsed, but a geometry candidate set is not available."
            )

        if isinstance(lattice_reference_input, Mapping):
            lattice_value = lattice_reference_input.get("value_angstrom")
            lattice_ref = lattice_reference_input.get("evidence_ref")
            if (
                isinstance(lattice_value, (int, float)) and not isinstance(lattice_value, bool)
                and isinstance(lattice_ref, Mapping) and lattice_ref.get("evidence_id")
            ):
                lattice_ref = deepcopy(dict(lattice_ref))
                lattice_id = str(lattice_ref["evidence_id"])
                if not any(item.get("evidence_id") == lattice_id for item in evidence_refs):
                    evidence_refs.append(lattice_ref)
                    evidence_by_id[lattice_id] = lattice_ref
                params["lattice_constant_angstrom"] = float(lattice_value)
                parameter_sources["lattice_constant_angstrom"] = [lattice_ref]
        else:
            lattice_result = candidate_pipeline_result.get("lattice_reference_result")
            lattice_status = lattice_result.get("status") if isinstance(lattice_result, Mapping) else "PENDING"
            unresolved_reasons.append(
                f"Lattice reference is {lattice_status}; no physical lattice constant was inferred or substituted."
            )

        if isinstance(candidate_set, Mapping) and isinstance(composition_record, Mapping) and composition_record.get("status") == "PARSED":
            # Keep the materializer as the sole source of operation defaults.
            from pipeline_contracts.model_plugins.structure.operation_policy import materialize_operation_parameters
            source_rows_by_parameter: dict[str, list[dict[str, Any]]] = {}
            for name, value in params.items():
                declared_rows = parameter_source_rows.get(name) or []
                if declared_rows:
                    source_rows_by_parameter[name] = deepcopy(declared_rows)
                    continue
                refs = parameter_sources.get(name) or []
                valid_refs = [
                    item for item in refs
                    if isinstance(item, Mapping) and item.get("evidence_id")
                    and item.get("evidence_id") in evidence_by_id
                ]
                if not valid_refs:
                    continue
                parameter_decision = approved_by_subject.get(
                    f"model_recipe.construction_steps.parameters.{name}"
                )
                is_approved_parameter = (
                    isinstance(parameter_decision, Mapping)
                    and parameter_decision.get("status") == "APPROVED_BY_USER"
                    and parameter_decision.get("selected_value") is not None
                    and _equivalent(parameter_decision.get("selected_value"), value)
                )
                source_kind = (
                    "STRUCTURE_REFERENCE" if name == "lattice_constant_angstrom"
                    else "APPROVED_DECISION" if is_approved_parameter
                    else "MANIFEST_EVIDENCE"
                )
                row = {
                    "parameter_path": name,
                    "source_kind": source_kind,
                    "evidence_ids": [str(item["evidence_id"]) for item in valid_refs],
                    "value_sha256": canonical_sha256(value),
                }
                if source_kind == "APPROVED_DECISION":
                    decision = approved_by_subject.get(f"model_recipe.construction_steps.parameters.{name}")
                    if isinstance(decision, Mapping) and decision.get("decision_id"):
                        row["decision_id"] = str(decision["decision_id"])
                    else:
                        continue
                source_rows_by_parameter[name] = [row]

            materialized = materialize_operation_parameters(
                "build_finite_metal_cluster", params, source_rows_by_parameter
            )
            if materialized.get("status") == "READY":
                params = deepcopy(materialized["parameters"])
                finite_cluster_parameter_source_rows = [
                    deepcopy(row)
                    for name in sorted(materialized.get("parameter_sources") or {})
                    for row in materialized["parameter_sources"][name]
                ]
                finite_cluster_operation_descriptor_ref = deepcopy(materialized.get("operation_descriptor_ref"))
                from .model_recipe_dag import build_finite_cluster_steps
                formula_evidence = composition_record.get("source_evidence_ref")
                formula_evidence_id = (
                    str(formula_evidence.get("evidence_id"))
                    if isinstance(formula_evidence, Mapping) else ""
                )
                candidate_set_ref = {
                    "schema_version": candidate_set.get("schema_version"),
                    "candidate_set_id": candidate_set.get("candidate_set_id"),
                    "candidate_set_sha256": candidate_set.get("candidate_set_sha256"),
                }
                finite_cluster_dag_result = build_finite_cluster_steps(
                    operation_descriptors=semantic_operation_descriptors,
                    formula_evidence_id=formula_evidence_id,
                    builder_parameters=params,
                    builder_parameter_sources=finite_cluster_parameter_source_rows,
                    builder_operation_descriptor_ref=finite_cluster_operation_descriptor_ref or {},
                    candidate_set_ref=candidate_set_ref,
                    unresolved_reasons=unresolved_reasons,
                )
                if finite_cluster_dag_result.get("blockers"):
                    for message in finite_cluster_dag_result["blockers"]:
                        if message not in unresolved_reasons:
                            unresolved_reasons.append(message)
            else:
                implementation_gaps.append(evidence_gap(
                    "FINITE_CLUSTER_OPERATION_DEFAULT_MATERIALIZATION_PENDING",
                    "model_recipe.construction_steps",
                    "; ".join(materialized.get("blockers") or ["The versioned FINITE_CLUSTER operation parameters are not materialized."]),
                    "Use the registered operation descriptor; do not hardcode a vacuum default.",
                    evidence_refs,
                ))

    candidate_handoff = None
    if isinstance(candidate_pipeline_result, Mapping):
        compiled_plan = (
            semantic_component_plan_result.get("component_plan")
            if isinstance(semantic_component_plan_result, Mapping) else None
        )
        candidate_set = candidate_pipeline_result.get("candidate_set")
        resolution = candidate_pipeline_result.get("candidate_resolution")
        candidate_rows = []
        if isinstance(candidate_set, Mapping):
            if isinstance(candidate_set.get("candidates"), list):
                candidate_rows = candidate_set["candidates"]
            elif isinstance(candidate_set.get("geometry_candidates"), list):
                candidate_rows = candidate_set["geometry_candidates"]
        builder_rows = candidate_pipeline_result.get("builder_requests")
        candidate_handoff = {
            "status": candidate_pipeline_result.get("status"),
            "component_plan_id": compiled_plan.get("plan_id") if isinstance(compiled_plan, Mapping) else None,
            "component_plan_sha256": compiled_plan.get("plan_sha256") if isinstance(compiled_plan, Mapping) else None,
            "candidate_set_id": candidate_set.get("candidate_set_id") if isinstance(candidate_set, Mapping) else None,
            "candidate_set_sha256": candidate_set.get("candidate_set_sha256") if isinstance(candidate_set, Mapping) else None,
            "candidate_options": [
                {
                    "candidate_id": item.get("candidate_id"),
                    "candidate_content_sha256": item.get("candidate_sha256"),
                }
                for item in candidate_rows if isinstance(item, Mapping)
            ],
            "ranked_candidate_ids": deepcopy(
                resolution.get("ranked_candidate_ids") or []
                if isinstance(resolution, Mapping) else []
            ),
            "selected_candidate_ids": deepcopy(
                resolution.get("selected_candidate_ids") or []
                if isinstance(resolution, Mapping) else []
            ),
            "pending_decision_records": deepcopy(
                candidate_pipeline_result.get("pending_decision_records") or []
            ),
            "unresolved_component_plan_slots": deepcopy(
                candidate_pipeline_result.get("unresolved_component_plan_slots") or []
            ),
            "builder_requests": [
                {
                    "operation_id": item.get("operation_id"),
                    "provider_id": item.get("provider_id"),
                    "status": item.get("status"),
                    "unresolved_inputs": deepcopy(item.get("unresolved_inputs") or []),
                }
                for item in (builder_rows if isinstance(builder_rows, list) else [])
                if isinstance(item, Mapping)
            ],
            "execution_status": "NOT_EXECUTED",
            "scientific_approval": False,
            "artifact_registration": "NOT_PERFORMED",
            "geometry_status": candidate_pipeline_result.get("geometry_status", "NOT_GENERATED"),
            "energy_status": candidate_pipeline_result.get("energy_status", "NOT_SCHEDULED"),
        }


    # Issue #201 integration: keep the semantic and deterministic stages as a
    # separately hashed sidecar. A missing SemanticIntent provider must not
    # suppress the Python-only parameter engine; Builder remains gated.
    if (
        model_type == "FINITE_CLUSTER" and not existing_structure_input
        and not owner_approved_builder_generation and isinstance(compiled_plan, Mapping)
    ):
        try:
            from .model_recipe_finite_cluster_integration import (
                run_finite_cluster_parameter_pipeline,
            )
            finite_cluster_parameter_pipeline_result = run_finite_cluster_parameter_pipeline(
                planning_input,
                compiled_plan,
                semantic_transport=semantic_transport,
                resolver_policy=resolver_policy,
                approved_decision_records=approved_decisions,
                ranking_provider=ranking_provider,
                builder_output_dir=builder_output_dir,
            )
        except Exception as exc:
            finite_cluster_parameter_pipeline_result = {
                "status": "BLOCKED",
                "stage_error": {"type": type(exc).__name__, "message": str(exc)},
                "execution": {
                    "builder_invoked": False,
                    "coordinates_generated": False,
                    "validator_invoked": False,
                    "scientific_approval": False,
                    "artifact_registration": "NOT_PERFORMED",
                    "freeze_status": "NOT_FROZEN",
                },
            }
        if not isinstance(candidate_pipeline_result, dict):
            candidate_pipeline_result = {
                "status": "FINITE_CLUSTER_PARAMETER_PIPELINE_ATTACHED",
                "scientific_approval": False,
                "artifact_registration": "NOT_PERFORMED",
            }
        candidate_pipeline_result["parameter_candidate_pipeline"] = deepcopy(
            finite_cluster_parameter_pipeline_result
        )

    finite_cluster_capability_ref = None
    if isinstance(finite_cluster_builder_descriptor, Mapping):
        capability_fields = (
            "capability_id", "capability_version", "operation_id",
            "operation_version", "provider_id",
        )
        if all(finite_cluster_builder_descriptor.get(field) for field in capability_fields):
            finite_cluster_capability_ref = {
                field: str(finite_cluster_builder_descriptor[field])
                for field in capability_fields
            }

    # The direct, legacy FINITE_CLUSTER operation is allowed only when the
    # existing Registry has returned one exact, scoped Builder descriptor.
    # When a semantic ComponentPlan/DAG exists, its typed two-step handoff
    # remains authoritative and this compatibility path is not used.
    finite_cluster_direct_route_ready = (
        model_type == "FINITE_CLUSTER"
        and not owner_approved_builder_generation
        and semantic_context is None
        and finite_cluster_dag_result is None
        and finite_cluster_capability_ref is not None
        and finite_cluster_capability_ref.get("operation_id") == operation
        and finite_cluster_capability_ref.get("provider_id")
        == str(route.get("plugin_id") or route.get("provider_id") or "")
        and route_identity_compatible
    )
    non_parameter_evidence_gaps = [
        gap for gap in evidence_gaps
        if not any(gap == missing_gap for missing_gap in missing_parameters)
    ]

    recipe = None
    if model_type is not None and not (len(model_type_options) > 1):
        construction_steps = []
        if model_type == "COORDINATION_COMPLEX":
            construction_steps = list((dag_plan_result or {}).get("construction_steps") or [])
        elif model_type == "FINITE_CLUSTER" and isinstance(finite_cluster_dag_result, Mapping):
            construction_steps = list(finite_cluster_dag_result.get("construction_steps") or [])
        elif existing_structure_input and structure_artifact_ref and operation and not implementation_gaps and not evidence_gaps:
            construction_steps.append({
                "step_id": "import-existing-structure-001",
                "operation_id": str(operation),
                "inputs": ["registered_input_artifact_refs"],
                "parameters": {
                    "structure_type": model_type,
                    "artifact_id": str(structure_artifact_ref["object_id"]),
                },
                "expected_artifacts": ["verified_input_structure", "source_readback_provenance"],
            })
        elif (
            structure_builder_capability_ref is not None
            and not existing_structure_input
            and (model_type != "FINITE_CLUSTER" or owner_approved_builder_generation)
        ):
            construction_steps.append({
                "step_id": "construct-model-001",
                "operation_id": "invoke_registered_structure_builder",
                "inputs": ["confirmed_high_level_requirements", "source_artifacts_when_required"],
                "parameters": deepcopy(params),
                "parameter_sources": [
                    deepcopy(row)
                    for name in sorted(parameter_source_rows)
                    for row in parameter_source_rows[name]
                ],
                "builder_capability_ref": deepcopy(structure_builder_capability_ref),
                **(
                    {"operation_descriptor_ref": deepcopy(finite_cluster_operation_descriptor_ref)}
                    if model_type != "FINITE_CLUSTER"
                    and isinstance(finite_cluster_operation_descriptor_ref, Mapping) else {}
                ),
                "expected_artifacts": ["candidate_structure", "builder_provenance", "readback_validation"],
            })
        elif (
            operation and not existing_structure_input and not implementation_gaps
            and not non_parameter_evidence_gaps and not decision_proposals
            and route_status in {"SUPPORTED", "AVAILABLE", "READY", "INTEGRATED"}
            and route_identity_compatible
            and (
                model_type != "FINITE_CLUSTER"
                or (finite_cluster_direct_route_ready and not missing_parameters)
            )
        ):
            step = {
                "step_id": "construct-model-001",
                "operation_id": str(operation),
                "inputs": ["confirmed_high_level_requirements", "source_artifacts_when_required"],
                "parameters": deepcopy(params),
                "parameter_sources": [
                    deepcopy(row)
                    for name in sorted(parameter_source_rows)
                    for row in parameter_source_rows[name]
                ],
                "expected_artifacts": ["candidate_structure", "builder_provenance", "readback_validation"],
            }
            construction_steps.append(step)
        recipe_status = "BLOCKED"
        if model_type == "FINITE_CLUSTER" and isinstance(finite_cluster_dag_result, Mapping) and finite_cluster_dag_result.get("construction_steps"):
            # Legacy candidate-set plans remain planning-only until an exact
            # candidate is selected; Owner-approved direct construction uses
            # the normal registered-Builder/ModelRecipe review lifecycle.
            recipe_status = "DRAFT"
        elif decision_proposals:
            recipe_status = "DRAFT"
        elif implementation_gaps:
            recipe_status = "BLOCKED"
        elif evidence_gaps:
            recipe_status = "BLOCKED"
        elif route_status in {"SUPPORTED", "AVAILABLE", "READY", "INTEGRATED"}:
            recipe_status = "READY_FOR_REVIEW"

        body = {
            **({"project_id": project_id} if isinstance(project_id, str) and project_id else {}),
            **({"project_run_id": project_run_id} if isinstance(project_run_id, str) and project_run_id else {}),
            **({"target_id": target_id} if isinstance(target_id, str) and target_id else {}),
            "schema_version": MODEL_RECIPE_DAG_VERSION if model_type == "COORDINATION_COMPLEX" or (model_type == "FINITE_CLUSTER" and isinstance(finite_cluster_dag_result, Mapping) and finite_cluster_dag_result.get("construction_steps")) else PLANNING_SCHEMA_VERSION,
            "recipe_id": "",
            "model_type": model_type,
            "plugin_id": plugin_id,
            "plugin_version": (
                str(selected_structure_builder_descriptor["capability_version"])
                if selected_structure_builder_descriptor is not None
                else MODEL_RECIPE_DAG_VERSION if model_type == "COORDINATION_COMPLEX" or (model_type == "FINITE_CLUSTER" and isinstance(finite_cluster_dag_result, Mapping) and finite_cluster_dag_result.get("construction_steps")) else "1.0.0"
            ),
            "input_artifact_refs": input_artifact_refs,
            "source_artifact_refs": source_artifact_refs,
            "target_definition": {
                "scientific_role": str(role_value),
                "model_origin": model_origin,
            },
            "composition": deepcopy(composition) if isinstance(composition, Mapping) else None,
            "topology": deepcopy(topology) if isinstance(topology, Mapping) else None,
            "electronic_state": {
                "charge": charge if isinstance(charge, int) and not isinstance(charge, bool) else None,
                "multiplicity": multiplicity if isinstance(multiplicity, int) and not isinstance(multiplicity, bool) else None,
                "multiplicities": deepcopy(selected_multiplicities) if selected_multiplicities is not None else None,
                "spin_label": str(spin_label) if isinstance(spin_label, str) else None,
                "source_evidence_refs": electronic_refs,
            },
            "construction_steps": construction_steps,
            "constraints": [
                str(text) for group, record in records if group == "scientific_constraints"
                and _confirmed_value(record, evidence_by_id)
                for text in (
                    [_value(record)] if isinstance(_value(record), str)
                    else ([ _value(record).get("description") ] if isinstance(_value(record), Mapping) and _value(record).get("description")
                          else ([x for x in _value(record) if isinstance(x, str)] if isinstance(_value(record), list) else []))
                )
                if text and str(text).strip()
            ],
            "validation_contract": {
                "execution_status": "NOT_EXECUTED",
                "composition_evidence_status": (
                    "EXPLICIT_SOURCE_LITERAL_UNCONFIRMED"
                    if model_type == "FINITE_CLUSTER" and not existing_structure_input and any(
                        item.get("source_type") == "owner_intake"
                        for item in (composition_refs or []) if isinstance(item, Mapping)
                    )
                    else "SOURCE_BACKED" if composition is not None and composition_refs
                    else "NOT_ESTABLISHED"
                ),
                "topology_evidence_status": "CONFIRMED" if topology is not None and topology_refs else "NOT_ESTABLISHED",
                "geometry_status": (
                    "CANDIDATES_READY_SHAPE_UNRESOLVED"
                    if model_type == "FINITE_CLUSTER" and not existing_structure_input and isinstance(candidate_pipeline_result, Mapping)
                    and isinstance(candidate_pipeline_result.get("candidate_set"), Mapping)
                    else "NOT_GENERATED"
                ),
                "required_checks": ["element_identity", "composition", "atom_mapping", "geometry_readback", "topology_consistency"],
                "scientific_review_required": True,
                "builder_must_not_treat_missing_topology_as_an_approved_graph": True,
                "declared_task_intents": deepcopy(planning_input.get("task_intents") or []),
                "declared_systems": deepcopy(planning_input.get("systems") or []),
                "unresolved_or_unmapped": deepcopy(planning_input.get("unresolved_or_unmapped") or []),
                "method_requirements_not_interpreted": deepcopy(planning_input.get("method_requirements") or []),
                "data_classification": str(planning_input.get("data_classification") or "UNSPECIFIED"),
                **({
                    "construction_scope": "ISOLATED_FINITE_METAL_CLUSTER_COMPONENT_ONLY",
                    "support_assembly_status": "PENDING_SOURCE_BACKED_SUPPORT_FRAGMENT_RECORDS",
                    "complete_model_assembly_status": "PENDING_ATOM_INDEXED_TOPOLOGY_AND_APPROVED_PLACEMENT",
                    "topology_status": "NOT_EVALUATED_BY_FINITE_CLUSTER_BUILDER",
                    "builder_parameter_evidence_refs": deepcopy(parameter_sources),
                    "builder_parameter_sources": deepcopy(finite_cluster_parameter_source_rows),
                    "finite_cluster_candidate_set_ref": deepcopy(
                        (candidate_pipeline_result or {}).get("candidate_set_sidecar_ref")
                    ),
                    "candidate_selection_status": "NOT_SELECTED",
                    "selected_candidate_ids": [],
                    "scientific_approval": False,
                    "candidate_resolution_status": (
                        "UNRESOLVED"
                        if isinstance(candidate_pipeline_result, Mapping)
                        and (candidate_pipeline_result.get("candidate_set") or {}).get("shape_resolution", {}).get("selection_status") == "NOT_SELECTED"
                        else "PENDING"
                    ),
                    "lattice_reference_status": (
                        (candidate_pipeline_result.get("lattice_reference_result") or {}).get("status")
                        if isinstance(candidate_pipeline_result, Mapping)
                        and isinstance(candidate_pipeline_result.get("lattice_reference_result"), Mapping)
                        else "PENDING"
                    ),
                } if model_type == "FINITE_CLUSTER" and isinstance(finite_cluster_dag_result, Mapping) and finite_cluster_dag_result.get("construction_steps") else ({
                    "construction_scope": "ISOLATED_FINITE_METAL_CLUSTER_INTERMEDIATE_ONLY",
                    "support_assembly_status": "NOT_PROVIDED_BY_FINITE_CLUSTER_BUILDER",
                    "topology_status": "NOT_EVALUATED_BY_FINITE_CLUSTER_BUILDER",
                    "builder_parameter_evidence_refs": deepcopy(parameter_sources),
                } if model_type == "FINITE_CLUSTER" and not existing_structure_input else {})),
                **({
                    "required_capabilities": deepcopy(required_capabilities),
                    "builder_route_contract": {
                        "plugin_id": plugin_id,
                        "provider": route.get("provider"),
                        "entrypoint": operation,
                        "parameter_fields": deepcopy(route.get("parameter_fields") or []),
                        "required_parameters": deepcopy(route.get("required_parameters") or []),
                        "conditional_required_parameters": deepcopy(
                            route.get("conditional_required_parameters") or {}
                        ),
                    },
                } if finite_cluster_direct_route_ready else {}),
                **({
                    "workflow_profile": "FRAGMENT_FIRST_COORDINATION_COMPLEX",
                    "energy_evaluation_status": (dag_plan_result or {}).get("energy_evaluation_status", "NOT_SCHEDULED"),
                    "dag_execution_adapter_status": (dag_plan_result or {}).get("dag_execution_adapter_status", "NOT_INTEGRATED"),
                    "selected_capabilities": deepcopy(required_capabilities),
                    "rejected_capabilities": deepcopy(rejected_capabilities),
                    "candidate_state": "UNAPPROVED; existing Review/Approval lifecycle required",
                    **({"semantic_candidate_handoff": deepcopy(candidate_handoff)} if candidate_handoff is not None else {}),
                    "requested_geometry_type": (
                        "explicit_coordination_complex_recipe"
                        if direct_coordination_recipe_ready and dag_plan_result.get("status") == "READY"
                        else coordination_values.get("geometry_type")
                    ),
                    "execution_platform": planning_input.get("execution_platform") or planning_input.get("platform"),
                    "dag_execution_adapter_status": dag_plan_result.get("dag_execution_adapter_status"),
                    "planner_execution_policy": (
                        "DELEGATE_TO_EXISTING_DAG_EXECUTOR; explicit source-bound STK construction and independent validation only"
                        if direct_coordination_recipe_ready and dag_plan_result.get("status") == "READY"
                        else "PLAN_ONLY; no Builder, optimizer, calculator, Artifact registration or approval is invoked"
                    ),
                } if model_type == "COORDINATION_COMPLEX" else {}),
            },
            "source_evidence_refs": evidence_refs,
            "decision_records": decision_records,
            "evidence_gaps": evidence_gaps,
            "status": recipe_status,
            "provenance": {
                "source_evidence_refs": evidence_refs,
                "generated_by": {"component_id": "pipeline.model_recipe_planner", "version": MODEL_RECIPE_DAG_VERSION if model_type == "COORDINATION_COMPLEX" or (model_type == "FINITE_CLUSTER" and isinstance(finite_cluster_dag_result, Mapping) and finite_cluster_dag_result.get("construction_steps")) else "1.0.0"},
                "transform_sha256": canonical_sha256(planning_input),
            },
        }
        recipe = seal_object(
            body, object_type="ModelRecipe", id_field="recipe_id", prefix="model-recipe",
            status=recipe_status,
            source_evidence_refs=evidence_refs,
            upstream_sha256s={
                "manifest": manifest_sha256,
                (
                    "frozen_docx" if source_type == "document"
                    else "owner_intake" if source_type == "owner_intake"
                    else "user_statement"
                ): source_document_sha256,
            },
            selection_records=decision_records,
            missing_items=evidence_gaps + implementation_gaps,
        )
        try:
            validate_object(recipe, "ModelRecipe")
            if model_type == "COORDINATION_COMPLEX":
                validate_model_recipe_dag(
                    recipe,
                    capability_descriptors=operation_descriptors,
                )
            elif model_type == "FINITE_CLUSTER" and isinstance(finite_cluster_dag_result, Mapping) and finite_cluster_dag_result.get("construction_steps"):
                validate_model_recipe_dag(
                    recipe,
                    capability_descriptors=semantic_operation_descriptors,
                )
        except (TypeError, ValueError) as exc:
            return {
                "status": "BLOCKED", "model_recipe": None,
                "decision_proposals": decision_proposals,
                "evidence_gaps": evidence_gaps + [evidence_gap(
                    "MODEL_RECIPE_SCHEMA_INVALID", "model_recipe",
                    str(exc), "Correct the source/adapter mapping; do not bypass the existing ModelRecipe schema.",
                    evidence_refs,
                )],
                "implementation_gaps": implementation_gaps,
                "required_capabilities": required_capabilities,
                "rejected_capabilities": rejected_capabilities,
                "provenance": {
                    "project_id": project_id, "project_run_id": project_run_id,
                    "manifest_sha256": manifest_sha256, "frozen_docx_sha256": frozen_docx_sha256 or None,
                    "source_document_sha256": source_document_sha256, "source_type": source_type,
                    "planner": f"pipeline.model_recipe_planner/{MODEL_RECIPE_DAG_VERSION if model_type == 'COORDINATION_COMPLEX' else '1.0.0'}",
                },
            }

    if (
        model_type == "FINITE_CLUSTER"
        and isinstance(candidate_pipeline_result, Mapping)
        and isinstance(candidate_pipeline_result.get("candidate_set"), Mapping)
        and isinstance(finite_cluster_dag_result, Mapping)
        and finite_cluster_dag_result.get("construction_steps")
    ):
        status = "PLANNABLE_WITH_UNRESOLVED_CANDIDATES"
    elif implementation_gaps:
        # Preserve a concrete capability/integration blocker even when a
        # separate source-backed scientific decision is also pending. The
        # DecisionRecords and proposals remain available for the owner, but
        # resolving them alone cannot make an unavailable workflow executable.
        status = "TOOL_UNAVAILABLE" if any(g["code"] in {
            "MODEL_BUILDER_UNAVAILABLE", "FINITE_CLUSTER_BUILDER_UNAVAILABLE",
            "MODEL_BUILDER_SCOPE_UNAVAILABLE", "MODEL_CANDIDATE_ENUMERATOR_UNAVAILABLE",
        } for g in implementation_gaps) else "IMPLEMENTATION_GAP"
    elif decision_proposals:
        # With no implementation blocker, the genuine source-backed choice is
        # the next owner action.
        status = "DECISION_REQUIRED"
    elif evidence_gaps:
        status = "BLOCKED"
    else:
        status = "READY"

    return {
        "status": status,
        "model_recipe": (
            None if (
                structure_builder_model_descriptors
                and structure_builder_capability_ref is None
                and (implementation_gaps or evidence_gaps)
            ) else recipe
        ),
        # Canonical DecisionRecords are returned independently when a pending
        # model-family choice means no executable ModelRecipe can yet be emitted.
        # Task 4 seals these records into its hash-protected ModelRecipe placeholder.
        "decision_records": deepcopy(decision_records),
        "owner_decision_requirements": deepcopy(owner_decision_requirements),
        "decision_proposals": decision_proposals,
        "evidence_gaps": evidence_gaps,
        "implementation_gaps": implementation_gaps,
        "user_answer_context": {
            "status": (
                "CONFLICT" if user_answer_conflicts
                else "CONSUMED" if isinstance(verified_user_answer_context, Mapping)
                and any(
                    isinstance(row, Mapping) and row.get("source_kind") == "USER_ANSWER"
                    for rows in parameter_source_rows.values() for row in rows
                )
                else "VALIDATED_NOT_APPLIED" if isinstance(verified_user_answer_context, Mapping)
                else "NOT_PROVIDED"
            ),
            "schema": (
                verified_user_answer_context.get("schema")
                if isinstance(verified_user_answer_context, Mapping) else None
            ),
            "schema_version": (
                verified_user_answer_context.get("schema_version")
                if isinstance(verified_user_answer_context, Mapping) else None
            ),
            "consumed_record_ids": [
                str(row["user_answer_record_id"])
                for rows in parameter_source_rows.values()
                for row in rows
                if isinstance(row, Mapping) and row.get("source_kind") == "USER_ANSWER"
            ],
            "record_provenance": [
                {
                    "record_id": str(record.get("record_id") or ""),
                    "record_sha256": str(record.get("record_sha256") or ""),
                    "source_kind": "USER_ANSWER",
                    "field_path": str(record.get("field_path") or ""),
                    "original_answer": deepcopy(record.get("original_answer")),
                    "normalized_value": deepcopy(
                        record.get("normalized_value")
                        if record.get("normalized_value") is not None else record.get("value")
                    ),
                    "unit": record.get("unit"),
                    "responder_trust_level": record.get("trust_level"),
                    "responder_id": record.get("created_by"),
                    "source_refs": deepcopy(record.get("source_refs") or []),
                    "dependencies": deepcopy(dict(record.get("dependencies") or {})),
                    "lifecycle_state": record.get("lifecycle_state"),
                }
                for record in (
                    verified_user_answer_context.get("records", [])
                    if isinstance(verified_user_answer_context, Mapping) else []
                )
                if isinstance(record, Mapping)
            ],
            "conflicts": deepcopy(user_answer_conflicts),
            "user_answers_are_not_evidence": True,
            "user_answers_are_not_owner_approval": True,
        },
        "required_capabilities": required_capabilities,
        "rejected_capabilities": rejected_capabilities,
        "component_plan_result": deepcopy(semantic_component_plan_result)
        if isinstance(semantic_component_plan_result, Mapping) else None,
        "component_plan": (
            deepcopy(semantic_component_plan_result.get("component_plan"))
            if isinstance(semantic_component_plan_result, Mapping)
            and isinstance(semantic_component_plan_result.get("component_plan"), Mapping)
            else None
        ),
        "component_plan_status": (
            str(semantic_component_plan_result.get("status"))
            if isinstance(semantic_component_plan_result, Mapping) else "NOT_REQUESTED"
        ),
        "candidate_pipeline_result": deepcopy(candidate_pipeline_result),
        "finite_cluster_parameter_pipeline_result": deepcopy(finite_cluster_parameter_pipeline_result),
        "component_plan_sha256": (
            str(semantic_component_plan_result["component_plan"].get("plan_sha256"))
            if isinstance(semantic_component_plan_result, Mapping)
            and isinstance(semantic_component_plan_result.get("component_plan"), Mapping) else None
        ),
        "semantic_provider": deepcopy(semantic_component_plan_result.get("provider"))
        if isinstance(semantic_component_plan_result, Mapping) else {"status": "NOT_REQUESTED"},
        "semantic_intent": (
            {
                "intent_id": validated_semantic_intent.get("intent_id"),
                "intent_sha256": validated_semantic_intent.get("intent_sha256"),
                "status": validated_semantic_intent.get("status"),
            }
            if isinstance(validated_semantic_intent, Mapping) else None
        ),
        "provenance": {
            "project_id": project_id,
            "project_run_id": project_run_id,
            "manifest_sha256": manifest_sha256,
            "frozen_docx_sha256": frozen_docx_sha256 or None,
            "source_document_sha256": source_document_sha256,
            "source_type": source_type,
            **({
                "semantic_intent_id": validated_semantic_intent.get("intent_id"),
                "semantic_intent_sha256": validated_semantic_intent.get("intent_sha256"),
                "semantic_intent_status": validated_semantic_intent.get("status"),
            } if isinstance(validated_semantic_intent, Mapping) else {}),
            "source_evidence_refs": evidence_refs,
            "pipeline_decision_ids": [item["decision_id"] for item in decision_records],
            "builder_derived_data": "NONE; no builder is invoked by this planner",
            "planner": f"pipeline.model_recipe_planner/{MODEL_RECIPE_DAG_VERSION if model_type == 'COORDINATION_COMPLEX' else '1.0.0'}",
            "planning_input_sha256": canonical_sha256(planning_input),
        },
    }


__all__ = ["plan_model_recipe_from_context"]
