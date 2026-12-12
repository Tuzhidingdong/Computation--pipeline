"""ORCA 5/6 output parser for the universal calculation-reporting contracts."""
from __future__ import annotations

import re
from typing import Any

from .orca_runtime_watchdog import inspect_orca_runtime_health
from .reporting import (
    CalculationReport,
    MetricValue,
    OptimizationSection,
    PhysicsCoreSection,
    ReportEnvelope,
    StaticSinglePointSection,
    VibrationalSection,
)

_FLOAT = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][-+]?\d+)?"
_VERSION_RE = re.compile(r"(?i)(?:Program\s+Version|ORCA\s+VERSION|Version)\s*[:=]?\s*(\d+\.\d+\.\d+)")
_ENERGY_RE = re.compile(rf"(?i)^\s*FINAL\s+SINGLE\s+POINT\s+ENERGY\s+({_FLOAT})\b")
_SCF_OK_RE = re.compile(r"(?i)(?:SCF\s+CONVERGED(?:\s+AFTER\b|\b)|THE\s+SCF\s+CONVERGED)")
_OPT_OK_RE = re.compile(r"(?i)(?:THE\s+OPTIMIZATION\s+HAS\s+CONVERGED|GEOMETRY\s+OPTIMIZATION\s+CONVERGED|OPTIMIZATION\s+CONVERGED)")
_FREQ_RE = re.compile(rf"(?i)^\s*\d+\s*:\s*({_FLOAT})\s*cm(?:\*\*|\^)?-1\b")
_ZPE_RE = re.compile(rf"(?i)^\s*zero\s+point\s+energy\b[^\r\n]*?({_FLOAT})\s*(?:Eh|a\.u\.|hartree)?\b")
_ENTHALPY_RE = re.compile(rf"(?i)^\s*(?:total\s+enthalpy|final\s+enthalpy|enthalpy)\b[^\r\n]*?({_FLOAT})\s*(?:Eh|a\.u\.|hartree)?\b")
_GIBBS_RE = re.compile(rf"(?i)^\s*(?:final\s+gibbs\s+free\s+energy|gibbs\s+free\s+energy|final\s+free\s+energy)\b[^\r\n]*?({_FLOAT})\s*(?:Eh|a\.u\.|hartree)?\b")


def _number(token: str) -> float | None:
    try:
        value = float(token.replace("D", "E").replace("d", "e"))
    except (TypeError, ValueError, OverflowError):
        return None
    return value if value == value and abs(value) != float("inf") else None


def _last_metric(lines: list[str], pattern: re.Pattern[str], *, unit: str = "hartree") -> MetricValue:
    found = None
    for index, line in enumerate(lines):
        match = pattern.search(line)
        if match:
            value = _number(match.group(1))
            if value is not None:
                found = MetricValue.measured(value, unit, source_line=index + 1)
    return found or MetricValue.not_printed("No matching ORCA measurement was printed.")


def _route_operation(route_lines: list[str]) -> str:
    """Classify only task keywords found on ORCA ! route lines."""
    route = " ".join(route_lines).upper()
    if re.search(r"\b(?:FREQ|NUMFREQ|ANFREQ)\b", route):
        return "orca.freq"
    if re.search(r"\b(?:OPT|COPT|OPTTS)\b", route):
        return "orca.opt"
    return "orca.sp"


def _echoed_input_route_lines(output_text: str) -> list[str]:
    """Return ! route lines from the ORCA INPUT FILE echo block only."""
    lines = output_text.splitlines()
    for index, line in enumerate(lines):
        if not re.fullmatch(r"\s*INPUT FILE\s*", line, flags=re.IGNORECASE):
            continue

        route_lines: list[str] = []
        echo_started = False
        for candidate in lines[index + 1:]:
            echo = re.match(r"^\s*\|\s*\d+\s*>\s?(.*)$", candidate)
            if echo:
                echo_started = True
                route = re.match(r"^\s*!\s*(\S.*)$", echo.group(1))
                if route:
                    route_lines.append(route.group(1).strip())
                continue

            # ORCA separates the heading from its numbered input echo with
            # blank or dashed lines. Once the echo starts, its first non-echo
            # line closes the block.
            stripped = candidate.strip()
            if not echo_started and (not stripped or re.fullmatch(r"[-=]+", stripped)):
                continue
            if echo_started:
                break
            break

        if route_lines:
            return route_lines
    return []


