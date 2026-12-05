"""Read-only target readiness overlay over an immutable Structure Inventory."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
import re
from typing import Any

from .bundle import canonical_sha256
from .contracts import validate_object
from .structure_inventory import _REQUIRED_PARAMETERS

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_INVENTORY_BLOCKERS = {
    "SOURCE_EVIDENCE_NOT_VERIFIABLE",
    "REQUIRED_BUILDER_PARAMETERS_MISSING",
}
_EVIDENCE_SOURCE_KINDS = {"MANIFEST_EVIDENCE", "PROJECT_PROFILE", "ARTIFACT_METADATA"}


def _sha(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256.fullmatch(value.lower()))


def _same(left: Any, right: Any) -> bool:
    return canonical_sha256(left) == canonical_sha256(right)


def _decision_for_parameter(
    recipe: Mapping[str, Any], parameter: str, value: Any, row: Mapping[str, Any],
) -> bool:
    decision_id = str(row.get("decision_id") or "")
    default_subject = f"model_recipe.construction_steps.parameters.{parameter}"
    subject = str(row.get("decision_subject") or default_subject)
    allowed_subjects = {
        default_subject,
        (
            "model_recipe.construction_steps.parameters.vacuum_angstrom"
            if parameter == "vacuum_padding_per_side_angstrom" else ""
        ),
    }
    if subject not in allowed_subjects:
        return False
    matches = [
        item for item in recipe.get("decision_records", [])
        if isinstance(item, Mapping) and str(item.get("decision_id") or "") == decision_id
    ]
    if len(matches) != 1:
        return False
    decision = matches[0]
    approval = decision.get("approval_ref")
    return bool(
        decision.get("status") == "APPROVED_BY_USER"
        and decision.get("subject") == subject
        and _same(decision.get("selected_value"), value)
        and str(decision.get("target_id") or recipe.get("target_id") or "") == str(recipe.get("target_id") or "")
        and isinstance(approval, Mapping)
        and str(approval.get("object_type") or "") in {
            "LifecycleOwnerDecisionRecord", "LifecycleScientificDecisionRecord", "UserApproval",
        }
        and str(approval.get("object_id") or "").strip()
        and str(approval.get("schema_version") or "").strip()
        and _sha(approval.get("sha256"))
    )


def _source_row_is_valid(
    recipe: Mapping[str, Any], parameter: str, value: Any, row: Mapping[str, Any],
    evidence_by_id: Mapping[str, Mapping[str, Any]],
) -> bool:
    if row.get("parameter_path") != parameter or row.get("value_sha256") != canonical_sha256(value):
        return False
    kind = str(row.get("source_kind") or "")
    if kind == "APPROVED_DECISION":
        return _decision_for_parameter(recipe, parameter, value, row)
    if kind == "USER_ANSWER":
        dependencies = row.get("dependencies")
        refs = row.get("source_refs")
        refs_are_questions = (
            isinstance(refs, list)
            and all(
                isinstance(item, Mapping)
                and item.get("kind") == "clarification_question"
                and isinstance(item.get("ref"), str) and item.get("ref").strip()
                for item in refs
            )
        )
        return bool(
            str(row.get("user_answer_record_id") or "").strip()
            and _sha(row.get("user_answer_record_sha256"))
            and isinstance(row.get("original_answer"), str) and row.get("original_answer", "").strip()
            and _same(row.get("normalized_value"), value)
            and row.get("responder_trust_level") == "UNVERIFIED"
            and row.get("confirmation_status") == "UNCONFIRMED"
            and row.get("responder_id") is None
            and row.get("unit") is None
            and refs_are_questions
            and isinstance(dependencies, Mapping)
            and dependencies.get("target_id") == recipe.get("target_id")
            and dependencies.get("parent_manifest_sha256")
                == ((recipe.get("planning_metadata") or {}).get("upstream_sha256s") or {}).get("manifest")
            and dependencies.get("parent_planning_input_sha256") == (recipe.get("provenance") or {}).get("transform_sha256")
        )
    if kind in _EVIDENCE_SOURCE_KINDS:
        evidence_ids = row.get("evidence_ids")
        return bool(
            isinstance(evidence_ids, list) and evidence_ids
            and all(str(item) in evidence_by_id for item in evidence_ids)
        )
    if kind == "OPERATION_DEFAULT":
        return bool(
            parameter == "random_seed" and value == 0
            and row.get("default_id") == "rdkit_conformer.random_seed.v1"
        )
    return False


def evaluate_target_runtime_readiness(
    inventory_target: Mapping[str, Any],
    model_recipe: Mapping[str, Any],
    *,
    inventory_sha256: str,
) -> dict[str, Any]:
    """Evaluate a scoped target without mutating the supplied Inventory data."""
    def blocked(code: str, message: str, **details: Any) -> dict[str, Any]:
        return {
            "status": "BLOCKED",
            "diagnostics": [{"code": code, "message": message, **details}],
            "no_builder_invoked": True,
            "no_artifact_registered": True,
        }

    if not isinstance(inventory_target, Mapping) or not isinstance(model_recipe, Mapping):
        return blocked("TARGET_READINESS_INPUT_INVALID", "Inventory target and ModelRecipe must be mappings.")
    if not _sha(inventory_sha256):
        return blocked("TARGET_READINESS_INVENTORY_SHA_INVALID", "The immutable Inventory SHA-256 is required.")
    try:
        validate_object(model_recipe, "ModelRecipe")
    except Exception as exc:
        return blocked("TARGET_READINESS_RECIPE_INVALID", str(exc))
    if model_recipe.get("status") != "READY_FOR_REVIEW":
        return blocked(
            "TARGET_READINESS_RECIPE_NOT_READY",
            "Only a schema-valid READY_FOR_REVIEW ModelRecipe can resolve target readiness.",
            recipe_status=model_recipe.get("status"),
        )

    target_id = str(inventory_target.get("target_id") or "")
    recipe_target_id = str(model_recipe.get("target_id") or "")
    family = str(inventory_target.get("model_family") or "").upper().replace("-", "_").replace(" ", "_")
    recipe_family = str(model_recipe.get("model_type") or "").upper().replace("-", "_").replace(" ", "_")
    if not target_id or target_id != recipe_target_id:
        return blocked(
            "TARGET_READINESS_SCOPE_MISMATCH",
            "The ModelRecipe must bind the exact selected Inventory target.",
            inventory_target_id=target_id or None, recipe_target_id=recipe_target_id or None,
        )
    if not family or family != recipe_family:
        return blocked(
            "TARGET_READINESS_MODEL_FAMILY_MISMATCH",
            "The planned model family must exactly match the immutable Inventory target family.",
            inventory_model_family=family or None, recipe_model_family=recipe_family or None,
        )

    inventory_status = str(inventory_target.get("status") or "").upper()
    if inventory_status == "READY":
        return {
            "status": "READY",
            "target": deepcopy(dict(inventory_target)),
            "runtime_readiness": {
                "schema_version": "1.0.0", "status": "INVENTORY_READY",
                "inventory_status": inventory_status, "inventory_sha256": inventory_sha256.lower(),
                "inventory_mutated": False, "user_answers_are_not_evidence": True,
                "user_answers_are_not_owner_approval": True,
            },
            "diagnostics": [],
        }
    if inventory_status not in {"MISSING_SOURCE_EVIDENCE", "MISSING_PARAMETERS"}:
        return blocked(
            "TARGET_READINESS_INVENTORY_STATUS_UNSUPPORTED",
            "Runtime decision resolution cannot override this Inventory status.",
            inventory_status=inventory_status,
        )

    reasons = inventory_target.get("blocking_reasons") or []
    if not isinstance(reasons, Sequence) or isinstance(reasons, (str, bytes)):
        return blocked("TARGET_READINESS_INVENTORY_BLOCKERS_INVALID", "Inventory blocker list is malformed.")
    owner_generation_decision = next((
        item for item in model_recipe.get("decision_records", [])
        if isinstance(item, Mapping)
        and item.get("subject") == "model_recipe.construction_mode"
    ), None)
    owner_approved_generation = bool(
        family == "FINITE_CLUSTER"
        and isinstance(owner_generation_decision, Mapping)
        and owner_generation_decision.get("status") == "APPROVED_BY_USER"
        and owner_generation_decision.get("selected_value") == "OWNER_APPROVED_BUILDER_GENERATION"
        and str(owner_generation_decision.get("target_id") or "") == target_id
        and str(owner_generation_decision.get("project_id") or "") == str(model_recipe.get("project_id") or "")
        and str(owner_generation_decision.get("project_run_id") or "") == str(model_recipe.get("project_run_id") or "")
        and str(owner_generation_decision.get("owner_identity") or "").strip()
        and str(owner_generation_decision.get("owner_authority") or "").strip()
        and str(owner_generation_decision.get("authorization_ref") or "").strip()
        and str(owner_generation_decision.get("rationale") or "").strip()
        and isinstance(owner_generation_decision.get("approval_ref"), Mapping)
        and owner_generation_decision["approval_ref"].get("object_type") == "LifecycleOwnerDecisionRecord"
        and str(owner_generation_decision["approval_ref"].get("object_id") or "").strip()
        and _sha(owner_generation_decision["approval_ref"].get("sha256"))
    )
    missing_claims = inventory_target.get("source_evidence_missing_claims") or []
    coordinate_only_missing_claims = bool(
        isinstance(missing_claims, list) and missing_claims
        and all(
            isinstance(item, Mapping)
            and any(
                token in str(item.get("field_path") or "").casefold()
                for token in (
                    "coordinates", "cartesian_coordinates", "atomic_positions",
                    "xyz_file", "structure_coordinates",
                )
            )
            for item in missing_claims
        )
    )
    reasons_set = {str(item) for item in reasons}
    owner_coordinate_override = bool(
        owner_approved_generation
        and coordinate_only_missing_claims
        and "SOURCE_EVIDENCE_MISSING" in reasons_set
        and isinstance(inventory_target.get("composition"), Mapping)
        and _same(inventory_target.get("composition"), model_recipe.get("composition"))
    )
    allowed_blockers = set(_ALLOWED_INVENTORY_BLOCKERS)
    if owner_coordinate_override:
        allowed_blockers.add("SOURCE_EVIDENCE_MISSING")
    unexpected = sorted(reasons_set - allowed_blockers)
    if unexpected:
        return blocked(
            "TARGET_READINESS_INVENTORY_HAS_NON_PARAMETER_BLOCKERS",
            "Scientific conflicts, identity gaps and capability failures remain blocking.",
            unexpected_blocking_reasons=unexpected,
        )

    steps = model_recipe.get("construction_steps")
    if not isinstance(steps, list) or len(steps) != 1 or not isinstance(steps[0], Mapping):
        return blocked("TARGET_READINESS_BUILDER_STEP_AMBIGUOUS", "Exactly one Builder construction step is required.")
    parameters = steps[0].get("parameters")
    source_rows = steps[0].get("parameter_sources")
    if not isinstance(parameters, Mapping) or not isinstance(source_rows, list):
        return blocked("TARGET_READINESS_PARAMETER_PROVENANCE_MISSING", "ModelRecipe parameter values and source rows are required.")

    refs = model_recipe.get("source_evidence_refs") or []
    evidence_by_id = {
        str(item.get("evidence_id")): item for item in refs
        if isinstance(item, Mapping) and item.get("evidence_id")
    } if isinstance(refs, list) else {}
    rows_by_parameter: dict[str, list[Mapping[str, Any]]] = {}
    for row in source_rows:
        if isinstance(row, Mapping) and row.get("parameter_path"):
            rows_by_parameter.setdefault(str(row["parameter_path"]), []).append(row)

    effective_parameters = deepcopy(dict(inventory_target.get("parameters") or {}))
    effective_sources: list[dict[str, Any]] = []
    for name, value in parameters.items():
        if value is None:
            continue
        rows = rows_by_parameter.get(str(name), [])
        valid_rows = [
            row for row in rows
            if _source_row_is_valid(model_recipe, str(name), value, row, evidence_by_id)
        ]
        old_value = effective_parameters.get(str(name))
        if old_value is not None and not _same(old_value, value):
            if not any(row.get("source_kind") == "APPROVED_DECISION" for row in valid_rows):
                return blocked(
                    "TARGET_READINESS_PARAMETER_CONFLICT",
                    "Only an exact formal approval may resolve a ModelRecipe/Inventory value conflict.",
                    parameter=str(name),
                )
        if rows and len(valid_rows) != len(rows):
            return blocked(
                "TARGET_READINESS_PARAMETER_SOURCE_INVALID",
                "A ModelRecipe source row failed value, scope or provenance validation.",
                parameter=str(name),
            )
        if not valid_rows and old_value is None:
            return blocked(
                "TARGET_READINESS_PARAMETER_SOURCE_MISSING",
                "A value absent from Inventory has no verified DecisionRecord, USER_ANSWER, EvidenceRef or operation default provenance.",
                parameter=str(name),
            )
        effective_parameters[str(name)] = deepcopy(value)
        effective_sources.extend(deepcopy(dict(row)) for row in valid_rows)

    required = tuple(_REQUIRED_PARAMETERS.get(family, ()))
    required_aliases = {"vacuum_angstrom": "vacuum_padding_per_side_angstrom"}
    missing = [
        str(item) for item in required
        if (
            item not in effective_parameters
            and required_aliases.get(str(item)) not in effective_parameters
        )
        or effective_parameters.get(
            str(item), effective_parameters.get(required_aliases.get(str(item), ""))
        ) is None
    ]
    inventory_missing = ((inventory_target.get("parameter_completeness") or {}).get("missing") or [])
    unresolved = [
        str(item) for item in inventory_missing
        if str(item).rsplit(".", 1)[-1] not in effective_parameters
        and str(item) not in {"composition / atom_count", "consistent atom_count/composition"}
    ]
    composition = inventory_target.get("composition")
    atom_count = inventory_target.get("atom_count")
    if not isinstance(composition, Mapping) or not composition or not isinstance(atom_count, int) or isinstance(atom_count, bool):
        unresolved.append("composition / atom_count")
    elif sum(
        count for count in composition.values()
        if isinstance(count, int) and not isinstance(count, bool)
    ) != atom_count:
        unresolved.append("consistent atom_count/composition")
    if missing or unresolved:
        return blocked(
            "TARGET_READINESS_PARAMETERS_INCOMPLETE",
            "The merged view did not resolve every required parameter and immutable target fact.",
            missing_parameters=sorted(set(missing)),
            unresolved_inventory_fields=sorted(set(unresolved)),
        )

    runtime_target = deepcopy(dict(inventory_target))
    runtime_target["parameters"] = effective_parameters
    runtime_readiness = {
        "schema_version": "1.0.0",
        "status": "READY_FROM_SCOPED_RUNTIME_INPUTS",
        "inventory_status": inventory_status,
        "inventory_sha256": inventory_sha256.lower(),
        "model_recipe_id": model_recipe.get("recipe_id"),
        "model_recipe_sha256": (model_recipe.get("planning_metadata") or {}).get("object_sha256"),
        "resolved_parameter_names": sorted(str(item) for item in parameters),
        "parameter_sources": effective_sources,
        "inventory_mutated": False,
        "source_evidence_status_preserved": True,
        "user_answers_are_not_evidence": True,
        "user_answers_are_not_owner_approval": True,
    }
    runtime_target["runtime_readiness"] = deepcopy(runtime_readiness)
    return {
        "status": "READY", "target": runtime_target,
        "runtime_readiness": runtime_readiness, "diagnostics": [],
        "no_builder_invoked": False, "no_artifact_registered": False,
    }
