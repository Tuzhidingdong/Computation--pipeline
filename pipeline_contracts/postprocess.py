"""Stage-gated project post-processing.

The orchestrator is intentionally policy-free about scientific operations: it
only dispatches stages explicitly selected by the caller.  Handlers own the
actual collection, QC, analysis, plotting and report contracts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

POSTPROCESS_STAGES = ("collect", "qc", "analyze", "plot", "report")
DEFAULT_POSTPROCESS_STAGES = ("collect", "qc")
SUPPORTED_POSTPROCESS_ENGINES = frozenset({"cp2k", "orca", "lammps"})


def normalize_engine_name(engine_name: str | None) -> str:
    """Require an explicit supported engine; never infer or fall back to CP2K."""
    if not isinstance(engine_name, str) or not engine_name.strip():
        raise PostprocessRequestError(
            "engine_name is required and must be explicitly declared as cp2k, orca or lammps"
        )
    normalized = engine_name.strip().casefold()
    if normalized not in SUPPORTED_POSTPROCESS_ENGINES:
        raise PostprocessRequestError(
            f"unsupported engine_name {engine_name!r}; supported engines are cp2k, orca and lammps"
        )
    return normalized


class PostprocessRequestError(ValueError):
    """Invalid stage selection or a missing explicit operation request."""


@dataclass(frozen=True)
class PostprocessRequest:
    stages: tuple[str, ...] | None = None
    requested_analyses: tuple[str, ...] = ()
    requested_plots: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.stages is not None:
            if not self.stages:
                raise PostprocessRequestError("at least one postprocess stage must be selected")
            invalid = [item for item in self.stages if item not in POSTPROCESS_STAGES]
            if invalid:
                raise PostprocessRequestError(
                    "unsupported postprocess stage(s): " + ", ".join(map(str, invalid))
                )
            if len(set(self.stages)) != len(self.stages):
                raise PostprocessRequestError("postprocess stages must be unique")
        for label, values in (
            ("requested_analyses", self.requested_analyses),
            ("requested_plots", self.requested_plots),
        ):
            if any(not isinstance(item, str) or not item.strip() for item in values):
                raise PostprocessRequestError(f"{label} entries must be non-empty strings")
            if len(set(values)) != len(values):
                raise PostprocessRequestError(f"{label} entries must be unique")

    @property
    def selected_stages(self) -> tuple[str, ...]:
        selected = DEFAULT_POSTPROCESS_STAGES if self.stages is None else self.stages
        # Keep a deterministic dependency-safe order even when CLI flags are
        # supplied in a different order.
        return tuple(stage for stage in POSTPROCESS_STAGES if stage in selected)


@dataclass(frozen=True)
class PostprocessResult:
    engine_name: str
    status: str
    stages: tuple[Mapping[str, Any], ...] = ()
    selected_stages: tuple[str, ...] = ()
    requested_analyses: tuple[str, ...] = ()
    requested_plots: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_id": "pipeline-stage-gated-postprocess",
            "contract_version": "1.0.0",
            "engine_name": self.engine_name,
            "status": self.status,
            "selected_stages": list(self.selected_stages),
            "requested_analyses": list(self.requested_analyses),
            "requested_plots": list(self.requested_plots),
            "stages": [dict(item) for item in self.stages],
            "warnings": list(self.warnings),
        }


def run_postprocess(
    request: PostprocessRequest | None = None,
    *,
    engine_name: str | None = None,
    handlers: Mapping[str, Any],
    context: Mapping[str, Any] | None = None,
) -> PostprocessResult:
    """Run only selected stages and only explicitly named analysis/plot items.

    A caller may provide all stage handlers, but an unselected handler is never
    looked up or invoked.  Empty analyze/plot request lists are represented as
    skipped stages instead of being interpreted as "run everything".
    """
    engine = normalize_engine_name(engine_name)
    selected = request or PostprocessRequest()
    payload = dict(context or {})
    payload["engine_name"] = engine
    nested_handlers = any(isinstance(value, Mapping) for value in handlers.values())
    if nested_handlers:
        selected_handlers = handlers.get(engine)
        if not isinstance(selected_handlers, Mapping):
            raise PostprocessRequestError(f"no postprocess handlers are registered for engine {engine!r}")
    else:
        if engine != "cp2k":
            raise PostprocessRequestError(
                f"engine-scoped handlers are required for {engine!r}; flat legacy handlers are CP2K-only"
            )
        selected_handlers = handlers
    records: list[dict[str, Any]] = []
    warnings: list[str] = []
    for stage in selected.selected_stages:
        operations: tuple[str, ...] = ()
        if stage == "analyze":
            operations = selected.requested_analyses
            if not operations:
                records.append({"stage": stage, "status": "SKIPPED_NO_EXPLICIT_ANALYSES"})
                continue
        elif stage == "plot":
            operations = selected.requested_plots
            if not operations:
                records.append({"stage": stage, "status": "SKIPPED_NO_EXPLICIT_PLOTS"})
                continue
        handler = selected_handlers.get(stage)
        if not callable(handler):
            records.append({
                "stage": stage,
                "status": "BLOCKED_HANDLER_UNAVAILABLE",
                "reason": f"no handler is configured for selected stage {stage}",
            })
            warnings.append(f"{stage}: handler unavailable")
            continue
        result = handler(
            context=payload,
            requested_operations=operations,
            request=selected,
            engine_name=engine,
        )
        if not isinstance(result, Mapping):
            raise PostprocessRequestError(f"{stage} handler must return a mapping")
        stage_result = dict(result)
        status = str(stage_result.get("status") or "COMPLETED").upper()
        records.append({"stage": stage, **stage_result, "status": status})
        warnings.extend(str(item) for item in stage_result.get("warnings") or ())
        if status.startswith("BLOCKED") or status.endswith("_FAILED"):
            # Do not run dependent later stages after a failed prerequisite.
            break
    statuses = [str(item.get("status") or "").upper() for item in records]
    if any(status.startswith("BLOCKED") or status.endswith("_FAILED") for status in statuses):
        status = "BLOCKED"
    elif any(status.startswith("WARNING") or status == "COMPLETED_WITH_WARNINGS" for status in statuses):
        status = "COMPLETED_WITH_WARNINGS"
    else:
        status = "COMPLETED"
    return PostprocessResult(
        engine_name=engine,
        status=status,
        stages=tuple(records),
        selected_stages=selected.selected_stages,
        requested_analyses=selected.requested_analyses,
        requested_plots=selected.requested_plots,
        warnings=tuple(warnings),
    )


def postprocess_project_run(
    pipeline: Any,
    project_run_id: str,
    *,
    data_analysis_api: Any,
    data_analysis_project_root: str,
    data_analysis_source_root: str | None = None,
    runtime_config: Any | None = None,
    stages: Sequence[str] | None = None,
    requested_analyses: Sequence[str] = (),
    requested_plots: Sequence[str] = (),
    workflow_run_id: str | None = None,
    force_partial_report: bool = False,
    engine_name: str | None = None,
) -> dict[str, Any]:
    """Run selected postprocess stages for an existing Project/Workflow Run.

    The collector only retrieves a missing output when a persisted Job ID and
    an explicitly configured runtime are available. It never creates or
    submits a new HPC job. QC, analysis, plotting and reporting are separate
    handlers and are only entered when selected.
    """
    import hashlib
    import json
    import shutil
    from pathlib import Path
    from types import SimpleNamespace

    from .data_analysis_artifact_readback import read_data_analysis_artifact
    from .manuscript_and_viz_delivery import DefaultDataAnalysisVisualizationExecutor
    from .project_task_integration import _task_outputs, evaluate_workflow_recovery
    from .project_result_delivery import VisualizationRequest

    engine = normalize_engine_name(engine_name)
    if engine != "cp2k":
        from .engine_postprocess_dispatch import postprocess_engine_project_run
        return postprocess_engine_project_run(
            pipeline,
            project_run_id,
            engine_name=engine,
            data_analysis_api=data_analysis_api,
            data_analysis_project_root=data_analysis_project_root,
            data_analysis_source_root=data_analysis_source_root,
            stages=stages,
            requested_analyses=requested_analyses,
            requested_plots=requested_plots,
            workflow_run_id=workflow_run_id,
            force_partial_report=force_partial_report,
        )

    request = PostprocessRequest(
        stages=None if stages is None else tuple(stages),
        requested_analyses=tuple(requested_analyses),
        requested_plots=tuple(requested_plots),
    )
    root = Path(data_analysis_project_root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Data_analysis project root must be an existing directory")
    project_info = pipeline.lifecycle.run_info(project_run_id)
    workflow_id = workflow_run_id or pipeline.status(project_run_id).get("workflow_run_id")
    if not workflow_id:
        return {
            "contract_id": "pipeline-stage-gated-postprocess",
            "status": "BLOCKED_NO_WORKFLOW_RUN",
            "engine_name": engine,
            "project_run_id": project_run_id,
            "stages": [],
            "reason": "the Project Run has no persisted Workflow Run",
        }

    workflow_info = pipeline.store.run_info(str(workflow_id))
    persisted_plan = json.loads(workflow_info["plan_json"])
    plan_metadata = persisted_plan.get("metadata") if isinstance(persisted_plan.get("metadata"), Mapping) else {}
    workflow_source_kind = str(
        persisted_plan.get("source_kind") or plan_metadata.get("source_kind") or ""
    ).upper()
    declared_engine = None
    for source in (
        persisted_plan.get("execution") if isinstance(persisted_plan.get("execution"), Mapping) else {},
        plan_metadata,
        persisted_plan,
    ):
        for key in ("engine_name", "calculation_engine"):
            value = source.get(key)
            if value is not None and value != "":
                declared_engine = value
                break
        if declared_engine is not None:
            break
    if declared_engine is not None and str(declared_engine).strip().casefold() != engine:
        raise PostprocessRequestError(
            f"explicit engine_name {engine!r} conflicts with persisted plan engine {declared_engine!r}"
        )

    declared_engine = None
    for source in (
        persisted_plan.get("execution") if isinstance(persisted_plan.get("execution"), Mapping) else {},
        plan_metadata,
        persisted_plan,
    ):
        for key in ("engine_name", "calculation_engine"):
            value = source.get(key)
            if value is not None and value != "":
                declared_engine = value
                break
        if declared_engine is not None:
            break
    if declared_engine is not None and str(declared_engine).strip().casefold() != engine:
        raise PostprocessRequestError(
            f"explicit engine_name {engine!r} conflicts with persisted plan engine {declared_engine!r}"
        )

    if workflow_source_kind == "USER_SUPPLIED":
        from .user_supplied import UserSuppliedWorkflowPlan
        plan = UserSuppliedWorkflowPlan.from_mapping(persisted_plan)
    else:
        from .calculation_plan import CalculationPlan
        plan = CalculationPlan.from_mapping(persisted_plan)

    def load_rows():
        rows = pipeline.store.tasks(str(workflow_id))
        decoded = []
        for row in rows:
            task = row.get("task_json") or {}
            result = row.get("result_json") or {}
            if isinstance(task, str):
                task = json.loads(task)
            if isinstance(result, str):
                result = json.loads(result)
            decoded.append((dict(row), dict(task or {}), dict(result or {})))
        return decoded

    adapter = None
    if runtime_config is not None:
        from .real_workflow import RealCP2KWorkflowAdapter, UserSuppliedRealCP2KWorkflowAdapter
        adapter_type = (
            UserSuppliedRealCP2KWorkflowAdapter
            if workflow_source_kind == "USER_SUPPLIED"
            else RealCP2KWorkflowAdapter
        )
        adapter = adapter_type(
            plan, root, runtime_config, data_analysis_api=data_analysis_api,
        )

    def _artifact_rows():
        values: dict[str, dict[str, Any]] = {}
        task_by_artifact: dict[str, str] = {}
        for row, task, result in load_rows():
            task_id = str(row.get("task_id") or task.get("task_id") or "")
            for item in _task_outputs(result):
                artifact_id = str(item.get("artifact_id") or "")
                digest = str(item.get("sha256") or "").lower()
                if not artifact_id:
                    continue
                current = values.setdefault(artifact_id, dict(item))
                if digest:
                    current["sha256"] = digest
                if task_id:
                    task_by_artifact[artifact_id] = task_id
        return values, task_by_artifact

    def _verify_artifacts():
        rows, task_map = _artifact_rows()
        verified = {}
        failures = []
        for artifact_id, descriptor in rows.items():
            expected = str(descriptor.get("sha256") or "").lower() or None
            try:
                readback = read_data_analysis_artifact(
                    artifact_id, project_root=root, api=data_analysis_api,
                    expected_sha256=expected,
                )
                if not readback.verified:
                    raise ValueError("provider byte read-back did not verify")
                verified[artifact_id] = SimpleNamespace(
                    reference=SimpleNamespace(
                        format_id=readback.format_id,
                        sha256=readback.sha256,
                    ),
                    path=readback.resolved_path,
                    project_root=root,
                    readback=readback,
                )
            except Exception as exc:
                failures.append({
                    "artifact_id": artifact_id,
                    "reason": f"{type(exc).__name__}: {exc}",
                })
        return rows, task_map, verified, failures

    def collect_handler(**_kwargs):
        collected_jobs = []
        if adapter is not None:
            for row, task, result in load_rows():
                outputs = _task_outputs(result)
                if not row.get("job_id"):
                    continue
                task_id = str(row.get("task_id") or task.get("task_id") or "")
                runtime_state = dict(result)
                runtime_state["_postprocess_stages"] = ["collect"]
                handoff = task.get("user_supplied_input_handoff")
                try:
                    if outputs:
                        synchronizer = getattr(adapter, "synchronize_job_status", None)
                        if callable(synchronizer):
                            sync = synchronizer(
                                task, str(row["job_id"]),
                                runtime_state={
                                    **runtime_state,
                                    **({
                                        "user_supplied_input_handoff": dict(handoff)
                                    } if handoff is not None else {}),
                                },
                            )
                            collected_jobs.append({
                                "task_id": task_id,
                                "status": sync.get("status"),
                                "job_id": sync.get("job_id"),
                                "status_synchronized": True,
                                "diagnostics": list(sync.get("diagnostics") or ()),
                            })
                            merged = {
                                **result,
                                "scheduler_state": sync.get("scheduler_state"),
                                "backend_status_sync": {
                                    "status": sync.get("status"),
                                    "scheduler_state": sync.get("scheduler_state"),
                                    "runtime": dict(sync.get("runtime") or {}),
                                },
                            }
                            current_status = str(row.get("status") or "UNKNOWN").upper()
                            active_statuses = {
                                "SUBMITTED", "QUEUED", "RUNNING", "INTERRUPTED_RECOVERY",
                                "SUBMISSION_UNKNOWN", "UNAVAILABLE",
                            }
                            next_status = (
                                str(sync.get("status") or current_status).upper()
                                if current_status in active_statuses else current_status
                            )
                            pipeline.store.update_task(
                                str(workflow_id), task_id, next_status,
                                job_id=str(row["job_id"]), result=merged, merge_result=True,
                            )
                        else:
                            collected_jobs.append({
                                "task_id": task_id,
                                "status": str(row.get("status") or "UNKNOWN"),
                                "job_id": row.get("job_id"),
                                "status_synchronized": False,
                                "diagnostics": ["adapter does not expose persisted Job status synchronization"],
                            })
                        continue
                    runtime_state["_postprocess_stages"] = ["collect"]
                    if handoff is not None:
                        execute = getattr(adapter, "execute_user_supplied", None)
                        if not callable(execute):
                            raise RuntimeError("configured adapter cannot resume USER_SUPPLIED tasks")
                        outcome = execute(
                            task, handoff, str(row["job_id"]),
                            runtime_state={
                                **runtime_state,
                                "user_supplied_input_handoff": dict(handoff),
                            },
                        )
                    else:
                        outcome = adapter.execute(
                            task, str(row["job_id"]), runtime_state=runtime_state,
                        )
                    collected_jobs.append({
                        "task_id": task_id,
                        "status": outcome.status,
                        "job_id": outcome.job_id,
                        "diagnostics": list(outcome.diagnostics),
                    })
                    if outcome.status == "COMPLETED":
                        merged = {
                            **result,
                            "status": outcome.status,
                            "job_id": outcome.job_id,
                            "scheduler_state": outcome.scheduler_state,
                            "application_exit_code": outcome.application_exit_code,
                            "output_artifacts": [dict(item) for item in outcome.output_artifacts],
                            "qc": dict(outcome.qc),
                            "diagnostics": list(outcome.diagnostics),
                            "execution_mode": outcome.execution_mode,
                        }
                        pipeline.store.update_task(
                            str(workflow_id), task_id, "COMPLETED",
                            job_id=outcome.job_id, result=merged, merge_result=True,
                        )
                except Exception as exc:
                    collected_jobs.append({
                        "task_id": task_id,
                        "status": "COLLECTION_FAILED",
                        "job_id": row.get("job_id"),
                        "diagnostics": [f"{type(exc).__name__}: {exc}"],
                    })
        rows, task_map, verified, failures = _verify_artifacts()
        pending_collection = [
            {
                "task_id": str(row.get("task_id")),
                "status": str(row.get("status") or "UNKNOWN").upper(),
                "job_id": row.get("job_id"),
            }
            for row, task, result in load_rows()
            if row.get("job_id")
            and str(row.get("status") or "").upper() in {
                "SUBMITTED", "QUEUED", "RUNNING", "INTERRUPTED_RECOVERY",
                "SUBMISSION_UNKNOWN", "UNAVAILABLE",
            }
            and not _task_outputs(result)
        ]
        pending_status_sync = [
            {
                "task_id": str(row.get("task_id")),
                "status": str(row.get("status") or "UNKNOWN").upper(),
                "job_id": row.get("job_id"),
            }
            for row, task, result in load_rows()
            if row.get("job_id")
            and str(row.get("status") or "").upper() in {
                "SUBMITTED", "QUEUED", "RUNNING", "INTERRUPTED_RECOVERY",
                "SUBMISSION_UNKNOWN", "UNAVAILABLE",
            }
            and bool(_task_outputs(result))
        ]
        missing_outputs = [
            str(row.get("task_id"))
            for row, task, result in load_rows()
            if str(row.get("status") or "").upper() in {"COMPLETED", "QC_PASSED"}
            and not _task_outputs(result)
        ]
        if failures:
            return {
                "status": "BLOCKED_ARTIFACT_VERIFICATION",
                "verified_artifact_count": len(verified),
                "verification_failures": failures,
                "collected_jobs": collected_jobs,
            }
        if missing_outputs:
            return {
                "status": "BLOCKED_REQUIRED_OUTPUTS_NOT_COLLECTED",
                "verified_artifact_count": len(verified),
                "missing_output_task_ids": missing_outputs,
                "collected_jobs": collected_jobs,
            }
        if (pending_collection or pending_status_sync) and adapter is None:
            return {
                "status": "BLOCKED_COLLECTION_REQUIRES_RUNTIME_CONFIG",
                "verified_artifact_count": len(verified),
                "pending_collection": pending_collection,
                "pending_status_sync": pending_status_sync,
                "reason": "live backend polling/retrieval requires runtime_config and an existing persisted Job ID",
            }
        warnings = [
            f"backend status was not synchronized for task {item.get('task_id')}"
            for item in collected_jobs
            if item.get("status_synchronized") is False
        ]
        return {
            "status": "COMPLETED_WITH_WARNINGS" if warnings or pending_collection or any(
                item["status"] != "COMPLETED" for item in collected_jobs
            ) else "COMPLETED",
            "workflow_run_id": str(workflow_id),
            "workflow_status": workflow_info.get("status"),
            "task_statuses": [
                {"task_id": row.get("task_id"), "status": row.get("status"), "job_id": row.get("job_id")}
                for row, _, _ in load_rows()
            ],
            "verified_artifact_count": len(verified),
            "collected_jobs": collected_jobs,
            "missing_output_task_ids": missing_outputs,
            "warnings": warnings,
        }

    def qc_handler(**_kwargs):
        qc_updates = []
        if adapter is not None and callable(getattr(adapter, "qc_task", None)):
            for row, task, result in load_rows():
                if str(row.get("status") or "").upper() not in {"COMPLETED", "QC_PASSED"}:
                    continue
                outputs = _task_outputs(result)
                if not any(str(item.get("kind") or "") == "cp2k_output" for item in outputs):
                    continue
                existing_qc = result.get("qc")
                if isinstance(existing_qc, Mapping) and isinstance(existing_qc.get("cst"), Mapping):
                    continue
                runtime_state = dict(result)
                handoff = task.get("user_supplied_input_handoff")
                if handoff is not None:
                    runtime_state["user_supplied_input_handoff"] = dict(handoff)
                qc_result = adapter.qc_task(task, outputs, runtime_state=runtime_state)
                merged = dict(result)
                merged["qc"] = dict(qc_result.get("qc") or {})
                merged["converged"] = qc_result.get("converged")
                merged["qc_diagnostics"] = list(qc_result.get("diagnostics") or ())
                pipeline.store.update_task(
                    str(workflow_id), str(row["task_id"]), str(row.get("status") or "COMPLETED"),
                    job_id=row.get("job_id"), result=merged, merge_result=True,
                )
                qc_updates.append({
                    "task_id": row.get("task_id"),
                    "status": qc_result.get("status"),
                    "qc": merged["qc"],
                })
        recovery = evaluate_workflow_recovery(
            pipeline.store, str(workflow_id), plan, data_analysis_api, root,
            project_id=str(project_info.get("project_id") or ""),
        )
        missing_cst_qc = []
        if adapter is None:
            for row, task, result in load_rows():
                outputs = _task_outputs(result)
                if (
                    str(row.get("status") or "").upper() in {"COMPLETED", "QC_PASSED"}
                    and any(str(item.get("kind") or "") == "cp2k_output" for item in outputs)
                    and not (
                        isinstance(result.get("qc"), Mapping)
                        and isinstance(result["qc"].get("cst"), Mapping)
                    )
                ):
                    missing_cst_qc.append(str(row.get("task_id")))
        failures = [
            item for item in recovery.get("subtask_briefs", ())
            if str(item.get("brief_status") or "").upper() in {
                "POSTPROCESS_BLOCKED", "OUTPUT_ARTIFACT_UNAVAILABLE",
            }
        ]
        qc_warnings = [
            str(item.get("reason") or item.get("brief_status"))
            for item in failures
        ]
        if missing_cst_qc:
            qc_warnings.append(
                "RealCSTAdapter was not run for tasks without persisted CST evidence; supply --runtime-config: "
                + ", ".join(missing_cst_qc)
            )
        return {
            "status": (
                "BLOCKED_REAL_CST_QC_UNAVAILABLE" if missing_cst_qc
                else "COMPLETED_WITH_WARNINGS" if failures else "COMPLETED"
            ),
            "real_cst_qc_updates": qc_updates,
            "recovery": recovery,
            "warnings": qc_warnings,
        }

    def analyze_handler(*, requested_operations, **_kwargs):
        catalog = data_analysis_api.list_dft_operations()
        descriptors = {
            str(item.get("operation_id")): item
            for item in catalog if isinstance(item, Mapping) and item.get("operation_id")
        }
        available_ids = set(descriptors)
        results = []
        rows, _, _, _ = _verify_artifacts()
        by_task: dict[str, list[str]] = {}
        for row, task, result in load_rows():
            task_id = str(row.get("task_id") or task.get("task_id") or "")
            ids = [str(item.get("artifact_id")) for item in _task_outputs(result) if item.get("artifact_id")]
            if task_id and ids:
                by_task[task_id] = ids
        failures = []
        for requested in requested_operations:
            operation_id = requested if requested in available_ids else ""
            if not operation_id:
                matches = [item for item in available_ids if item.rsplit(".", 1)[-1].casefold() == requested.casefold()]
                if len(matches) == 1:
                    operation_id = matches[0]
            if not operation_id:
                failures.append({"operation": requested, "reason": "operation is not uniquely registered by Data_analysis"})
                continue
            descriptor = descriptors[operation_id]
            if operation_id.casefold().endswith(".plot") or descriptor.get("delivery_kind") == "visualization":
                failures.append({"operation": operation_id, "reason": "visualization operations belong to the explicit plot stage"})
                continue
            if descriptor.get("status") != "implemented":
                failures.append({"operation": operation_id, "reason": f"registered status is {descriptor.get('status')!r}"})
                continue
            for task_id, artifact_ids in by_task.items():
                try:
                    outcome = data_analysis_api.run_dft_operation(
                        operation_id, project_root=str(root),
                        artifact_ids=artifact_ids,
                    )
                    results.append({
                        "task_id": task_id,
                        "operation_id": operation_id,
                        "status": outcome.get("status") if isinstance(outcome, Mapping) else "INVALID_RESPONSE",
                        "analysis_run_id": outcome.get("analysis_run_id") if isinstance(outcome, Mapping) else None,
                        "evidence": outcome.get("evidence") if isinstance(outcome, Mapping) else None,
                    })
                except Exception as exc:
                    failures.append({
                        "task_id": task_id, "operation": operation_id,
                        "reason": f"{type(exc).__name__}: {exc}",
                    })
        return {
            "status": "COMPLETED_WITH_WARNINGS" if failures else "COMPLETED",
            "analyses": results,
            "warnings": [str(item) for item in failures],
        }

    def _plot_requests():
        rows, task_map, verified, failures = _verify_artifacts()
        if failures:
            raise RuntimeError("plot inputs failed Data_analysis read-back: " + json.dumps(failures, ensure_ascii=False))
        executor = DefaultDataAnalysisVisualizationExecutor(
            data_analysis_api, source_root=data_analysis_source_root,
        )
        requests = executor.build_default_requests(
            verified,
            requested_plots=request.requested_plots,
            task_ids_by_artifact=task_map,
            project_root=root,
        )
        return executor, requests, verified, task_map

    completed_plot_cache: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}

    def plot_handler(*, requested_operations, **_kwargs):
        executor, requests, verified, task_map = _plot_requests()
        catalog = {
            str(item.get("operation_id")): item
            for item in executor.list_registered_operations()
            if isinstance(item, Mapping) and item.get("operation_id")
        }
        if not requests:
            return {
                "status": "BLOCKED_NO_REQUESTED_PLOT_INPUTS",
                "requests": [],
                "warnings": ["no verified Artifacts matched the explicitly requested plot kinds"],
            }
        output_root = root / "data" / "derived" / "pipeline-postprocess" / str(project_run_id)
        output_root.mkdir(parents=True, exist_ok=True)
        figure_root = output_root / "visualizations"
        figure_root.mkdir(parents=True, exist_ok=True)
        records = []
        registered = []
        warnings = []
        plot_group_counts: dict[str, int] = {}
        for plot_request in requests:
            if plot_request.operation_id == "dft.pdos.plot":
                group = str(plot_request.parameters.get("plot_group") or "pdos")
                plot_group_counts[group] = plot_group_counts.get(group, 0) + 1
        for plot_request in requests:
            descriptor = catalog.get(plot_request.operation_id)
            if not descriptor or descriptor.get("status") != "implemented":
                records.append({
                    "operation_id": plot_request.operation_id,
                    "status": "VISUALIZATION_CAPABILITY_UNAVAILABLE",
                    "reason": "requested operation is not registered as implemented",
                })
                continue
            parameters = dict(plot_request.parameters)
            parameters["source_artifact_ids"] = list(plot_request.input_artifact_ids)
            parameters["_project_root"] = str(root)
            try:
                execution = executor.execute(
                    descriptor,
                    input_paths=[verified[item].path for item in plot_request.input_artifact_ids],
                    output_dir=figure_root,
                    parameters=parameters,
                )
                source_rows = list(execution.get("source_data_artifacts") or ())
                verified_source_rows = []
                for item in source_rows:
                    source_id = str(item.get("source_data_artifact_id") or "")
                    source_sha = str(item.get("source_data_sha256") or "")
                    source_format = str(item.get("source_data_format") or "")
                    if not source_id or len(source_sha) != 64 or not source_format:
                        continue
                    source_readback = read_data_analysis_artifact(
                        source_id, project_root=root, api=data_analysis_api,
                        expected_sha256=source_sha,
                    )
                    if not source_readback.verified or source_readback.format_id != source_format:
                        raise ValueError(f"Source Data Artifact {source_id} failed read-back")
                    if not set(plot_request.input_artifact_ids).issubset(set(source_readback.parent_artifact_ids)):
                        raise ValueError(f"Source Data Artifact {source_id} lost selected input parentage")
                    verified_source_rows.append({
                        "source_data_artifact_id": source_readback.artifact_id,
                        "source_data_sha256": source_readback.sha256,
                        "source_data_format": source_readback.format_id,
                        "verified_readback": True,
                        "readback": source_readback.to_receipt(),
                    })
                source_warning = None
                if not verified_source_rows:
                    source_warning = {
                        "code": "MISSING_PLOT_SOURCE_DATA",
                        "message": "plot has no independently verified companion Source Data Artifact; journal-grade reproducibility is not satisfied",
                    }
                    warnings.append(source_warning)
                image_rows = []
                group_name = str(plot_request.parameters.get("plot_group") or plot_request.operation_id.rsplit(".", 1)[-1])
                aliases = []
                for artifact_id in execution.get("registered_artifacts") or ():
                    image_readback = read_data_analysis_artifact(
                        str(artifact_id), project_root=root, api=data_analysis_api,
                    )
                    if not image_readback.verified:
                        raise ValueError(f"figure Artifact {artifact_id} failed Data_analysis read-back")
                    if not set(plot_request.input_artifact_ids).issubset(set(image_readback.parent_artifact_ids)):
                        raise ValueError(f"figure Artifact {artifact_id} lost selected source parentage")
                    summary = {
                        "artifact_id": image_readback.artifact_id,
                        "sha256": image_readback.sha256,
                        "format_id": image_readback.format_id,
                        "parent_artifact_ids": list(image_readback.parent_artifact_ids),
                        "verified_readback": True,
                    }
                    image_rows.append(summary)
                    registered.append(summary)
                    suffix = Path(str(image_readback.record.get("original_name") or "")).suffix.lower()
                    if not suffix:
                        suffix = ".svg" if "svg" in image_readback.format_id.lower() else ".png"
                    alias_stem = group_name
                    if plot_group_counts.get(group_name, 0) > 1:
                        task_group = str(plot_request.parameters.get("subtask_group") or "")
                        alias_stem += "__" + hashlib.sha256(task_group.encode("utf-8")).hexdigest()[:8]
                    alias_path = figure_root / f"{alias_stem}{suffix}"
                    if image_readback.resolved_path.resolve() != alias_path.resolve():
                        shutil.copyfile(image_readback.resolved_path, alias_path)
                    aliases.append({
                        "path": str(alias_path.relative_to(root).as_posix()),
                        "sha256": hashlib.sha256(alias_path.read_bytes()).hexdigest(),
                        "source_artifact_id": image_readback.artifact_id,
                    })
                completed_plot_cache[(
                    plot_request.operation_id,
                    tuple(plot_request.input_artifact_ids),
                )] = {
                    "registered_artifacts": [item["artifact_id"] for item in image_rows],
                    "source_data_artifacts": verified_source_rows,
                    "warnings": [source_warning] if source_warning else [],
                }
                records.append({
                    "operation_id": plot_request.operation_id,
                    "operation_version": plot_request.operation_version,
                    "plot_group": plot_request.parameters.get("plot_group"),
                    "subtask_group": plot_request.parameters.get("subtask_group"),
                    "status": "COMPLETED" if verified_source_rows else "COMPLETED_WITH_WARNINGS",
                    "input_artifact_ids": list(plot_request.input_artifact_ids),
                    "artifacts": image_rows,
                    "source_data_artifacts": verified_source_rows,
                    **({
                        "source_data_artifact_id": verified_source_rows[0]["source_data_artifact_id"],
                        "source_data_sha256": verified_source_rows[0]["source_data_sha256"],
                        "source_data_format": verified_source_rows[0]["source_data_format"],
                    } if len(verified_source_rows) == 1 else {}),
                    "output_aliases": aliases,
                    "warnings": [source_warning] if source_warning else [],
                })
            except Exception as exc:
                records.append({
                    "operation_id": plot_request.operation_id,
                    "status": "VISUALIZATION_RENDER_FAILED",
                    "reason": f"{type(exc).__name__}: {exc}",
                })
        bundle = {
            "schema_version": "1.0.0",
            "contract_id": "pipeline-visualization-source-data-bundle",
            "project_run_id": project_run_id,
            "workflow_run_id": str(workflow_id),
            "status": (
                "COMPLETED_WITH_WARNINGS"
                if warnings or any(item.get("status") == "VISUALIZATION_RENDER_FAILED" for item in records)
                else "COMPLETED"
            ),
            "requests": records,
            "registered_visualization_artifacts": registered,
            "warnings": warnings,
            "note": "Every completed plot must link its canonical Source Data Artifact; MISSING_PLOT_SOURCE_DATA means journal-grade reproducibility is not satisfied.",
        }
        bundle_path = output_root / "visualization_bundle.json"
        bundle_bytes = (json.dumps(bundle, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
        bundle_path.write_bytes(bundle_bytes)
        return {
            "status": bundle["status"],
            "visualization_bundle_path": str(bundle_path),
            "visualization_bundle_sha256": hashlib.sha256(bundle_bytes).hexdigest(),
            "requests": records,
            "warnings": [str(item.get("message") or item) for item in warnings],
        }

    def report_handler(**_kwargs):
        requested_visualizations = ()
        report_visualization_executor = None
        if request.requested_plots:
            base_executor, requested_visualizations, _, _ = _plot_requests()
            if not requested_visualizations:
                return {
                    "status": "BLOCKED_NO_REQUESTED_PLOT_INPUTS",
                    "reason": "no verified Artifacts matched the explicitly requested report plots",
                }
            if "plot" in request.selected_stages:
                # The plot stage already created and independently read back
                # these exact figures and Source Data Artifacts. The report
                # stage verifies/reuses them; it must not render them a second
                # time merely to assemble the four-piece report.
                class CachedVisualizationExecutor:
                    def list_registered_operations(self):
                        return base_executor.list_registered_operations()

                    def execute(self, operation, *, input_paths, output_dir, parameters):
                        del input_paths, output_dir
                        operation_id = str(operation.get("operation_id") or "")
                        source_ids = tuple(parameters.get("source_artifact_ids") or ())
                        cached = completed_plot_cache.get((operation_id, source_ids))
                        if cached is None:
                            raise RuntimeError(
                                f"plot stage has no completed cached output for {operation_id} and {source_ids}"
                            )
                        return {
                            "registered_artifacts": list(cached["registered_artifacts"]),
                            "source_artifact_ids": list(source_ids),
                            "source_data_artifacts": list(cached["source_data_artifacts"]),
                            "warnings": list(cached["warnings"]),
                        }

                report_visualization_executor = CachedVisualizationExecutor()
        result = pipeline.deliver_final_report(
            project_run_id,
            data_analysis_api=data_analysis_api,
            data_analysis_project_root=root,
            data_analysis_source_root=data_analysis_source_root,
            force_partial_report=force_partial_report,
            requested_visualizations=requested_visualizations,
            visualization_executor=report_visualization_executor,
            auto_discover_visualizations=False,
        )
        return result

    result = run_postprocess(
        request,
        engine_name=engine,
        handlers={
            "cp2k": {
                "collect": collect_handler,
                "qc": qc_handler,
                "analyze": analyze_handler,
                "plot": plot_handler,
                "report": report_handler,
            },
        },
        context={
            "project_run_id": project_run_id,
            "workflow_run_id": str(workflow_id),
            "project_id": str(project_info.get("project_id") or ""),
        },
    )
    return {
        **result.to_dict(),
        "project_run_id": project_run_id,
        "workflow_run_id": str(workflow_id),
        "project_id": str(project_info.get("project_id") or ""),
    }


__all__ = [
    "DEFAULT_POSTPROCESS_STAGES",
    "POSTPROCESS_STAGES",
    "PostprocessRequest",
    "PostprocessRequestError",
    "SUPPORTED_POSTPROCESS_ENGINES",
    "normalize_engine_name",
    "PostprocessResult",
    "postprocess_project_run",
    "run_postprocess",
]