_OPT_EXECUTION_TITLE_RE = re.compile(
    r"(?i)^\s*(?:GEOMETRY\s+OPTIMIZATION\s+CYCLE\b|"
    r"ORCA\s+GEOMETRY\s+RELAXATION\s+STEP\b)"
)
_FREQ_EXECUTION_TITLE_RE = re.compile(
    r"(?i)^\s*(?:VIBRATIONAL\s+FREQUENCIES\b|"
    r"ORCA\s+NUMERICAL\s+FREQUENCIES\b)"
)


def _operation(output_text: str, input_text: str, explicit: str | None) -> str:
    # Priority 1: a recognized caller-supplied operation is authoritative.
    if explicit:
        token = str(explicit).strip().casefold()
        if token in {"orca.sp", "orca.opt", "orca.freq"}:
            return token

    # Priority 2: when an input deck is supplied, its ! route lines are the
    # only task evidence. Never let a citation banner in output override it.
    if input_text.strip():
        route_lines = [
            match.group(1).strip()
            for line in input_text.splitlines()
            if (match := re.match(r"^\s*!\s*(\S.*)$", line))
        ]
        return _route_operation(route_lines) if route_lines else "orca.sp"

    # Priority 3: without a supplied deck, first inspect ORCA's own numbered
    # INPUT FILE echo. If that is absent, use narrowly anchored execution
    # section titles rather than broad keyword scans over the output banner.
    echoed_routes = _echoed_input_route_lines(output_text)
    if echoed_routes:
        return _route_operation(echoed_routes)

    if any(_FREQ_EXECUTION_TITLE_RE.match(line) for line in output_text.splitlines()):
        return "orca.freq"
    if any(_OPT_EXECUTION_TITLE_RE.match(line) for line in output_text.splitlines()):
        return "orca.opt"
    return "orca.sp"


def _frequencies(lines: list[str]) -> list[MetricValue]:
    values: list[MetricValue] = []
    in_block = False
    for index, line in enumerate(lines):
        if re.search(r"(?i)VIBRATIONAL\s+FREQUENCIES", line):
            in_block = True
            continue
        if in_block and re.search(r"(?i)NORMAL\s+MODES|THERMOCHEMISTRY|IR\s+SPECTRUM", line):
            if re.search(r"(?i)THERMOCHEMISTRY", line):
                in_block = False
            elif re.search(r"(?i)NORMAL\s+MODES|IR\s+SPECTRUM", line):
                in_block = False
            continue
        if in_block:
            match = _FREQ_RE.search(line)
            if match:
                value = _number(match.group(1))
                if value is not None:
                    values.append(MetricValue.measured(value, "cm^-1", source_line=index + 1))
    return values


