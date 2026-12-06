"""Fail-closed execution of typed ModelRecipe construction-step DAGs.

The Planner owns the recipe and DAG semantics. This module owns execution-time
handoff, immutable step receipts, idempotency, output read-back and validation
gates. It deliberately accepts provider runners by injection so it never
imports an unreviewed provider implementation.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any


DAG_SCHEMA_VERSION = "1.1.0"
RECEIPT_SCHEMA_VERSION = "pipeline.construction_step_receipt/1.0.0"
MAX_STEPS = 32
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_SHA256 = re.compile(r"^[a-fA-F0-9]{64}$")
_APPROVED_STATES = {"APPROVED", "FROZEN", "SCIENTIFICALLY_APPROVED"}
_ERROR_STATUS = {
    "SOURCE_NOT_FOUND": "IMPLEMENTATION_GAP",
    "SOURCE_TRUNCATED": "IMPLEMENTATION_GAP",
    "NETWORK_BLOCKED": "IMPLEMENTATION_GAP",
    "FRAGMENT_GRAPH_UNRESOLVED": "IMPLEMENTATION_GAP",
    "ASSEMBLY_INPUT_INCOMPLETE": "IMPLEMENTATION_GAP",
    "TOPOLOGY_UNSUPPORTED": "TOOL_UNAVAILABLE",
    "PLACEMENT_COLLISION": "FAILED_VALIDATION",
    "SEARCH_BUDGET_EXHAUSTED": "FAILED_VALIDATION",
    "CALCULATOR_UNAVAILABLE": "TOOL_UNAVAILABLE",
    "CALCULATOR_OUT_OF_DOMAIN": "TOOL_UNAVAILABLE",
    "CANDIDATE_VALIDATION_FAILED": "FAILED_VALIDATION",
    "DECISION_REQUIRED": "DECISION_REQUIRED",
}


class ConstructionStepError(RuntimeError):
    """A provider/runtime error with a stable workflow failure code."""

    def __init__(self, code: str, message: str, *, status: str = "FAILED") -> None:
        super().__init__(message)
        self.code = str(code or "STEP_EXECUTION_FAILED")
        self.status = str(status or "FAILED")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("non-finite values are not valid in a construction-step receipt")
        return value
    if hasattr(value, "tolist"):
        return _jsonable(value.tolist())
    raise TypeError(f"unsupported receipt value: {type(value).__name__}")


def _safe_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_SAFE_ID.fullmatch(value)) and value not in {".", ".."}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write_immutable_json(path: Path, value: Mapping[str, Any]) -> str:
    """Atomically create a receipt; identical re-entry is harmless, mutation is not."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(_jsonable(value), ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    if path.exists():
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConstructionStepError("STALE_STEP_RECEIPT", f"Existing receipt is unreadable: {path}") from exc
        if canonical_sha256(current) != canonical_sha256(value):
            raise ConstructionStepError("STALE_STEP_RECEIPT", f"Refusing to overwrite a different receipt: {path}")
        return digest
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(payload, encoding="utf-8")
    try:
        temporary.replace(path)
    except OSError:
        if path.exists():
            temporary.unlink(missing_ok=True)
            current = json.loads(path.read_text(encoding="utf-8"))
            if canonical_sha256(current) == canonical_sha256(value):
                return sha256_file(path)
        raise
    return digest


def _contained_file(root: Path, raw_path: Any, *, label: str) -> Path:
    if not isinstance(raw_path, (str, Path)) or not str(raw_path).strip():
        raise ConstructionStepError("STEP_OUTPUT_MISSING", f"{label} has no file path.")
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise ConstructionStepError("STEP_OUTPUT_PATH_ESCAPE", f"{label} resolves outside its attempt directory.") from exc
    if not resolved.is_file():
        raise ConstructionStepError("STEP_OUTPUT_MISSING", f"{label} is not a readable file: {resolved}")
    return resolved


def _topological_order(steps: Sequence[Mapping[str, Any]]) -> list[str]:
    if not isinstance(steps, Sequence) or isinstance(steps, (str, bytes)) or not steps:
        raise ConstructionStepError("CONSTRUCTION_STEPS_MISSING", "ModelRecipe requires non-empty construction_steps.")
    if len(steps) > MAX_STEPS:
        raise ConstructionStepError("CONSTRUCTION_STEP_LIMIT", f"At most {MAX_STEPS} construction steps are accepted.")
    by_id: dict[str, Mapping[str, Any]] = {}
    indegree: dict[str, int] = {}
    children: dict[str, list[str]] = defaultdict(list)
    for step in steps:
        if not isinstance(step, Mapping):
            raise ConstructionStepError("INVALID_STEP", "Each construction step must be an object.")
        step_id = step.get("step_id")
        if not _safe_id(step_id) or step_id in by_id:
            raise ConstructionStepError("INVALID_STEP_ID", f"Missing, unsafe or duplicate step_id: {step_id!r}")
        by_id[step_id] = step
        indegree[step_id] = 0
    for step_id, step in by_id.items():
        dependencies = step.get("depends_on", [])
        if not isinstance(dependencies, list) or any(not isinstance(item, str) for item in dependencies):
            raise ConstructionStepError("INVALID_STEP_DEPENDENCIES", f"{step_id}.depends_on must be a list of step IDs.")
        if len(dependencies) != len(set(dependencies)):
            raise ConstructionStepError("INVALID_STEP_DEPENDENCIES", f"{step_id}.depends_on contains duplicates.")
        for dependency in dependencies:
            if dependency not in by_id or dependency == step_id:
                raise ConstructionStepError("DANGLING_STEP_DEPENDENCY", f"{step_id} has invalid dependency {dependency!r}.")
            indegree[step_id] += 1
            children[dependency].append(step_id)
    ready = sorted(step_id for step_id, degree in indegree.items() if degree == 0)
    ordered: list[str] = []
    while ready:
        current = ready.pop(0)
        ordered.append(current)
        for child in sorted(children[current]):
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
                ready.sort()
    if len(ordered) != len(by_id):
        cycle = sorted(step_id for step_id, degree in indegree.items() if degree > 0)
        raise ConstructionStepError("CONSTRUCTION_STEP_CYCLE", "Construction-step dependency cycle: " + ", ".join(cycle))
    return ordered


def _valid_evidence_refs(recipe: Mapping[str, Any]) -> bool:
    refs = recipe.get("source_evidence_refs")
    if not isinstance(refs, list) or not refs:
        return False
    for ref in refs:
        if not isinstance(ref, Mapping):
            return False
        if not isinstance(ref.get("evidence_id"), str) or not ref["evidence_id"].strip():
            return False
        if not isinstance(ref.get("source_sha256"), str) or not _SHA256.fullmatch(ref["source_sha256"]):
            return False
        locator = ref.get("locator")
        if not isinstance(locator, Mapping) or not locator.get("kind") or not locator.get("value"):
            return False
    return True


def _readiness_gate(recipe: Mapping[str, Any]) -> None:
    if recipe.get("schema_version") != DAG_SCHEMA_VERSION:
        raise ConstructionStepError(
            "MODEL_RECIPE_DAG_VERSION_UNSUPPORTED",
            f"This executor accepts ModelRecipe DAG version {DAG_SCHEMA_VERSION!r} only.",
            status="BLOCKED",
        )
    if recipe.get("status") != "READY_FOR_REVIEW":
        raise ConstructionStepError(
            "RECIPE_NOT_EXECUTABLE",
            f"ModelRecipe status {recipe.get('status')!r} is not executable.",
            status="BLOCKED",
        )
    if recipe.get("evidence_gaps"):
        raise ConstructionStepError("SOURCE_NOT_FOUND", "ModelRecipe still contains unresolved evidence gaps.", status="BLOCKED")
    if not _valid_evidence_refs(recipe):
        raise ConstructionStepError(
            "SOURCE_NOT_FOUND",
            "A fragment-first execution requires validated source EvidenceRefs with immutable SHA-256 and locators.",
            status="BLOCKED",
        )
    decisions = recipe.get("decision_records") or []
    if not isinstance(decisions, list):
        raise ConstructionStepError("DECISION_REQUIRED", "decision_records must be a list.", status="BLOCKED")
    pending = []
    for record in decisions:
        if not isinstance(record, Mapping):
            raise ConstructionStepError("DECISION_REQUIRED", "A DecisionRecord is malformed.", status="BLOCKED")
        state = str(record.get("status") or record.get("decision_status") or "").upper()
        if state not in {"APPROVED", "APPROVED_BY_USER", "USER_APPROVED", "RESOLVED", "ACCEPTED"}:
            pending.append(str(record.get("decision_id") or record.get("subject") or "unspecified"))
    if pending:
        raise ConstructionStepError(
            "DECISION_REQUIRED",
            "Scientific alternatives remain unresolved: " + ", ".join(pending),
            status="BLOCKED",
        )
    if str(recipe.get("model_type") or "").upper() == "COORDINATION_COMPLEX":
        if not isinstance(recipe.get("topology"), Mapping):
            raise ConstructionStepError(
                "DECISION_REQUIRED",
                "A coordination-complex route requires an explicit, evidence-backed topology; formula-only topology inference is prohibited.",
                status="BLOCKED",
            )


