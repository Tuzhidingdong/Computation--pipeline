"""Generic, read-only CP2K runtime pathology detection and bounded remediation.

This module parses stdout text only. It never queries or mutates a scheduler, rewrites
an input deck, submits a job, or grants scientific/execution authorization.
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

_FLOAT = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][-+]?\d+)?"
_FLOAT_RE = re.compile(_FLOAT)
_CHARGE_RE = re.compile(
    rf"Total charge density on r-space grids\s*[:=]?\s*({_FLOAT})", re.IGNORECASE
)
_ENERGY_RE = re.compile(
    rf"^\s*ENERGY\|\s*Total\s+FORCE_EVAL\b[^\r\n]*?\benergy\b"
    rf"(?:\s*(?:\([^()\r\n]*\)|\[[^\]\r\n]*\]))?\s*[:=]\s*({_FLOAT})",
    re.IGNORECASE,
)
_TOTAL_ENERGY_RE = re.compile(rf"^\s*Total energy\s*:\s*({_FLOAT})", re.IGNORECASE)
_STEP_RE = re.compile(
    r"(?:OPTIMIZATION\s+STEP|Informations\s+at\s+step|step\s+number)\s*[:=]?\s*(\d+)",
    re.IGNORECASE,
)
_FORCE_RE = re.compile(
    rf"^\s*(?:OPT\|\s*)?Max(?:imum)?\.?\s+(?:force|gradient)\s*(?:[:=]\s*)?({_FLOAT})", re.IGNORECASE
)
_RMS_GRADIENT_RE = re.compile(
    rf"^\s*(?:OPT\|\s*)?RMS\s+gradient\s*(?:[:=]\s*)?({_FLOAT})", re.IGNORECASE
)
_SPIN_RE = re.compile(
    rf"^\s*(?:Total\s+magnetization|Integrated\s+spin\s+density|Total\s+spin\s+density)"
    rf"\s*[:=]\s*({_FLOAT})",
    re.IGNORECASE,
)
_JOB_ID_RE = re.compile(
    r"\b(?:SLURM_JOB_ID|SBATCH_JOB_ID|JOB_ID)\b\s*[:=]\s*([A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)


class _JsonRecord(dict):
    """A dict-backed record with attribute access and standard JSON support."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def to_dict(self) -> dict[str, Any]:
        return dict(self)


class Cp2kRuntimeHealthReport(_JsonRecord):
    """JSON-serializable result of a read-only runtime inspection."""


class RemediationAuditRecord(_JsonRecord):
    """JSON-serializable audit receipt for one remediation decision."""


def _finite_float(token: Any) -> float | None:
    try:
        value = float(str(token).replace("D", "E").replace("d", "e"))
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _evidence(lines: list[str], indices: list[int]) -> list[str]:
    seen: set[int] = set()
    result: list[str] = []
    for index in indices:
        if index not in seen and 0 <= index < len(lines):
            seen.add(index)
            result.append(f"{index + 1}: {lines[index].rstrip()}")
    return result


def _energy_rows(lines: list[str]) -> list[tuple[float, int]]:
    canonical: list[tuple[float, int]] = []
    fallback: list[tuple[float, int]] = []
    for index, line in enumerate(lines):
        match = _ENERGY_RE.search(line) or _TOTAL_ENERGY_RE.search(line)
        if match:
            value = _finite_float(match.group(1))
            if value is not None:
                fallback.append((value, index))
                if "ENERGY|" in line.upper():
                    canonical.append((value, index))
    return canonical or fallback


def _scf_rows(lines: list[str]) -> dict[int, list[tuple[float, int, str, float | None]]]:
    """Parse CP2K SCF rows into residual, line, solver and iteration energy."""
    grouped: dict[int, list[tuple[float, int, str, float | None]]] = {}
    geometry_step = 0
    for index, line in enumerate(lines):
        step_match = _STEP_RE.search(line)
        if step_match:
            geometry_step = int(step_match.group(1))
        prefix = re.match(r"^\s*\d+\s+", line)
        if prefix is None:
            continue
        remainder = line[prefix.end():]
        numbers = list(_FLOAT_RE.finditer(remainder))
        if len(numbers) < 4:
            continue
        method = remainder[:numbers[0].start()]
        if not re.search(r"\b(?:OT|DIIS|PULAY|BROY\w*|P_MIX|ANDERSON)\b", method, re.I):
            continue
        # CP2K SCF columns after the update-method text are Time,
        # Convergence, Total energy and Change.
        residual = _finite_float(numbers[1].group(0))
        energy = _finite_float(numbers[2].group(0))
        if re.search(r"\bOT\b", method, re.I):
            solver = "OT"
        elif re.search(r"\b(?:BROY\w*|P_MIX|ANDERSON)\b", method, re.I):
            solver = "DIAGONALIZATION"
        else:
            solver = "UNKNOWN"
        if residual is not None:
            grouped.setdefault(geometry_step, []).append((abs(residual), index, solver, energy))
    return grouped


