"""Read-only subtask de-duplication and calculation-plan DAG progress reporting.

The module deliberately does not mutate WorkflowStore or Data_analysis. A
candidate is reusable only after its complete scientific identity, QC gates,
and original Artifact bytes have been verified through Data_analysis' public
read-back facade.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping, Sequence


_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_ACTIVE_STATES = {
    "SUBMITTING", "SUBMITTED", "QUEUED", "RUNNING", "POSTPROCESSING",
    "INTERRUPTED_RECOVERY", "SUBMISSION_UNKNOWN", "RETRY_WAIT",
}
_FAILED_STATES = {
    "FAILED", "FAILED_PERMANENT", "FAILED_INFRASTRUCTURE", "CANCELLED",
    "UNCONVERGED", "QC_FAILED", "FAILED_VERIFICATION",
}
_COMPLETED_STATES = {"COMPLETED", "QC_PASSED"}
_OPERATION_ALIASES = {
    "CP2K.GEO_OPT": "GEO_OPT", "GEO_OPT": "GEO_OPT",
    "GEOMETRY_OPTIMIZATION": "GEO_OPT", "CP2K.ENERGY": "ENERGY",
    "ENERGY": "ENERGY", "CP2K.PDOS": "PDOS", "PDOS": "PDOS",
    "CP2K.CUBE": "CUBE", "CUBE": "CUBE",
}


def _json_fingerprint(value: Any) -> str:
    try:
        payload = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("method parameters must be finite JSON-compatible values") from exc
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _as_mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if hasattr(value, "as_dict") and callable(value.as_dict):
        result = value.as_dict()
        return result if isinstance(result, Mapping) else {}
    return {}


def _json_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def _first(sources: Sequence[Mapping[str, Any]], names: Sequence[str]) -> Any:
    for source in sources:
        for name in names:
            if name in source and source[name] is not None:
                return source[name]
    return None


def _nested_sources(value: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    sources: list[Mapping[str, Any]] = [value]
    for key in (
        "provenance", "metadata", "calculation", "calculation_spec",
        "subtask", "task", "task_spec", "input", "parameters", "method",
        "quality_control", "qc", "cst", "structure", "user_supplied_input_handoff",
        "prepared_input_handoff", "handoff",
    ):
        nested = value.get(key)
        if isinstance(nested, Mapping):
            sources.append(nested)
            # CalculationPlan.structure and compiled task.input carry the
            # structure digest as a scoped sha256 field. Normalize only
            # those two containers; never treat an arbitrary nested SHA (for
            # example, a CP2K deck digest) as the geometry identity.
            if key in {"input", "structure"}:
                digest = nested.get("input_structure_sha256") or nested.get("sha256")
                if isinstance(digest, str):
                    sources.append({"input_structure_sha256": digest})
    return sources


def _operation(value: Any) -> str:
    text = str(value or "").strip().upper()
    return _OPERATION_ALIASES.get(text, text)


def _normalise_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    sources = _nested_sources(spec)
    task_id = _first(sources, ("task_id", "id"))
    operation = _operation(_first(sources, ("operation", "calculation_type")))
    input_sha = _first(
        sources, ("input_structure_sha256", "structure_sha256", "input_sha256", "geometry_sha256")
    )
    project_id = _first(sources, ("project_id",))
    charge = _first(sources, ("charge", "total_charge"))
    multiplicity = _first(sources, ("multiplicity", "spin_multiplicity", "spin"))
    method_parameters = _first(
        sources, ("method_parameters", "method_summary", "method_fingerprint", "method")
    )
    if not isinstance(method_parameters, Mapping):
        method_parameters = spec.get("parameters")
    if not isinstance(method_parameters, Mapping):
        method_parameters = {}
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("target subtask task_id is required")
    if operation not in {"GEO_OPT", "ENERGY", "PDOS", "CUBE"}:
        raise ValueError(f"unsupported or missing subtask operation: {operation or '<empty>'}")
    if not isinstance(input_sha, str) or not _SHA256.fullmatch(input_sha):
        raise ValueError("input structure SHA-256 must be a 64-character hexadecimal digest")
    if not isinstance(project_id, str) or not project_id.strip():
        raise ValueError("project_id is required for project-scoped de-duplication")
    if type(charge) is not int:
        raise ValueError("integer charge is required")
    if type(multiplicity) is not int or multiplicity < 1:
        raise ValueError("positive integer spin multiplicity is required")
    method_parameters = dict(method_parameters)
    if not method_parameters:
        raise ValueError("non-empty method_parameters summary is required for fail-closed matching")
    keys = {str(key).lower() for key in method_parameters}
    if not keys.intersection({"functional", "xc", "exchange_correlation"}):
        raise ValueError("method_parameters must identify the functional")
    if not keys.intersection({"basis", "basis_set", "basis_sets"}):
        raise ValueError("method_parameters must identify the basis set")
    if not keys.intersection({"pseudopotential", "pseudo_potential", "potential", "potential_file"}):
        raise ValueError("method_parameters must identify the pseudopotential/potential")
    if not keys.intersection({"cutoff", "cutoff_energy", "cutoff_ry", "cutoff_ev", "plane_wave_cutoff"}):
        raise ValueError("method_parameters must identify the cutoff energy")
    method_hash = _json_fingerprint(method_parameters)
    return {
        "task_id": task_id.strip(), "operation": operation,
        "input_structure_sha256": input_sha.lower(), "project_id": project_id.strip(),
        "charge": charge, "multiplicity": multiplicity,
        "method_parameters": method_parameters, "method_parameters_sha256": method_hash,
    }


@dataclass(frozen=True)
class SubtaskDeduplicationResult:
    reusable: bool
    match_status: str
    matched_artifact_ids: tuple[str, ...] = ()
    matched_workflow_run_id: str | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["matched_artifact_ids"] = list(self.matched_artifact_ids)
        return value


@dataclass(frozen=True)
class PlanProgressReport:
    total_tasks: int
    completed_tasks: int
    running_or_queued_tasks: int
    ready_to_submit_tasks: int
    blocked_by_dependency_tasks: int
    failed_or_unconverged_tasks: int
    completion_ratio: float
    all_tasks_completed: bool
    task_details: tuple[Mapping[str, Any], ...] = field(default_factory=tuple)
    ready_to_submit_task_ids: tuple[str, ...] = ()
    blocked_task_ids: tuple[str, ...] = ()
    failed_task_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_tasks": self.total_tasks, "completed_tasks": self.completed_tasks,
            "running_or_queued_tasks": self.running_or_queued_tasks,
            "ready_to_submit_tasks": self.ready_to_submit_tasks,
            "blocked_by_dependency_tasks": self.blocked_by_dependency_tasks,
            "failed_or_unconverged_tasks": self.failed_or_unconverged_tasks,
            "completion_ratio": self.completion_ratio,
            "all_tasks_completed": self.all_tasks_completed,
            "ready_to_submit_task_ids": list(self.ready_to_submit_task_ids),
            "blocked_task_ids": list(self.blocked_task_ids),
            "failed_task_ids": list(self.failed_task_ids),
            "task_details": [dict(item) for item in self.task_details],
        }

    def to_markdown(self) -> str:
        lines = [
            "# Calculation plan progress", "",
            "| Metric | Count / value |", "|---|---:|",
            f"| Total tasks | {self.total_tasks} |",
            f"| Completed | {self.completed_tasks} |",
            f"| Running / queued | {self.running_or_queued_tasks} |",
            f"| Ready to submit | {self.ready_to_submit_tasks} |",
            f"| Blocked by dependency | {self.blocked_by_dependency_tasks} |",
            f"| Failed / unconverged | {self.failed_or_unconverged_tasks} |",
            f"| Completion | {self.completion_ratio:.1f}% |",
            f"| All tasks completed | {'yes' if self.all_tasks_completed else 'no'} |", "",
            "| Task ID | Name / system | Layer | State | Artifact IDs | Dependency blocker |",
            "|---|---|---|---|---|---|",
        ]
        for item in self.task_details:
            values = [
                item.get("task_id", ""),
                f"{item.get('name', '')} / {item.get('system_label', '')}".strip(" /"),
                item.get("execution_layer", ""), item.get("state", ""),
                ", ".join(item.get("registered_artifact_ids", ())),
                item.get("dependency_block_reason", ""),
            ]
            lines.append("| " + " | ".join(str(v).replace("|", "\\|").replace("\n", " ") for v in values) + " |")
        return "\n".join(lines)


def _iter_workflow_task_rows(workflow_store: Any) -> list[dict[str, Any]]:
    """Read persisted history using SELECT only; no WorkflowStore mutation."""
    if workflow_store is None:
        return []
    for method_name in ("iter_task_history", "list_task_history", "completed_task_history"):
        method = getattr(workflow_store, method_name, None)
        if callable(method):
            try:
                rows = method()
                return [dict(row) for row in rows if isinstance(row, Mapping)]
            except Exception:
                return []
    connection = getattr(workflow_store, "_db", None)
    if connection is None or not callable(getattr(connection, "execute", None)):
        return []
    try:
        rows = connection.execute(
            "SELECT r.run_id, r.plan_id, r.plan_json, r.status AS run_status, "
            "r.updated_at AS run_updated_at, t.task_id, t.task_json, t.status AS task_status, "
            "t.result_json, t.error, t.updated_at AS task_updated_at "
            "FROM workflow_runs AS r JOIN workflow_tasks AS t ON t.run_id = r.run_id "
            "ORDER BY t.updated_at DESC"
        ).fetchall()
    except Exception:
        return []
    result: list[dict[str, Any]] = []
    for row in rows:
        try:
            result.append(dict(row))
        except (TypeError, ValueError):
            continue
    return result


def _workflow_candidate_groups(workflow_store: Any) -> dict[str, dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for row in _iter_workflow_task_rows(workflow_store):
        task = _json_mapping(row.get("task_json"))
        result = _json_mapping(row.get("result_json"))
        plan = _json_mapping(row.get("plan_json"))
        plan_metadata = _as_mapping(plan.get("metadata"))
        run_id = row.get("run_id")
        task_id = row.get("task_id") or task.get("task_id")
        if not run_id or not task_id:
            continue
        key = f"{run_id}:{task_id}"
        output_refs: list[Any] = []
        # Energy post-processing keeps Data_analysis-derived outputs in the
        # legacy output_artifacts field and the original CP2K bytes in the
        # explicit execution_output_artifacts field. Both are valid registered
        # references, but dedup must select the source cp2k_output role.
        for output_key in (
            "execution_output_artifacts", "output_artifacts",
            "analysis_derived_artifacts", "artifacts",
        ):
            raw_refs = result.get(output_key) or []
            if isinstance(raw_refs, Mapping):
                raw_refs = [raw_refs]
            if isinstance(raw_refs, (list, tuple)):
                output_refs.extend(item for item in raw_refs if isinstance(item, Mapping))
        group = groups.setdefault(key, {
            "key": key, "workflow_run_id": str(run_id), "task_id": str(task_id),
            "task_status": str(row.get("task_status") or "").upper(),
            "run_status": str(row.get("run_status") or "").upper(),
            "task": task, "result": result, "plan": plan,
            "project_id": (
                task.get("project_id") or plan.get("project_id") or plan_metadata.get("project_id")
                or _first(_nested_sources(task), ("project_id",))
            ),
            "artifact_hints": {},
            "sources": [
                *_nested_sources(task), *_nested_sources(result), *_nested_sources(plan), plan_metadata
            ],
        })
        for item in output_refs:
            if not isinstance(item, Mapping):
                continue
            artifact_id = item.get("artifact_id") or item.get("id")
            if isinstance(artifact_id, str) and artifact_id:
                group["artifact_hints"][artifact_id] = dict(item)
    return groups


def _list_artifact_records(api: Any, project_root: str | Path) -> list[Mapping[str, Any]]:
    """Use an explicitly exposed, read-only Artifact listing capability if present."""
    if api is None:
        return []
    for name in ("list_artifact_records", "list_artifacts", "query_artifacts"):
        method = getattr(api, name, None)
        if not callable(method):
            continue
        try:
            try:
                value = method(project_root=str(project_root))
            except TypeError:
                value = method(str(project_root))
        except Exception:
            return []
        if isinstance(value, Mapping):
            value = value.get("records", value.get("artifacts", []))
        if isinstance(value, Iterable) and not isinstance(value, (str, bytes, Mapping)):
            return [dict(item) for item in value if isinstance(item, Mapping)]
        return []
    return []


def _artifact_record(api: Any, project_root: str | Path, artifact_id: str) -> Mapping[str, Any]:
    """Read canonical record and bytes through the existing read-back facade."""
    from .data_analysis_artifact_readback import read_data_analysis_artifact
    verified = read_data_analysis_artifact(artifact_id, project_root=project_root, api=api)
    return verified.record


def _artifact_sources(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    sources = _nested_sources(record)
    provenance = record.get("provenance")
    if isinstance(provenance, Mapping):
        sources.extend(_nested_sources(provenance))
    return sources


def _identity_from_sources(sources: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    method = _first(sources, ("method_parameters", "method_summary", "method_fingerprint", "method"))
    if not isinstance(method, Mapping):
        method = {}
    return {
        "project_id": _first(sources, ("project_id",)),
        "operation": _operation(_first(sources, ("operation", "calculation_type"))),
        "input_structure_sha256": _first(
            sources, ("input_structure_sha256", "structure_sha256", "input_sha256", "geometry_sha256")
        ),
        "charge": _first(sources, ("charge", "total_charge")),
        "multiplicity": _first(sources, ("multiplicity", "spin_multiplicity", "spin")),
        "method_parameters": dict(method),
    }


def _identity_matches(target: Mapping[str, Any], candidate: Mapping[str, Any]) -> bool:
    if candidate.get("project_id") != target["project_id"]:
        return False
    if _operation(candidate.get("operation")) != target["operation"]:
        return False
    sha = candidate.get("input_structure_sha256")
    if not isinstance(sha, str) or sha.lower() != target["input_structure_sha256"]:
        return False
    if type(candidate.get("charge")) is not int or candidate["charge"] != target["charge"]:
        return False
    if type(candidate.get("multiplicity")) is not int or candidate["multiplicity"] != target["multiplicity"]:
        return False
    method = candidate.get("method_parameters")
    if not isinstance(method, Mapping) or not method:
        return False
    try:
        return _json_fingerprint(dict(method)) == target["method_parameters_sha256"]
    except ValueError:
        return False


def _qc_passed(sources: Sequence[Mapping[str, Any]]) -> bool:
    value = _first(sources, ("qc_passed", "quality_control_passed", "scientific_qc_passed"))
    if value is True:
        return True
    qc = _first(sources, ("qc", "quality_control"))
    if isinstance(qc, Mapping):
        if qc.get("qc_passed") is True or qc.get("passed") is True:
            return True
        status = str(qc.get("qc_status") or qc.get("status") or "").upper()
        if status in {"PASS", "PASSED", "QC_PASSED"}:
            return True
    cst = _first(sources, ("cst",))
    if isinstance(cst, Mapping):
        return (
            cst.get("program_normal_termination") is True
            and cst.get("scf_converged") is True
        )
    status = str(_first(sources, ("qc_status",)) or "").upper()
    return status in {"PASS", "PASSED", "QC_PASSED"}


def _converged(sources: Sequence[Mapping[str, Any]]) -> bool:
    value = _first(sources, ("converged", "geometry_converged", "optimization_converged"))
    return value is True


def _artifact_kind(record: Mapping[str, Any], hint: Mapping[str, Any] | None = None) -> str:
    hint = hint or {}
    sources = _artifact_sources(record) + [hint]
    kind = _first(sources, ("kind", "artifact_kind", "output_kind", "role"))
    if kind:
        return str(kind).strip().lower()
    fmt = str(record.get("format_id") or "").strip().lower()
    if fmt == "cp2k_output":
        return "cp2k_output"
    if fmt in {"optimized_structure", "optimized-structure"}:
        return "optimized_structure"
    return fmt


def _collect_dedup_groups(api: Any, project_root: str | Path, workflow_store: Any) -> dict[str, dict[str, Any]]:
    groups = _workflow_candidate_groups(workflow_store)
    by_artifact: dict[str, tuple[str, dict[str, Any]]] = {}
    for key, group in groups.items():
        for artifact_id, hint in group["artifact_hints"].items():
            by_artifact[artifact_id] = (key, hint)
    listed = _list_artifact_records(api, project_root)
    for listed_record in listed:
        artifact_id = listed_record.get("artifact_id") or listed_record.get("id")
        if not isinstance(artifact_id, str) or not artifact_id or artifact_id in by_artifact:
            continue
        sources = _artifact_sources(listed_record)
        run_id = _first(sources, ("workflow_run_id", "run_id", "project_run_id"))
        task_id = _first(sources, ("task_id", "subtask_id", "calculation_task_id"))
        group_identity = _first(sources, ("subtask_result_id", "calculation_id", "execution_id"))
        identity = group_identity or (f"{run_id}:{task_id}" if run_id and task_id else task_id or run_id)
        if not identity:
            identity = f"artifact:{artifact_id}"
        key = f"artifact-list:{identity}"
        group = groups.setdefault(key, {
            "key": key, "workflow_run_id": str(run_id) if run_id else None,
            "task_id": str(task_id) if task_id else None, "task_status": "",
            "task": {}, "result": {}, "plan": {},
            "project_id": _first(sources, ("project_id",)),
            "artifact_hints": {}, "sources": sources,
        })
        group["artifact_hints"][artifact_id] = dict(listed_record)
        by_artifact[artifact_id] = (key, dict(listed_record))
    return groups


def find_reusable_subtask_result(
    target_subtask: Mapping[str, Any],
    data_analysis_api: Any,
    project_root: str | Path,
    workflow_store: Any | None = None,
) -> SubtaskDeduplicationResult:
    """Find a prior exact QC-passed result without mutating persistent state.

    Data_analysis must expose its read-only record, path resolver and byte
    stream APIs. It may additionally expose a read-only Artifact listing method.
    Without listing, only Artifact IDs referenced by WorkflowStore history are
    considered.
    """
    try:
        target = _normalise_spec(_as_mapping(target_subtask))
    except Exception as exc:
        return SubtaskDeduplicationResult(
            False, "NO_MATCH", reason=f"Target subtask specification is incomplete: {exc}"
        )
    if data_analysis_api is None:
        return SubtaskDeduplicationResult(False, "NO_MATCH", reason="Data_analysis read-only Artifact API is unavailable")
    groups = _collect_dedup_groups(data_analysis_api, project_root, workflow_store)
    incomplete: list[tuple[list[str], str | None, str]] = []
    for group in groups.values():
        sources = list(group.get("sources") or [])
        sources.extend([group.get("task") or {}, group.get("result") or {}, group.get("plan") or {}])
        candidate = _identity_from_sources(sources)
        if not candidate.get("project_id"):
            candidate["project_id"] = group.get("project_id")
        if not _identity_matches(target, candidate):
            continue
        run_status = str(group.get("run_status") or "").upper()
        if run_status and run_status not in _COMPLETED_STATES:
            incomplete.append((list(group["artifact_hints"]), group.get("workflow_run_id"),
                               f"matching WorkflowRun was not COMPLETED (state={run_status})"))
            continue
        status = str(group.get("task_status") or "").upper()
        if status and status not in _COMPLETED_STATES:
            incomplete.append((list(group["artifact_hints"]), group.get("workflow_run_id"),
                               f"matching historical task was not COMPLETED (state={status})"))
            continue
        if not _qc_passed(sources):
            incomplete.append((list(group["artifact_hints"]), group.get("workflow_run_id"),
                               "matching result has no explicit passed QC evidence"))
            continue
        if target["operation"] == "GEO_OPT" and not _converged(sources):
            incomplete.append((list(group["artifact_hints"]), group.get("workflow_run_id"),
                               "matching GEO_OPT result is not explicitly converged"))
            continue
        required_kinds = {"cp2k_output"}
        if target["operation"] == "GEO_OPT":
            required_kinds.add("optimized_structure")
        verified_ids: list[str] = []
        found_kinds: set[str] = set()
        reasons: list[str] = []
        for artifact_id, hint in group["artifact_hints"].items():
            try:
                record = _artifact_record(data_analysis_api, project_root, artifact_id)
                kind = _artifact_kind(record, hint)
                if kind not in required_kinds:
                    continue
                record_identity = _identity_from_sources(_artifact_sources(record))
                if not _identity_matches(target, record_identity):
                    reasons.append(f"{artifact_id}: canonical Artifact provenance mismatch")
                    continue
                verified_ids.append(artifact_id)
                found_kinds.add(kind)
            except Exception as exc:
                reasons.append(f"{artifact_id}: Artifact verification failed ({type(exc).__name__}: {exc})")
        if required_kinds.issubset(found_kinds):
            return SubtaskDeduplicationResult(
                True, "REUSABLE_HIT", tuple(sorted(verified_ids)),
                str(group.get("workflow_run_id")) if group.get("workflow_run_id") else None,
                "Exact same-project scientific fingerprint; QC passed; required Artifact bytes verified",
            )
        missing = sorted(required_kinds - found_kinds)
        detail = "missing or unverifiable required Artifact kind(s): " + ", ".join(missing)
        if reasons:
            detail += "; " + "; ".join(reasons)
        incomplete.append((sorted(set(verified_ids) | set(group["artifact_hints"])),
                           group.get("workflow_run_id"), detail))
    if incomplete:
        artifacts, run_id, reason = incomplete[0]
        return SubtaskDeduplicationResult(
            False, "INCOMPLETE_OR_UNCONVERGED_FOUND", tuple(artifacts),
            str(run_id) if run_id else None, reason,
        )
    return SubtaskDeduplicationResult(
        False, "NO_MATCH",
        reason="No prior Artifact/WorkflowRun matched the complete project-scoped scientific fingerprint",
    )


def _plan_mapping(plan: Any) -> dict[str, Any]:
    if isinstance(plan, Mapping):
        return dict(plan)
    if hasattr(plan, "as_dict") and callable(plan.as_dict):
        result = plan.as_dict()
        if isinstance(result, Mapping):
            return dict(result)
    raise ValueError("plan must be a CalculationPlan or mapping")


def _plan_task_specs(plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_tasks = plan.get("calculations") or plan.get("tasks") or plan.get("subtasks")
    if not isinstance(raw_tasks, (list, tuple)) or not raw_tasks:
        raise ValueError("plan must contain a non-empty calculations/tasks list")
    tasks: list[dict[str, Any]] = []
    ids: set[str] = set()
    aliases: dict[str, str] = {}
    for raw in raw_tasks:
        if not isinstance(raw, Mapping):
            raise ValueError("every calculation stage must be a mapping")
        task = dict(raw)
        stage_id = str(task.get("id") or task.get("stage_id") or task.get("task_id") or "").strip()
        task_id = str(task.get("task_id") or stage_id).strip()
        if not stage_id or not task_id:
            raise ValueError("each calculation stage requires id/stage_id or task_id")
        if task_id in ids or stage_id in aliases:
            raise ValueError(f"duplicate calculation task/stage id: {task_id}")
        ids.add(task_id)
        aliases[stage_id] = task_id
        task["_task_id"] = task_id
        task["_stage_id"] = stage_id
        tasks.append(task)
    for task in tasks:
        dependencies = task.get("depends_on", task.get("dependencies", [])) or []
        if not isinstance(dependencies, (list, tuple)):
            raise ValueError(f"dependencies for {task['_task_id']} must be a list")
        resolved: list[str] = []
        for dependency in dependencies:
            value = str(dependency)
            dep_id = aliases.get(value, value)
            if dep_id not in ids:
                raise ValueError(f"unknown dependency {value!r} for {task['_task_id']}")
            if dep_id == task["_task_id"]:
                raise ValueError(f"task {task['_task_id']} cannot depend on itself")
            resolved.append(dep_id)
        task["_dependencies"] = resolved
    graph = {task["_task_id"]: task["_dependencies"] for task in tasks}
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(task_id: str) -> None:
        if task_id in visiting:
            raise ValueError(f"calculation dependency graph contains a cycle at {task_id}")
        if task_id in visited:
            return
        visiting.add(task_id)
        for parent in graph[task_id]:
            visit(parent)
        visiting.remove(task_id)
        visited.add(task_id)

    for task_id in graph:
        visit(task_id)
    return tasks


def _store_states_for_plan(workflow_store: Any, plan: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    plan_id = plan.get("plan_id")
    states: dict[str, Mapping[str, Any]] = {}
    rows = _iter_workflow_task_rows(workflow_store)
    for row in rows:
        row_plan = _json_mapping(row.get("plan_json"))
        if plan_id and row_plan.get("plan_id") != plan_id and row.get("plan_id") != plan_id:
            continue
        task_id = str(row.get("task_id") or "")
        if not task_id or task_id in states:
            continue
        task = _json_mapping(row.get("task_json"))
        result = _json_mapping(row.get("result_json"))
        refs = result.get("output_artifacts") or result.get("artifacts") or []
        states[task_id] = {
            **task, **result, "status": row.get("task_status") or task.get("status"),
            "registered_artifacts": refs if isinstance(refs, (list, tuple)) else [],
            "error": row.get("error"), "workflow_run_id": row.get("run_id"),
            "updated_at": row.get("task_updated_at"),
        }
    return states


def _artifact_ids(state: Mapping[str, Any]) -> list[str]:
    raw = (
        state.get("registered_artifacts") or state.get("registered_artifact_ids") or
        state.get("output_artifacts") or state.get("artifacts") or []
    )
    if isinstance(raw, Mapping):
        raw = [raw]
    ids: list[str] = []
    if isinstance(raw, (list, tuple, set)):
        for item in raw:
            value = (item.get("artifact_id") or item.get("id")) if isinstance(item, Mapping) else item
            if isinstance(value, str) and value.strip():
                ids.append(value.strip())
    return list(dict.fromkeys(ids))


def _verify_registered_artifacts(
    artifact_ids: Sequence[str], api: Any, project_root: str | Path | None,
    project_id: str | None,
) -> tuple[bool, list[str], str]:
    if not artifact_ids:
        return False, [], "no registered output Artifact IDs are available"
    if api is None or project_root is None:
        return True, list(artifact_ids), ""
    verified: list[str] = []
    try:
        for artifact_id in artifact_ids:
            record = _artifact_record(api, project_root, artifact_id)
            record_project_id = _first(_artifact_sources(record), ("project_id",))
            if project_id and record_project_id != project_id:
                return False, verified, f"Artifact {artifact_id} does not prove project_id={project_id}"
            verified.append(artifact_id)
    except Exception as exc:
        return False, verified, f"Artifact read-back failed: {type(exc).__name__}: {exc}"
    return True, verified, ""


def evaluate_plan_progress(
    plan: Any,
    task_states: Mapping[str, Any] | None = None,
    workflow_store: Any | None = None,
    data_analysis_api: Any | None = None,
    project_root: str | Path | None = None,
) -> PlanProgressReport:
    """Evaluate a complete parallel/serial plan without submitting work.

    Task state values may be strings or mappings with status, qc_passed,
    converged and registered Artifact references. WorkflowStore history is
    read using SELECT-only queries; explicit task_states take precedence.
    """
    plan_data = _plan_mapping(plan)
    specs = _plan_task_specs(plan_data)
    states: dict[str, Mapping[str, Any]] = _store_states_for_plan(workflow_store, plan_data)
    for key, value in (task_states or {}).items():
        states[str(key)] = dict(value) if isinstance(value, Mapping) else {"status": str(value)}
    lookup: dict[str, Mapping[str, Any]] = {}
    for spec in specs:
        task_id = spec["_task_id"]
        state = states.get(task_id) or states.get(spec["_stage_id"]) or {}
        lookup[task_id] = state if isinstance(state, Mapping) else {"status": str(state)}

    project_id = plan_data.get("project_id") or _as_mapping(plan_data.get("metadata")).get("project_id")
    task_status: dict[str, str] = {}
    details: list[dict[str, Any]] = []
    ready_ids: list[str] = []
    blocked_ids: list[str] = []
    failed_ids: list[str] = []
    completed = running = failed = blocked = ready = 0

    def dependency_depth(task_id: str, depth_cache: dict[str, int]) -> int:
        if task_id in depth_cache:
            return depth_cache[task_id]
        spec = next(item for item in specs if item["_task_id"] == task_id)
        depth = 0 if not spec["_dependencies"] else 1 + max(
            dependency_depth(parent, depth_cache) for parent in spec["_dependencies"]
        )
        depth_cache[task_id] = depth
        return depth

    depth_cache: dict[str, int] = {}
    by_id = {item["_task_id"]: item for item in specs}
    ordered: list[str] = []
    visited: set[str] = set()

    def append_parent_first(task_id: str) -> None:
        if task_id in visited:
            return
        for parent in by_id[task_id]["_dependencies"]:
            append_parent_first(parent)
        visited.add(task_id)
        ordered.append(task_id)

    for spec in specs:
        append_parent_first(spec["_task_id"])

    for task_id in ordered:
        spec = by_id[task_id]
        state = lookup[task_id]
        raw_state = str(state.get("status") or state.get("state") or "PENDING").upper()
        qc_ok = _qc_passed([state])
        convergence_required = _operation(spec.get("operation")) == "GEO_OPT"
        is_converged = _converged([state])
        artifact_ids = _artifact_ids(state)
        registered, verified_ids, artifact_error = _verify_registered_artifacts(
            artifact_ids, data_analysis_api, project_root, str(project_id) if project_id else None,
        )
        expected = spec.get("outputs") or spec.get("expected_outputs") or []
        if isinstance(expected, (list, tuple)) and expected:
            raw_refs = state.get("registered_artifacts") or state.get("output_artifacts") or []
            if isinstance(raw_refs, Mapping):
                raw_refs = [raw_refs]
            kinds = {
                str(item.get("kind") or item.get("artifact_kind") or "").lower()
                for item in raw_refs if isinstance(item, Mapping)
            } if isinstance(raw_refs, (list, tuple)) else set()
            expected_kinds = {
                str(item.get("kind") or item.get("artifact_kind") or item).lower()
                if isinstance(item, Mapping) else str(item).lower()
                for item in expected
            }
            if not expected_kinds.issubset(kinds):
                registered = False
                artifact_error = "missing expected registered Artifact kind(s): " + ", ".join(sorted(expected_kinds - kinds))
        dep_blockers = [
            parent for parent in spec["_dependencies"] if task_status.get(parent) != "COMPLETED"
        ]
        error_text = str(state.get("error") or state.get("reason") or "")
        if raw_state in _FAILED_STATES or raw_state.startswith("FAILED_"):
            classification = "FAILED_OR_UNCONVERGED"
            dependency_reason = ""
            failed += 1
            failed_ids.append(task_id)
        elif raw_state in _COMPLETED_STATES:
            if not qc_ok:
                classification = "FAILED_OR_UNCONVERGED"
                dependency_reason = ""
                failed += 1
                failed_ids.append(task_id)
                error_text = error_text or "completed execution has no explicit passed QC evidence"
            elif convergence_required and not is_converged:
                classification = "FAILED_OR_UNCONVERGED"
                dependency_reason = ""
                failed += 1
                failed_ids.append(task_id)
                error_text = error_text or "GEO_OPT did not provide explicit convergence evidence"
            elif not registered:
                classification = "FAILED_OR_UNCONVERGED"
                dependency_reason = ""
                failed += 1
                failed_ids.append(task_id)
                error_text = error_text or artifact_error or "completed task output is not registered/verified"
            elif dep_blockers:
                classification = "BLOCKED_BY_DEPENDENCY"
                dependency_reason = "upstream task(s) not completed and QC-passed: " + ", ".join(dep_blockers)
                blocked += 1
                blocked_ids.append(task_id)
            else:
                classification = "COMPLETED"
                dependency_reason = ""
                completed += 1
        elif raw_state in _ACTIVE_STATES:
            classification = raw_state
            dependency_reason = ""
            running += 1
        elif dep_blockers:
            classification = "BLOCKED_BY_DEPENDENCY"
            dependency_reason = "upstream task(s) not completed and QC-passed: " + ", ".join(dep_blockers)
            blocked += 1
            blocked_ids.append(task_id)
        elif raw_state in {"PENDING", "READY", "BLOCKED", "NOT_STARTED"}:
            classification = "READY_TO_SUBMIT"
            dependency_reason = ""
            ready += 1
            ready_ids.append(task_id)
        else:
            classification = "BLOCKED"
            dependency_reason = error_text or f"task state {raw_state!r} is not submit-ready"
            blocked += 1
            blocked_ids.append(task_id)
        task_status[task_id] = classification
        group = str(spec.get("parallel_group") or spec.get("group") or "")
        depth = dependency_depth(task_id, depth_cache)
        if spec["_dependencies"]:
            layer = f"serial depth {depth}"
        else:
            layer = f"parallel layer {depth}" + (f" ({group})" if group else "")
        detail_artifact_ids = verified_ids if registered else artifact_ids
        details.append({
            "task_id": task_id,
            "name": str(spec.get("name") or spec.get("title") or task_id),
            "system_label": str(spec.get("system_label") or spec.get("system") or spec.get("structure_label") or ""),
            "execution_layer": layer,
            "parallel_or_serial": "serial" if spec["_dependencies"] else "parallel",
            "status": raw_state,
            "state": classification,
            "registered_artifact_ids": detail_artifact_ids,
            "dependency_block_reason": dependency_reason,
            "error": error_text,
            "depends_on": list(spec["_dependencies"]),
            "workflow_run_id": state.get("workflow_run_id"),
        })
    total = len(specs)
    ratio = round((completed / total) * 100.0, 2) if total else 0.0
    return PlanProgressReport(
        total_tasks=total, completed_tasks=completed,
        running_or_queued_tasks=running, ready_to_submit_tasks=ready,
        blocked_by_dependency_tasks=blocked, failed_or_unconverged_tasks=failed,
        completion_ratio=ratio, all_tasks_completed=(completed == total and failed == 0),
        task_details=tuple(details), ready_to_submit_task_ids=tuple(ready_ids),
        blocked_task_ids=tuple(blocked_ids), failed_task_ids=tuple(failed_ids),
    )


__all__ = [
    "PlanProgressReport", "SubtaskDeduplicationResult",
    "evaluate_plan_progress", "find_reusable_subtask_result",
]