def _catalogue_index(operation_descriptors: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    index: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    if not isinstance(operation_descriptors, Sequence) or isinstance(operation_descriptors, (str, bytes)):
        raise ConstructionStepError("OPERATION_CATALOG_INVALID", "Operation descriptors must be a sequence.")
    for descriptor in operation_descriptors:
        if isinstance(descriptor, Mapping) and isinstance(descriptor.get("operation_id"), str):
            index[descriptor["operation_id"]].append(descriptor)
    return index


def _step_descriptor(step: Mapping[str, Any], catalogue: Mapping[str, list[Mapping[str, Any]]]) -> Mapping[str, Any]:
    operation_id = step.get("operation_id")
    ref = step.get("capability_ref")
    if not isinstance(operation_id, str) or not isinstance(ref, Mapping):
        raise ConstructionStepError("OPERATION_DESCRIPTOR_MISSING", f"{step.get('step_id')}: operation_id/capability_ref is missing.")
    matches = [
        item for item in catalogue.get(operation_id, [])
        if item.get("capability_id") == ref.get("capability_id")
        and item.get("capability_version") == ref.get("capability_version")
        and item.get("operation_id") == ref.get("operation_id")
        and item.get("operation_version") == ref.get("operation_version")
        and item.get("provider_id") == ref.get("provider_id")
    ]
    if len(matches) != 1:
        code = "OPERATION_DESCRIPTOR_AMBIGUOUS" if len(matches) > 1 else "OPERATION_DESCRIPTOR_MISSING"
        raise ConstructionStepError(code, f"{step['step_id']}: exact capability/operation/provider identity did not resolve once.")
    return matches[0]


def _positive_limit(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)) and value > 0


def _descriptor_verified_scope_matches(descriptor: Mapping[str, Any], recipe: Mapping[str, Any]) -> bool:
    """Accept VERIFIED_FOR_SCOPE only against a published, verifiable scope.

    Providers may publish either exact scope rows (composition/geometry/constructor)
    or a complete generic scope domain. A generic claim is accepted only when every
    scope axis is independently VERIFIED and the exact request stays inside the
    declared domain. An absent or malformed declaration is never treated as a scope.
    """
    target = recipe.get("target_definition")
    composition = recipe.get("composition")
    if not isinstance(target, Mapping) or not isinstance(composition, Mapping) or not composition:
        return False
    geometry = target.get("geometry_type")
    constructor = target.get("constructor")
    if (
        not isinstance(geometry, str) or not geometry.strip()
        or not isinstance(constructor, str) or not constructor.strip()
    ):
        return False
    scopes = descriptor.get("verified_scopes")
    if isinstance(scopes, list):
        for scope in scopes:
            if not isinstance(scope, Mapping):
                continue
            if (
                scope.get("composition") == dict(composition)
                and scope.get("geometry") == geometry
                and scope.get("constructor") == constructor
                and set(composition) == {str(scope.get("element") or "")}
            ):
                return True
        return False
    if scopes is not None:
        return False
    # Generic published domain: no per-composition rows, so the provider must
    # declare every scope axis explicitly as VERIFIED and pin its implementation.
    supported = descriptor.get("supported_elements")
    if (
        not isinstance(supported, Mapping) or supported.get("status") != "VERIFIED"
        or not isinstance(supported.get("elements"), list) or not supported["elements"]
        or not set(composition).issubset(set(supported["elements"]))
    ):
        return False
    families = descriptor.get("model_families")
    geometry_types = descriptor.get("geometry_types")
    platforms = descriptor.get("platforms")
    return (
        isinstance(families, list) and recipe.get("model_type") in families
        and isinstance(geometry_types, list) and geometry in geometry_types
        and descriptor.get("geometry_applicability_status") == "VERIFIED"
        and descriptor.get("platform_applicability_status") == "VERIFIED"
        and isinstance(platforms, list) and bool(platforms)
    )


def _valid_approved_owner_decisions(recipe: Mapping[str, Any], step: Mapping[str, Any]) -> bool:
    """Require same-Run, SHA-pinned Owner DecisionRecords for approved step parameters."""
    sources = step.get("parameter_sources")
    if not isinstance(sources, list):
        return False
    decision_ids = [
        str(row.get("decision_id"))
        for row in sources
        if isinstance(row, Mapping)
        and row.get("source_kind") == "APPROVED_DECISION"
        and str(row.get("decision_id") or "").strip()
    ]
    if not decision_ids:
        return False
    records = recipe.get("decision_records")
    if not isinstance(records, list) or not records:
        return False
    recipe_refs = {
        str(ref.get("evidence_id")): dict(ref)
        for ref in (recipe.get("source_evidence_refs") or [])
        if isinstance(ref, Mapping) and str(ref.get("evidence_id") or "").strip()
    }
    for decision_id in decision_ids:
        matches = [
            row for row in records
            if isinstance(row, Mapping) and str(row.get("decision_id")) == decision_id
        ]
        if len(matches) != 1:
            return False
        record = matches[0]
        if str(record.get("status")) not in {"APPROVED", "APPROVED_BY_USER", "USER_APPROVED"}:
            return False
        if any(not str(record.get(key) or "").strip() for key in ("project_id", "project_run_id", "target_id", "owner_identity")):
            return False
        if record.get("owner_authority") not in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}:
            return False
        if record.get("requires_user_approval") is not False:
            return False
        approval_ref = record.get("approval_ref")
        approval_object_id = (
            str(approval_ref.get("object_id") or "").strip()
            if isinstance(approval_ref, Mapping) else ""
        )
        approval_sha256 = (
            str(approval_ref.get("sha256") or "").lower()
            if isinstance(approval_ref, Mapping) else ""
        )
        recorded_object_id = record.get("decision_record_id")
        if (
            not isinstance(approval_ref, Mapping)
            or approval_ref.get("object_type") != "LifecycleOwnerDecisionRecord"
            or not approval_object_id
            or (
                recorded_object_id is not None
                and str(recorded_object_id).strip() != approval_object_id
            )
            or not _SHA256.fullmatch(approval_sha256)
        ):
            return False
        # The semantic decision_id identifies the record in the Resolver;
        # approval_ref.object_id identifies the immutable Lifecycle object.
        # They are separate identities and must not be compared for equality.
        declared_source_refs = [
            row.get("source_refs")
            for row in sources
            if isinstance(row, Mapping)
            and row.get("source_kind") == "APPROVED_DECISION"
            and str(row.get("decision_id") or "") == decision_id
        ]
        if len(declared_source_refs) != 1:
            return False
        source_refs = declared_source_refs[0]
        if (
            not isinstance(source_refs, list)
            or len(source_refs) != 1
            or not isinstance(source_refs[0], Mapping)
            or source_refs[0].get("object_type") != approval_ref.get("object_type")
            or source_refs[0].get("object_id") != approval_object_id
            or source_refs[0].get("schema_version") != approval_ref.get("schema_version")
            or str(source_refs[0].get("sha256") or "").lower() != approval_sha256
        ):
            return False
        decision_refs = record.get("source_evidence_refs")
        if not isinstance(decision_refs, list) or not decision_refs:
            return False
        for ref in decision_refs:
            if (
                not isinstance(ref, Mapping)
                or recipe_refs.get(str(ref.get("evidence_id"))) != dict(ref)
            ):
                return False
    return True


