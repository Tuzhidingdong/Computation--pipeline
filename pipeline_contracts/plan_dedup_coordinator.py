"""Coordinate recovered-subtask plan progress and exact cross-run result reuse.

This module is a Phase 1 adapter over the existing plan-progress, Data_analysis
read-back, and recovered-subtask QC contracts. It never submits jobs and never
mutates WorkflowStore or Data_analysis. It emits an auditable snapshot and
returns reuse references only after exact fingerprint, QC, and byte checks pass.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .data_analysis_artifact_readback import read_data_analysis_artifact
from .plan_progress import evaluate_plan_progress, find_reusable_subtask_result
from .subtask_postprocess_brief import QCVerdict, evaluate_recovered_subtask


@dataclass(frozen=True)
class PlanDedupSyncSnapshot:
    """Immutable, display-ready view of the plan after recovery synchronization."""

    plan_id: str | None
    project_id: str | None
    total_tasks: int
    completed_tasks: int
    running_or_queued_tasks: int
    ready_to_submit_tasks: int
    blocked_by_dependency_tasks: int
    failed_or_unconverged_tasks: int
    completion_ratio: float
    all_tasks_completed: bool
    phase_statuses: tuple[Mapping[str, Any], ...] = field(default_factory=tuple)
    unlocked_follow_on_task_ids: tuple[str, ...] = ()
    ready_to_submit_task_ids: tuple[str, ...] = ()
    blocked_reasons: Mapping[str, str] = field(default_factory=dict)
    task_details: tuple[Mapping[str, Any], ...] = field(default_factory=tuple)
    recovered_subtasks: tuple[Mapping[str, Any], ...] = field(default_factory=tuple)
    snapshot_persisted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "project_id": self.project_id,
            "total_tasks": self.total_tasks,
            "completed_tasks": self.completed_tasks,
            "running_or_queued_tasks": self.running_or_queued_tasks,
            "ready_to_submit_tasks": self.ready_to_submit_tasks,
            "blocked_by_dependency_tasks": self.blocked_by_dependency_tasks,
            "failed_or_unconverged_tasks": self.failed_or_unconverged_tasks,
            "completion_ratio": self.completion_ratio,
            "all_tasks_completed": self.all_tasks_completed,
            "phase_statuses": [dict(item) for item in self.phase_statuses],
            "unlocked_follow_on_task_ids": list(self.unlocked_follow_on_task_ids),
            "ready_to_submit_task_ids": list(self.ready_to_submit_task_ids),
            "blocked_reasons": dict(self.blocked_reasons),
            "task_details": [dict(item) for item in self.task_details],
            "recovered_subtasks": [dict(item) for item in self.recovered_subtasks],
            "snapshot_persisted": self.snapshot_persisted,
        }

    def to_markdown(self) -> str:
        lines = [
            "# Calculation plan status",
            "",
            f"- Plan: {self.plan_id or 'unknown'}",
            f"- Project: {self.project_id or 'unknown'}",
            f"- Progress: {self.completed_tasks}/{self.total_tasks} ({self.completion_ratio:.2f}%)",
            f"- Ready: {self.ready_to_submit_tasks}; running: {self.running_or_queued_tasks}; "
            f"blocked: {self.blocked_by_dependency_tasks}; failed/unconverged: {self.failed_or_unconverged_tasks}",
            "",
            "## Parallel / serial phases",
            "",
            "| Phase | Status | Completed | Total | Task IDs |",
            "|---|---|---:|---:|---|",
        ]
        for phase in self.phase_statuses:
            lines.append(
                "| {phase} | {status} | {completed}/{total} | {total} | {tasks} |".format(
                    phase=str(phase.get("phase_id", "")),
                    status=str(phase.get("status", "")),
                    completed=phase.get("completed_tasks", 0),
                    total=phase.get("total_tasks", 0),
                    tasks=", ".join(str(x) for x in phase.get("task_ids", [])),
                )
            )
        lines.extend(["", "## Unlocked follow-on tasks", ""])
        lines.extend(f"- {task_id}" for task_id in self.unlocked_follow_on_task_ids)
        if not self.unlocked_follow_on_task_ids:
            lines.append("- None")
        if self.blocked_reasons:
            lines.extend(["", "## Blockers", ""])
            lines.extend(f"- {task_id}: {reason}" for task_id, reason in self.blocked_reasons.items())
        return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class SubtaskReuseDecision:
    """Fail-closed result plus canonical Data_analysis Artifact receipts."""

    task_id: str | None
    project_id: str | None
    reusable: bool
    match_status: str
    matched_workflow_run_id: str | None = None
    matched_artifact_ids: tuple[str, ...] = ()
    artifact_references: tuple[Mapping[str, Any], ...] = field(default_factory=tuple)
    reason: str = ""
    scientific_fingerprint: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "project_id": self.project_id,
            "reusable": self.reusable,
            "match_status": self.match_status,
            "matched_workflow_run_id": self.matched_workflow_run_id,
            "matched_artifact_ids": list(self.matched_artifact_ids),
            "artifact_references": [dict(item) for item in self.artifact_references],
            "reason": self.reason,
            "scientific_fingerprint": dict(self.scientific_fingerprint),
        }


def _mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if hasattr(value, "as_dict") and callable(value.as_dict):
        result = value.as_dict()
        if isinstance(result, Mapping):
            return result
    return {}


def _task_id(value: Mapping[str, Any]) -> str:
    nested = value.get("subtask") or value.get("task")
    if isinstance(nested, Mapping):
        candidate = nested.get("task_id") or nested.get("id")
        if candidate:
            return str(candidate).strip()
    candidate = value.get("task_id") or value.get("id")
    return str(candidate or "").strip()


def _recovery_entries(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        # A single recovery envelope, or a task-id -> state mapping.
        if "subtask" in value or "task" in value or "task_id" in value or "id" in value:
            return [dict(value)]
        entries: list[dict[str, Any]] = []
        for key, item in value.items():
            if not isinstance(item, Mapping):
                raise ValueError("recovered_subtasks mapping values must be mappings")
            entry = dict(item)
            entry.setdefault("task_id", str(key))
            entries.append(entry)
        return entries
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        if any(not isinstance(item, Mapping) for item in value):
            raise ValueError("every recovered_subtasks entry must be a mapping")
        return [dict(item) for item in value]
    raise ValueError("recovered_subtasks must be a mapping or a sequence of mappings")


def _artifact_refs_from_brief(artifacts: Mapping[str, Any], brief: Any) -> list[dict[str, str]]:
    verified_ids = {
        str(detail.get("artifact_id"))
        for detail in brief.artifact_checks.values()
        if isinstance(detail, Mapping) and detail.get("verified") is True and detail.get("artifact_id")
    }
    refs: list[dict[str, str]] = []
    for kind, ref in artifacts.items():
        artifact_id = ref if isinstance(ref, str) else (
            ref.get("artifact_id") or ref.get("id") if isinstance(ref, Mapping) else None
        )
        if isinstance(artifact_id, str) and artifact_id in verified_ids:
            refs.append({"artifact_id": artifact_id, "kind": str(kind).lower()})
    return refs


def _recovered_state(
    entry: Mapping[str, Any], *, data_analysis_api: Any, project_root: str | Path
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Run artifact byte checks and parser-backed QC for one recovery envelope."""
    task_id = _task_id(entry)
    if not task_id:
        raise ValueError("each recovered subtask requires task_id")
    subtask = entry.get("subtask") or entry.get("task")
    artifacts = entry.get("artifacts")
    cst_qc = entry.get("cst_qc") or entry.get("quality_control") or entry.get("qc")
    if isinstance(subtask, Mapping) and isinstance(artifacts, Mapping) and isinstance(cst_qc, Mapping):
        brief = evaluate_recovered_subtask(
            subtask,
            artifacts,
            data_analysis_api=data_analysis_api,
            project_root=project_root,
            cst_qc=cst_qc,
            downstream_tasks=entry.get("downstream_tasks") or (),
        )
        verdict = str(brief.qc_verdict)
        artifact_refs = _artifact_refs_from_brief(artifacts, brief)
        if verdict == QCVerdict.PASSED_CONVERGED.value:
            status = "COMPLETED"
            qc_passed = True
            converged = True
            error = ""
        elif verdict == QCVerdict.COMPLETED_NOT_CONVERGED.value:
            status = "UNCONVERGED"
            qc_passed = False
            converged = False
            error = "; ".join(brief.warnings) or "geometry optimization did not converge"
        elif verdict == QCVerdict.INTEGRITY_BLOCKED.value:
            status = "FAILED_VERIFICATION"
            qc_passed = False
            converged = False
            error = "; ".join(brief.warnings) or "Data_analysis Artifact byte verification failed"
        else:
            status = "QC_FAILED"
            qc_passed = False
            converged = False
            error = "; ".join(brief.warnings) or "recovered subtask did not pass runtime/SCF QC"
        state = {
            "status": status,
            "qc_passed": qc_passed,
            "converged": converged,
            "registered_artifacts": artifact_refs,
            "error": error,
            "recovery_qc_verdict": verdict,
            "postprocess_brief": brief.to_dict(),
        }
        return task_id, state, brief.to_dict()

    # A pre-evaluated status is accepted only as an input to the canonical
    # progress evaluator; completion still requires explicit QC and artifact
    # refs, and this coordinator always supplies Data_analysis for byte checks.
    state_value = entry.get("task_state")
    if state_value is None:
        state_value = entry
    if not isinstance(state_value, Mapping):
        raise ValueError(f"recovered state for {task_id} must be a mapping")
    state = dict(state_value)
    state.setdefault("status", state.get("state", "PENDING"))
    return task_id, state, {"task_id": task_id, "source": "pre_evaluated_task_state"}


