"""Project-facing wiring for recovered-subtask QC, deduplication and final reports."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from .plan_progress import evaluate_plan_progress, find_reusable_subtask_result
from .subtask_postprocess_brief import evaluate_recovered_subtask


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    method = getattr(value, "as_dict", None)
    if callable(method):
        result = method()
        return dict(result) if isinstance(result, Mapping) else {}
    raise ValueError("calculation plan must be a mapping or expose as_dict()")


def _first(sources: Sequence[Mapping[str, Any]], names: Sequence[str]) -> Any:
    for source in sources:
        for name in names:
            value = source.get(name)
            if value is not None and value != "":
                return value
    return None


def _integer(value: Any) -> int | None:
    if type(value) is int:
        return value
    if isinstance(value, str):
        try:
            parsed = int(value.strip())
        except ValueError:
            return None
        return parsed
    return None


def build_dedup_target(
    plan: Any,
    project_id: str,
    task: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the strict fingerprint consumed by find_reusable_subtask_result."""
    plan_data = _as_dict(plan)
    structure = _mapping(plan_data.get("structure"))
    method = _mapping(plan_data.get("method"))
    parameters = _mapping(task.get("parameters"))
    handoff = _mapping(
        task.get("user_supplied_input_handoff")
        or task.get("prepared_input_handoff")
        or task.get("handoff")
    )
    input_value = _mapping(task.get("input"))
    sources = (dict(task), parameters, input_value, handoff, structure, method)
    operation = str(task.get("operation") or task.get("calculation_type") or "").strip()
    input_sha = _first(
        (input_value, handoff, structure, dict(task)),
        ("sha256", "structure_sha256", "input_structure_sha256", "input_sha256"),
    )
    charge = _integer(_first(sources, ("charge", "total_charge")))
    multiplicity = _integer(
        _first(sources, ("multiplicity", "spin_multiplicity", "spin"))
    )
    functional = _first((method, parameters, dict(task)), ("functional", "xc", "exchange_correlation"))
    basis = _first(
        (method, parameters, dict(task)),
        ("basis", "basis_set", "basis_sets", "basis_file_name", "basis_name"),
    )
    pseudopotential = _first(
        (method, parameters, dict(task)),
        ("pseudopotential", "pseudo_potential", "potential", "potential_file_name", "potential_name"),
    )
    cutoff = _first(
        (method, parameters, dict(task)),
        ("cutoff", "cutoff_energy", "cutoff_ry", "cutoff_ev", "plane_wave_cutoff"),
    )
    # Keep the complete immutable method mapping. The dedup engine compares
    # canonical fingerprints, so projecting it to a subset would create false
    # positives or false negatives when method settings are added.
    method_parameters = dict(method)
    if not method_parameters:
        method_parameters = _mapping(parameters.get("method_parameters") or parameters.get("key_parameters"))
    return {
        "task_id": str(task.get("task_id") or task.get("stage_id") or task.get("id") or ""),
        "operation": operation,
        "input_structure_sha256": str(input_sha or ""),
        "project_id": str(project_id or handoff.get("project_id") or ""),
        "charge": charge,
        "multiplicity": multiplicity,
        "method_parameters": method_parameters,
    }


def check_dedup_targets(
    plan: Any,
    project_id: str,
    data_analysis_api: Any,
    project_root: str | Path,
    workflow_store: Any,
    *,
    task_id: str | None = None,
) -> dict[str, Any]:
    plan_data = _as_dict(plan)
    calculations = plan_data.get("calculations") or plan_data.get("tasks") or ()
    if not isinstance(calculations, (list, tuple)):
        raise ValueError("frozen CalculationPlan calculations must be a list")
    results: list[dict[str, Any]] = []
    for raw in calculations:
        if not isinstance(raw, Mapping):
            continue
        stage = dict(raw)
        selected_id = str(stage.get("task_id") or stage.get("id") or stage.get("stage_id") or "")
        if task_id and selected_id != task_id:
            continue
        target = build_dedup_target(plan_data, project_id, stage)
        from .plan_dedup_coordinator import coordinate_subtask_reuse
        decision = coordinate_subtask_reuse(
            target, data_analysis_api, project_root, workflow_store,
        )
        results.append({
            "task_id": selected_id,
            "target": target,
            **decision.to_dict(),
        })
    if task_id and not results:
        raise KeyError(f"CalculationPlan has no task {task_id!r}")
    hits = [item for item in results if item.get("reusable") is True]
    return {
        "status": "REUSABLE_HIT" if hits else "NO_REUSABLE_HIT",
        "project_id": project_id,
        "results": results,
        "reusable_task_count": len(hits),
        "submission_authorized": False,
        "workflow_run_created": False,
    }