def _descriptor_blockers(
    descriptor: Mapping[str, Any],
    step: Mapping[str, Any],
    recipe: Mapping[str, Any],
    *,
    platform: str,
) -> list[str]:
    blockers: list[str] = []
    verified_scope = _descriptor_verified_scope_matches(descriptor, recipe)
    integration_status = descriptor.get("integration_status")
    if integration_status not in {"INTEGRATED", "VERIFIED"} and not (
        integration_status == "VERIFIED_FOR_SCOPE" and verified_scope
    ):
        blockers.append("provider integration is not verified for the exact requested scope")
    execution_status = descriptor.get("execution_status")
    if execution_status != "VERIFIED" and not (
        execution_status == "AVAILABLE" and verified_scope
    ):
        blockers.append("provider execution status is not VERIFIED for the exact requested scope")
    applicability_status = descriptor.get("applicability_status")
    if applicability_status != "VERIFIED" and not (
        applicability_status == "VERIFIED_FOR_SCOPE" and verified_scope
    ):
        blockers.append("scientific/model-family applicability is not verified for the exact requested scope")
    if descriptor.get("license_status") != "VERIFIED":
        blockers.append("provider license is not verified")
    source_evidence_status = descriptor.get("source_evidence_status")
    if source_evidence_status not in {"VERIFIED", "PINNED"} and not (
        source_evidence_status == "RUNTIME_TYPED_EVIDENCE_REFS_REQUIRED"
        and _valid_evidence_refs(recipe)
    ) and not (
        # Stronger generic lineage claim: same-Run typed EvidenceRefs plus an
        # exact, SHA-pinned Owner DecisionRecord for every approved parameter.
        source_evidence_status == "SAME_RUN_EVIDENCE_AND_OWNER_SELECTION_REQUIRED"
        and _valid_evidence_refs(recipe)
        and _valid_approved_owner_decisions(recipe, step)
    ):
        blockers.append("provider source evidence is not pinned or supplied as validated runtime EvidenceRefs")
    if descriptor.get("platform_applicability_status") != "VERIFIED":
        blockers.append("platform applicability is not verified")
    platforms = descriptor.get("platforms")
    if not isinstance(platforms, list) or platform not in platforms:
        blockers.append(f"platform {platform!r} is not explicitly supported")
    families = descriptor.get("model_families")
    if not isinstance(families, list) or str(recipe.get("model_type")) not in families:
        blockers.append("requested model family is not declared")
    if descriptor.get("geometry_applicability_status") != "VERIFIED":
        blockers.append("geometry applicability is not verified")
    target = recipe.get("target_definition") or {}
    geometry = target.get("geometry_type") if isinstance(target, Mapping) else None
    geometry_types = descriptor.get("geometry_types")
    if geometry and (not isinstance(geometry_types, list) or geometry not in geometry_types):
        blockers.append(f"geometry type {geometry!r} is not declared")
    supported = descriptor.get("supported_elements")
    composition = recipe.get("composition")
    requested_elements = set(composition) if isinstance(composition, Mapping) else set()
    if not isinstance(supported, Mapping) or supported.get("status") != "VERIFIED":
        blockers.append("element coverage is not verified")
    elif (
        requested_elements
        and "*" not in set(supported.get("elements") or [])
        and not requested_elements.issubset(set(supported.get("elements") or []))
    ):
        blockers.append("one or more requested elements are outside the verified provider domain")
    dependencies = descriptor.get("dependencies")
    if not isinstance(dependencies, list) or any(
        not isinstance(item, Mapping) or item.get("status") != "VERIFIED" for item in dependencies
    ):
        blockers.append("one or more runtime dependencies are not verified")
    required_limits = descriptor.get("required_limit_fields")
    limits = descriptor.get("limits")
    parameters = step.get("parameters") or {}
    if (
        not isinstance(required_limits, list)
        or not isinstance(limits, Mapping)
        or any(not _positive_limit(limits.get(name)) for name in required_limits)
    ):
        blockers.append("bounded execution limits are absent or invalid")
    elif not isinstance(parameters, Mapping) or any(
        not _positive_limit(parameters.get(name))
        or float(parameters.get(name)) > float(limits[name])
        for name in required_limits
    ):
        blockers.append("step parameters do not declare positive limits within the provider's verified budget")
    output_contract = descriptor.get("output_contract")
    declared_outputs = {item.get("output_name"): item for item in output_contract if isinstance(item, Mapping)} if isinstance(output_contract, list) else {}
    output_bindings = step.get("output_bindings")
    if not isinstance(output_bindings, list) or not output_bindings:
        blockers.append("typed output bindings are missing")
    else:
        for binding in output_bindings:
            if not isinstance(binding, Mapping):
                blockers.append("an output binding is malformed")
                continue
            declared = declared_outputs.get(binding.get("output_name"))
            if not isinstance(declared, Mapping):
                blockers.append(f"output {binding.get('output_name')!r} is not declared by the provider")
                continue
            for key in ("data_type", "format_id", "schema_version", "validator_operation_id"):
                if declared.get(key) != binding.get(key):
                    blockers.append(f"output {binding.get('output_name')!r} mismatches descriptor field {key}")
            if declared.get("validator_status") != "VERIFIED":
                blockers.append(f"independent validator {declared.get('validator_operation_id')!r} is not verified")
    input_contract = descriptor.get("input_contract")
    if not isinstance(input_contract, list):
        blockers.append("provider input contract is missing")
    else:
        declared_inputs = {item.get("input_name"): item for item in input_contract if isinstance(item, Mapping)}
        bindings = step.get("input_bindings")
        if not isinstance(bindings, list):
            blockers.append("typed input bindings are missing")
        else:
            for binding in bindings:
                if not isinstance(binding, Mapping):
                    blockers.append("an input binding is malformed")
                    continue
                declared = declared_inputs.get(binding.get("input_name"))
                if not isinstance(declared, Mapping):
                    blockers.append(f"input {binding.get('input_name')!r} is not declared by the provider")
                    continue
                accepted = declared.get("accepted_data_types") or [declared.get("data_type")]
                if binding.get("data_type") not in accepted:
                    blockers.append(f"input {binding.get('input_name')!r} has an incompatible data_type")
    return blockers


