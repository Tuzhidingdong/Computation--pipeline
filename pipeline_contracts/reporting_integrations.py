"""Adapters that join the universal report with existing Pipeline analysis contracts."""
from __future__ import annotations

from typing import Any, Mapping

from .reporting import CalculationReport, MetricValue


def attach_job_analysis_response(
    report: CalculationReport,
    response: Mapping[str, Any],
    request_payload: Mapping[str, Any],
) -> CalculationReport:
    """Validate the existing Job Analysis receipt and attach its SHA-pinned lineage.

    Validation remains owned by pipeline_contracts.job_analysis. This function
    only projects already-verified identifiers and artifact digests into the report.
    """
    from .job_analysis import validate_job_analysis_response

    checked = validate_job_analysis_response(response, request_payload)
    reference = request_payload.get("job_reference", {})
    provenance = request_payload.get("producer_provenance", {})
    report.envelope.job_id = str(reference.get("scheduler_job_id") or reference.get("job_id") or report.envelope.job_id or "") or None
    report.envelope.job_name = str(reference.get("task_id") or report.envelope.job_name or "") or None
    report.envelope.pipeline_commit_sha = provenance.get("pipeline_commit")
    report.envelope.scheduler = {
        key: value for key, value in reference.items()
        if key in {"scheduler", "scheduler_name", "partition", "account", "queue", "job_id", "scheduler_job_id"}
        and value is not None
    }
    selected = set(request_payload.get("selected_input_artifact_ids", []))
    artifacts = request_payload.get("job_artifacts", [])
    report.envelope.input_artifacts = [
        {"artifact_id": item.get("artifact_id"), "sha256": item.get("sha256"), "format_id": item.get("format_id")}
        for item in artifacts if item.get("artifact_id") in selected
    ]
    report.envelope.output_artifacts = [
        {"artifact_id": item.get("artifact_id"), "sha256": item.get("sha256"), "format_id": item.get("format_id")}
        for item in artifacts if item.get("artifact_id") not in selected
    ]
    report.envelope.gating_status = str(checked.get("status", "UNASSESSED")).upper()
    if checked.get("status") != "completed":
        report.envelope.current_action = "BLOCK_DOWNSTREAM_AND_REVIEW_JOB_ANALYSIS"
    return report


def attach_subtask_postprocess_brief(
    report: CalculationReport,
    brief: Any,
) -> CalculationReport:
    """Project the existing Artifact-verified subtask brief into universal fields."""
    payload = brief.to_dict() if callable(getattr(brief, "to_dict", None)) else (
        dict(brief) if isinstance(brief, Mapping) else None
    )
    if payload is None:
        raise TypeError("brief must be a SubtaskPostprocessBrief or mapping")
    report.envelope.job_id = str(payload.get("task_id") or report.envelope.job_id or "") or None
    verdict = str(payload.get("qc_verdict") or "UNASSESSED")
    report.envelope.gating_status = verdict
    report.envelope.current_action = (
        "REVIEW_AND_ARCHIVE" if verdict == "PASSED_CONVERGED" else "BLOCK_DOWNSTREAM_AND_INSPECT"
    )
    report.envelope.watchdog_status = verdict
    for role, detail in payload.get("artifact_checks", {}).items():
        if isinstance(detail, Mapping):
            record = {
                "role": role,
                "artifact_id": detail.get("artifact_id"),
                "sha256": detail.get("sha256"),
                "verified": detail.get("verified"),
            }
            if record["artifact_id"] or record["sha256"]:
                report.envelope.input_artifacts.append(record)
    metrics = payload.get("metrics", {})
    if isinstance(metrics, Mapping):
        value = metrics.get("total_energy")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            report.physics_core.total_energy = MetricValue.measured(value, "hartree")
        max_force = metrics.get("max_force")
        if isinstance(max_force, (int, float)) and not isinstance(max_force, bool):
            report.physics_core.geometry_health["max_force"] = MetricValue.measured(max_force, "hartree/bohr")
    if payload.get("program_normal_termination") is True:
        report.completion_marker_seen = True
    if payload.get("qc_verdict") == "PASSED_CONVERGED":
        report.converged = bool(report.completion_marker_seen and payload.get("scf_converged") is True)
        report.status = "COMPLETED_CONVERGED" if report.converged else "COMPLETED_QC_PASS_NO_TERMINAL_MARKER"
    elif payload.get("qc_verdict") == "COMPLETED_NOT_CONVERGED":
        report.converged = False
        report.status = "COMPLETED_NOT_CONVERGED"
    for warning in payload.get("warnings", []):
        report.add_alert("SUBTASK_POSTPROCESS_WARNING", "MEDIUM", str(warning), priority=45)
    return report


__all__ = ["attach_job_analysis_response", "attach_subtask_postprocess_brief"]