def _artifact_kind(record: Mapping[str, Any]) -> str:
    return str(
        record.get("kind")
        or record.get("artifact_kind")
        or record.get("format_id")
        or record.get("role")
        or ""
    ).strip().lower()


def apply_user_supplied_dedup_hits(
    workflow_store: Any,
    workflow_run_id: str,
    plan: Any,
    tasks: Sequence[Mapping[str, Any]],
    data_analysis_api: Any,
    project_root: str | Path,
) -> list[dict[str, Any]]:
    """Mark only byte-verified exact prior results complete before controller.run()."""
    plan_data = _as_dict(plan)
    hits: list[dict[str, Any]] = []
    for task_value in tasks:
        task = dict(task_value)
        task_id = str(task.get("task_id") or "")
        if not task_id:
            continue
        try:
            row = workflow_store.task(workflow_run_id, task_id)
            if str(row.get("status") or "").upper() in {"COMPLETED", "QC_PASSED"}:
                continue
        except (AttributeError, KeyError):
            continue
        handoff = _mapping(task.get("user_supplied_input_handoff"))
        target = build_dedup_target(plan_data, str(handoff.get("project_id") or ""), task)
        match = find_reusable_subtask_result(
            target, data_analysis_api, project_root, workflow_store
        )
        if not match.reusable:
            continue
        outputs: list[dict[str, Any]] = []
        for artifact_id in match.matched_artifact_ids:
            record = data_analysis_api.load_artifact_record(str(project_root), artifact_id)
            kind = _artifact_kind(record)
            if kind not in {"cp2k_output", "optimized_structure"}:
                continue
            digest = str(record.get("sha256") or "").lower()
            if len(digest) != 64:
                continue
            resolved = Path(data_analysis_api.resolve_artifact_path(str(project_root), artifact_id)).resolve(strict=True)
            if not resolved.is_file() or hashlib.sha256(resolved.read_bytes()).hexdigest() != digest:
                continue
            outputs.append({
                "artifact_id": artifact_id,
                "sha256": digest,
                "kind": kind,
                "source_system": "Data_analysis",
                "verified": True,
                "reused": True,
            })
        required = {"cp2k_output"}
        if str(task.get("operation") or "").lower() == "cp2k.geo_opt":
            required.add("optimized_structure")
        if not required.issubset({item["kind"] for item in outputs}):
            continue
        previous_cst: dict[str, Any] = {}
        if match.matched_workflow_run_id:
            try:
                for previous_row in workflow_store.tasks(match.matched_workflow_run_id):
                    previous_result = _mapping(previous_row.get("result_json"))
                    previous_ids = {
                        str(item.get("artifact_id"))
                        for item in _task_outputs(previous_result)
                        if item.get("artifact_id")
                    }
                    if previous_ids.intersection(match.matched_artifact_ids):
                        previous_cst = _cst_qc(previous_result)
                        break
            except (AttributeError, KeyError):
                previous_cst = {}
        result = {
            "status": "COMPLETED",
            "scheduler_state": "REUSED_VERIFIED_RESULT",
            "application_exit_code": 0,
            "output_artifacts": outputs,
            "converged": "optimized_structure" in {item["kind"] for item in outputs},
            "qc": {
                **({"cst": previous_cst} if previous_cst else {}),
                "qc_status": "PASSED",
                "passed": True,
                "source": "same-project historical WorkflowStore QC plus Data_analysis Artifact byte verification",
            },
            "source_kind": "REUSED_SUBTASK_RESULT",
            "reused_from_workflow_run_id": match.matched_workflow_run_id,
            "reused_from_artifact_ids": list(match.matched_artifact_ids),
            "scientific_qc": "NOT_ASSESSED",
            "scientific_approval": "NOT_CLAIMED",
            "execution_mode": "real",
        }
        workflow_store.update_task(
            workflow_run_id, task_id, "COMPLETED", result=result, merge_result=True
        )
        workflow_store.event(
            workflow_run_id, task_id, "REUSABLE_SUBTASK_RESULT_ACCEPTED",
            {"source_workflow_run_id": match.matched_workflow_run_id,
             "artifact_ids": list(match.matched_artifact_ids),
             "fingerprint": target},
        )
        hits.append({
            "task_id": task_id,
            "status": "REUSABLE_HIT",
            "matched_workflow_run_id": match.matched_workflow_run_id,
            "artifact_ids": list(match.matched_artifact_ids),
        })
    return hits