class OrcaParser:
    """Deterministic ORCA output parser; version reporting is evidence-only."""

    engine_id = "ORCA"

    def parse(
        self,
        output_text: str,
        input_text: str = "",
        *,
        engine_name: str = "ORCA",
        envelope: ReportEnvelope | None = None,
        source_log_path: str | None = None,
        source_input_path: str | None = None,
        operation: str | None = None,
        job_id: str | None = None,
        **_kwargs: Any,
    ) -> CalculationReport:
        if str(engine_name).strip().upper() != "ORCA":
            raise ValueError("OrcaParser only accepts engine_name='ORCA'")
        if not isinstance(output_text, str) or not isinstance(input_text, str):
            raise TypeError("ORCA output_text and input_text must be strings")
        lines = output_text.splitlines()
        task = _operation(output_text, input_text, operation)
        version_match = None
        for line in lines:
            version_match = _VERSION_RE.search(line)
            if version_match:
                break
        version = version_match.group(1) if version_match else None
        normal = any("ORCA TERMINATED NORMALLY" in line.upper() for line in lines)
        watchdog = inspect_orca_runtime_health(output_text, job_id=job_id)
        scf_failed = watchdog.get("pathology_code") == "ORCA_SCF_NOT_CONVERGED"
        scf_converged = any(_SCF_OK_RE.search(line) for line in lines) and not scf_failed
        opt_converged = any(_OPT_OK_RE.search(line) for line in lines)
        energy = _last_metric(lines, _ENERGY_RE)
        physics = PhysicsCoreSection(total_energy=energy)
        physics.geometry_health["orca_version"] = version
        physics.geometry_health["version_dialect"] = (
            "orca_5" if version and version.startswith("5.") else
            "orca_6" if version and version.startswith("6.") else None
        )
        physics.geometry_health["scf_converged"] = scf_converged
        sections: list[Any] = []
        if task == "orca.opt":
            sections.append(OptimizationSection(
                task_types=["OPT"],
                converged=bool(opt_converged),
            ))
        elif task == "orca.freq":
            frequencies = _frequencies(lines)
            numeric = [float(item.value) for item in frequencies]
            imaginary = [item for item in frequencies if float(item.value) < 0]
            vibrational = VibrationalSection(
                task_types=["FREQ"],
                imaginary_frequency_count=MetricValue.measured(len(imaginary)),
                imaginary_frequencies=MetricValue.measured(
                    [float(item.value) for item in imaginary], "cm^-1"
                ) if imaginary else MetricValue.measured([], "cm^-1"),
                minimum_real_frequency=MetricValue.measured(
                    min((value for value in numeric if value >= 0), default=0.0), "cm^-1"
                ) if any(value >= 0 for value in numeric) else MetricValue.not_printed(),
                zpe=_last_metric(lines, _ZPE_RE),
                # These are absolute thermochemistry values, not correction terms.
                enthalpy=_last_metric(lines, _ENTHALPY_RE),
                gibbs_free_energy=_last_metric(lines, _GIBBS_RE),
            )
            sections.append(vibrational)
        else:
            sections.append(StaticSinglePointSection(task_types=["SP"]))

        completion = bool(normal)
        terminal_failure = watchdog.get("status") == "FAILED_TERMINAL"
        converged = completion and scf_converged and not terminal_failure
        if task == "orca.opt":
            converged = converged and opt_converged
        if watchdog.get("status") == "FAILED_TERMINAL":
            status = "FAILED"
        elif converged:
            status = "COMPLETED_CONVERGED"
        elif completion:
            status = "COMPLETED_NOT_CONVERGED"
        else:
            status = "INCOMPLETE"
        report = CalculationReport(
            envelope=envelope or ReportEnvelope(),
            physics_core=physics,
            sections=sections,
            completion_marker_seen=completion,
            converged=converged,
            status=status,
            source_engine="ORCA",
            source_log_path=source_log_path,
            source_input_path=source_input_path,
        )
        report.envelope.watchdog_status = str(watchdog.get("status") or "UNKNOWN")
        if watchdog.get("pathology_code"):
            report.add_alert(
                str(watchdog["pathology_code"]),
                "HIGH",
                f"ORCA runtime watchdog detected {watchdog['pathology_code']}.",
                priority=10,
            )
        if version is None:
            report.add_alert(
                "ORCA_VERSION_NOT_REPORTED", "LOW",
                "ORCA output did not contain a recognizable program version line.",
                priority=80,
            )
        if watchdog.get("status") == "FAILED_TERMINAL":
            report.envelope.gating_status = "BLOCKED"
            report.envelope.current_action = "BLOCK_DOWNSTREAM_AND_INSPECT"
        elif not completion:
            report.envelope.gating_status = "PENDING"
            report.envelope.current_action = "CONTINUE_MONITORING"
        elif converged:
            report.envelope.gating_status = "PASS_WITH_WARNINGS" if report.alerts else "PASS"
            report.envelope.current_action = "REVIEW_AND_ARCHIVE"
        else:
            report.envelope.gating_status = "BLOCKED"
            report.envelope.current_action = "BLOCK_DOWNSTREAM_AND_INSPECT"
        return report


def parse_orca_report(
    output_text: str,
    input_text: str = "",
    **kwargs: Any,
) -> CalculationReport:
    return OrcaParser().parse(output_text, input_text, **kwargs)


__all__ = ["OrcaParser", "parse_orca_report"]