def _monotonic_energy_descent(values: list[float]) -> bool:
    """Return true only for a finite, non-increasing sequence with a real decrease."""
    if len(values) < 2 or not all(math.isfinite(value) for value in values):
        return False
    tolerance = 1.0e-10
    return (
        all(right <= left + tolerance for left, right in zip(values, values[1:]))
        and any(right < left - tolerance for left, right in zip(values, values[1:]))
    )


def _slope(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean_x = (len(values) - 1) / 2.0
    mean_y = sum(values) / len(values)
    numerator = sum((i - mean_x) * (value - mean_y) for i, value in enumerate(values))
    denominator = sum((i - mean_x) ** 2 for i in range(len(values)))
    return numerator / denominator if denominator else 0.0


def _report(status: str, code: str | None, action: str,
            lines: list[str], indices: list[int],
            metrics: Mapping[str, Any], job_id: str | None) -> Cp2kRuntimeHealthReport:
    return Cp2kRuntimeHealthReport({
        "schema_version": "1.0.0",
        "status": status,
        "pathology_code": code,
        "recommended_action": action,
        "evidence_lines": _evidence(lines, indices),
        "metrics": dict(metrics),
        "job_id": job_id,
    })


def inspect_cp2k_runtime_health(
    output_text: str,
    *,
    expected_multiplicity: int | None = None,
    has_bs: bool = False,
    max_slosh_scf_steps: int = 300,
    job_id: str | None = None,
) -> Cp2kRuntimeHealthReport:
    """Inspect stdout for generic numerical/convergence pathologies.

    Missing or ambiguous measurements never become guessed pathology evidence.
    """
    if not isinstance(output_text, str):
        raise TypeError("output_text must be a string")
    if isinstance(expected_multiplicity, bool) or (
        expected_multiplicity is not None
        and (not isinstance(expected_multiplicity, int) or expected_multiplicity < 1)
    ):
        raise ValueError("expected_multiplicity must be a positive integer or None")
    if isinstance(max_slosh_scf_steps, bool) or not isinstance(max_slosh_scf_steps, int) or max_slosh_scf_steps < 1:
        raise ValueError("max_slosh_scf_steps must be a positive integer")
    if not isinstance(has_bs, bool):
        raise TypeError("has_bs must be a boolean")

    lines = output_text.splitlines()
    # Most report-only CP2K excerpts contain no runtime-health signals. Avoid
    # running the multi-pass watchdog heuristics on these large, metadata-light
    # snapshots; preserve terminal/healthy classification directly.
    upper_text = output_text.upper()
    runtime_markers = (
        "NAN", "INFINITY", "CHOLESKY", "ENERGY|", "TOTAL ENERGY",
        "SCF", "CHARGE", "RMS GRADIENT", "MAXIMUM FORCE", "MAX FORCE", "MAX. FORCE",
        "MAXIMUM GRADIENT", "MAX GRADIENT", "MAX. GRADIENT", "SPIN DENSITY",
        "TOTAL MAGNETIZATION", "UKS", "UNRESTRICTED KOHN-SHAM",
        "METHOD OT", "&OT", "DIIS", "PULAY", "BROY", "P_MIX", "ANDERSON",
        "SLURM_JOB_ID", "SBATCH_JOB_ID", "JOB_ID", "WALLTIME",
        "RUN TERMINATED", "EXCEEDED REQUESTED EXECUTION TIME",
    )
    if not any(marker in upper_text for marker in runtime_markers):
        terminal = [i for i, line in enumerate(lines) if "PROGRAM ENDED AT" in line.upper()]
        if terminal:
            return _report("COMPLETED", None, "NO_ACTION", lines, terminal[-1:], {}, job_id)
        return _report("HEALTHY", None, "CONTINUE_MONITORING", lines, [], {}, job_id)

    if job_id is None:
        for line in lines:
            match = _JOB_ID_RE.search(line)
            if match:
                job_id = match.group(1)
                break
    job_id = str(job_id).strip() or None if job_id is not None else None
    metrics: dict[str, Any] = {}

    numerical = [
        i for i, line in enumerate(lines)
        if re.search(r"\b(?:NaN|Infinity)\b|Cholesky\s+decompose\s+failed", line, re.I)
    ]
    if numerical:
        metrics["numerical_failure_marker_count"] = len(numerical)
        return _report(
            "FAILED_TERMINAL", "SCF_NUMERICAL_EXPLOSION", "STOP_AND_ESCALATE",
            lines, numerical[:8], metrics, job_id,
        )

    energies = _energy_rows(lines)
    if energies:
        metrics["last_energy_ha"] = energies[-1][0]
    for previous, current in zip(energies, energies[1:]):
        jump = current[0] - previous[0]
        if abs(jump) > 50.0:
            metrics["energy_jump_ha"] = jump
            return _report(
                "FAILED_TERMINAL", "SCF_NUMERICAL_EXPLOSION",
                "STOP_AND_ESCALATE", lines, [previous[1], current[1]], metrics, job_id,
            )

    charge_rows: list[tuple[float, int]] = []
    for index, line in enumerate(lines):
        match = _CHARGE_RE.search(line)
        if match:
            value = _finite_float(match.group(1))
            if value is not None:
                charge_rows.append((abs(value), index))
    if charge_rows:
        tail = charge_rows[-4:]
        values = [value for value, _ in tail]
        metrics["rspace_charge_abs_max"] = max(value for value, _ in charge_rows)
        metrics["rspace_charge_tail"] = values
        rising = (
            len(values) == 4
            and all(right > left for left, right in zip(values, values[1:]))
            and values[-1] > 0.05
        )
        single_spike = values[-1] > 0.5
        aligned = min(len(tail), len(energies))
        energy_delta = None
        energy_indices: list[int] = []
        if rising and aligned >= 2:
            # For a four-round monotonic drift, evaluate the energy rise over the
            # same aligned outer-SCF window before considering the single-spike rule.
            energy_delta = energies[-1][0] - energies[-aligned][0]
            energy_indices = [energies[-aligned][1], energies[-1][1]]
        elif single_spike and len(energies) >= 2:
            # An isolated extreme charge observation needs a rising adjacent
            # energy step; an earlier cumulative rise must not hide a latest-step fall.
            energy_delta = energies[-1][0] - energies[-2][0]
            energy_indices = [energies[-2][1], energies[-1][1]]
        metrics["rspace_energy_delta_ha"] = energy_delta
        if (rising or single_spike) and energy_delta is not None and energy_delta > 0.5:
            return _report(
                "ABORT_AND_REMEDIATE", "RSPACE_CHARGE_LEAKAGE",
                "ABORT_AND_REMEDIATE", lines,
                [i for _, i in tail] + energy_indices, metrics, job_id,
            )

    rms_gradient_rows: list[tuple[float, int]] = []
    max_gradient_rows: list[tuple[float, int]] = []
    for index, line in enumerate(lines):
        rms_match = _RMS_GRADIENT_RE.search(line)
        if rms_match:
            value = _finite_float(rms_match.group(1))
            if value is not None:
                rms_gradient_rows.append((abs(value), index))
        force_match = _FORCE_RE.search(line)
        if force_match:
            value = _finite_float(force_match.group(1))
            if value is not None:
                max_gradient_rows.append((abs(value), index))
    last_gradient_row = (
        rms_gradient_rows[-1] if rms_gradient_rows else
        max_gradient_rows[-1] if max_gradient_rows else None
    )
    if last_gradient_row is not None:
        metrics["last_gradient_ha_bohr"] = last_gradient_row[0]
        if rms_gradient_rows:
            metrics["rms_gradient_ha_bohr"] = rms_gradient_rows[-1][0]

    grouped = _scf_rows(lines)
    current_solver = "UNKNOWN"
    latest_rows: list[tuple[float, int, str, float | None]] = []
    tail_residual: float | None = None
    residual_drop_orders = 0.0
    energy_monotonic = False
    if grouped:
        latest_step = next(reversed(grouped))
        latest_rows = grouped[latest_step]
        recent = latest_rows[-50:]
        minimum = min((row[0] for row in recent), default=None)
        initial_residual = latest_rows[0][0]
        tail_residual = latest_rows[-1][0]
        current_solver = next(
            (row[2] for row in reversed(latest_rows) if row[2] != "UNKNOWN"),
            "UNKNOWN",
        )
        if initial_residual > 0 and tail_residual > 0:
            residual_drop_orders = math.log10(initial_residual / tail_residual)
        scf_energies = [row[3] for row in latest_rows if row[3] is not None]
        trend_energies = (
            scf_energies[-50:] if len(scf_energies) >= 2
            else [value for value, _ in energies[-50:]]
        )
        energy_monotonic = _monotonic_energy_descent(trend_energies)
        metrics["same_geometry_scf_steps"] = len(latest_rows)
        metrics["same_geometry_step"] = latest_step
        metrics["recent_50_min_residual"] = minimum
        metrics["tail_residual"] = tail_residual
        metrics["initial_residual"] = initial_residual
        metrics["residual_drop_orders_of_magnitude"] = residual_drop_orders
        metrics["current_solver"] = current_solver
        metrics["scf_energy_monotonic_descent"] = energy_monotonic

    if current_solver == "UNKNOWN" and re.search(
        r"(?im)^\s*(?:METHOD\s+)?OT\b|&OT\b", output_text
    ):
        current_solver = "OT"
        metrics["current_solver"] = current_solver

    outer_failure_lines = [
        i for i, line in enumerate(lines)
        if re.search(r"outer\s+SCF\s+loop\s+FAILED\s+to\s+converge", line, re.I)
    ]
    charge_tail = [value for value, _ in charge_rows[-4:]]
    no_charge_leakage = bool(charge_tail) and max(charge_tail) <= 0.05
    if outer_failure_lines and current_solver == "OT":
        gradient_is_small = last_gradient_row is not None and last_gradient_row[0] < 1.0e-4
        if gradient_is_small or (energy_monotonic and no_charge_leakage):
            metrics["outer_scf_exhausted"] = True
            metrics["no_charge_leakage_evidence"] = no_charge_leakage
            evidence = outer_failure_lines[-4:]
            if last_gradient_row is not None:
                evidence.append(last_gradient_row[1])
            if latest_rows:
                evidence.append(latest_rows[-1][1])
            return _report(
                "ABORT_AND_REMEDIATE", "OT_OUTER_SCF_EXHAUSTED",
                "ABORT_AND_REMEDIATE", lines, evidence, metrics, job_id,
            )

    ot_converging_healthily = bool(
        current_solver == "OT"
        and tail_residual is not None
        and (
            tail_residual < 1.0e-4
            or (residual_drop_orders >= 1.0 and energy_monotonic)
        )
    )
    if ot_converging_healthily:
        metrics["ot_convergence_guard"] = "HEALTHY_MONOTONIC_OT"

    if (
        latest_rows
        and not ot_converging_healthily
        and len(latest_rows) >= max_slosh_scf_steps
        and len(latest_rows[-50:]) == 50
        and min(row[0] for row in latest_rows[-50:]) > 1e-3
    ):
        return _report(
            "ABORT_AND_REMEDIATE", "SCF_CHARGE_SLOSHING",
            "ABORT_AND_REMEDIATE", lines,
            [row[1] for row in latest_rows[-50:]], metrics, job_id,
        )

    soft_timeout = [
        i for i, line in enumerate(lines)
        if "exceeded requested execution time" in line.casefold()
        or re.search(r"run\s+terminated.*(?:walltime|requested\s+execution\s+time)", line, re.I)
    ]
    if soft_timeout:
        return _report(
            "SOFT_TIMEOUT_RESUME", "SOFT_WALLTIME_TIMEOUT", "RESUME_FROM_RESTART",
            lines, soft_timeout[-4:], metrics, job_id,
        )

    force_rows: list[tuple[float, int]] = []
    force_rows_by_geometry_step: dict[int, tuple[float, int]] = {}
    unscoped_force_rows: list[tuple[float, int]] = []
    current_geometry_step: int | None = None
    has_geometry_step_markers = False
    for index, line in enumerate(lines):
        step_match = _STEP_RE.search(line)
        if step_match:
            current_geometry_step = int(step_match.group(1))
            has_geometry_step_markers = True
        match = _FORCE_RE.search(line)
        if match:
            value = _finite_float(match.group(1))
            if value is not None:
                row = (abs(value), index)
                if current_geometry_step is None:
                    unscoped_force_rows.append(row)
                else:
                    # Keep one latest force sample per distinct geometry step.
                    force_rows_by_geometry_step[current_geometry_step] = row
    if has_geometry_step_markers:
        force_rows = list(force_rows_by_geometry_step.values())
    else:
        # Some output excerpts omit optimizer step banners; retain their ordered
        # force samples as the only available step-level evidence.
        force_rows = unscoped_force_rows
    if force_rows:
        last = [value for value, _ in force_rows[-15:]]
        metrics["geo_opt_force_sample_count"] = len(force_rows)
        metrics["geo_opt_max_force_tail_ha_bohr"] = last
        if len(force_rows) >= 15 and all(value >= 0.05 for value in last) and _slope(last) >= 0.0:
            return _report(
                "WARNING", "GEO_OPT_STALL", "WARNING",
                lines, [i for _, i in force_rows[-15:]], metrics, job_id,
            )

    uks = bool(re.search(
        r"(?im)^\s*UKS\s+(?:\.TRUE\.|TRUE|T|1)\b|Unrestricted\s+Kohn[- ]Sham",
        output_text,
    ))
    signed_spin: list[tuple[float, int]] = []
    for index, line in enumerate(lines):
        match = _SPIN_RE.search(line)
        if match:
            value = _finite_float(match.group(1))
            if value is not None:
                signed_spin.append((value, index))
    if signed_spin:
        observed, index = signed_spin[-1]
        converged = any(
            "SCF run converged" in line or "outer SCF loop converged" in line
            for line in lines
        )
        metrics["observed_spin_density"] = observed
        metrics["uks_detected"] = uks or has_bs
        metrics["scf_converged"] = converged
        if expected_multiplicity is not None:
            metrics["expected_spin_density"] = float(expected_multiplicity - 1)
        collapsed = bool(
            (uks or has_bs) and has_bs and abs(observed) < 0.5
        )
        if (uks or has_bs) and expected_multiplicity is not None and expected_multiplicity > 1:
            collapsed = collapsed or abs(abs(observed) - (expected_multiplicity - 1)) > 0.5
        if collapsed and converged:
            return _report(
                "WARNING", "SPIN_COLLAPSE_WARNING", "WARNING",
                lines, [index], metrics, job_id,
            )

    if any("PROGRAM ENDED AT" in line.upper() for line in lines):
        terminal = [i for i, line in enumerate(lines) if "PROGRAM ENDED AT" in line.upper()]
        return _report("COMPLETED", None, "NO_ACTION", lines, terminal[-1:], metrics, job_id)

    converged = [
        i for i, line in enumerate(lines)
        if "SCF run converged" in line or "outer SCF loop converged" in line
    ]
    return _report(
        "HEALTHY", None, "CONTINUE_MONITORING",
        lines, converged[-3:], metrics, job_id,
    )


_RSPACE_LADDER = (
    {"solver": "OT", "preconditioner": "FULL_SINGLE_INVERSE",
     "energy_gap": 0.05, "linesearch": "3PNT", "outer_scf_max_scf": 40},
    {"solver": "DIAGONALIZATION", "smear_temperature_k": 300,
     "broyden_alpha": 0.1, "broyden_beta": 1.5, "nbroyden": 8},
)
_SLOSH_LADDER = (
    {"solver": "DIAGONALIZATION", "broyden_alpha": 0.1,
     "broyden_beta": 1.5, "nbroyden": 8, "smear_temperature_k": 600,
     "added_mos": 150, "max_scf": 300},
    {"solver": "DIAGONALIZATION", "broyden_alpha": 0.05,
     "broyden_beta": 1.5, "nbroyden": 8, "smear_temperature_k": 1000,
     "added_mos": 200},
)
_OT_OUTER_SCF_LADDER = (
    {"solver": "OT", "outer_scf_max_scf": 50},
    {"solver": "OT", "outer_scf_max_scf": 80,
     "linesearch": "3PNT", "energy_gap": 0.05},
)


def _counter(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _value(report: Any, key: str, default: Any = None) -> Any:
    return report.get(key, default) if isinstance(report, Mapping) else getattr(report, key, default)


def plan_cp2k_remediation(
    health_report: Cp2kRuntimeHealthReport | Mapping[str, Any],
    current_policy: Mapping[str, Any] | None,
    *,
    attempt_index: int = 0,
    max_auto_remediations: int = 2,
) -> dict[str, Any]:
    """Return a deterministic remediation decision and JSON-serializable audit record."""
    attempt_index = _counter(attempt_index, "attempt_index")
    max_auto_remediations = _counter(max_auto_remediations, "max_auto_remediations")
    if max_auto_remediations > 2:
        raise ValueError("max_auto_remediations cannot exceed the hard cap of 2")
    if not isinstance(health_report, Mapping):
        raise TypeError("health_report must be a mapping or Cp2kRuntimeHealthReport")
    if current_policy is not None and not isinstance(current_policy, Mapping):
        raise TypeError("current_policy must be a mapping or None")

    code = _value(health_report, "pathology_code")
    evidence = list(_value(health_report, "evidence_lines", []) or [])
    job_id = _value(health_report, "job_id")
    current = dict(current_policy or {})
    diff: dict[str, Any] = {}
    previous: dict[str, Any] = {}
    consumes = False
    restart_directive: dict[str, Any] | None = None

    if attempt_index >= max_auto_remediations:
        decision, reason = "STOP_AND_ESCALATE", "MAX_AUTO_REMEDIATIONS_REACHED"
    elif code == "RSPACE_CHARGE_LEAKAGE":
        if attempt_index >= len(_RSPACE_LADDER):
            decision, reason = "STOP_AND_ESCALATE", "NO_REMAINING_REMEDIATION_LEVEL"
        else:
            decision, reason = "APPLY_RUNTIME_POLICY_OVERRIDE", "RSPACE_LEAKAGE_ESCALATION"
            diff = dict(_RSPACE_LADDER[attempt_index])
            consumes = True
    elif code == "SCF_CHARGE_SLOSHING":
        if attempt_index >= len(_SLOSH_LADDER):
            decision, reason = "STOP_AND_ESCALATE", "NO_REMAINING_REMEDIATION_LEVEL"
        else:
            decision, reason = "APPLY_RUNTIME_POLICY_OVERRIDE", "SCF_SLOSHING_ESCALATION"
            diff = dict(_SLOSH_LADDER[attempt_index])
            consumes = True
    elif code == "OT_OUTER_SCF_EXHAUSTED":
        if attempt_index >= len(_OT_OUTER_SCF_LADDER):
            decision, reason = "STOP_AND_ESCALATE", "NO_REMAINING_REMEDIATION_LEVEL"
        else:
            decision, reason = "APPLY_RUNTIME_POLICY_OVERRIDE", "OT_OUTER_SCF_EXHAUSTION_ESCALATION"
            diff = dict(_OT_OUTER_SCF_LADDER[attempt_index])
            restart_directive = {
                "preferred_artifact_role": "wfn",
                "prefer_existing_wfn": True,
                "binding_validation": ["sha256", "parent_run_id"],
                "fallback": "require_explicit_restart_strategy_when_no_valid_lineage_bound_wfn_exists",
            }
            consumes = True
    elif code == "SOFT_WALLTIME_TIMEOUT":
        decision, reason = "RESUME_FROM_RESTART", "SOFT_WALLTIME_RESTART_RESUME"
    elif code == "SCF_NUMERICAL_EXPLOSION":
        decision, reason = "STOP_AND_ESCALATE", "NO_SAFE_GENERIC_NUMERICAL_RETRY"
    elif code in {"GEO_OPT_STALL", "SPIN_COLLAPSE_WARNING"}:
        decision, reason = "WARNING_ONLY", "OPERATOR_REVIEW_REQUIRED"
    elif code is None:
        decision, reason = "CONTINUE_MONITORING", "NO_PATHOLOGY_DETECTED"
    else:
        decision, reason = "STOP_AND_ESCALATE", "UNKNOWN_PATHOLOGY_FAIL_CLOSED"

    for key, target in diff.items():
        if key in current:
            previous[key] = current[key]
    audit = RemediationAuditRecord({
        "job_id": job_id,
        "pathology_code": code,
        "evidence_lines": evidence,
        "attempt_index": attempt_index,
        "parameter_diff": dict(diff),
        "previous_values": previous,
        "decision": decision,
        "reason": reason,
        "consumes_retry_budget": consumes,
        "restart_directive": restart_directive,
    })
    return {
        "decision": decision,
        "reason": reason,
        "attempt_index": attempt_index,
        "max_auto_remediations": max_auto_remediations,
        "consumes_retry_budget": consumes,
        "parameter_diff": diff,
        "restart_directive": restart_directive,
        "audit_record": audit,
    }


__all__ = [
    "Cp2kRuntimeHealthReport", "RemediationAuditRecord",
    "inspect_cp2k_runtime_health", "plan_cp2k_remediation",
]
