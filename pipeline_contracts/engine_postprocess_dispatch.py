"""Five-stage ORCA/LAMMPS project-result post-processing dispatcher.

The dispatcher consumes only already-persisted, byte-verified engine outputs.
It does not submit jobs and never routes ORCA/LAMMPS results through a CP2K
reader. Data_analysis remains the authority for Artifact registration,
normalized analysis, paper figures, Source Data and figure manifests.
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from enum import Enum
import hashlib
import importlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence


def _json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value):
        return _json_value(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_value(item) for item in value]
    return value


def _first(*sources: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for source in sources:
        for key in keys:
            value = source.get(key)
            if value is not None and value != "":
                return value
    return None


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    return {}


def _plan_mapping(plan: Any) -> dict[str, Any]:
    if isinstance(plan, Mapping):
        return dict(plan)
    method = getattr(plan, "as_dict", None)
    if callable(method):
        return dict(method())
    raise ValueError("persisted calculation plan is not a mapping")


def _workflow_rows(store: Any, workflow_id: str) -> list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    decoded = []
    for row_value in store.tasks(workflow_id):
        row = dict(row_value)
        task = row.get("task_json") or {}
        result = row.get("result_json") or {}
        if isinstance(task, str):
            task = json.loads(task)
        if isinstance(result, str):
            result = json.loads(result)
        decoded.append((row, _mapping(task), _mapping(result)))
    return decoded


def _output_descriptors(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    from .project_task_integration import _task_outputs
    return _task_outputs(result)


def _engine_task_operation(task: Mapping[str, Any], result: Mapping[str, Any], plan: Mapping[str, Any]) -> str:
    parameters = _mapping(task.get("parameters"))
    method = _mapping(plan.get("method"))
    operation = _first(task, parameters, result, method, keys=("operation", "calculation_type", "task_type"))
    return str(operation or "").strip()


def _input_text(task: Mapping[str, Any], result: Mapping[str, Any]) -> str:
    parameters = _mapping(task.get("parameters"))
    candidates = (
        parameters.get("engine_input_text"),
        parameters.get("input_text"),
        task.get("engine_input_text"),
        task.get("input_text"),
        result.get("engine_input_text"),
        result.get("input_text"),
    )
    return next((item for item in candidates if isinstance(item, str)), "")


def _engine_metadata(
    engine_name: str,
    task: Mapping[str, Any],
    result: Mapping[str, Any],
    plan: Mapping[str, Any],
    qc_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    method = _mapping(plan.get("method"))
    parameters = _mapping(task.get("parameters"))
    metadata = _mapping(plan.get("metadata"))
    analysis = _mapping(plan.get("analysis"))
    qc = _mapping(qc_payload)
    operation = _engine_task_operation(task, result, plan)
    output: dict[str, Any] = {"engine_name": engine_name}
    for source in (method, parameters, task, result, metadata, analysis):
        for key in (
            "functional", "xc_functional", "basis_set", "basis", "software_version", "version", "engine_version", "lammps_version",
            "dispersion_correction", "dispersion", "solvation_model", "solvent_model",
            "convergence_criteria", "convergence", "force_field", "force_field_family",
            "required_packages", "packages", "potential_files", "compile_packages",
            "units", "unit_style", "ensemble", "ensemble_parameters",
            "thermostat", "barostat", "timestep", "timestep_unit",
            "pressure_unit", "time_unit", "thermochemistry", "rdf_artifacts",
            "msd_artifacts", "rdf_path", "msd_path", "trajectory",
        ):
            if key not in output and source.get(key) is not None:
                output[key] = source[key]
    force_field = _mapping(output.get("force_field"))
    if engine_name == "lammps" and output.get("potential_files") is None and force_field.get("files") is not None:
        output["potential_files"] = force_field["files"]
    if engine_name == "lammps" and isinstance(output.get("compile_packages"), list):
        output["compile_packages"] = [
            {"name": item} if isinstance(item, str) else dict(item)
            for item in output["compile_packages"]
        ]
    if engine_name == "orca":
        task_types = []
        for report_key in ("optimization_report", "frequency_report"):
            report = _mapping(qc.get(report_key))
            structured = _mapping(report.get("structured_report"))
            sections = structured.get("sections", [])
            for section in sections if isinstance(sections, list) else []:
                family = str(section.get("family") or "").upper()
                if family == "OPTIMIZATION":
                    task_types.append("OPT")
                elif family == "VIBRATIONAL_ANALYSIS":
                    task_types.append("FREQ")
                elif family == "STATIC_SINGLE_POINT":
                    task_types.append("SP")
        if not task_types and operation:
            folded = operation.casefold()
            if "freq" in folded:
                task_types.append("FREQ")
            if "opt" in folded or "geo" in folded:
                task_types.append("OPT")
            if not task_types:
                task_types.append("SP")
        output["task_type"] = "+".join(dict.fromkeys(task_types)) or str(output.get("task_type") or "SP")
        version = _first(qc, keys=("engine_version",))
        if version:
            output["software_version"] = version
    else:
        version = _first(qc, keys=("engine_version",))
        if version:
            output["software_version"] = version
        elif output.get("lammps_version"):
            output["software_version"] = output["lammps_version"]
        if not force_field and output.get("force_field_family"):
            output["force_field"] = {"family": output["force_field_family"]}
    return output


def _lammps_package_qc(
    task: Mapping[str, Any],
    result: Mapping[str, Any],
    plan: Mapping[str, Any],
) -> dict[str, Any]:
    method = _mapping(plan.get("method"))
    force_field = _mapping(method.get("force_field"))
    parameters = _mapping(task.get("parameters"))
    metadata = _mapping(plan.get("metadata"))
    candidates = (
        result.get("compile_packages"), result.get("package_manifest"),
        parameters.get("compile_packages"), method.get("compile_packages"),
        metadata.get("compile_packages"),
    )
    evidence = next((value for value in candidates if isinstance(value, list)), [])
    required = _first(force_field, method, parameters, keys=("required_packages", "packages")) or []
    if isinstance(required, str):
        required = [required]
    required_names = {str(item).strip().upper() for item in required if str(item).strip()}
    observed: dict[str, Mapping[str, Any]] = {}
    invalid: list[str] = []
    for item in evidence:
        if not isinstance(item, Mapping):
            invalid.append("package evidence entry is not an object")
            continue
        name = str(item.get("name") or item.get("package") or "").strip().upper()
        if not name:
            invalid.append("package evidence entry has no package name")
            continue
        observed[name] = dict(item)
    missing = sorted(required_names - set(observed))
    return {
        "status": "PASS" if required_names and not missing and not invalid else "WARNING",
        "required_packages": sorted(required_names),
        "verified_packages": sorted(observed),
        "missing_packages": missing,
        "invalid_evidence": invalid,
        "source": "persisted build/package manifest with declared package names",
    }


def _lammps_potential_qc(plan: Mapping[str, Any]) -> dict[str, Any]:
    method = _mapping(plan.get("method"))
    force_field = _mapping(method.get("force_field"))
    potential_rows = force_field.get("files") or method.get("potential_files") or []
    if isinstance(potential_rows, Mapping):
        potential_rows = [{"path": name, "sha256": digest} for name, digest in potential_rows.items()]
    verified = []
    invalid = []
    for item in potential_rows if isinstance(potential_rows, list) else []:
        if not isinstance(item, Mapping):
            invalid.append("potential entry is not an object")
            continue
        digest = str(item.get("sha256") or "").lower()
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            invalid.append(str(item.get("path") or item.get("input_name") or "potential") + " has no valid SHA-256")
        else:
            verified.append({
                "name": str(item.get("input_name") or item.get("path") or "potential"),
                "sha256": digest,
            })
    return {
        "status": "PASS" if verified and not invalid else "WARNING",
        "verified_potential_count": len(verified),
        "potentials": verified,
        "invalid_evidence": invalid,
    }


def _read_engine_api(data_analysis_source_root: str | None):
    module = importlib.import_module("data_analysis.pipeline_api")
    analyze = getattr(module, "analyze", None)
    plot = getattr(module, "plot", None)
    if not callable(analyze) or not callable(plot):
        raise RuntimeError("Data_analysis pipeline_api must expose callable analyze() and plot()")
    if data_analysis_source_root:
        checkout = Path(data_analysis_source_root).expanduser().resolve(strict=True)
        expected_package = (checkout / "src" / "data_analysis").resolve()
        origin_value = getattr(module, "__file__", None)
        if not origin_value:
            raise RuntimeError("cannot verify the imported Data_analysis pipeline_api origin")
        origin = Path(origin_value).expanduser().resolve(strict=True)
        try:
            origin.relative_to(expected_package)
        except ValueError as exc:
            raise RuntimeError(
                f"Data_analysis pipeline_api was imported outside the supplied checkout: {origin}"
            ) from exc
    return module


def _verify_data_analysis_facade_pin(api: Any) -> None:
    """Require the Artifact facade returned by the pinned Data_analysis integration."""
    from .integrations.data_analysis import (
        EXPECTED_DATA_ANALYSIS_COMMIT,
        EXPECTED_DATA_ANALYSIS_TREE,
    )

    info_method = getattr(api, "integration_info", None)
    if not callable(info_method):
        raise RuntimeError(
            "ORCA/LAMMPS result intake requires the pinned Data_analysis integration facade"
        )
    info = info_method()
    if not isinstance(info, Mapping):
        raise RuntimeError("Data_analysis integration_info() must return a mapping")
    if (
        info.get("expected_commit") != EXPECTED_DATA_ANALYSIS_COMMIT
        or info.get("expected_tree") != EXPECTED_DATA_ANALYSIS_TREE
        or info.get("api_tree") != EXPECTED_DATA_ANALYSIS_TREE
        or info.get("pin_verification") not in {"commit", "tree"}
        or (
            info.get("pin_verification") == "commit"
            and info.get("api_commit") != EXPECTED_DATA_ANALYSIS_COMMIT
        )
    ):
        raise RuntimeError(
            "ORCA/LAMMPS post-processing requires the exact verified Data_analysis PR #96 commit/tree"
        )


def postprocess_engine_project_run(
    pipeline: Any,
    project_run_id: str,
    *,
    engine_name: str,
    data_analysis_api: Any,
    data_analysis_project_root: str,
    data_analysis_source_root: str | None = None,
    stages: Sequence[str] | None = None,
    requested_analyses: Sequence[str] = (),
    requested_plots: Sequence[str] = (),
    workflow_run_id: str | None = None,
    force_partial_report: bool = False,
) -> dict[str, Any]:
    """Run all selected stages against persisted ORCA/LAMMPS outputs."""
    from .postprocess import PostprocessRequest, run_postprocess
    from .project_result_intake import ProjectResultIntakeRequest, ProjectResultIntakeService
    from .data_analysis_artifact_readback import read_data_analysis_artifact

    engine = str(engine_name).strip().casefold()
    if engine not in {"orca", "lammps"}:
        raise ValueError(f"engine-specific dispatcher does not accept {engine_name!r}")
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
    source_kind = str(persisted_plan.get("source_kind") or plan_metadata.get("source_kind") or "").upper()
    if source_kind == "USER_SUPPLIED":
        from .user_supplied import UserSuppliedWorkflowPlan
        plan = UserSuppliedWorkflowPlan.from_mapping(persisted_plan)
    else:
        from .calculation_plan import CalculationPlan
        plan = CalculationPlan.from_mapping(persisted_plan)
    plan_data = _plan_mapping(plan)
    execution_engine = _first(
        _mapping(plan_data.get("execution")),
        _mapping(plan_data.get("metadata")),
        plan_data,
        keys=("engine_name", "calculation_engine"),
    )
    if execution_engine is not None and str(execution_engine).strip().casefold() != engine:
        raise ValueError(
            f"explicit engine_name {engine!r} conflicts with persisted plan engine {execution_engine!r}"
        )

    output_records: dict[str, dict[str, Any]] = {}
    verified: dict[str, Any] = {}
    task_outputs: dict[str, list[dict[str, Any]]] = {}
    task_inputs: dict[str, dict[str, Any]] = {}
    stage_cache: dict[str, dict[str, Any]] = {}
    api_cache: dict[str, Any] = {}

    def _load_engine_outputs():
        if output_records:
            return output_records, verified, task_outputs, task_inputs
        for row, task, result in _workflow_rows(pipeline.store, str(workflow_id)):
            task_id = str(row.get("task_id") or task.get("task_id") or "")
            if not task_id:
                continue
            task_inputs[task_id] = {"row": row, "task": task, "result": result}
            descriptors = _output_descriptors(result)
            selected = []
            for item in descriptors:
                artifact_id = str(item.get("artifact_id") or "")
                if not artifact_id:
                    continue
                try:
                    readback = read_data_analysis_artifact(
                        artifact_id,
                        project_root=root,
                        api=data_analysis_api,
                        expected_sha256=str(item.get("sha256") or "").lower() or None,
                    )
                except Exception:
                    continue
                format_id = str(readback.format_id or "").strip().casefold()
                expected_output_formats = {
                    "orca": {"orca_output"},
                    "lammps": {"lammps_log"},
                }[engine]
                if format_id not in expected_output_formats:
                    continue
                if item.get("format_id") and str(item["format_id"]).strip().casefold() != format_id:
                    continue
                descriptor = {
                    **dict(item),
                    "artifact_id": artifact_id,
                    "sha256": readback.sha256,
                    "format_id": format_id,
                    "path": str(readback.resolved_path),
                    "source_class": readback.source_class,
                }
                output_records[artifact_id] = descriptor
                verified[artifact_id] = readback
                selected.append(descriptor)
            if selected:
                task_outputs[task_id] = selected
        return output_records, verified, task_outputs, task_inputs

    def _ensure_engine_api():
        if "module" not in api_cache:
            api_cache["module"] = _read_engine_api(data_analysis_source_root)
        return api_cache["module"]

    def collect_handler(**_kwargs):
        _, valid, selected, inputs = _load_engine_outputs()
        missing = [
            task_id for task_id, info in inputs.items()
            if str(info["row"].get("status") or "").upper() in {"COMPLETED", "QC_PASSED"}
            and task_id not in selected
        ]
        if missing:
            return {
                "status": "BLOCKED_ENGINE_OUTPUT_NOT_FOUND",
                "engine_name": engine,
                "verified_artifact_count": len(valid),
                "missing_output_task_ids": missing,
                "reason": f"no byte-verified {engine} output Artifact was found for completed task(s)",
            }
        pending = [
            {"task_id": task_id, "status": str(info["row"].get("status") or "UNKNOWN").upper(),
             "job_id": info["row"].get("job_id")}
            for task_id, info in inputs.items()
            if task_id not in selected
        ]
        if pending:
            return {
                "status": "BLOCKED_ENGINE_OUTPUT_NOT_COLLECTED",
                "engine_name": engine,
                "verified_artifact_count": len(valid),
                "pending_tasks": pending,
                "reason": "post-processing consumes persisted outputs only; collection requires an existing backend collector",
            }
        return {
            "status": "COMPLETED",
            "engine_name": engine,
            "verified_artifact_count": len(valid),
            "task_output_counts": {key: len(value) for key, value in selected.items()},
        }

    def qc_handler(**_kwargs):
        _, _, selected, inputs = _load_engine_outputs()
        records = []
        warnings = []
        for task_id, descriptors in selected.items():
            info = inputs[task_id]
            task, result = info["task"], info["result"]
            task_checks = []
            for descriptor in descriptors:
                output_path = Path(descriptor["path"])
                output_text = output_path.read_text(encoding="utf-8-sig", errors="replace")
                input_text = _input_text(task, result)
                operation = _engine_task_operation(task, result, plan_data)
                if engine == "orca":
                    from .orca_reporting import parse_orca_report
                    operation_names = ["orca.opt", "orca.freq"] if (
                        "opt" in operation.casefold() and "freq" in operation.casefold()
                    ) else [operation or None]
                    reports = {}
                    for operation_name in operation_names:
                        report = parse_orca_report(
                            output_text, input_text,
                            operation=operation_name,
                            source_log_path=str(output_path),
                        )
                        report_payload = _json_value(report)
                        if operation_name == "orca.freq":
                            reports["frequency_report"] = report_payload
                        else:
                            reports["optimization_report"] = report_payload
                    opt_report = reports.get("optimization_report") or {}
                    freq_report = reports.get("frequency_report") or {}
                    freq_section = next((
                        section for section in freq_report.get("sections", [])
                        if section.get("family") == "VIBRATIONAL_ANALYSIS"
                    ), {})
                    imaginary = _mapping(freq_section.get("imaginary_frequency_count"))
                    imaginary_count = imaginary.get("value")
                    qc_source_report = opt_report or freq_report
                    geometry_health = _mapping(
                        _mapping(qc_source_report.get("physics_core")).get("geometry_health")
                    )
                    scf_converged = geometry_health.get("scf_converged")
                    engine_version = geometry_health.get("orca_version")
                    converged = (
                        bool(opt_report.get("converged") and freq_report.get("converged"))
                        if len(operation_names) > 1
                        else bool(opt_report.get("converged") or freq_report.get("converged"))
                    )
                    qc_record = {
                        "status": "PASS" if converged else "WARNING",
                        "converged": converged,
                        "scf_converged": scf_converged,
                        "engine_version": engine_version,
                        "imaginary_frequency_count": imaginary_count,
                        "imaginary_frequency_check": (
                            "not_available" if imaginary_count is None
                            else "imaginary_frequencies_present" if int(imaginary_count) > 0
                            else "no_imaginary_frequencies_observed"
                        ),
                        **reports,
                    }
                else:
                    from .lammps_reporting import parse_lammps_report
                    report = parse_lammps_report(
                        output_text, input_text, source_log_path=str(output_path),
                    )
                    report_payload = _json_value(report)
                    thermo = []
                    for section in report_payload.get("sections", []):
                        if section.get("family") == "MOLECULAR_DYNAMICS":
                            thermo = section.get("thermo_series") or []
                            break
                    required_columns = {"step", "temp", "poteng", "toteng", "press", "vol"}
                    complete_rows = sum(
                        1 for row in thermo if required_columns.issubset(set(row))
                    )
                    package_qc = _lammps_package_qc(task, result, plan_data)
                    potential_qc = _lammps_potential_qc(plan_data)
                    complete = bool(report_payload.get("completion_marker_seen")) and complete_rows >= 2
                    version_ok = bool(report_payload.get("engine_version"))
                    passed = complete and version_ok and package_qc["status"] == "PASS" and potential_qc["status"] == "PASS"
                    qc_record = {
                        "status": "PASS" if passed else "WARNING",
                        "converged": complete and version_ok,
                        "engine_version": report_payload.get("engine_version"),
                        "thermo_row_count": len(thermo),
                        "complete_thermo_row_count": complete_rows,
                        "required_thermo_columns": sorted(required_columns),
                        "package_integrity": package_qc,
                        "potential_integrity": potential_qc,
                        "structured_report": report_payload,
                    }
                task_checks.append(qc_record)
                warnings.extend(
                    f"{task_id}: {item}"
                    for item in (
                        [f"QC status is {qc_record['status']}"]
                        if qc_record["status"] != "PASS" else []
                    )
                )
            records.append({"task_id": task_id, "outputs": task_checks})
        stage_cache["qc"] = {item["task_id"]: item["outputs"][0] for item in records if item["outputs"]}
        return {
            "status": "COMPLETED_WITH_WARNINGS" if warnings else "COMPLETED",
            "engine_name": engine,
            "quality_checks": records,
            "warnings": warnings,
        }

    def analyze_handler(*, requested_operations, **_kwargs):
        _, _, selected, inputs = _load_engine_outputs()
        module = _ensure_engine_api()
        _verify_data_analysis_facade_pin(data_analysis_api)
        service = ProjectResultIntakeService(
            api=data_analysis_api,
            # The API facade is created only by build_data_analysis_integration(),
            # which pins and verifies this exact checkout. The intake service's
            # independent checkout probe cannot see through that Pipeline facade.
            allow_unpinned_api_for_tests=True,
        )
        results = []
        warnings = []
        for task_id, descriptors in selected.items():
            info = inputs[task_id]
            task, result = info["task"], info["result"]
            descriptor = descriptors[0]
            format_id = str(descriptor["format_id"])
            receipt = service.intake(ProjectResultIntakeRequest(
                project_root=root,
                artifact_id=str(descriptor["artifact_id"]),
                expected_sha256=str(descriptor["sha256"]),
                format_id=format_id,
                project_id=str(project_info.get("project_id") or ""),
                project_run_id=project_run_id,
                task_id=task_id,
                engine_name=engine,
                parameters={
                    "operation": _engine_task_operation(task, result, plan_data),
                    "engine_input_text": _input_text(task, result),
                },
            ))
            receipt_payload = receipt.to_dict()
            if receipt.status.startswith("BLOCKED"):
                warnings.extend(blocker.get("message", blocker.get("code", "intake blocked"))
                                for blocker in receipt_payload.get("blockers", []))
                results.append({"task_id": task_id, "status": receipt.status, "intake": receipt_payload})
                continue
            output_path = Path(descriptor["path"])
            metadata = _engine_metadata(
                engine, task, result, plan_data, stage_cache.get("qc", {}).get(task_id),
            )
            analysis_dir = (
                root / "data" / "derived" / "pipeline-postprocess" / project_run_id
                / engine / task_id / "analysis"
            )
            try:
                analysis_result = module.analyze(
                    engine, output_path, analysis_dir, metadata,
                )
                entry = {
                    "task_id": task_id,
                    "status": "COMPLETED",
                    "artifact_id": descriptor["artifact_id"],
                    "format_id": format_id,
                    "intake": receipt_payload,
                    "analysis": _json_value(analysis_result),
                    "metadata": metadata,
                }
                results.append(entry)
                stage_cache.setdefault("analysis", {})[task_id] = entry
            except Exception as exc:
                warnings.append(f"{task_id}: {type(exc).__name__}: {exc}")
                results.append({
                    "task_id": task_id,
                    "status": "ANALYSIS_FAILED",
                    "intake": receipt_payload,
                    "reason": f"{type(exc).__name__}: {exc}",
                })
        failed = any(item["status"] != "COMPLETED" for item in results)
        return {
            "status": "COMPLETED_WITH_WARNINGS" if failed else "COMPLETED",
            "engine_name": engine,
            "analyses": results,
            "warnings": warnings,
        }

    def plot_handler(*, requested_operations, **_kwargs):
        _, _, selected, inputs = _load_engine_outputs()
        module = _ensure_engine_api()
        results = []
        warnings = []
        for task_id, descriptors in selected.items():
            analysis = stage_cache.get("analysis", {}).get(task_id)
            if not analysis or analysis.get("status") != "COMPLETED":
                warnings.append(f"{task_id}: plotting skipped because engine analysis did not complete")
                continue
            output_path = Path(descriptors[0]["path"])
            plot_dir = (
                root / "data" / "derived" / "pipeline-postprocess" / project_run_id
                / engine / task_id / "visualizations"
            )
            try:
                plot_result = module.plot(
                    engine,
                    output_path,
                    plot_dir,
                    project_root=root,
                    source_artifact_ids=[str(analysis["artifact_id"])],
                    summary=analysis["metadata"],
                    export_mode="publication",
                )
                manifest_rows = []
                for figure in plot_result.get("figures", []):
                    manifest = figure.get("manifest_path")
                    if manifest and Path(manifest).is_file():
                        manifest_rows.append({
                            "path": str(Path(manifest).relative_to(root).as_posix()),
                            "sha256": hashlib.sha256(Path(manifest).read_bytes()).hexdigest(),
                            "source_data": _json_value(figure.get("source_data") or {}),
                            "registered_artifacts": _json_value(figure.get("registered_artifacts") or []),
                        })
                bundle = {
                    "schema_version": "1.0.0",
                    "contract_id": "pipeline-engine-figure-manifest-index",
                    "engine_name": engine,
                    "task_id": task_id,
                    "figures": manifest_rows,
                    "plot_result": _json_value(plot_result),
                }
                bundle_path = plot_dir / "figure_manifest_index.json"
                bundle_path.parent.mkdir(parents=True, exist_ok=True)
                bundle_path.write_text(
                    json.dumps(bundle, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                    encoding="utf-8",
                )
                result = {"task_id": task_id, "status": str(plot_result.get("status") or "completed").upper(),
                          "figure_manifest_index": str(bundle_path), "plot": _json_value(plot_result)}
                results.append(result)
                stage_cache.setdefault("plot", {})[task_id] = result
                if result["status"] not in {"COMPLETED", "COMPLETED_WITH_WARNINGS"}:
                    warnings.append(f"{task_id}: plotting status {result['status']}")
            except Exception as exc:
                warnings.append(f"{task_id}: {type(exc).__name__}: {exc}")
                results.append({"task_id": task_id, "status": "PLOT_FAILED",
                                "reason": f"{type(exc).__name__}: {exc}"})
        failed = any(item.get("status") in {"PLOT_FAILED", "NOT_AVAILABLE"} for item in results)
        return {
            "status": "COMPLETED_WITH_WARNINGS" if failed or warnings else "COMPLETED",
            "engine_name": engine,
            "plots": results,
            "warnings": warnings,
        }

    def report_handler(**_kwargs):
        _, _, selected, inputs = _load_engine_outputs()
        reports = []
        warnings = []
        from .academic_methods_renderer import render_academic_methods_bundle
        for task_id, descriptors in selected.items():
            qc_record = stage_cache.get("qc", {}).get(task_id, {})
            metadata = _engine_metadata(engine, inputs[task_id]["task"], inputs[task_id]["result"],
                                        plan_data, qc_record)
            if engine == "lammps":
                metadata.setdefault("lammps_version", metadata.get("software_version"))
                metadata["engine_name"] = "lammps"
            try:
                methods_bundle = render_academic_methods_bundle(metadata, audience="internal")
                methods = str(methods_bundle["markdown"])
            except Exception as exc:
                warnings.append(f"{task_id}: methods metadata incomplete: {type(exc).__name__}: {exc}")
                reports.append({"task_id": task_id, "status": "REPORT_BLOCKED",
                                "reason": f"{type(exc).__name__}: {exc}"})
                continue
            analysis = stage_cache.get("analysis", {}).get(task_id, {})
            plot = stage_cache.get("plot", {}).get(task_id, {})
            output_dir = (
                root / "data" / "derived" / "pipeline-postprocess" / project_run_id
                / engine / task_id / "report"
            )
            output_dir.mkdir(parents=True, exist_ok=True)
            methods_path = output_dir / "computational_methods.md"
            bibliography_path = output_dir / "references.bib"
            summary_path = output_dir / "structured_summary.json"
            bibliography_path.write_text(str(methods_bundle.get("bibtex") or ""), encoding="utf-8")
            summary = {
                "schema_version": "1.0.0",
                "contract_id": "pipeline-engine-postprocess-report",
                "engine_name": engine,
                "project_run_id": project_run_id,
                "workflow_run_id": str(workflow_id),
                "task_id": task_id,
                "source_artifact": {
                    "artifact_id": descriptors[0]["artifact_id"],
                    "sha256": descriptors[0]["sha256"],
                    "format_id": descriptors[0]["format_id"],
                },
                "qc": _json_value(qc_record),
                "analysis": _json_value(analysis.get("analysis") or {}),
                "figures": _json_value(plot.get("plot") or {}),
                "figure_manifest_index": plot.get("figure_manifest_index"),
                "methods_renderer": "pipeline_contracts.academic_methods_renderer.render_academic_methods_bundle",
                "references_bib_path": str(bibliography_path),
                "citations_resolved_count": len(methods_bundle.get("citations") or ()),
                "unresolved_citations": list(methods_bundle.get("unresolved_citations") or ()),
                "force_partial_report": bool(force_partial_report),
            }
            methods_path.write_text(methods, encoding="utf-8")
            summary_bytes = (json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
            summary_path.write_bytes(summary_bytes)
            reports.append({
                "task_id": task_id,
                "status": "COMPLETED",
                "methods_path": str(methods_path),
                "references_path": str(bibliography_path),
                "citations_resolved_count": len(methods_bundle.get("citations") or ()),
                "unresolved_citations": list(methods_bundle.get("unresolved_citations") or ()),
                "report_artifacts": [
                    {"name": "computational_methods.md", "path": str(methods_path), "format": "markdown"},
                    {"name": "references.bib", "path": str(bibliography_path), "format": "bibtex"},
                    {"name": "structured_summary.json", "path": str(summary_path), "format": "json"},
                ],
                "structured_summary_path": str(summary_path),
                "structured_summary_sha256": hashlib.sha256(summary_bytes).hexdigest(),
            })
        failed = any(item["status"] != "COMPLETED" for item in reports)
        return {
            "status": "COMPLETED_WITH_WARNINGS" if failed or warnings else "COMPLETED",
            "engine_name": engine,
            "reports": reports,
            "warnings": warnings,
        }

    stage_handlers = {
        engine: {
            "collect": collect_handler,
            "qc": qc_handler,
            "analyze": analyze_handler,
            "plot": plot_handler,
            "report": report_handler,
        }
    }
    result = run_postprocess(
        request,
        engine_name=engine,
        handlers=stage_handlers,
        context={
            "project_run_id": project_run_id,
            "workflow_run_id": str(workflow_id),
            "project_id": str(project_info.get("project_id") or ""),
            "engine_name": engine,
        },
    )
    return {
        **result.to_dict(),
        "engine_name": engine,
        "project_run_id": project_run_id,
        "workflow_run_id": str(workflow_id),
        "project_id": str(project_info.get("project_id") or ""),
    }


__all__ = ["postprocess_engine_project_run"]