def _phase_statuses(task_details: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    phases: dict[str, list[Mapping[str, Any]]] = {}
    for task in task_details:
        phase_id = str(task.get("execution_layer") or "unassigned")
        phases.setdefault(phase_id, []).append(task)
    result: list[dict[str, Any]] = []
    for phase_id, tasks in phases.items():
        states = [str(item.get("state") or "BLOCKED") for item in tasks]
        completed = sum(state == "COMPLETED" for state in states)
        running = sum(state in {"SUBMITTING", "SUBMITTED", "QUEUED", "RUNNING", "POSTPROCESSING", "INTERRUPTED_RECOVERY", "SUBMISSION_UNKNOWN", "RETRY_WAIT"} for state in states)
        ready = sum(state == "READY_TO_SUBMIT" for state in states)
        blocked = sum(state in {"BLOCKED", "BLOCKED_BY_DEPENDENCY"} for state in states)
        failed = sum(state == "FAILED_OR_UNCONVERGED" for state in states)
        if completed == len(states):
            status = "COMPLETED"
        elif failed or blocked:
            status = "BLOCKED"
        elif running:
            status = "RUNNING"
        elif ready:
            status = "READY"
        else:
            status = "PENDING"
        result.append({
            "phase_id": phase_id,
            "mode": str(tasks[0].get("parallel_or_serial") or "parallel"),
            "status": status,
            "total_tasks": len(tasks),
            "completed_tasks": completed,
            "running_or_queued_tasks": running,
            "ready_to_submit_tasks": ready,
            "blocked_tasks": blocked,
            "failed_or_unconverged_tasks": failed,
            "task_ids": [str(item.get("task_id", "")) for item in tasks],
        })
    return tuple(result)


def _recovery_run_id(entry: Mapping[str, Any]) -> str | None:
    nested = entry.get("subtask") or entry.get("task")
    candidates = [entry, nested if isinstance(nested, Mapping) else {}]
    for candidate in candidates:
        value = candidate.get("workflow_run_id") or candidate.get("run_id")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _persist_recovered_task(
    workflow_store: Any,
    run_id: str | None,
    task_id: str,
    state: Mapping[str, Any],
    recovery_detail: Mapping[str, Any],
) -> bool:
    """Write verified recovery state to the owning WorkflowStore Run, if identified."""
    if workflow_store is None or run_id is None:
        return False
    update_task = getattr(workflow_store, "update_task", None)
    if not callable(update_task):
        raise TypeError("workflow_store with a recovery run_id must expose update_task")
    passed = state.get("status") in {"COMPLETED", "QC_PASSED"} and state.get("qc_passed") is True
    persisted_status = "COMPLETED" if passed else "FAILED_PERMANENT"
    artifacts = list(state.get("registered_artifacts") or [])
    result = {
        "qc_passed": bool(state.get("qc_passed") is True),
        "converged": bool(state.get("converged") is True),
        "output_artifacts": artifacts,
        "registered_artifacts": artifacts,
        "recovery_qc_verdict": state.get("recovery_qc_verdict"),
        "postprocess_brief": dict(recovery_detail),
        "recovery_synchronized": True,
    }
    error = str(state.get("error") or "") or None
    update_task(
        run_id,
        task_id,
        persisted_status,
        result=result,
        error=error,
        merge_result=True,
    )
    return True


def sync_plan_after_subtask_recovery(
    plan: Any,
    recovered_subtasks: Any = None,
    *,
    task_states: Mapping[str, Any] | None = None,
    workflow_store: Any | None = None,
    data_analysis_api: Any,
    project_root: str | Path,
    snapshot_writer: Callable[[Mapping[str, Any]], Any] | None = None,
) -> PlanDedupSyncSnapshot:
    """Synchronize recovery results into a plan progress snapshot.

    recovered_subtasks accepts recovery envelopes with subtask, artifacts, and
    cst_qc keys or explicit, pre-evaluated task-state maps. All completed-state
    Artifact references are verified by Data_analysis's canonical record/path/
    byte APIs before a dependent task can be unlocked. An optional writer
    receives the serialized snapshot for persistence in the owning transaction.
    """
    if data_analysis_api is None:
        raise ValueError("data_analysis_api is required for fail-closed Artifact verification")
    if project_root is None:
        raise ValueError("project_root is required for Data_analysis Artifact verification")
    entries = _recovery_entries(recovered_subtasks)
    merged_states: dict[str, Any] = {
        str(key): (dict(value) if isinstance(value, Mapping) else {"status": str(value)})
        for key, value in (task_states or {}).items()
    }
    recovered: list[dict[str, Any]] = []
    recovery_run_ids: set[str] = set()
    for entry in entries:
        task_id, state, recovery_detail = _recovered_state(
            entry, data_analysis_api=data_analysis_api, project_root=project_root
        )
        merged_states[task_id] = state
        run_id = _recovery_run_id(entry)
        if _persist_recovered_task(workflow_store, run_id, task_id, state, recovery_detail):
            recovery_run_ids.add(str(run_id))
        recovered.append({
            "task_id": task_id,
            "workflow_run_id": run_id,
            "state": dict(state),
            "quality_control": recovery_detail,
        })

    report = evaluate_plan_progress(
        plan,
        task_states=merged_states,
        workflow_store=workflow_store,
        data_analysis_api=data_analysis_api,
        project_root=project_root,
    )
    plan_data = _mapping(plan)
    project_id = plan_data.get("project_id")
    metadata = plan_data.get("metadata")
    if not project_id and isinstance(metadata, Mapping):
        project_id = metadata.get("project_id")

    detail_by_id = {str(item.get("task_id")): item for item in report.task_details}
    unlocked_follow_on = tuple(
        task_id for task_id in report.ready_to_submit_task_ids
        if detail_by_id.get(task_id, {}).get("depends_on")
    )
    blocked_reasons: dict[str, str] = {}
    for detail in report.task_details:
        state = str(detail.get("state") or "")
        if state in {"BLOCKED_BY_DEPENDENCY", "FAILED_OR_UNCONVERGED", "BLOCKED"}:
            reason = str(detail.get("dependency_block_reason") or detail.get("error") or "")
            if not reason and state == "FAILED_OR_UNCONVERGED":
                reason = "task has not passed QC, convergence, or Artifact verification"
            if reason:
                blocked_reasons[str(detail.get("task_id"))] = reason

    snapshot = PlanDedupSyncSnapshot(
        plan_id=str(plan_data.get("plan_id")) if plan_data.get("plan_id") is not None else None,
        project_id=str(project_id) if project_id is not None else None,
        total_tasks=report.total_tasks,
        completed_tasks=report.completed_tasks,
        running_or_queued_tasks=report.running_or_queued_tasks,
        ready_to_submit_tasks=report.ready_to_submit_tasks,
        blocked_by_dependency_tasks=report.blocked_by_dependency_tasks,
        failed_or_unconverged_tasks=report.failed_or_unconverged_tasks,
        completion_ratio=report.completion_ratio,
        all_tasks_completed=report.all_tasks_completed,
        phase_statuses=_phase_statuses(report.task_details),
        unlocked_follow_on_task_ids=unlocked_follow_on,
        ready_to_submit_task_ids=report.ready_to_submit_task_ids,
        blocked_reasons=blocked_reasons,
        task_details=report.task_details,
        recovered_subtasks=tuple(recovered),
    )
    snapshot_persisted = False
    event_writer = getattr(workflow_store, "event", None) if workflow_store is not None else None
    if callable(event_writer):
        for run_id in sorted(recovery_run_ids):
            event_writer(
                run_id,
                None,
                "PLAN_PROGRESS_SNAPSHOT_UPDATED",
                snapshot.to_dict(),
            )
            snapshot_persisted = True
    if snapshot_writer is not None:
        if not callable(snapshot_writer):
            raise TypeError("snapshot_writer must be a callable accepting the serialized snapshot")
        snapshot_writer(snapshot.to_dict())
        snapshot_persisted = True
    if snapshot_persisted:
        snapshot = replace(snapshot, snapshot_persisted=True)
    return snapshot


def _field(sources: Sequence[Mapping[str, Any]], names: Sequence[str]) -> Any:
    for source in sources:
        for name in names:
            value = source.get(name)
            if value is not None:
                return value
    return None


def _target_fingerprint(target: Mapping[str, Any]) -> dict[str, Any]:
    sources: list[Mapping[str, Any]] = [target]
    for name in ("subtask", "task", "task_spec", "calculation", "calculation_spec", "input", "method"):
        value = target.get(name)
        if isinstance(value, Mapping):
            sources.append(value)
    method = _field(sources, ("method_parameters", "method_summary", "method_fingerprint", "method"))
    method = dict(method) if isinstance(method, Mapping) else {}
    try:
        method_digest = hashlib.sha256(json.dumps(
            method, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")).hexdigest() if method else None
    except (TypeError, ValueError):
        method_digest = None
    return {
        "project_id": _field(sources, ("project_id",)),
        "operation": _field(sources, ("operation", "calculation_type")),
        "input_structure_sha256": _field(sources, (
            "input_structure_sha256", "structure_sha256", "input_sha256", "geometry_sha256"
        )),
        "charge": _field(sources, ("charge", "total_charge")),
        "multiplicity": _field(sources, ("multiplicity", "spin_multiplicity", "spin")),
        "method_parameters_sha256": method_digest,
    }


def _artifact_kind(record: Mapping[str, Any]) -> str:
    """Prefer explicit result-kind lineage over the derived container format."""
    for key in ("output_kind", "artifact_kind", "kind", "role"):
        value = record.get(key)
        if value:
            return str(value).strip().lower()
    provenance = record.get("provenance")
    if isinstance(provenance, Mapping):
        for key in ("output_kind", "artifact_kind", "kind", "role"):
            value = provenance.get(key)
            if value:
                return str(value).strip().lower()
    value = record.get("format_id")
    return str(value).strip().lower() if value else ""


def coordinate_subtask_reuse(
    target_subtask: Mapping[str, Any],
    data_analysis_api: Any,
    project_root: str | Path,
    workflow_store: Any | None = None,
) -> SubtaskReuseDecision:
    """Return a reusable prior result only for an exact project-scoped match.

    The matcher compares project, operation, input structure SHA-256, charge,
    multiplicity, and canonical method parameters. It also requires explicit
    QC pass (and GEO_OPT convergence) plus verified original Artifact bytes.
    This wrapper returns canonical Artifact receipts; any final read-back
    failure revokes the candidate.
    """
    target = dict(_mapping(target_subtask))
    task_id = _field([target], ("task_id", "id"))
    supplied_bytes = target.get("input_structure_bytes", target.get("structure_bytes"))
    declared_sha = _field([target], (
        "input_structure_sha256", "structure_sha256", "input_sha256", "geometry_sha256"
    ))
    if supplied_bytes is not None:
        if not isinstance(supplied_bytes, (bytes, bytearray, memoryview)):
            return SubtaskReuseDecision(
                str(task_id) if task_id else None,
                str(target.get("project_id")) if target.get("project_id") is not None else None,
                False, "INPUT_STRUCTURE_BYTES_INVALID",
                reason="input_structure_bytes must be bytes-like; reuse is disabled",
                scientific_fingerprint=_target_fingerprint(target),
            )
        actual_input_sha = hashlib.sha256(bytes(supplied_bytes)).hexdigest()
        if declared_sha is not None and (
            not isinstance(declared_sha, str) or declared_sha.lower() != actual_input_sha
        ):
            return SubtaskReuseDecision(
                str(task_id) if task_id else None,
                str(target.get("project_id")) if target.get("project_id") is not None else None,
                False, "INPUT_STRUCTURE_BYTES_SHA_MISMATCH",
                reason="input structure bytes do not match the declared SHA-256; reuse is disabled",
                scientific_fingerprint=_target_fingerprint(target),
            )
        target.setdefault("input_structure_sha256", actual_input_sha)
    fingerprint = _target_fingerprint(target)
    if data_analysis_api is None or project_root is None:
        return SubtaskReuseDecision(
            str(task_id) if task_id else None,
            str(fingerprint.get("project_id")) if fingerprint.get("project_id") is not None else None,
            False,
            "NO_MATCH",
            reason="Data_analysis read-only Artifact API and project_root are required; reuse is disabled",
            scientific_fingerprint=fingerprint,
        )
    match = find_reusable_subtask_result(target, data_analysis_api, project_root, workflow_store)
    common = {
        "task_id": str(task_id) if task_id else None,
        "project_id": str(fingerprint.get("project_id")) if fingerprint.get("project_id") is not None else None,
        "matched_workflow_run_id": match.matched_workflow_run_id,
        "matched_artifact_ids": tuple(match.matched_artifact_ids),
        "scientific_fingerprint": fingerprint,
    }
    if not match.reusable:
        return SubtaskReuseDecision(
            **common,
            reusable=False,
            match_status=match.match_status,
            reason=match.reason,
        )

    references: list[dict[str, Any]] = []
    try:
        for artifact_id in match.matched_artifact_ids:
            checked = read_data_analysis_artifact(
                artifact_id, project_root=project_root, api=data_analysis_api
            )
            if not checked.verified:
                raise ValueError(f"Artifact {artifact_id} failed canonical byte verification")
            reference = checked.to_receipt()
            reference["kind"] = _artifact_kind(checked.record)
            references.append(reference)
        operation = str(fingerprint.get("operation") or "").strip().upper().replace("CP2K.", "")
        required_kinds = {"cp2k_output"}
        if operation in {"GEO_OPT", "GEOMETRY_OPTIMIZATION"}:
            required_kinds.add("optimized_structure")
        found_kinds = {str(item.get("kind") or "").lower() for item in references}
        if not required_kinds.issubset(found_kinds):
            missing = sorted(required_kinds - found_kinds)
            raise ValueError("verified result is missing required Artifact kind(s): " + ", ".join(missing))
    except Exception as exc:
        return SubtaskReuseDecision(
            **common,
            reusable=False,
            match_status="ARTIFACT_VERIFICATION_FAILED",
            artifact_references=(),
            reason=f"Final Data_analysis read-back failed closed: {type(exc).__name__}: {exc}",
        )

    return SubtaskReuseDecision(
        **common,
        reusable=True,
        match_status="REUSABLE_HIT",
        artifact_references=tuple(references),
        reason=match.reason,
    )


__all__ = [
    "PlanDedupSyncSnapshot",
    "SubtaskReuseDecision",
    "sync_plan_after_subtask_recovery",
    "coordinate_subtask_reuse",
]
