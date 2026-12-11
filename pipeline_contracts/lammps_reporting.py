"""Deterministic parser for LAMMPS log output and thermodynamic records."""
from __future__ import annotations

import math
import re
import statistics
from typing import Any

from .reporting import (
    CalculationReport,
    MetricValue,
    MolecularDynamicsSection,
    PhysicsCoreSection,
    ReportAlert,
    ReportEnvelope,
)


_FLOAT = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][-+]?\d+)?"
_FLOAT_FULL = re.compile(rf"^{_FLOAT}$")
_VERSION_RE = re.compile(r"(?i)\bLAMMPS\s*\(\s*(\d{1,2}\s+[A-Za-z]{3}\s+20\d{2})")
_WALL_RE = re.compile(r"(?i)^\s*Total\s+wall\s+time\s*:")
_ERROR_RE = re.compile(r"(?i)^\s*ERROR\s*:")
_LOST_RE = re.compile(r"(?i)\bLost\s+atoms\b")
_OPERATION_RE = re.compile(r"(?im)^\s*#\s*pipeline\s+operation\s*:\s*(lammps\.(?:minimize|nvt|npt))\b")
_UNITS_RE = re.compile(r"(?im)^\s*units\s+(metal|real)\b")
_THERMO_COLUMNS = ("Step", "Temp", "PotEng", "TotEng", "Press", "Vol")
_KEY_MAP = {
    "Step": "step",
    "Temp": "temp",
    "PotEng": "poteng",
    "TotEng": "toteng",
    "Press": "press",
    "Vol": "vol",
}


def _number(token: str) -> float | int | None:
    try:
        value = float(token.replace("D", "E").replace("d", "e"))
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(value):
        return None
    if value.is_integer() and abs(value) < 2**53:
        return int(value)
    return value


def _parse_thermo(lines: list[str]) -> tuple[list[dict[str, Any]], list[tuple[int, str]]]:
    rows: list[dict[str, Any]] = []
    headers: list[tuple[int, str]] = []
    columns: list[str] | None = None
    for line_number, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        tokens = stripped.split()
        normalized_tokens = ["Vol" if token == "Volume" else token for token in tokens]
        if "Step" in normalized_tokens and all(name in normalized_tokens for name in _THERMO_COLUMNS):
            columns = normalized_tokens
            headers.append((line_number, " ".join(tokens)))
            continue
        if columns is None or len(tokens) != len(columns):
            continue
        if not all(_FLOAT_FULL.fullmatch(token) for token in tokens):
            continue
        parsed = [_number(token) for token in tokens]
        if any(value is None for value in parsed):
            continue
        record: dict[str, Any] = {
            _KEY_MAP[key]: value
            for key, value in zip(columns, parsed)
            if key in _KEY_MAP
        }
        record["source_line"] = line_number
        if all(name in record for name in _KEY_MAP.values()):
            rows.append(record)
    return rows, headers