def _task_outputs(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return raw execution and Data_analysis-derived Artifact refs without loss."""
    values = []
    for key in ("execution_output_artifacts", "output_artifacts", "analysis_derived_artifacts", "artifacts"):
        value = result.get(key) or ()
        if isinstance(value, Mapping):
            value = [value]
        if isinstance(value, (list, tuple)):
            values.extend(dict(item) for item in value if isinstance(item, Mapping))
    deduplicated: dict[str, dict[str, Any]] = {}
    anonymous: list[dict[str, Any]] = []
    for item in values:
        artifact_id = item.get("artifact_id") or item.get("id")
        if isinstance(artifact_id, str) and artifact_id:
            deduplicated.setdefault(artifact_id, item)
        else:
            anonymous.append(item)
    return [*deduplicated.values(), *anonymous]


def _run_type(task: Mapping[str, Any]) -> str:
    params = _mapping(task.get("parameters"))
    value = str(params.get("run_type") or task.get("operation") or "").upper()
    if value.endswith(".GEO_OPT") or value == "GEO_OPT":
        return "GEO_OPT"
    if value.endswith(".ENERGY") or value == "ENERGY":
        return "ENERGY"
    if value.endswith(".PDOS") or value == "PDOS":
        return "PDOS"
    return value


def _cst_qc(result: Mapping[str, Any]) -> dict[str, Any]:
    qc = _mapping(result.get("qc"))
    nested = _mapping(qc.get("cst"))
    return nested or qc


def _quality_passed(task: Mapping[str, Any], result: Mapping[str, Any]) -> bool:
    cst = _cst_qc(result)
    run_type = _run_type(task)
    if cst:
        required = (
            cst.get("program_normal_termination") is True
            and cst.get("scf_converged") is True
        )
        if run_type == "GEO_OPT":
            required = required and cst.get("geometry_optimization_completed") is True
        return required
    qc = _mapping(result.get("qc"))
    status = str(qc.get("qc_status") or qc.get("status") or "").upper()
    return (
        str(result.get("execution_mode") or "").lower() == "real"
        and status in {"PASS", "PASSED", "QC_PASSED"}
    )


def _build_reused_task_payload(
    task: Mapping[str, Any],
    decision: Any,
    workflow_store: Any,
) -> dict[str, Any]:
    """Translate canonical coordinator receipts into a completed WorkflowStore result."""
    refs = list(getattr(decision, "artifact_references", ()) or ())
    outputs: list[dict[str, Any]] = []
    for reference in refs:
        artifact_id = reference.get("object_id") or reference.get("artifact_id")
        digest = str(reference.get("sha256") or "").lower()
        kind = str(reference.get("kind") or reference.get("role") or "").lower()
        if artifact_id and len(digest) == 64 and kind:
            outputs.append({
                "artifact_id": str(artifact_id),
                "sha256": digest,
                "kind": kind,
                "source_system": "Data_analysis",
                "verified": True,
                "reused": True,
            })
    if not outputs:
        raise ValueError("reuse coordinator returned no byte-verified output references")

    prior_result: dict[str, Any] = {}
    prior_run_id = getattr(decision, "matched_workflow_run_id", None)
    matched_ids = {str(item.get("artifact_id")) for item in outputs}
    if prior_run_id:
        for row in workflow_store.tasks(str(prior_run_id)):
            candidate = _mapping(row.get("result_json"))
            candidate_ids = {
                str(item.get("artifact_id"))
                for item in _task_outputs(candidate)
                if item.get("artifact_id")
            }
            if matched_ids.intersection(candidate_ids):
                prior_result = candidate
                break

    prior_cst = _cst_qc(prior_result)
    if prior_cst and not _quality_passed(task, prior_result):
        prior_cst = {}
    qc: dict[str, Any] = {
        "qc_status": "PASSED",
        "passed": True,
        "source": "same-project historical QC plus canonical Artifact byte verification",
    }
    if prior_cst:
        qc["cst"] = prior_cst
    kinds = {item["kind"] for item in outputs}
    is_geo_opt = _run_type(task) == "GEO_OPT"
    return {
        "status": "COMPLETED",
        "scheduler_state": "REUSED_VERIFIED_RESULT",
        "application_exit_code": 0,
        "output_artifacts": outputs,
        "execution_output_artifacts": outputs,
        "converged": bool(is_geo_opt and "optimized_structure" in kinds),
        "qc": qc,
        "analysis_run_id": prior_result.get("analysis_run_id"),
        "evidence_package_id": prior_result.get("evidence_package_id"),
        "source_kind": "REUSED_SUBTASK_RESULT",
        "reused_from_workflow_run_id": prior_run_id,
        "reused_from_artifact_ids": sorted(matched_ids),
        "scientific_qc": "NOT_ASSESSED",
        "scientific_approval": "NOT_CLAIMED",
        "execution_mode": "real",
    }


def coordinate_workflow_task_reuse(
    plan: Any,
    project_id: str,
    task: Mapping[str, Any],
    data_analysis_api: Any,
    project_root: str | Path,
    workflow_store: Any,
) -> dict[str, Any]:
    """Run exact project-scoped reuse coordination before preparing/submitting one task."""
    from .plan_dedup_coordinator import coordinate_subtask_reuse

    target = build_dedup_target(plan, project_id, task)
    decision = coordinate_subtask_reuse(
        target, data_analysis_api, project_root, workflow_store,
    )
    payload = decision.to_dict()
    if not decision.reusable:
        return {"reusable": False, "decision": payload}
    return {
        "reusable": True,
        "decision": payload,
        "result": _build_reused_task_payload(task, decision, workflow_store),
    }


def synchronize_workflow_plan_progress(
    workflow_store: Any,
    workflow_run_id: str,
    plan: Any,
    data_analysis_api: Any,
    project_root: str | Path,
) -> dict[str, Any]:
    """Persist a verified plan-progress snapshot after each completed/reused task."""
    plan_data = _as_dict(plan)
    rows = workflow_store.tasks(workflow_run_id)
    specifications: list[dict[str, Any]] = []
    task_states: dict[str, dict[str, Any]] = {}
    for row in rows:
        task = _mapping(row.get("task_json"))
        result = _mapping(row.get("result_json"))
        task_id = str(row.get("task_id") or task.get("task_id") or "")
        if not task_id:
            continue
        dependencies = row.get("dependencies_json") or task.get("dependencies") or []
        if isinstance(dependencies, str):
            try:
                dependencies = json.loads(dependencies)
            except (TypeError, ValueError):
                dependencies = []
        if not isinstance(dependencies, (list, tuple)):
            dependencies = []
        specifications.append({
            "id": str(task.get("stage_id") or task.get("id") or task_id),
            "task_id": task_id,
            "operation": task.get("operation"),
            "depends_on": [str(item) for item in dependencies],
            "name": task.get("name") or task.get("stage_id") or task_id,
            "system_label": task.get("system_label") or task.get("system"),
            "outputs": task.get("expected_outputs") or task.get("outputs") or [],
        })
        outputs = _task_outputs(result)
        cst = _cst_qc(result)
        task_states[task_id] = {
            **task,
            **result,
            "status": str(row.get("status") or "PENDING").upper(),
            "registered_artifacts": outputs,
            "output_artifacts": outputs,
            "qc_passed": _quality_passed(task, result),
            "converged": (
                result.get("converged") is True
                or cst.get("geometry_optimization_completed") is True
            ),
            "workflow_run_id": workflow_run_id,
        }
    project_id = plan_data.get("project_id") or _mapping(plan_data.get("metadata")).get("project_id")
    progress_plan = {
        "plan_id": str(plan_data.get("plan_id") or workflow_run_id),
        "project_id": project_id,
        "metadata": {"project_id": project_id},
        "calculations": specifications,
    }
    from .plan_dedup_coordinator import sync_plan_after_subtask_recovery

    snapshot = sync_plan_after_subtask_recovery(
        progress_plan,
        task_states=task_states,
        workflow_store=workflow_store,
        data_analysis_api=data_analysis_api,
        project_root=project_root,
    )
    payload = snapshot.to_dict()
    workflow_store.event(
        workflow_run_id, None, "PLAN_PROGRESS_SNAPSHOT_UPDATED", payload,
    )
    return payload


def evaluate_workflow_recovery(
    workflow_store: Any,
    workflow_run_id: str,
    plan: Any,
    data_analysis_api: Any,
    project_root: str | Path,
    *,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Generate post-recovery technical briefs and exact-run DAG progress."""
    plan_data = _as_dict(plan)
    rows = workflow_store.tasks(workflow_run_id)
    decoded: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    for row in rows:
        task = _mapping(row.get("task_json"))
        result = _mapping(row.get("result_json"))
        task_id = str(row.get("task_id") or task.get("task_id") or "")
        if not task_id:
            continue
        decoded.append((dict(row), task, result))

    briefs: list[dict[str, Any]] = []
    for row, task, result in decoded:
        task_id = str(row.get("task_id") or task.get("task_id") or "")
        outputs = _task_outputs(result)
        by_kind = {
            str(item.get("kind") or item.get("artifact_kind") or "").lower(): item
            for item in outputs
        }
        run_type = _run_type(task)
        downstream = []
        for other_row, other_task, _ in decoded:
            raw_deps = other_task.get("dependencies") or other_row.get("dependencies_json") or []
            if isinstance(raw_deps, str):
                try:
                    raw_deps = json.loads(raw_deps)
                except ValueError:
                    raw_deps = []
            if task_id in raw_deps:
                downstream.append({
                    "task_id": other_row.get("task_id") or other_task.get("task_id"),
                    "run_type": _run_type(other_task),
                    "required_artifact_ids": [
                        _mapping(other_task.get("input")).get("artifact_id")
                    ] if _mapping(other_task.get("input")).get("artifact_id") else [],
                })
        if str(row.get("status") or "").upper() not in {"COMPLETED", "QC_PASSED"}:
            briefs.append({
                "task_id": task_id,
                "status": str(row.get("status") or "UNKNOWN").upper(),
                "brief_status": "NOT_READY",
                "reason": "task has not reached a completed state",
            })
            continue
        if "cp2k_output" not in by_kind:
            briefs.append({
                "task_id": task_id,
                "status": str(row.get("status") or "").upper(),
                "brief_status": "OUTPUT_ARTIFACT_UNAVAILABLE",
                "reason": "completed task record does not retain a cp2k_output Artifact reference",
            })
            continue
        try:
            brief = evaluate_recovered_subtask(
                {"task_id": task_id, "case_id": task.get("stage_id"),
                 "run_type": run_type,
                 "system_label": task.get("system_label"),
                 "spin_label": _mapping(task.get("parameters")).get("spin_label"),
                 "method_parameters": _mapping(plan_data.get("method"))},
                {
                    "cp2k_output": by_kind["cp2k_output"],
                    **({"optimized_structure": by_kind["optimized_structure"]}
                       if "optimized_structure" in by_kind else {}),
                },
                data_analysis_api=data_analysis_api,
                project_root=project_root,
                cst_qc=_cst_qc(result),
                downstream_tasks=downstream,
            )
            briefs.append(brief.to_dict())
        except Exception as exc:
            briefs.append({
                "task_id": task_id,
                "status": str(row.get("status") or "").upper(),
                "brief_status": "POSTPROCESS_BLOCKED",
                "reason": f"{type(exc).__name__}: {exc}",
            })

    inferred_project_id = project_id
    if not inferred_project_id:
        for _, task, _ in decoded:
            handoff = _mapping(
                task.get("user_supplied_input_handoff")
                or task.get("prepared_input_handoff")
            )
            if handoff.get("project_id"):
                inferred_project_id = str(handoff["project_id"])
                break
    if not inferred_project_id:
        inferred_project_id = str(plan_data.get("project_id") or _mapping(plan_data.get("metadata")).get("project_id") or "")

    specs: list[dict[str, Any]] = []
    states: dict[str, dict[str, Any]] = {}
    for row, task, result in decoded:
        task_id = str(row.get("task_id") or task.get("task_id") or "")
        stage_id = str(task.get("stage_id") or task.get("id") or task_id)
        raw_dependencies = task.get("dependencies") or row.get("dependencies_json") or []
        if isinstance(raw_dependencies, str):
            try:
                raw_dependencies = json.loads(raw_dependencies)
            except ValueError:
                raw_dependencies = []
        if not isinstance(raw_dependencies, (list, tuple)):
            raw_dependencies = []
        specs.append({
            "id": stage_id, "task_id": task_id,
            "operation": task.get("operation"),
            "depends_on": [str(item) for item in raw_dependencies],
            "name": task.get("name") or stage_id,
            "system_label": task.get("system_label") or task.get("system"),
        })
        cst = _cst_qc(result)
        qc_value = _quality_passed(task, result)
        outputs = _task_outputs(result)
        states[task_id] = {
            **task, **result,
            "status": str(row.get("status") or task.get("status") or "PENDING").upper(),
            "workflow_run_id": workflow_run_id,
            "registered_artifacts": outputs,
            "output_artifacts": outputs,
            "qc_passed": qc_value,
            "converged": (
                result.get("converged") is True
                or cst.get("geometry_optimization_completed") is True
            ),
        }
    progress_plan = {
        "plan_id": str(plan_data.get("plan_id") or workflow_run_id),
        "project_id": inferred_project_id,
        "metadata": {"project_id": inferred_project_id},
        "calculations": specs,
    }
    try:
        from .plan_dedup_coordinator import sync_plan_after_subtask_recovery
        snapshot = sync_plan_after_subtask_recovery(
            progress_plan,
            task_states=states,
            workflow_store=workflow_store,
            data_analysis_api=data_analysis_api,
            project_root=project_root,
        )
        progress = snapshot.to_dict()
        event_writer = getattr(workflow_store, "event", None)
        if callable(event_writer):
            event_writer(workflow_run_id, None, "PLAN_PROGRESS_SNAPSHOT_UPDATED", progress)
    except Exception as exc:
        progress = {
            "status": "PROGRESS_EVALUATION_BLOCKED",
            "error": f"{type(exc).__name__}: {exc}",
            "total_tasks": len(specs),
            "completed_tasks": 0,
            "completion_ratio": 0.0,
            "ready_to_submit_task_ids": [],
        }
    return {
        "workflow_run_id": workflow_run_id,
        "subtask_briefs": briefs,
        "plan_progress": progress,
        "scientific_review": "NOT_ASSESSED",
        "scientific_approval": "NOT_CLAIMED",
    }


def _collect_artifact_ids(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            if (
                key in {"artifact_id", "object_id"} or str(key).endswith("_artifact_id")
            ) and isinstance(child, str) and child.strip():
                found.append(child.strip())
            else:
                found.extend(_collect_artifact_ids(child))
    elif isinstance(value, (list, tuple)):
        for child in value:
            found.extend(_collect_artifact_ids(child))
    return list(dict.fromkeys(found))


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _verified_artifact_reference(
    data_analysis_api: Any,
    project_root: str | Path,
    artifact_id: str,
    role: str,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    from .data_analysis_artifact_readback import read_data_analysis_artifact

    verified = read_data_analysis_artifact(
        artifact_id, project_root=project_root, api=data_analysis_api,
        expected_sha256=expected_sha256,
    )
    return {
        "object_type": "DataAnalysisArtifact",
        "object_id": artifact_id,
        "schema_version": verified.schema_version,
        "sha256": verified.sha256,
        "format_id": verified.format_id,
        "size_bytes": verified.size_bytes,
        "parent_artifact_ids": list(verified.parent_artifact_ids),
        "role": role,
    }


def generate_project_final_report(
    workflow_store: Any,
    workflow_run_id: str,
    *,
    project_id: str,
    project_run_id: str,
    calculation_plan: Any,
    calculation_plan_frozen: bool,
    data_analysis_api: Any,
    project_root: str | Path,
    force_partial_report: bool = False,
    data_analysis_source_root: str | Path | None = None,
    visualization_executor: Any | None = None,
    requested_visualizations: Sequence[Any] = (),
    auto_discover_visualizations: bool = False,
) -> dict[str, Any]:
    """Build a Data_analysis provenance receipt, then four manuscript-grade deliverables."""
    from .final_project_report import (
        BLOCKED_WAITING_FOR_SUBTASKS,
        evaluate_final_report_gate,
    )
    from .manuscript_and_viz_delivery import (
        DefaultDataAnalysisVisualizationExecutor,
        build_manuscript_grade_deliverables,
    )

    plan_data = _as_dict(calculation_plan)
    rows = workflow_store.tasks(workflow_run_id)
    report_tasks: list[dict[str, Any]] = []
    task_data: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]]]] = []
    for row in rows:
        task = _mapping(row.get("task_json"))
        result = _mapping(row.get("result_json"))
        outputs = _task_outputs(result)
        qc_passed = _quality_passed(task, result)
        linked_ids = [
            str(item.get("artifact_id"))
            for item in outputs
            if item.get("artifact_id")
        ]
        report_task = {
            "task_id": str(row.get("task_id") or task.get("task_id") or ""),
            "status": str(row.get("status") or task.get("status") or "PENDING").upper(),
            "operation": task.get("operation"),
            "calculation_type": task.get("operation"),
            "system": task.get("system_label") or task.get("system"),
            "spin_multiplicity": _mapping(task.get("parameters")).get("multiplicity"),
            "cp2k_version": _cst_qc(result).get("cp2k_version"),
            "qc": {
                "status": "PASS" if qc_passed else "NOT_ASSESSED",
                "source": "CST/Data_analysis persisted execution QC",
                "scientific_review": "NOT_ASSESSED",
            },
            "result_artifact_ids": linked_ids,
            "parsed_results": _mapping(result.get("parsed_results") or result.get("analysis_result")),
            "scientific_qc": "NOT_ASSESSED",
        }
        report_tasks.append(report_task)
        task_data.append((dict(row), task, result, outputs))

    all_completed = bool(report_tasks) and all(
        str(item.get("status") or "").upper() == "COMPLETED"
        and _mapping(item.get("qc")).get("status") == "PASS"
        for item in report_tasks
    )
    gate = evaluate_final_report_gate(
        all_tasks_completed=all_completed,
        explicit_user_request=force_partial_report,
        subtasks=report_tasks,
    )
    if not gate.allowed:
        return {
            "status": BLOCKED_WAITING_FOR_SUBTASKS,
            "gate": gate.to_dict(),
            "missing_subtasks": [dict(item) for item in gate.missing_subtasks],
            "project_run_id": project_run_id,
        }

    output_ids: dict[str, tuple[str, str]] = {}
    input_ids: dict[str, str] = {}
    for row, task, result, outputs in task_data:
        row_status = str(row.get("status") or "").upper()
        qc_passed = _quality_passed(task, result)
        if row_status != "COMPLETED" or not qc_passed:
            continue
        for item in outputs:
            artifact_id = str(item.get("artifact_id") or "")
            digest = str(item.get("sha256") or "").lower()
            if artifact_id and len(digest) == 64:
                output_ids.setdefault(
                    artifact_id, (digest, str(item.get("kind") or item.get("format_id") or "result"))
                )
        for key in ("input", "calculation_input", "user_supplied_input_handoff", "prepared_input_handoff"):
            input_ids.update({item: item for item in _collect_artifact_ids(task.get(key))})

    structure = _mapping(plan_data.get("structure"))
    for artifact_id in _collect_artifact_ids(structure):
        input_ids.setdefault(artifact_id, artifact_id)
    for artifact_id in output_ids:
        input_ids.pop(artifact_id, None)
    if not output_ids:
        return {
            "status": "BLOCKED_NO_QC_PASSED_RESULTS",
            "gate": gate.to_dict(),
            "reason": "no completed task has QC-passed, registered output Artifacts",
        }
    if not input_ids:
        return {
            "status": "BLOCKED_MISSING_INPUT_ARTIFACTS",
            "gate": gate.to_dict(),
            "reason": "no registered input Artifact IDs were retained by the frozen plan or task records",
        }

    input_refs = [
        _verified_artifact_reference(data_analysis_api, project_root, artifact_id, "input")
        for artifact_id in sorted(input_ids)
    ]
    output_refs = [
        _verified_artifact_reference(
            data_analysis_api, project_root, artifact_id, "output", expected_sha256=digest
        )
        for artifact_id, (digest, _) in sorted(output_ids.items())
    ]
    api_outputs = [
        {"artifact_id": item["object_id"], "sha256": item["sha256"], "role": "verified_subtask_result"}
        for item in output_refs
    ]
    operation_parameters = {
        "operation_id": "pipeline.project.final-report-source",
        "project_id": project_id,
        "project_run_id": project_run_id,
        "workflow_run_id": workflow_run_id,
        "calculation_plan_id": plan_data.get("plan_id"),
        "subtask_ids": [item["task_id"] for item in report_tasks],
        "report_source": "verified completed subtask Artifact set",
    }
    provenance_response = data_analysis_api.run_dft_operation(
        "dft.provenance.package",
        project_root=str(project_root),
        input_artifact_ids=[item["object_id"] for item in input_refs],
        output_artifacts=api_outputs,
        operation_version="1.0.0",
        parameters=operation_parameters,
        software={"pipeline": "Computation--pipeline", "component": "project_task_integration"},
        status="completed",
        qc_status="passed",
        warnings=(),
        assumptions=(
            "This AnalysisRun records existing byte-verified task Artifacts; it does not execute or reinterpret CP2K calculations.",
            "Scientific review and scientific approval remain NOT_ASSESSED / NOT_CLAIMED.",
        ),
    )
    analysis_run = _mapping(provenance_response.get("analysis_run"))
    if (
        str(provenance_response.get("status") or "").lower() != "completed"
        or not analysis_run.get("analysis_run_id")
        or str(analysis_run.get("status") or "").lower() != "completed"
        or str(_mapping(analysis_run.get("dft_provenance")).get("qc_status") or "").lower() != "passed"
    ):
        raise RuntimeError("Data_analysis did not return a completed QC-passed provenance AnalysisRun")
    receipt = {
        "status": "completed",
        "analysis_run_id": str(analysis_run["analysis_run_id"]),
        "operation_id": str(analysis_run.get("operation_id") or ""),
        "operation_version": str(analysis_run.get("operation_version") or ""),
        "parameters": _mapping(analysis_run.get("parameters")),
        "consumed_input_artifacts": input_refs,
        "derived_artifacts": output_refs,
        "qc": {
            "status": "PASS",
            "source": "Data_analysis persisted DFT provenance AnalysisRun",
        },
        "warnings": list(analysis_run.get("warnings") or []),
        "blocking_reasons": [],
    }
    request = {
        "project_id": project_id,
        "project_run_id": project_run_id,
        "all_tasks_completed": all_completed,
        "explicit_user_request": force_partial_report,
        "subtasks": report_tasks,
        "calculation_plan": plan_data,
        "calculation_plan_frozen": calculation_plan_frozen,
        "analysis_receipt": receipt,
        "input_deck_parameters": _mapping(plan_data.get("method")),
        "requested_visualizations": list(requested_visualizations),
    }
    executor = visualization_executor or DefaultDataAnalysisVisualizationExecutor(
        data_analysis_api, source_root=data_analysis_source_root,
    )
    result = build_manuscript_grade_deliverables(
        request,
        data_analysis_api=data_analysis_api,
        project_root=project_root,
        visualization_executor=executor,
        data_analysis_source_root=data_analysis_source_root,
        auto_discover_visualizations=auto_discover_visualizations,
    )
    payload = result.to_dict() if callable(getattr(result, "to_dict", None)) else dict(result)
    payload["workflow_run_id"] = workflow_run_id
    payload["analysis_run_id"] = receipt["analysis_run_id"]
    return payload


__all__ = [
    "apply_user_supplied_dedup_hits",
    "build_dedup_target",
    "check_dedup_targets",
    "coordinate_workflow_task_reuse",
    "evaluate_workflow_recovery",
    "generate_project_final_report",
    "synchronize_workflow_plan_progress",
]
