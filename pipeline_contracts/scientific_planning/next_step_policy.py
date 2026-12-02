"""Stage-aware, source-neutral workflow progression policy."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from enum import Enum
import hashlib
import json
import re
from typing import Any

SCHEMA = "pipeline.next_step_execution_policy"
SCHEMA_VERSION = "1.0.0"
USER_ANSWER_SCHEMA = "pipeline.user_answer_context"
USER_ANSWER_VERSION = "1.0.0"
_SHA = re.compile(r"^[0-9a-fA-F]{64}$")
_MISSING_CODES = {
    "MODEL_CONSTRUCTION_INPUT_MISSING", "SCIENTIFIC_INFORMATION_MISSING",
    "REQUIRED_FIELD_MISSING", "PLANNING_FIELD_MISSING",
}
_INPUT_GROUPS = (
    "scientific_goals", "systems", "task_intents", "model_requirements",
    "scientific_constraints", "method_requirements",
)


class RequestMode(str, Enum):
    NEXT_STEP = "NEXT_STEP"
    FULL_WORKFLOW = "FULL_WORKFLOW"


class DecisionStatus(str, Enum):
    READY_TO_EXECUTE_NEXT_STEP = "READY_TO_EXECUTE_NEXT_STEP"
    WAITING_FOR_NEXT_STEP_INPUT = "WAITING_FOR_NEXT_STEP_INPUT"
    BLOCKED_CAPABILITY = "BLOCKED_CAPABILITY"
    BLOCKED_TECHNICAL = "BLOCKED_TECHNICAL"
    FULL_WORKFLOW_INPUTS_REQUIRED = "FULL_WORKFLOW_INPUTS_REQUIRED"


class BlockerKind(str, Enum):
    SOFTWARE_CAPABILITY = "SOFTWARE_CAPABILITY"
    TECHNICAL_PROVENANCE = "TECHNICAL_PROVENANCE"
    SOURCE_CONFLICT = "SOURCE_CONFLICT"
    OWNER_AUTHORIZATION = "OWNER_AUTHORIZATION"
    PREREQUISITE = "PREREQUISITE"


class EvidenceStatus(str, Enum):
    VALID = "VALID"
    CONFLICT = "CONFLICT"
    INVALID = "INVALID"
    STALE = "STALE"


@dataclass(frozen=True)
class CapabilityReadiness:
    identity: str
    version: str
    registered: bool = True
    available: bool = True


@dataclass(frozen=True)
class ExecutionBlocker:
    code: str
    kind: BlockerKind
    message: str = ""
    field_paths: tuple[str, ...] = ()
    source_refs: tuple[Any, ...] = ()


@dataclass(frozen=True)
class WorkflowStep:
    step_id: str
    order: int
    dependencies: tuple[str, ...] = ()
    required_external_inputs: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()
    capability: CapabilityReadiness = field(
        default_factory=lambda: CapabilityReadiness("unregistered", "unknown", False, False)
    )
    execution_blockers: tuple[ExecutionBlocker, ...] = ()


@dataclass(frozen=True)
class WorkflowPlan:
    steps: tuple[WorkflowStep, ...]
    goal_step_ids: tuple[str, ...] = ()
    schema: str = "pipeline.workflow_plan"
    schema_version: str = "1.0.0"


@dataclass(frozen=True)
class FieldEvidence:
    field_path: str
    source_kind: str
    status: EvidenceStatus = EvidenceStatus.VALID
    source_refs: tuple[Any, ...] = ()


@dataclass(frozen=True)
class GeneratedOutput:
    producer_step_id: str
    field_path: str
    output_ref: str
    output_sha256: str
    status: EvidenceStatus = EvidenceStatus.VALID
    source_refs: tuple[Any, ...] = ()


@dataclass(frozen=True)
class RunStageState:
    project_id: str
    project_run_id: str
    target_id: str | None = None
    current_stage: str | None = None
    current_step_id: str | None = None
    completed_step_ids: tuple[str, ...] = ()
    field_evidence: tuple[FieldEvidence, ...] = ()
    generated_outputs: tuple[GeneratedOutput, ...] = ()
    dependency_fingerprints: Mapping[str, Any] = field(default_factory=dict)
    user_answer_context: Mapping[str, Any] | None = None
    global_blockers: tuple[ExecutionBlocker, ...] = ()


@dataclass(frozen=True)
class PolicyBlocker:
    code: str
    kind: BlockerKind
    message: str
    step_id: str | None = None
    field_paths: tuple[str, ...] = ()
    source_refs: tuple[Any, ...] = ()


@dataclass(frozen=True)
class NextStepDecision:
    schema: str
    schema_version: str
    request_mode: RequestMode
    status: DecisionStatus
    next_step_id: str | None
    capability_identity: str | None
    capability_version: str | None
    required_field_paths: tuple[str, ...]
    missing_external_field_paths: tuple[str, ...]
    generated_by_pipeline_field_paths: tuple[str, ...]
    deferred_field_paths: tuple[str, ...]
    missing_inputs_by_step: Mapping[str, tuple[str, ...]]
    blockers: tuple[PolicyBlocker, ...]
    deferred_blockers: tuple[PolicyBlocker, ...]
    dependency_fingerprints: Mapping[str, str]
    workflow_complete: bool
    decision_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return _plain(self)


@dataclass(frozen=True)
class ScopedPlannerResult:
    should_evaluate: bool
    reason: str
    included_field_paths: tuple[str, ...]
    excluded_field_paths: tuple[str, ...]
    decision_sha256: str
    planner_result: Mapping[str, Any] | None = None
    planning_input: Mapping[str, Any] | None = None
    profile: Mapping[str, Any] | None = None


class NextStepPolicyError(ValueError):
    """Invalid workflow or Run-state contract."""


def _plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if hasattr(value, "__dataclass_fields__"):
        return {k: _plain(v) for k, v in asdict(value).items()}
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(v) for v in value]
    return value


def canonical_sha256(value: Any) -> str:
    raw = json.dumps(_plain(value), ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _ancestors(step_id: str, index: Mapping[str, WorkflowStep]) -> set[str]:
    found: set[str] = set()
    todo = list(index[step_id].dependencies)
    while todo:
        item = todo.pop()
        if item not in found:
            found.add(item)
            todo.extend(index[item].dependencies)
    return found


def _validate_workflow(plan: WorkflowPlan) -> dict[str, WorkflowStep]:
    if plan.schema != "pipeline.workflow_plan" or plan.schema_version != "1.0.0" or not plan.steps:
        raise NextStepPolicyError("unsupported or empty workflow plan")
    if list(plan.steps) != sorted(plan.steps, key=lambda x: x.order):
        raise NextStepPolicyError("workflow steps must be in execution order")
    index: dict[str, WorkflowStep] = {}
    last_order = -1
    for step in plan.steps:
        if not step.step_id or step.step_id in index or step.order <= last_order:
            raise NextStepPolicyError("step IDs and order must be unique and increasing")
        if any(not p or p != p.strip() for p in (*step.required_external_inputs, *step.produces)):
            raise NextStepPolicyError("field paths must be exact non-empty strings")
        if not step.capability.identity or not step.capability.version:
            raise NextStepPolicyError("capability identity and version are required")
        index[step.step_id] = step
        last_order = step.order
    for step in plan.steps:
        if any(dep not in index or index[dep].order >= step.order for dep in step.dependencies):
            raise NextStepPolicyError(f"{step.step_id}: dependency must be a prior step")
    if any(goal not in index for goal in plan.goal_step_ids):
        raise NextStepPolicyError("unknown goal step")
    return index


def _answer_evidence(state: RunStageState) -> tuple[list[FieldEvidence], list[PolicyBlocker]]:
    context = state.user_answer_context
    if context is None:
        return [], []

    def invalid(message: str, path: str | None = None):
        return [], [PolicyBlocker(
            "USER_ANSWER_CONTEXT_INVALID_OR_STALE", BlockerKind.TECHNICAL_PROVENANCE,
            message, field_paths=(path,) if path else (),
        )]

    if not isinstance(context, Mapping) or context.get("schema") != USER_ANSWER_SCHEMA or context.get("schema_version") != USER_ANSWER_VERSION:
        return invalid("USER_ANSWER envelope schema/version is invalid")
    for key, expected in (("project_id", state.project_id), ("run_id", state.project_run_id), ("target_id", state.target_id)):
        if context.get(key) != expected:
            return invalid(f"USER_ANSWER {key} does not match active Run")
    deps = context.get("dependency_fingerprints")
    if not isinstance(deps, Mapping) or dict(deps) != dict(state.dependency_fingerprints):
        return invalid("USER_ANSWER dependency fingerprints do not match active Run")
    manifest = deps.get("parent_manifest_sha256")
    parent = deps.get("parent_planning_input_sha256")
    if not isinstance(manifest, str) or not _SHA.fullmatch(manifest) or not isinstance(parent, str) or not _SHA.fullmatch(parent):
        return invalid("USER_ANSWER parent Manifest/Planning Input digest is invalid")
    if context.get("parent_manifest_sha256") != manifest or context.get("parent_planning_input_digest") != parent:
        return invalid("USER_ANSWER parent digests do not match dependency fingerprints")
    records = context.get("records")
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        return invalid("USER_ANSWER records must be a sequence")
    output: list[FieldEvidence] = []
    seen: set[str] = set()
    for row in records:
        if not isinstance(row, Mapping):
            return invalid("USER_ANSWER record must be an object")
        path, rid, digest = row.get("field_path"), row.get("record_id"), row.get("record_sha256")
        valid = (
            row.get("schema_version") == "1.0.0" and row.get("source_kind") == "USER_ANSWER"
            and row.get("lifecycle_state") == "ACTIVE" and row.get("project_id") == state.project_id
            and row.get("project_run_id") == state.project_run_id and row.get("target_id") == state.target_id
            and isinstance(path, str) and bool(path) and path == path.strip()
            and isinstance(rid, str) and bool(rid) and rid not in seen
            and isinstance(digest, str) and bool(_SHA.fullmatch(digest))
            and isinstance(row.get("dependencies"), Mapping) and dict(row["dependencies"]) == dict(deps)
            and isinstance(row.get("original_answer"), str) and bool(row["original_answer"].strip())
            and isinstance(row.get("trust_level"), str) and bool(row["trust_level"])
        )
        if not valid:
            return invalid("USER_ANSWER record identity, lifecycle, scope or dependencies are invalid",
                           path if isinstance(path, str) else None)
        payload = dict(row)
        payload.pop("record_sha256", None)
        payload.pop("lifecycle_state", None)
        if canonical_sha256(payload) != digest.lower():
            return invalid("USER_ANSWER canonical record digest verification failed", path)
        seen.add(rid)
        output.append(FieldEvidence(path, "USER_ANSWER", EvidenceStatus.VALID,
                                    ({"record_id": rid, "record_sha256": digest},)))
    return output, []


class NextStepExecutionPolicy:
    """Read-only evaluator. It never starts tools or changes Run state."""

    def evaluate(self, workflow: WorkflowPlan, run_state: RunStageState,
                 request_mode: RequestMode = RequestMode.NEXT_STEP) -> NextStepDecision:
        mode = RequestMode(request_mode)
        index = _validate_workflow(workflow)
        if not run_state.project_id or not run_state.project_run_id:
            raise NextStepPolicyError("exact Project and Project Run IDs are required")
        complete = set(run_state.completed_step_ids)
        if complete - set(index) or any(not set(index[x].dependencies).issubset(complete) for x in complete):
            raise NextStepPolicyError("completed-step state violates workflow dependencies")

        answers, answer_blockers = _answer_evidence(run_state)
        evidence = (*run_state.field_evidence, *answers)
        active = [PolicyBlocker(b.code, b.kind, b.message, field_paths=b.field_paths,
                                source_refs=b.source_refs) for b in run_state.global_blockers]
        active.extend(answer_blockers)
        deferred_blockers: list[PolicyBlocker] = []
        if run_state.current_step_id and run_state.current_step_id not in index:
            active.append(PolicyBlocker("UNKNOWN_CURRENT_STEP", BlockerKind.TECHNICAL_PROVENANCE,
                                         "current_step_id is outside workflow"))

        if mode == RequestMode.NEXT_STEP:
            ready = [s for s in workflow.steps if s.step_id not in complete and set(s.dependencies).issubset(complete)]
            # Prefer the earliest ready step with a registered, available capability.
            # If every ready capability is unavailable, retain the earliest one as
            # the selected diagnostic target so the failure is explicit and fail-closed.
            candidate = next(
                (s for s in ready if s.capability.registered and s.capability.available),
                ready[0] if ready else None,
            )
            scoped = [candidate] if candidate else []
            deferred = [s for s in workflow.steps if s.step_id not in complete and s is not candidate]
            if candidate is None and len(complete) < len(index):
                active.append(PolicyBlocker("NO_DEPENDENCY_READY_STEP", BlockerKind.PREREQUISITE,
                                             "no incomplete step has all prerequisites complete"))
        else:
            goals = workflow.goal_step_ids or tuple(s.step_id for s in workflow.steps)
            closure = set(goals)
            for goal in goals:
                closure.update(_ancestors(goal, index))
            scoped = [s for s in workflow.steps if s.step_id in closure and s.step_id not in complete]
            candidate = scoped[0] if scoped else None
            deferred = []

        scoped_ids = {s.step_id for s in scoped}
        for step in workflow.steps:
            if step.step_id in complete:
                continue
            destination = active if step.step_id in scoped_ids else deferred_blockers
            if not step.capability.registered or not step.capability.available:
                destination.append(PolicyBlocker(
                    "CAPABILITY_NOT_REGISTERED" if not step.capability.registered else "CAPABILITY_UNAVAILABLE",
                    BlockerKind.SOFTWARE_CAPABILITY,
                    f"{step.capability.identity}@{step.capability.version} is not runnable", step.step_id,
                ))
            destination.extend(PolicyBlocker(b.code, b.kind, b.message, step.step_id, b.field_paths, b.source_refs)
                               for b in step.execution_blockers)

        receipts: dict[tuple[str, str], list[GeneratedOutput]] = {}
        for item in run_state.generated_outputs:
            receipts.setdefault((item.producer_step_id, item.field_path), []).append(item)

        def path_state(step: WorkflowStep, path: str) -> tuple[str, PolicyBlocker | None]:
            rows = [e for e in evidence if e.field_path == path]
            stale = next((b for b in answer_blockers if not b.field_paths or path in b.field_paths), None)
            if stale:
                return "BLOCKED", stale
            conflicts = [e for e in rows if e.status == EvidenceStatus.CONFLICT]
            if conflicts:
                return "BLOCKED", PolicyBlocker("SOURCE_CONFLICT_UNRESOLVED", BlockerKind.SOURCE_CONFLICT,
                    "conflicting sources need resolution", step.step_id, (path,),
                    tuple(ref for e in conflicts for ref in e.source_refs))
            invalid = [e for e in rows if e.status in (EvidenceStatus.INVALID, EvidenceStatus.STALE)]
            if invalid:
                return "BLOCKED", PolicyBlocker("FIELD_SOURCE_INVALID_OR_STALE", BlockerKind.TECHNICAL_PROVENANCE,
                    "field source failed validation or is stale", step.step_id, (path,),
                    tuple(ref for e in invalid for ref in e.source_refs))
            if any(e.status == EvidenceStatus.VALID for e in rows):
                return "SUPPLIED", None
            producers = [p for p in _ancestors(step.step_id, index) if path in index[p].produces]
            if producers:
                if mode == RequestMode.FULL_WORKFLOW and any(p not in complete for p in producers):
                    return "GENERATED", None
                for producer in producers:
                    rows_out = receipts.get((producer, path), [])
                    if producer in complete and any(
                        r.status == EvidenceStatus.VALID and r.output_ref and isinstance(r.output_sha256, str)
                        and _SHA.fullmatch(r.output_sha256) for r in rows_out
                    ):
                        return "GENERATED", None
                    if producer in complete:
                        return "BLOCKED", PolicyBlocker("PIPELINE_OUTPUT_RECEIPT_MISSING_OR_INVALID",
                            BlockerKind.TECHNICAL_PROVENANCE, "completed producer has no valid output receipt",
                            step.step_id, (path,))
            return "MISSING", None

        missing_by_step: dict[str, tuple[str, ...]] = {}
        generated: list[str] = []
        for step in scoped:
            gaps: list[str] = []
            for path in step.required_external_inputs:
                state, blocker = path_state(step, path)
                if blocker:
                    active.append(blocker)
                elif state == "MISSING":
                    gaps.append(path)
                elif state == "GENERATED":
                    generated.append(path)
            missing_by_step[step.step_id] = tuple(dict.fromkeys(gaps))

        deferred_fields: list[str] = []
        if mode == RequestMode.NEXT_STEP:
            for step in deferred:
                for path in step.required_external_inputs:
                    state, blocker = path_state(step, path)
                    if blocker is not None and blocker not in active and blocker not in deferred_blockers:
                        deferred_blockers.append(blocker)
                    elif state == "MISSING" and path not in deferred_fields:
                        deferred_fields.append(path)

        required = tuple(dict.fromkeys(p for s in scoped for p in s.required_external_inputs))
        missing = tuple(dict.fromkeys(p for values in missing_by_step.values() for p in values))
        if any(b.kind == BlockerKind.SOFTWARE_CAPABILITY for b in active):
            status = DecisionStatus.BLOCKED_CAPABILITY
        elif active:
            status = DecisionStatus.BLOCKED_TECHNICAL
        elif missing and mode == RequestMode.NEXT_STEP:
            status = DecisionStatus.WAITING_FOR_NEXT_STEP_INPUT
        elif missing:
            status = DecisionStatus.FULL_WORKFLOW_INPUTS_REQUIRED
        else:
            status = DecisionStatus.READY_TO_EXECUTE_NEXT_STEP
        workflow_complete = len(complete) == len(index)
        if workflow_complete and not active:
            status = DecisionStatus.READY_TO_EXECUTE_NEXT_STEP

        fingerprints = {str(k): str(v) for k, v in run_state.dependency_fingerprints.items()}
        fingerprints["workflow_sha256"] = canonical_sha256(workflow)
        fingerprints["run_stage_state_sha256"] = canonical_sha256(run_state)
        material = {
            "schema": SCHEMA, "schema_version": SCHEMA_VERSION, "request_mode": mode.value,
            "status": status.value, "next_step_id": candidate.step_id if candidate else None,
            "required": required, "missing": missing, "generated": tuple(dict.fromkeys(generated)),
            "deferred": tuple(deferred_fields), "missing_by_step": missing_by_step,
            "blockers": active, "deferred_blockers": deferred_blockers,
            "dependency_fingerprints": fingerprints, "workflow_complete": workflow_complete,
        }
        capability = candidate.capability if candidate else None
        return NextStepDecision(
            SCHEMA, SCHEMA_VERSION, mode, status, candidate.step_id if candidate else None,
            capability.identity if capability else None, capability.version if capability else None,
            required, missing, tuple(dict.fromkeys(generated)), tuple(deferred_fields), missing_by_step,
            tuple(active), tuple(deferred_blockers), fingerprints, workflow_complete, canonical_sha256(material),
        )


class _DigestPreservingPlanningInput(dict):
    """Expose only allowed candidate rows through .get(); keep serialized parent bytes intact."""
    def __init__(self, source: Mapping[str, Any], allowed: set[str]):
        super().__init__(source)
        self.allowed = allowed

    def get(self, key: str, default: Any = None):
        value = super().get(key, default)
        if key not in _INPUT_GROUPS or not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
            return value
        filtered = []
        for row in value:
            if not isinstance(row, Mapping):
                continue
            raw = row.get("raw_claim")
            path = raw.get("field") if isinstance(raw, Mapping) else (
                row.get("field_path") or row.get("source_field") or row.get("field") or row.get("key")
            )
            if path in self.allowed:
                filtered.append(row)
        return filtered


def _profile_view(profile: Mapping[str, Any] | None, allowed: set[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    def walk(source: Mapping[str, Any], target: dict[str, Any], prefix: str = "") -> None:
        for key, value in source.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, Mapping):
                child: dict[str, Any] = {}
                walk(value, child, path)
                if child:
                    target[str(key)] = child
            elif path in allowed:
                target[str(key)] = value
    if isinstance(profile, Mapping):
        walk(profile, result)
    return result


def scope_planner_result_for_information_gap_loop(
    planner_result: Mapping[str, Any], decision: NextStepDecision, *,
    planning_input: Mapping[str, Any] | None = None,
    profile: Mapping[str, Any] | None = None,
) -> ScopedPlannerResult:
    """Filter Planner gaps before #267 can persist questions."""
    actionable = {DecisionStatus.WAITING_FOR_NEXT_STEP_INPUT, DecisionStatus.FULL_WORKFLOW_INPUTS_REQUIRED}
    if decision.status not in actionable or not decision.missing_external_field_paths:
        return ScopedPlannerResult(False, "NO_ACTIONABLE_INPUT_GAP", (), decision.deferred_field_paths,
                                   decision.decision_sha256)
    if not isinstance(planning_input, Mapping):
        return ScopedPlannerResult(False, "ORIGINAL_PLANNING_INPUT_REQUIRED", (),
                                   decision.missing_external_field_paths, decision.decision_sha256)
    allowed = set(decision.missing_external_field_paths)
    rows = planner_result.get("evidence_gaps", ())
    included = [
        dict(row) for row in rows if isinstance(row, Mapping)
        and (row.get("field_path") or row.get("path")) in allowed
        and str(row.get("code") or "").upper() in _MISSING_CODES
    ] if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes)) else []
    paths = tuple(dict.fromkeys(str(r.get("field_path") or r.get("path")) for r in included))
    if not included:
        return ScopedPlannerResult(False, "NO_MATCHING_PLANNER_GAPS", (), tuple(allowed), decision.decision_sha256)
    scoped = dict(planner_result)
    scoped["evidence_gaps"] = included
    scoped["implementation_gaps"] = []
    scoped["owner_decision_requirements"] = []
    scoped["decision_proposals"] = []
    scoped["next_step_policy"] = {
        "schema": decision.schema, "schema_version": decision.schema_version,
        "request_mode": decision.request_mode.value, "next_step_id": decision.next_step_id,
        "decision_sha256": decision.decision_sha256, "scoped_field_paths": list(paths),
        "deferred_field_paths": list(decision.deferred_field_paths),
    }
    scoped_input = _DigestPreservingPlanningInput(planning_input, set(paths))
    if canonical_sha256(scoped_input) != canonical_sha256(planning_input):
        raise NextStepPolicyError("scoping changed the Planning Input digest")
    return ScopedPlannerResult(
        True, "SCOPED_TO_POLICY_ACTIONABLE_FIELDS", paths,
        tuple(p for p in decision.missing_external_field_paths if p not in paths),
        decision.decision_sha256, scoped, scoped_input, _profile_view(profile, set(paths)),
    )