def parse_lammps_report(
    output_text: str,
    input_text: str = "",
    *,
    envelope: ReportEnvelope | None = None,
    source_log_path: str | None = None,
    source_input_path: str | None = None,
    **_kwargs: Any,
) -> CalculationReport:
    """Parse LAMMPS version, thermo history, normal footer and fatal diagnostics."""
    if not isinstance(output_text, str):
        raise TypeError("LAMMPS output_text must be a string")
    lines = output_text.splitlines()
    version_match = next((_VERSION_RE.search(line) for line in lines if _VERSION_RE.search(line)), None)
    engine_version = re.sub(r"\s+", " ", version_match.group(1)).strip() if version_match else None
    thermo_rows, headers = _parse_thermo(lines)
    normal_end_line = next(
        (index for index, line in enumerate(lines, start=1) if _WALL_RE.search(line)),
        None,
    )
    lost_lines = [
        (index, line.strip())
        for index, line in enumerate(lines, start=1)
        if _LOST_RE.search(line)
    ]
    error_lines = [
        (index, line.strip())
        for index, line in enumerate(lines, start=1)
        if _ERROR_RE.search(line)
    ]

    operation_match = _OPERATION_RE.search(input_text or "")
    operation = operation_match.group(1).lower() if operation_match else None
    units_match = _UNITS_RE.search(input_text or "")
    units = units_match.group(1).lower() if units_match else None
    energy_unit = "eV" if units == "metal" else "kcal/mol" if units == "real" else None
    pressure_unit = "bar" if units == "metal" else "atm" if units == "real" else None

    temperatures = [float(row["temp"]) for row in thermo_rows]
    pressures = [float(row["press"]) for row in thermo_rows]
    final_energy = thermo_rows[-1]["toteng"] if thermo_rows else None
    sections: list[MolecularDynamicsSection] = []
    if operation or thermo_rows:
        section = MolecularDynamicsSection(
            task_types=[operation.upper().replace("LAMMPS.", "") if operation else "LAMMPS_MD"],
            ensemble=MetricValue.measured(operation.rsplit(".", 1)[-1].upper()) if operation else MetricValue.not_printed(),
            mean_temperature=(
                MetricValue.measured(statistics.fmean(temperatures), "K")
                if temperatures else MetricValue.not_printed()
            ),
            temperature_fluctuation=(
                MetricValue.measured(max(temperatures) - min(temperatures), "K")
                if len(temperatures) >= 2 else MetricValue.not_printed("At least two thermo rows are required.")
            ),
            mean_pressure=(
                MetricValue.measured(statistics.fmean(pressures), pressure_unit)
                if pressures else MetricValue.not_printed()
            ),
            pressure_fluctuation=(
                MetricValue.measured(max(pressures) - min(pressures), pressure_unit)
                if len(pressures) >= 2 else MetricValue.not_printed("At least two thermo rows are required.")
            ),
            thermo_series=thermo_rows,
        )
        if len(thermo_rows) >= 2:
            step_delta = float(thermo_rows[-1]["step"]) - float(thermo_rows[0]["step"])
            section.simulated_duration = MetricValue.measured(step_delta, "LAMMPS steps")
        else:
            section.simulated_duration = MetricValue.not_printed("At least two thermo rows are required.")
        sections.append(section)

    physics = PhysicsCoreSection(
        total_energy=(
            MetricValue.measured(final_energy, energy_unit, source_step=int(thermo_rows[-1]["step"]))
            if final_energy is not None else MetricValue.not_printed("LAMMPS TotEng was not printed.")
        )
    )
    normal_end = normal_end_line is not None
    failed = bool(lost_lines or error_lines)
    status = "FAILED" if failed else "COMPLETED" if normal_end else "INCOMPLETE"
    report_envelope = envelope or ReportEnvelope()
    report_envelope.gating_status = "BLOCKED" if failed else "PASS" if normal_end else "PENDING"
    report_envelope.current_action = "STOP" if failed else "REVIEW" if normal_end else "MONITOR"
    report_envelope.watchdog_status = "FAILED" if failed else "COMPLETED" if normal_end else "RUNNING_OR_INCOMPLETE"

    report = CalculationReport(
        envelope=report_envelope,
        physics_core=physics,
        sections=sections,
        completion_marker_seen=normal_end,
        converged=False,
        status=status,
        source_engine="LAMMPS",
        engine_version=engine_version,
        source_log_path=source_log_path,
        source_input_path=source_input_path,
    )
    if not engine_version:
        report.add_alert(
            "LAMMPS_VERSION_HEADER_MISSING", "MEDIUM",
            "The log does not contain a recognizable LAMMPS version header.",
            priority=35,
        )
    if not headers and not thermo_rows:
        report.add_alert(
            "LAMMPS_THERMO_TABLE_MISSING", "MEDIUM",
            "No complete Step/Temp/PotEng/TotEng/Press/Vol thermo table was found.",
            priority=30,
        )
    if not normal_end:
        report.add_alert(
            "LAMMPS_NORMAL_TERMINATION_MISSING", "MEDIUM",
            "The log does not contain the 'Total wall time' normal termination footer.",
            priority=25,
        )
    for line_number, message in lost_lines:
        report.add_alert(
            "LAMMPS_LOST_ATOMS", "HIGH",
            "LAMMPS reported lost atoms: " + message,
            source_line=line_number,
            priority=5,
        )
    for line_number, message in error_lines:
        report.add_alert(
            "LAMMPS_ERROR", "CRITICAL",
            "LAMMPS reported an ERROR: " + message,
            source_line=line_number,
            priority=1,
        )
    return report


class LammpsParser:
    engine_id = "LAMMPS"

    def parse(
        self,
        output_text: str,
        input_text: str = "",
        *,
        engine_name: str = "LAMMPS",
        envelope: ReportEnvelope | None = None,
        source_log_path: str | None = None,
        source_input_path: str | None = None,
        **kwargs: Any,
    ) -> CalculationReport:
        if str(engine_name).strip().upper() != self.engine_id:
            raise ValueError("LammpsParser only accepts engine_name='LAMMPS'")
        return parse_lammps_report(
            output_text,
            input_text,
            envelope=envelope,
            source_log_path=source_log_path,
            source_input_path=source_input_path,
            **kwargs,
        )


__all__ = ["LammpsParser", "parse_lammps_report"]