def _validate_calculator(
    step: Mapping[str, Any],
    descriptor: Mapping[str, Any],
    recipe: Mapping[str, Any],
    calculator_binding: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Require a caller-owned force-capable Calculator and pinned provenance."""
    if descriptor.get("requires_calculator_forces") is not True:
        return None
    parameters = step.get("parameters") or {}
    assessment = parameters.get("calculator_assessment") if isinstance(parameters, Mapping) else None
    if not isinstance(assessment, Mapping) or not assessment.get("calculator_id"):
        raise ConstructionStepError("CALCULATOR_UNAVAILABLE", f"{step['step_id']}: no explicit calculator assessment was supplied.", status="BLOCKED")
    if not isinstance(calculator_binding, Mapping) or calculator_binding.get("calculator") is None:
        raise ConstructionStepError("CALCULATOR_UNAVAILABLE", f"{step['step_id']}: caller must supply an in-domain Calculator instance separately from the Recipe.", status="BLOCKED")
    calculator_object = calculator_binding.get("calculator")
    try:
        implemented = set(getattr(calculator_object, "implemented_properties", ()) or ())
    except TypeError:
        implemented = set()
    force_capable = "forces" in implemented
    if not force_capable or not callable(getattr(calculator_object, "calculate", None)):
        raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: supplied Calculator does not expose a force-capable ASE calculation contract.", status="BLOCKED")
    if assessment.get("status") != "VERIFIED" or assessment.get("domain_status") != "VERIFIED":
        raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: calculator scope is not verified.", status="BLOCKED")
    if assessment.get("force_support") is not True:
        raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: global/local search requires verified forces.", status="BLOCKED")
    composition = recipe.get("composition")
    requested_elements = set(composition) if isinstance(composition, Mapping) else set()
    elements = assessment.get("supported_elements")
    if not isinstance(elements, list) or not requested_elements.issubset(set(elements)):
        raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: calculator element coverage is not verified.", status="BLOCKED")
    families = assessment.get("supported_model_families")
    if not isinstance(families, list) or recipe.get("model_type") not in families:
        raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: calculator model-family domain is not verified.", status="BLOCKED")
    state = recipe.get("electronic_state")
    if not isinstance(state, Mapping):
        raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: explicit charge/spin context is missing.", status="BLOCKED")
    charge, multiplicity = state.get("charge"), state.get("multiplicity")
    if isinstance(charge, bool) or not isinstance(charge, int) or isinstance(multiplicity, bool) or not isinstance(multiplicity, int):
        raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: explicit integer charge and multiplicity are required.", status="BLOCKED")
    if charge not in (assessment.get("supported_charges") or []) or multiplicity not in (assessment.get("supported_multiplicities") or []):
        raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: calculator charge/spin handling is not verified.", status="BLOCKED")
    method = assessment.get("method_fingerprint")
    if not isinstance(method, Mapping) or not method:
        raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: calculator method fingerprint is missing.", status="BLOCKED")
    method_sha = canonical_sha256(method)
    scope_sha = assessment.get("scope_evidence_sha256")
    reference_sha = assessment.get("reference_comparison_sha256")
    for label, digest in (("scope", scope_sha), ("reference", reference_sha)):
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: pinned calculator {label} fingerprint is invalid.", status="BLOCKED")
    if assessment.get("reference_comparison_status") != "PASSED":
        raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: representative reference comparison has not passed.", status="BLOCKED")
    expected = {"calculator_id": str(assessment["calculator_id"]),
                "method_fingerprint_sha256": method_sha,
                "scope_fingerprint_sha256": scope_sha,
                "reference_fingerprint_sha256": reference_sha}
    for field, value in expected.items():
        if calculator_binding.get(field) != value:
            raise ConstructionStepError("CALCULATOR_OUT_OF_DOMAIN", f"{step['step_id']}: Calculator {field} does not match the pinned Recipe assessment.", status="BLOCKED")
    return {**expected, "force_support": True}


def _validate_step_output_ref(
    ref: str,
    outputs_by_ref: Mapping[str, Mapping[str, Any]],
    *,
    expected_project_run_id: str | None = None,
) -> Mapping[str, Any]:
    if not isinstance(ref, str) or "." not in ref:
        raise ConstructionStepError("INPUT_BINDING_MISSING", f"Invalid STEP_OUTPUT reference: {ref!r}.")
    output = outputs_by_ref.get(ref)
    if not isinstance(output, Mapping):
        raise ConstructionStepError("INPUT_BINDING_MISSING", f"STEP_OUTPUT {ref!r} has not been produced.")
    if expected_project_run_id is not None and output.get("project_run_id") != expected_project_run_id:
        raise ConstructionStepError("CROSS_RUN_ARTIFACT_BLOCKED", f"STEP_OUTPUT {ref!r} belongs to another Project Run.", status="BLOCKED")
    path = Path(str(output.get("path") or ""))
    if not path.is_file() or sha256_file(path) != output.get("sha256"):
        raise ConstructionStepError("STALE_STEP_OUTPUT_SHA", f"STEP_OUTPUT {ref!r} no longer matches its receipt SHA.")
    return output


def _resolve_inputs(
    step: Mapping[str, Any],
    outputs_by_ref: Mapping[str, Mapping[str, Any]],
    external_inputs: Mapping[str, Mapping[str, Any]],
    *,
    attempt_root: Path | None = None,
    expected_project_run_id: str | None = None,
) -> dict[str, dict[str, Any]]:
    resolved: dict[str, dict[str, Any]] = {}
    for binding in step.get("input_bindings") or []:
        if not isinstance(binding, Mapping):
            raise ConstructionStepError("INPUT_BINDING_MISSING", f"{step['step_id']}: malformed input binding.")
        name = binding.get("input_name")
        source_kind = binding.get("source_kind")
        source_ref = binding.get("source_ref")
        if not isinstance(name, str) or not name:
            raise ConstructionStepError("INPUT_BINDING_MISSING", f"{step['step_id']}: input_name is missing.")
        if source_kind == "STEP_OUTPUT":
            parts = str(source_ref or "").rsplit(".", 1)
            if len(parts) != 2 or parts[0] not in set(step.get("depends_on") or []):
                raise ConstructionStepError("INPUT_BINDING_MISSING", f"{step['step_id']}: STEP_OUTPUT must reference a declared dependency.")
            value = dict(_validate_step_output_ref(str(source_ref), outputs_by_ref, expected_project_run_id=expected_project_run_id))
        elif source_kind in {"DATA_ANALYSIS_ARTIFACT", "MANIFEST_EVIDENCE"}:
            value = external_inputs.get(str(source_ref))
            if not isinstance(value, Mapping) or value.get("verified") is not True:
                code = "SOURCE_NOT_FOUND" if source_kind == "DATA_ANALYSIS_ARTIFACT" else "SOURCE_NOT_FOUND"
                raise ConstructionStepError(code, f"{step['step_id']}: input source {source_ref!r} is not resolved and verified.", status="BLOCKED")
            value = dict(value)
            if source_kind == "DATA_ANALYSIS_ARTIFACT":
                if (not expected_project_run_id or not value.get("artifact_id")
                        or value.get("project_run_id") != expected_project_run_id):
                    raise ConstructionStepError("CROSS_RUN_ARTIFACT_BLOCKED", f"{step['step_id']}: Data_analysis Artifact {source_ref!r} is not owned by this Project Run.", status="BLOCKED")
            if not isinstance(value.get("sha256"), str) or not _SHA256.fullmatch(value["sha256"]):
                raise ConstructionStepError("SOURCE_TRUNCATED", f"{step['step_id']}: source {source_ref!r} has no valid SHA-256.", status="BLOCKED")
            if value.get("path"):
                source_path = Path(str(value["path"])).expanduser().resolve()
                if not source_path.is_file() or sha256_file(source_path) != value["sha256"]:
                    raise ConstructionStepError("SOURCE_TRUNCATED", f"{step['step_id']}: resolved source bytes do not match the declared SHA-256.", status="BLOCKED")
                value["path"] = str(source_path)
        else:
            raise ConstructionStepError("INPUT_BINDING_MISSING", f"{step['step_id']}: unsupported source_kind {source_kind!r}.")
        if value.get("data_type") != binding.get("data_type"):
            raise ConstructionStepError("INPUT_TYPE_MISMATCH", f"{step['step_id']}: input {name!r} data_type mismatch.")
        if binding.get("expected_format_id") and value.get("format_id") != binding["expected_format_id"]:
            raise ConstructionStepError("INPUT_FORMAT_MISMATCH", f"{step['step_id']}: input {name!r} format_id mismatch.")
        if binding.get("expected_schema_version") and value.get("schema_version") != binding["expected_schema_version"]:
            raise ConstructionStepError("INPUT_SCHEMA_MISMATCH", f"{step['step_id']}: input {name!r} schema_version mismatch.")
        if binding.get("expected_sha256") and value.get("sha256") != binding["expected_sha256"]:
            raise ConstructionStepError("STALE_STEP_OUTPUT_SHA", f"{step['step_id']}: input {name!r} SHA-256 differs from the planned SHA.")
        if name in resolved:
            previous = resolved[name]
            if not isinstance(previous, list):
                previous = [previous]
            previous.append(value)
            resolved[name] = previous
        else:
            resolved[name] = value
    return resolved


def _validate_fragment_provenance(provenance: Mapping[str, Any], required: Sequence[str], step_id: str) -> None:
    requires_fragment_map = any(
        key in required for key in ("source_atom_ids", "fragment_atom_ids", "source_to_fragment_atom_id_map")
    )
    if requires_fragment_map:
        source_ids = provenance.get("source_atom_ids")
        fragment_ids = provenance.get("fragment_atom_ids")
        atom_map = provenance.get("source_to_fragment_atom_id_map")
        if not isinstance(source_ids, list) or not source_ids or len(source_ids) != len(set(source_ids)):
            raise ConstructionStepError("FRAGMENT_GRAPH_UNRESOLVED", f"{step_id}: source atom IDs are missing or duplicated.")
        if not isinstance(fragment_ids, list) or not fragment_ids or len(fragment_ids) != len(set(fragment_ids)):
            raise ConstructionStepError("FRAGMENT_GRAPH_UNRESOLVED", f"{step_id}: fragment atom IDs are missing or duplicated.")
        if not isinstance(atom_map, Mapping) or set(atom_map) != set(source_ids):
            raise ConstructionStepError("FRAGMENT_GRAPH_UNRESOLVED", f"{step_id}: source-to-fragment atom map does not cover every source atom.")
        if set(atom_map.values()) != set(fragment_ids) or len(set(atom_map.values())) != len(atom_map):
            raise ConstructionStepError("FRAGMENT_GRAPH_UNRESOLVED", f"{step_id}: fragment atom map loses or duplicates an atom.")
    if "donor_atom_ids" in required:
        donors = provenance.get("donor_atom_ids")
        if not isinstance(donors, list) or not donors or any(not isinstance(item, str) or not item for item in donors):
            raise ConstructionStepError("FRAGMENT_GRAPH_UNRESOLVED", f"{step_id}: explicit donor atom IDs are missing.")


def _calculator_convergence_gate(output: Mapping[str, Any], descriptor: Mapping[str, Any], step_id: str) -> None:
    if descriptor.get("requires_convergence") is not True:
        return
    metrics = output.get("metrics")
    if not isinstance(metrics, Mapping) or metrics.get("converged") is not True:
        raise ConstructionStepError("CANDIDATE_VALIDATION_FAILED", f"{step_id}: optimizer/search did not report convergence.")


def _verify_cached_receipt(receipt: Mapping[str, Any], output_root: Path) -> list[dict[str, Any]]:
    if receipt.get("status") != "SUCCEEDED":
        return []
    verified: list[dict[str, Any]] = []
    for output in receipt.get("outputs") or []:
        if not isinstance(output, Mapping):
            raise ConstructionStepError("STALE_STEP_OUTPUT_SHA", "Cached step receipt has a malformed output record.")
        try:
            path = _contained_file(output_root, output.get("path"), label="cached step output")
        except ConstructionStepError as exc:
            raise ConstructionStepError("STALE_STEP_OUTPUT_SHA", f"Cached output is missing or unsafe: {output.get('path')}") from exc
        if sha256_file(path) != output.get("sha256"):
            raise ConstructionStepError("STALE_STEP_OUTPUT_SHA", f"Cached output SHA mismatch: {path}")
        verified.append(dict(output))
    return verified


def _step_parameter_sources(step: Mapping[str, Any]) -> Any:
    sources = step.get("parameter_sources") or []
    if step.get("parameters") and not sources:
        raise ConstructionStepError(
            "PARAMETER_PROVENANCE_MISSING",
            f"{step['step_id']}: non-empty parameters require evidence/policy/DecisionRecord source references.",
        )
    return sources


def _idempotency_key(recipe_sha: str, step: Mapping[str, Any], inputs: Mapping[str, Any], calculator_provenance: Mapping[str, Any] | None = None) -> str:
    def identity(value: Any) -> dict[str, Any]:
        if isinstance(value, list):
            return {"items": [identity(item) for item in value]}
        if not isinstance(value, Mapping):
            return {"invalid_type": type(value).__name__}
        return {
            "output_id": value.get("output_id") or value.get("artifact_id") or value.get("evidence_id"),
            "sha256": value.get("sha256"),
        }
    input_identity = {
        name: identity(value)
        for name, value in sorted(inputs.items())
    }
    return canonical_sha256({
        "recipe_sha256": recipe_sha,
        "step": step,
        "inputs": input_identity,
        "parameters_sha256": canonical_sha256(step.get("parameters") or {}),
        "calculator_provenance": _jsonable(calculator_provenance) if calculator_provenance else None,
    })


_CANDIDATE_VALIDATOR_IDS = {"validate_candidate_geometry", "validate_candidate_topology"}


def _candidate_validation_report(
    report: Mapping[str, Any], attempt_root: Path,
) -> tuple[str, str, str, dict[str, Any]] | None:
    """Re-open and preserve a #169 Geometry/Topology report without rewriting it.

    The returned report mapping is the exact validator result (including the
    report file path/hash added by the validator). The separately derived
    structure SHA is used only as the candidate-attachment key.
    """
    validator_id = report.get("validator_id")
    if validator_id not in _CANDIDATE_VALIDATOR_IDS:
        return None
    if report.get("status") != "PASS" or report.get("operation_id") != validator_id:
        raise ConstructionStepError(
            "CANDIDATE_VALIDATION_FAILED",
            f"Independent candidate validator {validator_id!r} did not return its own PASS report.",
        )
    candidate_id = report.get("candidate_id")
    report_path_value = report.get("report_path")
    report_file_sha = report.get("report_file_sha256")
    report_id = report.get("report_id")
    report_content_sha = report.get("output_report_sha256")
    output_hashes = report.get("output_sha256s")
    structure_sha = output_hashes.get("builder_structure") if isinstance(output_hashes, Mapping) else None
    required_text = {
        "candidate_id": candidate_id,
        "report_path": report_path_value,
        "report_id": report_id,
    }
    if any(not isinstance(value, str) or not value.strip() for value in required_text.values()):
        raise ConstructionStepError(
            "INDEPENDENT_VALIDATION_RECEIPT_INVALID",
            f"{validator_id}: immutable report receipt identity/path fields are incomplete.",
        )
    for label, digest in (("report_file_sha256", report_file_sha),
                          ("output_report_sha256", report_content_sha),
                          ("output_sha256s.builder_structure", structure_sha)):
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise ConstructionStepError(
                "INDEPENDENT_VALIDATION_RECEIPT_INVALID",
                f"{validator_id}: {label} is missing or is not a SHA-256 digest.",
            )
    report_path = _contained_file(attempt_root, report_path_value, label=f"{validator_id} report")
    raw = report_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != report_file_sha:
        raise ConstructionStepError(
            "INDEPENDENT_VALIDATION_REPORT_SHA_MISMATCH",
            f"{validator_id}: persisted report file bytes do not match report_file_sha256.",
        )
    try:
        persisted = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConstructionStepError(
            "INDEPENDENT_VALIDATION_REPORT_INVALID",
            f"{validator_id}: persisted report is not UTF-8 JSON.",
        ) from exc
    if not isinstance(persisted, Mapping):
        raise ConstructionStepError("INDEPENDENT_VALIDATION_REPORT_INVALID", f"{validator_id}: report root is not an object.")
    persisted_body = dict(persisted)
    persisted_digest = persisted_body.pop("output_report_sha256", None)
    if persisted_digest != report_content_sha or canonical_sha256(persisted_body) != report_content_sha:
        raise ConstructionStepError(
            "INDEPENDENT_VALIDATION_REPORT_CONTENT_SHA_MISMATCH",
            f"{validator_id}: report content SHA-256 does not match the persisted report body.",
        )
    for key in ("validator_id", "status", "report_id", "candidate_id", "output_sha256s"):
        if persisted.get(key) != report.get(key):
            raise ConstructionStepError(
                "INDEPENDENT_VALIDATION_REPORT_CHANGED",
                f"{validator_id}: returned report metadata differs from the immutable persisted report ({key}).",
            )
    if not isinstance(report.get("input_ids"), Mapping):
        raise ConstructionStepError("INDEPENDENT_VALIDATION_RECEIPT_INVALID", f"{validator_id}: input_ids are missing.")
    source_ids = report["input_ids"].get("source_artifact_ids")
    if not isinstance(source_ids, list) or not source_ids or any(not isinstance(item, str) or not item for item in source_ids):
        raise ConstructionStepError("INDEPENDENT_VALIDATION_RECEIPT_INVALID", f"{validator_id}: source Artifact IDs are missing.")
    return str(validator_id), str(candidate_id), str(structure_sha), _jsonable(dict(report))

def _write_step_receipt(
    receipt_root: Path,
    recipe: Mapping[str, Any],
    recipe_sha: str,
    step: Mapping[str, Any],
    descriptor: Mapping[str, Any],
    attempt: int,
    key: str,
    *,
    status: str,
    inputs: Mapping[str, Mapping[str, Any]],
    outputs: Sequence[Mapping[str, Any]] = (),
    validations: Sequence[Mapping[str, Any]] = (),
    calculator_provenance: Mapping[str, Any] | None = None,
    error: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    body = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "receipt_id": "step-receipt-" + canonical_sha256({
            "recipe_sha256": recipe_sha, "step_id": step["step_id"],
            "idempotency_key": key, "attempt": attempt,
        })[:24],
        "recipe_id": recipe.get("recipe_id"),
        "recipe_sha256": recipe_sha,
        "step_id": step["step_id"],
        "operation": {
            "capability_id": descriptor.get("capability_id"),
            "capability_version": descriptor.get("capability_version"),
            "operation_id": descriptor.get("operation_id"),
            "operation_version": descriptor.get("operation_version"),
            "provider_id": descriptor.get("provider_id"),
        },
        "idempotency_key": key,
        "attempt": attempt,
        "status": status,
        "input_refs": {
            name: (
                [{
                    "output_id": value.get("output_id") or value.get("artifact_id") or value.get("evidence_id"),
                    "data_type": value.get("data_type"),
                    "format_id": value.get("format_id"),
                    "schema_version": value.get("schema_version"),
                    "sha256": value.get("sha256"),
                } for value in values]
                if isinstance(values, list) else {
                    "output_id": values.get("output_id") or values.get("artifact_id") or values.get("evidence_id"),
                    "data_type": values.get("data_type"),
                    "format_id": values.get("format_id"),
                    "schema_version": values.get("schema_version"),
                    "sha256": values.get("sha256"),
                }
            )
            for name, values in sorted(inputs.items())
        },
        "parameters_sha256": canonical_sha256(step.get("parameters") or {}),
        "calculator_provenance": _jsonable(calculator_provenance) if calculator_provenance else None,
        "parameter_sources": _jsonable(_step_parameter_sources(step)),
        "outputs": _jsonable(list(outputs)),
        "validations": _jsonable(list(validations)),
        "error": _jsonable(error) if error else None,
        "created_at": _now(),
        "scientific_approval": False,
        "artifact_registration": "NOT_PERFORMED",
    }
    path = receipt_root / step["step_id"] / key / f"attempt-{attempt:03d}.json"
    digest = _write_immutable_json(path, body)
    body["receipt_path"] = str(path.resolve())
    body["receipt_sha256"] = digest
    return body, digest


def _preflight_all(
    recipe: Mapping[str, Any],
    steps: Sequence[Mapping[str, Any]],
    catalogue: Mapping[str, list[Mapping[str, Any]]],
    *,
    platform: str,
    calculator_bindings: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[list[str], dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]]]:
    order = _topological_order(steps)
    by_id = {step["step_id"]: step for step in steps}
    descriptors: dict[str, Mapping[str, Any]] = {}
    calculator_provenance: dict[str, Mapping[str, Any]] = {}
    provided_calculators = calculator_bindings or {}
    for step_id in order:
        step = by_id[step_id]
        descriptor = _step_descriptor(step, catalogue)
        blockers = _descriptor_blockers(descriptor, step, recipe, platform=platform)
        if blockers:
            raise ConstructionStepError(
                "OPERATION_NOT_VERIFIED",
                f"{step_id}: operation is not executable: " + "; ".join(blockers),
                status="BLOCKED",
            )
        calculator_identity = _validate_calculator(step, descriptor, recipe, provided_calculators.get(step_id))
        if calculator_identity:
            calculator_provenance[step_id] = calculator_identity
        _step_parameter_sources(step)
        descriptors[step_id] = descriptor
    # STEP_OUTPUT must reference a declared dependency and an output declared by that producer.
    for step_id in order:
        step = by_id[step_id]
        dependencies = set(step.get("depends_on") or [])
        for binding in step.get("input_bindings") or []:
            if not isinstance(binding, Mapping) or binding.get("source_kind") != "STEP_OUTPUT":
                continue
            source_ref = str(binding.get("source_ref") or "")
            parts = source_ref.rsplit(".", 1)
            if len(parts) != 2 or parts[0] not in dependencies:
                raise ConstructionStepError("INPUT_BINDING_MISSING", f"{step_id}: STEP_OUTPUT reference is not a declared dependency.")
            producer = by_id[parts[0]]
            outputs = producer.get("output_bindings") or []
            if not any(isinstance(item, Mapping) and item.get("output_name") == parts[1] for item in outputs):
                raise ConstructionStepError("INPUT_BINDING_MISSING", f"{step_id}: producer output {source_ref!r} is not declared.")
    return order, descriptors, calculator_provenance


def orchestrate_model_recipe_dag(
    model_recipe: Mapping[str, Any],
    *,
    output_dir: str | Path,
    operation_descriptors: Sequence[Mapping[str, Any]],
    operation_runner: Callable[[Mapping[str, Any], Mapping[str, Mapping[str, Any]], Path], Mapping[str, Any]],
    validator_runner: Callable[[Mapping[str, Any], Mapping[str, Any], Path], Mapping[str, Any]] | None,
    external_inputs: Mapping[str, Mapping[str, Any]] | None = None,
    calculator_bindings: Mapping[str, Mapping[str, Any]] | None = None,
    platform: str,
    retry_failed_steps: Sequence[str] = (),
) -> dict[str, Any]:
    """Execute a typed ModelRecipe DAG through injected registered operations.

    A provider is invoked only after its exact descriptor, applicability,
    dependencies, license, platform, limits and independent validator pass.
    External inputs must already be resolved/verified by the existing Manifest
    and Data_analysis custody layers. This function never registers Artifacts or
    approves a scientific candidate.
    """
    if not isinstance(model_recipe, Mapping):
        return {"status": "FAILED_VALIDATION", "candidate_structures": [], "diagnostics": [{"code": "INVALID_MODEL_RECIPE", "message": "model_recipe must be a Mapping."}]}
    recipe_sha = canonical_sha256(model_recipe)
    try:
        _readiness_gate(model_recipe)
        steps = model_recipe.get("construction_steps")
        if not isinstance(steps, list):
            raise ConstructionStepError("CONSTRUCTION_STEPS_MISSING", "construction_steps must be a list.")
        catalogue = _catalogue_index(operation_descriptors)
        order, descriptors, calculator_provenance = _preflight_all(model_recipe, steps, catalogue, platform=platform, calculator_bindings=calculator_bindings)
    except ConstructionStepError as exc:
        status = "TOOL_UNAVAILABLE" if exc.code in {"OPERATION_DESCRIPTOR_MISSING", "OPERATION_NOT_VERIFIED", "CALCULATOR_UNAVAILABLE", "CALCULATOR_OUT_OF_DOMAIN"} else (
            "DECISION_REQUIRED" if exc.code == "DECISION_REQUIRED" else (
                "IMPLEMENTATION_GAP" if exc.status == "BLOCKED" else "FAILED_VALIDATION"
            )
        )
        return {
            "status": status,
            "candidate_structures": [],
            "provenance": {
                "recipe_id": model_recipe.get("recipe_id"),
                "recipe_sha256": recipe_sha,
                "step_execution": "NOT_STARTED",
                "artifact_registration": "NOT_PERFORMED",
                "scientific_approval": False,
            },
            "diagnostics": [{"code": exc.code, "message": str(exc)}],
        }
    except (TypeError, ValueError) as exc:
        return {
            "status": "FAILED_VALIDATION",
            "candidate_structures": [],
            "provenance": {"recipe_id": model_recipe.get("recipe_id"), "recipe_sha256": recipe_sha, "step_execution": "NOT_STARTED"},
            "diagnostics": [{"code": "DAG_PREFLIGHT_FAILED", "message": str(exc)}],
        }

    root = Path(output_dir).expanduser().resolve()
    allowed_existing = {"receipts", "steps", "orchestration_receipts"}
    if root.exists() and (
        not root.is_dir()
        or any(item.name not in allowed_existing for item in root.iterdir())
    ):
        return {
            "status": "FAILED_VALIDATION", "candidate_structures": [],
            "provenance": {"recipe_id": model_recipe.get("recipe_id"), "recipe_sha256": recipe_sha},
            "diagnostics": [{"code": "OUTPUT_DIRECTORY_NOT_EMPTY", "message": "output_dir contains files not owned by the construction-step orchestrator."}],
        }
    if not callable(operation_runner):
        return {"status": "IMPLEMENTATION_GAP", "candidate_structures": [], "diagnostics": [{"code": "OPERATION_RUNNER_UNAVAILABLE", "message": "No registered operation runner was supplied."}]}
    if not callable(validator_runner):
        return {"status": "IMPLEMENTATION_GAP", "candidate_structures": [], "diagnostics": [{"code": "INDEPENDENT_VALIDATOR_UNAVAILABLE", "message": "No independent output-validator runner was supplied."}]}

    root.mkdir(parents=True, exist_ok=True)
    receipt_root = root / "receipts"
    outputs_by_ref: dict[str, dict[str, Any]] = {}
    receipts: list[dict[str, Any]] = []
    diagnostics: list[dict[str, str]] = []
    states: dict[str, str] = {}
    retries = set(retry_failed_steps)
    step_by_id = {step["step_id"]: step for step in steps}

    for step_id in order:
        step = step_by_id[step_id]
        descriptor = descriptors[step_id]
        failed_dependencies = [dep for dep in step.get("depends_on") or [] if states.get(dep) != "SUCCEEDED"]
        if failed_dependencies:
            code = "STEP_DEPENDENCY_FAILED"
            message = f"{step_id}: upstream steps did not succeed: {', '.join(sorted(failed_dependencies))}"
            diagnostics.append({"code": code, "message": message})
            states[step_id] = "BLOCKED"
            continue
        try:
            resolved = _resolve_inputs(step, outputs_by_ref, external_inputs or {}, expected_project_run_id=model_recipe.get("project_run_id"))
            key = _idempotency_key(recipe_sha, step, resolved, calculator_provenance.get(step_id))
            key_root = receipt_root / step_id / key
            prior_paths = sorted(key_root.glob("attempt-*.json")) if key_root.exists() else []
            prior_receipt = json.loads(prior_paths[-1].read_text(encoding="utf-8")) if prior_paths else None
            if prior_receipt and prior_receipt.get("status") == "SUCCEEDED":
                cached = _verify_cached_receipt(prior_receipt, root)
                for record in cached:
                    outputs_by_ref[f"{step_id}.{record['output_name']}"] = record
                prior_receipt = dict(prior_receipt)
                prior_receipt["receipt_path"] = str(prior_paths[-1].resolve())
                prior_receipt["receipt_sha256"] = sha256_file(prior_paths[-1])
                receipts.append(prior_receipt)
                states[step_id] = "SUCCEEDED"
                continue
            attempt = int(prior_receipt.get("attempt", 0)) + 1 if prior_receipt else 1
            if prior_receipt and prior_receipt.get("status") != "SUCCEEDED":
                previous_error = prior_receipt.get("error") or {}
                policy = step.get("execution_policy") or {}
                allowed = set(policy.get("retryable_error_codes") or [])
                max_attempts = policy.get("max_attempts", 1)
                if step_id not in retries or previous_error.get("code") not in allowed or not isinstance(max_attempts, int) or attempt > max_attempts:
                    diagnostics.append({"code": str(previous_error.get("code") or "STEP_PREVIOUSLY_FAILED"), "message": str(previous_error.get("message") or f"{step_id} has a prior failed attempt; explicit retry is not allowed.")})
                    states[step_id] = "FAILED"
                    break
            attempt_root = root / "steps" / step_id / key / f"attempt-{attempt:03d}"
            attempt_root.mkdir(parents=True, exist_ok=False)
            try:
                provider_result = operation_runner(step, resolved, attempt_root)
                if not isinstance(provider_result, Mapping):
                    raise ConstructionStepError("STEP_OUTPUT_INVALID", f"{step_id}: operation runner returned a non-Mapping result.")
                if provider_result.get("status") in {"FAILED", "BLOCKED", "ERROR", "NEEDS_DECISION"}:
                    raw_error = provider_result.get("error") or {}
                    code = raw_error.get("code") if isinstance(raw_error, Mapping) else None
                    code = code or provider_result.get("error_code") or (
                        "DECISION_REQUIRED" if provider_result.get("status") == "NEEDS_DECISION" else "STEP_EXECUTION_FAILED"
                    )
                    raise ConstructionStepError(str(code), str(raw_error.get("message") if isinstance(raw_error, Mapping) else provider_result.get("message") or code),
                                                status="BLOCKED" if code == "DECISION_REQUIRED" else "FAILED")
                returned_outputs = provider_result.get("outputs")
                if not isinstance(returned_outputs, Mapping):
                    raise ConstructionStepError("STEP_OUTPUT_INVALID", f"{step_id}: provider must return outputs keyed by output_name.")
                output_records: list[dict[str, Any]] = []
                validation_records: list[dict[str, Any]] = []
                expected_bindings = step.get("output_bindings") or []
                if set(returned_outputs) != {item.get("output_name") for item in expected_bindings if isinstance(item, Mapping)}:
                    raise ConstructionStepError("STEP_OUTPUT_INVALID", f"{step_id}: returned output names do not exactly match the recipe contract.")
                for binding in expected_bindings:
                    output_name = binding["output_name"]
                    raw_output = returned_outputs[output_name]
                    if not isinstance(raw_output, Mapping):
                        raise ConstructionStepError("STEP_OUTPUT_INVALID", f"{step_id}.{output_name}: output record must be a Mapping.")
                    if raw_output.get("data_type") != binding.get("data_type") or raw_output.get("format_id") != binding.get("format_id") or raw_output.get("schema_version") != binding.get("schema_version"):
                        raise ConstructionStepError("OUTPUT_SCHEMA_MISMATCH", f"{step_id}.{output_name}: output type/format/schema does not match the declared contract.")
                    path = _contained_file(attempt_root, raw_output.get("path"), label=f"{step_id}.{output_name}")
                    digest = sha256_file(path)
                    if binding.get("expected_sha256") and digest != binding["expected_sha256"]:
                        raise ConstructionStepError("STALE_STEP_OUTPUT_SHA", f"{step_id}.{output_name}: output bytes do not match the planned SHA.")
                    if binding.get("format_id") == "json":
                        try:
                            data = json.loads(path.read_text(encoding="utf-8"))
                        except (OSError, json.JSONDecodeError) as exc:
                            raise ConstructionStepError("OUTPUT_SCHEMA_MISMATCH", f"{step_id}.{output_name}: JSON output is unreadable.") from exc
                        if isinstance(data, Mapping) and data.get("schema_version") not in {None, binding.get("schema_version")}:
                            raise ConstructionStepError("OUTPUT_SCHEMA_MISMATCH", f"{step_id}.{output_name}: embedded schema_version disagrees with the binding.")
                    provenance = raw_output.get("provenance")
                    if not isinstance(provenance, Mapping):
                        raise ConstructionStepError("OUTPUT_PROVENANCE_MISSING", f"{step_id}.{output_name}: provenance mapping is required.")
                    provenance = dict(provenance)
                    requirements = binding.get("provenance_requirements") or []
                    _validate_fragment_provenance(provenance, requirements, f"{step_id}.{output_name}")
                    required_missing = [name for name in requirements if name not in provenance or provenance[name] in (None, "", [], {})]
                    if required_missing:
                        raise ConstructionStepError("OUTPUT_PROVENANCE_MISSING", f"{step_id}.{output_name}: missing provenance fields {required_missing}.")
                    # Runtime-owned lineage is authoritative; providers may add domain-specific details but cannot override it.
                    runtime_lineage = {
                        "recipe_sha256": recipe_sha,
                        "step_id": step_id,
                        "operation_id": descriptor["operation_id"],
                        "operation_version": descriptor["operation_version"],
                        "provider_id": descriptor["provider_id"],
                        "input_sha256s": {
                            name: (
                                [item.get("sha256") for item in value]
                                if isinstance(value, list) else value.get("sha256")
                            )
                            for name, value in sorted(resolved.items())
                        },
                        "parameters_sha256": canonical_sha256(step.get("parameters") or {}),
                        "source_evidence_refs": _jsonable(model_recipe.get("source_evidence_refs") or []),
                        "decision_record_ids": [item.get("decision_id") for item in model_recipe.get("decision_records") or [] if isinstance(item, Mapping)],
                    }
                    for key_name, expected_value in runtime_lineage.items():
                        if key_name in provenance and provenance[key_name] != expected_value:
                            raise ConstructionStepError("OUTPUT_PROVENANCE_MISMATCH", f"{step_id}.{output_name}: provider lineage conflicts with runtime-owned {key_name}.")
                    provenance.update(runtime_lineage)
                    _calculator_convergence_gate(raw_output, descriptor, step_id)
                    output_id = "step-output-" + canonical_sha256({
                        "recipe_sha256": recipe_sha, "step_id": step_id,
                        "output_name": output_name, "sha256": digest,
                    })[:24]
                    state = str(binding.get("candidate_state") or "INTERMEDIATE").upper()
                    if state in _APPROVED_STATES:
                        raise ConstructionStepError("AUTO_APPROVAL_PROHIBITED", f"{step_id}.{output_name}: execution may not approve or freeze candidates.")
                    input_binding_index = {
                        item.get("input_name"): item
                        for item in (step.get("input_bindings") or [])
                        if isinstance(item, Mapping)
                    }
                    input_records = {}
                    for input_name, input_value in sorted(resolved.items()):
                        input_binding = input_binding_index.get(input_name, {})
                        def _input_record(value: Any) -> dict[str, Any]:
                            if not isinstance(value, Mapping):
                                raise ConstructionStepError(
                                    "INPUT_BINDING_MISSING",
                                    f"{step_id}: resolved input {input_name!r} is not an object.",
                                )
                            record_value = {
                                key: value.get(key)
                                for key in (
                                    "path", "sha256", "data_type", "format_id",
                                    "schema_version", "output_id", "artifact_id", "evidence_id",
                                    "project_run_id",
                                )
                                if value.get(key) is not None
                            }
                            record_value.update({
                                "source_kind": input_binding.get("source_kind"),
                                "source_ref": value.get("artifact_id") or input_binding.get("source_ref"),
                                "value_path": input_binding.get("value_path", ""),
                            })
                            return record_value
                        if isinstance(input_value, list):
                            input_records[input_name] = [_input_record(value) for value in input_value]
                        else:
                            input_records[input_name] = _input_record(input_value)
                    record = {
                        "output_id": output_id,
                        "output_name": output_name,
                        "artifact_role": binding.get("artifact_role"),
                        "data_type": binding.get("data_type"),
                        "format_id": binding.get("format_id"),
                        "schema_version": binding.get("schema_version"),
                        "candidate_state": state,
                        "path": str(path),
                        "sha256": digest,
                        "provenance": provenance,
                        "input_records": input_records,
                    }
                    for passthrough_key in ("topology_path", "builder_topology_sidecar_path", "coordination"):
                        if passthrough_key in raw_output:
                            record[passthrough_key] = deepcopy(raw_output[passthrough_key])
                    candidate_id = raw_output.get("candidate_id") or provenance.get("candidate_id")
                    if candidate_id:
                        record["candidate_id"] = str(candidate_id)
                    raw_candidate_reports = raw_output.get("independent_validation_reports") or []
                    if not isinstance(raw_candidate_reports, list):
                        raise ConstructionStepError(
                            "INDEPENDENT_VALIDATION_RECEIPT_INVALID",
                            f"{step_id}.{output_name}: independent_validation_reports must be a list.",
                        )
                    preserved_reports_for_output: list[dict[str, Any]] = []
                    for raw_report in raw_candidate_reports:
                        if not isinstance(raw_report, Mapping):
                            raise ConstructionStepError("INDEPENDENT_VALIDATION_RECEIPT_INVALID", f"{step_id}.{output_name}: validator report must be an object.")
                        report_info = _candidate_validation_report(raw_report, attempt_root)
                        if report_info is None:
                            continue
                        validator_id, report_candidate_id, structure_sha, preserved_report = report_info
                        if candidate_id and str(candidate_id) != report_candidate_id:
                            raise ConstructionStepError("INDEPENDENT_VALIDATION_CANDIDATE_MISMATCH", f"{validator_id}: report candidate_id differs from its provider output.")
                        matching_inputs = [
                            value for value in resolved.values()
                            if value.get("sha256") == structure_sha
                            and (not (value.get("candidate_id") or (value.get("provenance") or {}).get("candidate_id"))
                                 or str(value.get("candidate_id") or (value.get("provenance") or {}).get("candidate_id")) == report_candidate_id)
                        ]
                        if not matching_inputs:
                            raise ConstructionStepError(
                                "INDEPENDENT_VALIDATION_STRUCTURE_MISMATCH",
                                f"{validator_id}: report does not identify the exact structure bytes supplied to this validation step.",
                            )
                        previous = next((item for item in preserved_reports_for_output if item.get("validator_id") == validator_id), None)
                        if previous and previous.get("report_id") != preserved_report.get("report_id"):
                            raise ConstructionStepError("INDEPENDENT_VALIDATION_RECEIPT_CONFLICT", f"{validator_id}: conflicting immutable reports for one output.")
                        if not previous:
                            preserved_reports_for_output.append(preserved_report)
                    if preserved_reports_for_output:
                        record["independent_validation_reports"] = preserved_reports_for_output
                    validation = validator_runner(binding, record, attempt_root)
                    if (
                        str(binding.get("validator_operation_id") or "") == "validate_coordination_complex_build"
                        and isinstance(validation, Mapping)
                        and validation.get("status") == "PASS"
                    ):
                        # The composite coordination receipt is the independent
                        # MODEL_VALIDATE report for this exact structure candidate.
                        record["independent_validation_reports"] = [dict(validation)]
                        if validation.get("data_analysis_artifact_ref"):
                            record["data_analysis_artifact_ref"] = dict(
                                validation["data_analysis_artifact_ref"]
                            )
                    if not isinstance(validation, Mapping) or validation.get("status") != "PASS" or validation.get("operation_id") != binding.get("validator_operation_id"):
                        raise ConstructionStepError("CANDIDATE_VALIDATION_FAILED", f"{step_id}.{output_name}: independent validator {binding.get('validator_operation_id')!r} did not return a matching PASS report.")
                    validation_sha = canonical_sha256(validation)
                    record["validation"] = {
                        "validator_operation_id": binding.get("validator_operation_id"),
                        "status": "PASS",
                        "report_sha256": validation_sha,
                        "report": _jsonable(validation),
                    }
                    record["project_run_id"] = model_recipe.get("project_run_id")
                    output_records.append(record)
                    validation_records.append(record["validation"])
                receipt, receipt_sha = _write_step_receipt(
                    receipt_root, model_recipe, recipe_sha, step, descriptor, attempt, key,
                    status="SUCCEEDED", inputs=resolved, outputs=output_records, validations=validation_records, calculator_provenance=calculator_provenance.get(step_id),
                )
                receipt["receipt_sha256"] = receipt_sha
                receipts.append(receipt)
                states[step_id] = "SUCCEEDED"
                for record in output_records:
                    outputs_by_ref[f"{step_id}.{record['output_name']}"] = record
            except ConstructionStepError as exc:
                error = {"code": exc.code, "message": str(exc), "status": exc.status}
                receipt, _ = _write_step_receipt(
                    receipt_root, model_recipe, recipe_sha, step, descriptor, attempt, key,
                    status="BLOCKED" if exc.status == "BLOCKED" else "FAILED",
                    inputs=resolved, calculator_provenance=calculator_provenance.get(step_id), error=error,
                )
                receipts.append(receipt)
                diagnostics.append({"code": exc.code, "message": str(exc)})
                states[step_id] = "BLOCKED" if exc.status == "BLOCKED" else "FAILED"
                break
            except Exception as exc:
                error = {"code": "STEP_EXECUTION_FAILED", "message": f"{type(exc).__name__}: {exc}", "status": "FAILED"}
                receipt, _ = _write_step_receipt(
                    receipt_root, model_recipe, recipe_sha, step, descriptor, attempt, key,
                    status="FAILED", inputs=resolved, calculator_provenance=calculator_provenance.get(step_id), error=error,
                )
                receipts.append(receipt)
                diagnostics.append({"code": error["code"], "message": error["message"]})
                states[step_id] = "FAILED"
                break
        except ConstructionStepError as exc:
            diagnostics.append({"code": exc.code, "message": str(exc)})
            states[step_id] = "BLOCKED" if exc.status == "BLOCKED" else "FAILED"
            break
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            diagnostics.append({"code": "STEP_RECEIPT_OR_INPUT_INVALID", "message": f"{step_id}: {type(exc).__name__}: {exc}"})
            states[step_id] = "FAILED"
            break

    completed = len([state for state in states.values() if state == "SUCCEEDED"])
    all_succeeded = completed == len(order)
    candidate_validation_reports: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for output_record in outputs_by_ref.values():
        preserved_reports = output_record.get("independent_validation_reports") or []
        if not isinstance(preserved_reports, list):
            diagnostics.append({"code": "INDEPENDENT_VALIDATION_RECEIPT_INVALID", "message": "Cached/output receipt independent_validation_reports is malformed."})
            continue
        output_path = Path(str(output_record.get("path") or ""))
        for raw_report in preserved_reports:
            if not isinstance(raw_report, Mapping):
                diagnostics.append({"code": "INDEPENDENT_VALIDATION_RECEIPT_INVALID", "message": "Cached/output independent validator report is not an object."})
                continue
            try:
                info = _candidate_validation_report(raw_report, output_path.parent)
            except ConstructionStepError as exc:
                diagnostics.append({"code": exc.code, "message": str(exc)})
                continue
            if info is None:
                continue
            validator_id, report_candidate_id, structure_sha, preserved_report = info
            report_key = (report_candidate_id, structure_sha)
            reports_for_candidate = candidate_validation_reports.setdefault(report_key, {})
            previous = reports_for_candidate.get(validator_id)
            if previous and previous.get("report_id") != preserved_report.get("report_id"):
                diagnostics.append({"code": "INDEPENDENT_VALIDATION_RECEIPT_CONFLICT", "message": f"{validator_id}: conflicting immutable reports for one candidate/structure."})
                continue
            reports_for_candidate[validator_id] = preserved_report
    candidate_outputs = [
        record for record in outputs_by_ref.values()
        if str(record.get("candidate_state") or "").upper() in {"CANDIDATE", "VALIDATED_CANDIDATE", "REVIEW_READY"}
    ]
    attached_report_keys: set[tuple[str, str]] = set()
    for candidate in candidate_outputs:
        provenance = candidate.get("provenance") if isinstance(candidate.get("provenance"), Mapping) else {}
        candidate_id = str(candidate.get("candidate_id") or provenance.get("candidate_id") or "")
        structure_sha = str(candidate.get("sha256") or "")
        report_key = (candidate_id, structure_sha)
        reports = candidate_validation_reports.get(report_key, {}) if candidate_id and structure_sha else {}
        existing_reports = candidate.get("independent_validation_reports") or []
        candidate["independent_validation_reports"] = [
            item for item in existing_reports if isinstance(item, Mapping)
        ] + [
            reports[validator_id] for validator_id in ("validate_candidate_geometry", "validate_candidate_topology")
            if validator_id in reports
        ]
        if reports:
            candidate["candidate_id"] = candidate_id
            attached_report_keys.add(report_key)
    unattached = sorted(key for key in candidate_validation_reports if key not in attached_report_keys)
    if unattached:
        diagnostics.append({
            "code": "INDEPENDENT_VALIDATION_REPORT_UNATTACHED",
            "message": "Geometry/Topology validator reports could not be attached to an exact candidate output SHA: "
                       + ", ".join(f"{candidate_id}:{structure_sha}" for candidate_id, structure_sha in unattached),
        })
    if all_succeeded and not unattached:
        status = "CANDIDATES_READY_FOR_REVIEW"
    elif any(item.get("code") == "DECISION_REQUIRED" for item in diagnostics):
        status = "DECISION_REQUIRED"
    elif any(item.get("code") in {"CALCULATOR_UNAVAILABLE", "CALCULATOR_OUT_OF_DOMAIN", "OPERATION_NOT_VERIFIED", "OPERATION_DESCRIPTOR_MISSING"} for item in diagnostics):
        status = "TOOL_UNAVAILABLE"
    elif any(_ERROR_STATUS.get(item.get("code")) == "TOOL_UNAVAILABLE" for item in diagnostics):
        status = "TOOL_UNAVAILABLE"
    elif any(_ERROR_STATUS.get(item.get("code")) == "IMPLEMENTATION_GAP" for item in diagnostics):
        status = "IMPLEMENTATION_GAP"
    else:
        status = "FAILED_VALIDATION"
    receipt_index = {
        receipt["step_id"]: {
            "receipt_id": receipt.get("receipt_id"),
            "receipt_path": receipt.get("receipt_path"),
            "receipt_sha256": receipt.get("receipt_sha256"),
            "status": receipt.get("status"),
        }
        for receipt in receipts
    }
    decision_identity = [
        {
            "decision_id": str(record.get("decision_id") or ""),
            "decision_record_id": str(
                (record.get("approval_ref") or {}).get("object_id") or ""
            ) if isinstance(record.get("approval_ref"), Mapping) else "",
            "decision_object_type": str(
                (record.get("approval_ref") or {}).get("object_type") or ""
            ) if isinstance(record.get("approval_ref"), Mapping) else "",
            "decision_record_sha256": str(
                (record.get("approval_ref") or {}).get("sha256") or ""
            ).lower() if isinstance(record.get("approval_ref"), Mapping) else "",
        }
        for record in (model_recipe.get("decision_records") or [])
        if isinstance(record, Mapping)
        and str(record.get("decision_id") or "").strip()
        and isinstance(record.get("approval_ref"), Mapping)
        and str(record["approval_ref"].get("object_id") or "").strip()
    ]
    summary = {
        "status": status,
        "candidate_structures": candidate_outputs,
        "step_receipts": receipts,
        "step_states": states,
        "provenance": {
            "recipe_id": model_recipe.get("recipe_id"),
            "recipe_sha256": recipe_sha,
            "decision_identity": decision_identity,
            "execution_order": order,
            "receipt_index": receipt_index,
            "artifact_registration": "NOT_PERFORMED; use the existing Data_analysis Artifact handoff",
            "scientific_approval": False,
            "candidate_approval_state": "UNAPPROVED",
        },
        "diagnostics": diagnostics,
    }
    try:
        summary_key = canonical_sha256(summary)
        summary_path = root / "orchestration_receipts" / f"{summary_key[:24]}.json"
        summary_sha = _write_immutable_json(summary_path, summary)
        summary["provenance"]["orchestration_receipt_path"] = str(summary_path.resolve())
        summary["provenance"]["orchestration_receipt_sha256"] = summary_sha
    except ConstructionStepError as exc:
        summary["diagnostics"].append({"code": exc.code, "message": str(exc)})
        summary["status"] = "FAILED_VALIDATION"
    return summary


__all__ = [
    "DAG_SCHEMA_VERSION",
    "RECEIPT_SCHEMA_VERSION",
    "ConstructionStepError",
    "canonical_sha256",
    "orchestrate_model_recipe_dag",
    "sha256_file",
]
