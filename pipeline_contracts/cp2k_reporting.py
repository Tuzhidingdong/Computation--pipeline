"""CP2K log/deck adapter for the Universal Calculation Reporting Framework."""
from __future__ import annotations

from dataclasses import replace
import re
import statistics
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

from .cp2k_runtime_watchdog import inspect_cp2k_runtime_health
from .reporting import (
    CalculationReport, EnhancedSamplingSection, MetricValue, MolecularDynamicsSection,
    MultiReplicaBatchSection, OptimizationSection, PhysicsCoreSection,
    ReportEnvelope, SpectroscopyResponseSection, StaticSinglePointSection,
    TransitionStateSection, VibrationalSection,
)


_FLOAT = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][-+]?\d+)?"
_FLOAT_RE = re.compile(_FLOAT)
_TASK_TOKEN_RE = re.compile(r"[A-Z][A-Z0-9_]*", re.I)
_OPTIMIZER_DONE_RE = re.compile(r"(?i)(?:GEOMETRY OPTIMIZATION COMPLETED|CELL OPTIMIZATION COMPLETED|OPTIMIZATION CONVERGED)")
_SCF_DONE_RE = re.compile(r"(?i)(?:SCF run converged|outer SCF loop converged)")
_SCF_FAILED_RE = re.compile(r"(?i)(?:SCF run NOT converged|SCF run failed|outer SCF loop FAILED to converge)")
_RUN_TYPE_RE = re.compile(r"(?im)^\s*RUN_TYPE\s+([A-Z_]+)")
_STEP_RE = re.compile(r"(?i)(?:OPTIMIZATION\s+STEP|Informations\s+at\s+step|step\s+number)\s*[:=]?\s*(\d+)")
_ENERGY_RE = re.compile(
    rf"^\s*ENERGY\|\s*Total\s+FORCE_EVAL\b[^\r\n]*?\benergy\b"
    rf"(?:\s*(?:\([^()\r\n]*\)|\[[^\]\r\n]*\]))?\s*[:=]\s*({_FLOAT})",
    re.I,
)
_TOTAL_ENERGY_RE = re.compile(rf"^\s*Total energy\s*:\s*({_FLOAT})", re.I)
_DISPERSION_RE = re.compile(rf"^\s*(?:DISPERSION\|\s*)?(?:dispersion(?:\s+correction)?\s+energy|vdw\s+energy|d3\s+energy)\s*(?:\[[^\]\r\n]*\])?\s*[:=]\s*({_FLOAT})", re.I)
_SCF_RESIDUAL_RE = re.compile(rf"\bSCF\b[^\r\n]*?\b(?:residual|RMS error)\b\s*[:=]\s*({_FLOAT})", re.I)
_OUTER_SCF_RESIDUAL_RE = re.compile(rf"\bouter\s+SCF\b[^\r\n]*?\b(?:Convergence|rms\s+gradient)\b\s*[:=]\s*({_FLOAT})", re.I)
_FORCE_RE = re.compile(rf"(?:Max(?:imum)?\.?\s+(?:force|gradient)|MAXIMUM FORCE)\s*[:=]\s*({_FLOAT})", re.I)
_DISPLACEMENT_RE = re.compile(rf"(?:Max(?:imum)?\.?\s+(?:displacement|step)(?:\s+size)?)\s*[:=]\s*({_FLOAT})", re.I)
_MAX_GRADIENT_RE = re.compile(rf"^\s*(?:OPT\|\s*)?Max(?:imum)?\.?\s+gradient\s*(?:[:=]\s*)?({_FLOAT})", re.I)
_MAX_STEP_RE = re.compile(rf"^\s*(?:OPT\|\s*)?Max(?:imum)?\.?\s+step\s+size\s*(?:[:=]\s*)?({_FLOAT})", re.I)
_RMS_STEP_RE = re.compile(rf"^\s*(?:OPT\|\s*)?RMS\s+step\s+size\s*(?:[:=]\s*)?({_FLOAT})", re.I)
_RMS_GRADIENT_RE = re.compile(rf"^\s*(?:OPT\|\s*)?RMS\s+gradient\s*(?:[:=]\s*)?({_FLOAT})", re.I)
_OPT_DISPLACEMENT_RE = re.compile(rf"^\s*Max(?:imum)?\.?\s+displacement\s*[:=]\s*({_FLOAT})", re.I)
_SPIN_RE = re.compile(rf"^\s*(?:Integrated absolute spin density|Integrated spin density|Total magnetization|Total spin density|Spin density)\s*[:=]\s*({_FLOAT})", re.I)
_S2_RE = re.compile(rf"(?:<\s*S\s*\^?\s*2\s*>|S\s*\^?\s*2|⟨S²⟩)\s*[:=]\s*({_FLOAT})", re.I)
_S2_IDEAL_ACTUAL_RE = re.compile(rf"Ideal\s+and\s+(?:Self\s+consistent|single\s+determinant)\s+S\s*\*\*\s*2\s*:\s*({_FLOAT})\s+({_FLOAT})", re.I)
_WARNING_SUMMARY_RE = re.compile(r"(?im)^\s*The number of warnings for this run is\s*:\s*(\d+)\s*$")
_WARNING_BLOCK_RE = re.compile(r"(?i)(?:\*{3}\s*WARNING|DBCSR[^\n]*WARNING|WARNING[^\n]*DBCSR)")
_TEMPERATURE_RE = re.compile(rf"(?:temperature|temp(?:erature)?)\s*(?:\[K\])?\s*[:=]\s*({_FLOAT})", re.I)
_PRESSURE_RE = re.compile(rf"pressure\s*(?:\[([^]]+)\])?\s*[:=]\s*({_FLOAT})", re.I)
_PRESSURE_VALUE_RE = re.compile(rf"pressure\s*(?:\[[^]]+\])?\s*[:=]\s*({_FLOAT})", re.I)
_FREQUENCY_RE = re.compile(r"(?:VIB\|\s*)?(?:frequency|freq)\s*(?:\([^)]*\)|\[[^\]\r\n]+\])?\s*(?::|=)?\s*([^\r\n]*)$", re.I)
_CV_RE = re.compile(rf"(?:COLVAR|CV(?:\s+\d+)?)\s*[|:=]\s*({_FLOAT})", re.I)
_IMAGE_ENERGY_RE = re.compile(rf"(?:image|replica)\s*#?\s*(\d+)[^\r\n]*?(?:energy|E)\s*[:=]\s*({_FLOAT})", re.I)
_MD_CONSERVED_RE = re.compile(rf"^\s*(?:MD\|\s*)?(?:total energy|conserved quantity)\s*(?:\[[^]]+\])?\s*[:=]\s*({_FLOAT})", re.I)
_TIME_STEP_RE = re.compile(rf"(?:TIMESTEP|TIME_STEP|dt)\s+({_FLOAT})", re.I)
_NSTEPS_RE = re.compile(r"(?im)^\s*(?:STEPS|NSTEPS)\s+(\d+)")


def _number(token: str) -> float | None:
    try:
        value = float(token.replace("D", "E").replace("d", "e"))
    except (TypeError, ValueError, OverflowError):
        return None
    return value if value == value and abs(value) != float("inf") else None


def _has_terminal_marker(lines: Sequence[str]) -> bool:
    """Recognize CP2K's footer without regex backtracking over decoration rows."""
    return any("PROGRAM ENDED AT" in line.upper() for line in lines)


def _optimizer_completed(lines: Sequence[str]) -> bool:
    """Return whether an optimizer completion marker follows the last step record."""
    last_step = -1
    last_completion = -1
    for index, line in enumerate(lines):
        if _STEP_RE.search(line):
            last_step = index
        if _OPTIMIZER_DONE_RE.search(line):
            last_completion = index
    return last_completion >= 0 and last_completion > last_step


def _named_block_contents(text: str, name: str) -> str | None:
    """Extract a CP2K section with a linear, line-by-line nesting scan."""
    collecting = False
    depth = 0
    contents: list[str] = []
    directive = re.compile(r"^\s*&([A-Z_][A-Z0-9_]*)\b", re.I)
    for line in text.splitlines():
        match = directive.match(line)
        if not collecting:
            if match and match.group(1).upper() == name.upper():
                collecting = True
                depth = 1
            continue
        if match:
            keyword = match.group(1).upper()
            if keyword == "END":
                depth -= 1
                if depth == 0:
                    return "\n".join(contents)
            else:
                depth += 1
        contents.append(line)
    return "\n".join(contents) if collecting else None


def _last_match(lines: Sequence[str], pattern: re.Pattern[str], unit: str | None = None) -> MetricValue:
    found = None
    for index, line in enumerate(lines):
        match = pattern.search(line)
        if match:
            value = _number(match.group(1))
            if value is not None:
                found = MetricValue.measured(value, unit, source_line=index + 1)
    return found or MetricValue.not_printed("No matching measurement line in the CP2K output.")




def _last_scf_residual(lines: Sequence[str]) -> MetricValue:
    """Return an electron-SCF residual, never a wall-time or geometry gradient."""
    candidates: list[tuple[int, float]] = []
    for index, line in enumerate(lines):
        outer = _OUTER_SCF_RESIDUAL_RE.search(line)
        explicit = _SCF_RESIDUAL_RE.search(line)
        if outer or explicit:
            match = outer or explicit
            value = _number(match.group(1))
            if value is not None:
                candidates.append((index + 1, abs(value)))
            continue
        # CP2K iteration rows contain: iteration, method, time, convergence,
        # total energy, change. The second numeric field is the SCF residual.
        row = re.match(r"^\s*\d+\s+([^\r\n]+)$", line)
        if not row:
            continue
        remainder = row.group(1)
        numbers = list(_FLOAT_RE.finditer(remainder))
        if len(numbers) < 4:
            continue
        method = remainder[:numbers[0].start()]
        if not re.search(r"\b(?:OT|DIIS|PULAY|BROY\w*|P_MIX|ANDERSON)\b", method, re.I):
            continue
        value = _number(numbers[1].group(0))
        if value is not None:
            candidates.append((index + 1, abs(value)))
    if candidates:
        line_number, value = candidates[-1]
        return MetricValue.measured(value, source_line=line_number)
    return MetricValue.not_printed("No explicit SCF convergence residual was found in iteration or outer-SCF output.")

def _last_match_with_unit(lines: Sequence[str], pattern: re.Pattern[str], default_unit: str) -> MetricValue:
    found = None
    for index, line in enumerate(lines):
        match = pattern.search(line)
        if match:
            value = _number(match.group(2))
            if value is not None:
                unit = (match.group(1) or default_unit).strip()
                found = MetricValue.measured(value, unit, source_line=index + 1)
    return found or MetricValue.not_printed("No matching unit-bearing measurement line in the CP2K output.")


def _s2_match(lines: Sequence[str]) -> MetricValue:
    found = None
    for index, line in enumerate(lines):
        pair = _S2_IDEAL_ACTUAL_RE.search(line)
        if pair:
            value = _number(pair.group(2))
        else:
            match = _S2_RE.search(line)
            value = _number(match.group(1)) if match else None
        if value is not None:
            found = MetricValue.measured(value, source_line=index + 1)
    return found or MetricValue.not_printed("No measured S**2 value was printed.")


def _first_block_value(text: str, names: Sequence[str], cast: Any = str) -> MetricValue:
    for name in names:
        value = _block_value(text, name, cast)
        if value.state.value == "MEASURED":
            return value
    return MetricValue.not_printed(f"None of {', '.join(names)} is present in the input deck.")


def _metadyn_log_metrics(texts: Sequence[str]) -> tuple[list[tuple[float, int]], int]:
    cv_values: list[tuple[float, int]] = []
    hill_rows = 0
    for text in texts:
        source = re.search(r"(?im)^# __SOURCE_NAME__=(COLVAR|HILLS)\s*$", text)
        source_kind = source.group(1).upper() if source else ""
        fields: list[str] = []
        for line_no, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#!"):
                match = re.search(r"FIELDS\s+([^\r\n]+)$", stripped, re.I)
                if match:
                    fields = match.group(1).split()
                continue
            if stripped.startswith("#"):
                continue
            tokens = stripped.split()
            numeric = [_number(token) for token in tokens]
            if not tokens or any(value is None for value in numeric):
                continue
            if source_kind == "HILLS" or (fields and any(name.lower() == "height" for name in fields)):
                hill_rows += 1
            elif source_kind == "COLVAR" or (fields and len(fields) > 1):
                candidates = numeric[1:] if len(numeric) > 1 else numeric
                if candidates:
                    cv_values.append((candidates[0], line_no))
    return cv_values, hill_rows


def _all_matches(lines: Sequence[str], pattern: re.Pattern[str], unit: str | None = None) -> list[MetricValue]:
    values = []
    for index, line in enumerate(lines):
        match = pattern.search(line)
        if match:
            token = match.group(1)
            for candidate in _FLOAT_RE.findall(token):
                value = _number(candidate)
                if value is not None:
                    values.append(MetricValue.measured(value, unit, source_line=index + 1))
    return values


def _block_value(text: str, name: str, cast: Any = str) -> MetricValue:
    match = re.search(rf"(?im)^\s*{re.escape(name)}\s+([^\s#!]+)", text)
    if not match:
        return MetricValue.not_printed(f"{name} is not present in the input deck.")
    raw = match.group(1)
    if cast is int:
        try:
            return MetricValue.measured(int(raw), source_line=text[:match.start()].count("\n") + 1)
        except ValueError:
            return MetricValue.pending(f"Could not parse {name} from input.")
    if cast is float:
        value = _number(raw)
        return MetricValue.measured(value, source_line=text[:match.start()].count("\n") + 1) if value is not None else MetricValue.pending(f"Could not parse {name}.")
    return MetricValue.measured(raw, source_line=text[:match.start()].count("\n") + 1)


def _task_types(log: str, deck: str) -> list[str]:
    deck_run_types = [match.group(1).upper() for match in _RUN_TYPE_RE.finditer(deck)]
    log_run_types = [match.group(1).upper() for match in _RUN_TYPE_RE.finditer(log)]
    # The submitted input deck is authoritative; use echoed log RUN_TYPE only
    # when no deck RUN_TYPE was provided.
    tasks = list(dict.fromkeys(deck_run_types or log_run_types))
    combined = deck + "\n" + log
    tokens = set(_TASK_TOKEN_RE.findall(combined.upper()))
    explicit_md_execution = any(line.lstrip().upper().startswith("MD|") for line in log.splitlines())
    md_block_in_deck = any(
        line.lstrip().upper() == "&MD" or line.lstrip().upper().startswith("&MD ")
        for line in deck.splitlines()
    )
    md_declared = "MD" in tasks or (not deck_run_types and (md_block_in_deck or explicit_md_execution))
    families = {
        "BAND": bool(tokens.intersection({"BAND", "NEB"})),
        "DIMER": "DIMER" in tokens,
        "IRC": "IRC" in tokens,
        "VIBRATIONAL_ANALYSIS": (
            "VIBRATIONAL_ANALYSIS" in tokens
            or ("VIBRATIONAL" in tokens and "ANALYSIS" in tokens)
            or ("PARTIAL" in tokens and "HESSIAN" in tokens)
            or "PHONOPY" in tokens
        ),
        # Never infer a task from the CP2K startup banner/cited prose.
        "MD": md_declared,
        "METADYN": bool(tokens.intersection({"METADYN", "METADYNAMICS", "FREE_ENERGY"})),
    }
    for name, detected in families.items():
        if detected and name not in tasks:
            tasks.append(name)
    for name in ("TDDFPT", "LINEAR_RESPONSE", "NMR", "EPR", "XAS", "RT_PROPAGATION", "EHRENFEST_DYN",
                 "FARMING", "SWARM", "MC", "TMC", "PINT", "CELL_OPT", "GEO_OPT", "UMBRELLA", "SLOW_GROWTH", "TI"):
        if name in tokens and name not in tasks:
            tasks.append(name)
    if "ENERGY_FORCE" in tasks and "ENERGY" in tasks:
        tasks.remove("ENERGY")
    return tasks

def _family_sections(tasks: Sequence[str]) -> list[Any]:
    sections: list[Any] = []
    if any(item in tasks for item in ("ENERGY", "ENERGY_FORCE")):
        sections.append(StaticSinglePointSection(task_types=[item for item in tasks if item in {"ENERGY", "ENERGY_FORCE"}]))
    if any(item in tasks for item in ("GEO_OPT", "CELL_OPT")):
        sections.append(OptimizationSection(task_types=[item for item in tasks if item in {"GEO_OPT", "CELL_OPT"}]))
    if any(item in tasks for item in ("BAND", "DIMER", "IRC", "NEB")):
        sections.append(TransitionStateSection(task_types=[item for item in tasks if item in {"BAND", "DIMER", "IRC", "NEB"}]))
    if "VIBRATIONAL_ANALYSIS" in tasks:
        sections.append(VibrationalSection(task_types=["VIBRATIONAL_ANALYSIS"]))
    if "MD" in tasks:
        sections.append(MolecularDynamicsSection(task_types=["MD"]))
    if "METADYN" in tasks or any(item in tasks for item in ("UMBRELLA", "SLOW_GROWTH", "TI")):
        sections.append(EnhancedSamplingSection(task_types=[item for item in tasks if item in {"METADYN", "UMBRELLA", "SLOW_GROWTH", "TI"}]))
    spectroscopy = {"TDDFPT", "LINEAR_RESPONSE", "NMR", "EPR", "XAS", "RT_PROPAGATION", "EHRENFEST_DYN"}
    if any(item in tasks for item in spectroscopy):
        sections.append(SpectroscopyResponseSection(task_types=[item for item in tasks if item in spectroscopy]))
    replicas = {"FARMING", "SWARM", "MC", "TMC", "PINT"}
    if any(item in tasks for item in replicas):
        sections.append(MultiReplicaBatchSection(task_types=[item for item in tasks if item in replicas]))
    return sections


def _md_values(deck: str, lines: Sequence[str], section: MolecularDynamicsSection) -> None:
    section.ensemble = _block_value(deck, "ENSEMBLE")
    section.timestep = _block_value(deck, "TIMESTEP", float)
    step = _TIME_STEP_RE.search(deck)
    steps = _NSTEPS_RE.search(deck)
    if step and steps:
        dt, count = _number(step.group(1)), int(steps.group(1))
        if dt is not None:
            section.simulated_duration = MetricValue.measured(dt * count, "time", source_line=deck[:step.start()].count("\n") + 1)
    temperatures = [value.value for value in _all_matches(lines, _TEMPERATURE_RE, "K")]
    if temperatures:
        section.mean_temperature = MetricValue.measured(statistics.fmean(temperatures), "K")
        section.temperature_fluctuation = MetricValue.measured(statistics.pstdev(temperatures), "K")
    pressures = []
    for idx, line in enumerate(lines):
        match = _PRESSURE_RE.search(line)
        if match:
            value = _number(match.group(2))
            if value is not None:
                pressures.append((value, idx + 1, match.group(1)))
    if pressures:
        vals = [row[0] for row in pressures]
        section.mean_pressure = MetricValue.measured(statistics.fmean(vals), pressures[-1][2], source_line=pressures[-1][1])
        section.pressure_fluctuation = MetricValue.measured(statistics.pstdev(vals), pressures[-1][2], source_line=pressures[-1][1])
    conserved_rows = _all_matches(lines, _MD_CONSERVED_RE, "hartree")
    if len(conserved_rows) >= 2:
        drift = conserved_rows[-1].value - conserved_rows[0].value
        section.conserved_quantity_drift = MetricValue.measured(drift, "hartree", source_line=conserved_rows[-1].source_line)
    if any(re.search(r"(?i)(SCF extrapolation[^\r\n]*(?:good|excellent|stable)|EXTRAPOLATION[^\r\n]*OK)", line) for line in lines):
        section.scf_extrapolation_quality = MetricValue.measured("STABLE")
    elif any(re.search(r"(?i)(SCF extrapolation[^\r\n]*(?:poor|failed)|EXTRAPOLATION[^\r\n]*(?:WARN|FAIL))", line) for line in lines):
        section.scf_extrapolation_quality = MetricValue.measured("DEGRADED")
    if re.search(r"(?i)\b(?:NaN|Infinity|atom lost|broken molecule)\b", "\n".join(lines)):
        section.structure_integrity = MetricValue.measured("WARNING")
    elif _has_terminal_marker(lines):
        section.structure_integrity = MetricValue.measured("NO_FATAL_STRUCTURE_MARKER")
        

def _fill_sections(report: CalculationReport, tasks: Sequence[str], deck: str, lines: Sequence[str], metadyn_log_texts: Sequence[str] = ()) -> None:
    for section in report.sections:
        if isinstance(section, StaticSinglePointSection):
            components = {
                "total_energy": _last_match(lines, _ENERGY_RE, "hartree"),
                "dispersion_energy": report.physics_core.dispersion_energy,
            }
            for name, pattern in (
                ("kinetic_energy", re.compile(rf"kinetic energy\s*[:=]\s*({_FLOAT})", re.I)),
                ("potential_energy", re.compile(rf"potential energy\s*[:=]\s*({_FLOAT})", re.I)),
                ("xc_energy", re.compile(rf"(?:exchange[- ]correlation|xc) energy\s*[:=]\s*({_FLOAT})", re.I)),
                ("hartree_energy", re.compile(rf"hartree energy\s*[:=]\s*({_FLOAT})", re.I)),
            ):
                components[name] = _last_match(lines, pattern, "hartree")
            section.energy_components = components
            center = re.search(r"(?i)&CENTER_COORDINATES|CENTER_COORDINATES\s+\.(TRUE|FALSE)\.", deck)
            if center:
                explicit = re.search(r"(?i)CENTER_COORDINATES\s+\.(TRUE|FALSE)\.", deck)
                disabled = explicit.group(1).upper() == "FALSE" if explicit else False
                section.center_coordinates_disabled = MetricValue.measured(disabled, note="Parsed from the input-deck CENTER_COORDINATES declaration.")
            else:
                section.center_coordinates_disabled = MetricValue.not_printed("The input deck does not declare CENTER_COORDINATES.")
            shift = re.search(rf"(?i)(?:centroid translation|center translation|translation vector)\s*[:=]\s*({_FLOAT})\s+({_FLOAT})\s+({_FLOAT})", "\n".join(lines))
            if shift:
                section.centroid_translation_vector = MetricValue.measured([_number(shift.group(i)) for i in (1, 2, 3)], "angstrom", source_line="\n".join(lines)[:shift.start()].count("\n") + 1)
        elif isinstance(section, OptimizationSection):
            current_step = 0
            for idx, line in enumerate(lines):
                step = _STEP_RE.search(line)
                if step:
                    current_step = int(step.group(1))
                max_gradient = _MAX_GRADIENT_RE.search(line)
                if max_gradient:
                    val = _number(max_gradient.group(1))
                    if val is not None:
                        section.force_convergence_matrix.append({
                            "step": current_step,
                            "max_force": MetricValue.measured(abs(val), "hartree/bohr", source_step=current_step, source_line=idx + 1),
                        })
                max_displacement = _OPT_DISPLACEMENT_RE.search(line) or _MAX_STEP_RE.search(line)
                if max_displacement:
                    val = _number(max_displacement.group(1))
                    if val is not None:
                        section.displacement_convergence_matrix.append({
                            "step": current_step,
                            "max_displacement": MetricValue.measured(abs(val), "bohr", source_step=current_step, source_line=idx + 1),
                        })
                rms_step = _RMS_STEP_RE.search(line)
                if rms_step:
                    val = _number(rms_step.group(1))
                    if val is not None:
                        section.displacement_convergence_matrix.append({
                            "step": current_step,
                            "rms_displacement": MetricValue.measured(abs(val), "bohr", source_step=current_step, source_line=idx + 1),
                        })
                rms_gradient = _RMS_GRADIENT_RE.search(line)
                if rms_gradient:
                    val = _number(rms_gradient.group(1))
                    if val is not None:
                        section.rms_force = MetricValue.measured(abs(val), "hartree/bohr", source_step=current_step, source_line=idx + 1)
                        section.rms_force_convergence_matrix.append({"step": current_step, "rms_force": section.rms_force})
            section.trust_radius = _last_match(lines, re.compile(rf"trust radius\s*[:=]\s*({_FLOAT})", re.I), "bohr")
            section.single_step_walltime = _last_match(lines, re.compile(rf"(?:time per step|step walltime)\s*[:=]\s*({_FLOAT})", re.I), "s")
            section.cell_pressure = _last_match(lines, _PRESSURE_VALUE_RE, "reported pressure unit")
            section.stress_tensor = _last_match(lines, re.compile(rf"stress tensor\s*[:=]\s*({_FLOAT}(?:\s+{_FLOAT}){{8}})", re.I))
            cell = re.search(r"(?im)^\s*(?:CELL PARAMETERS|CELL)\s*[:=]\s*(.+)$", "\n".join(lines))
            if cell:
                section.cell_parameters = MetricValue.measured(cell.group(1).strip(), source_line="\n".join(lines)[:cell.start()].count("\n") + 1)
            section.volume_change = _last_match(lines, re.compile(rf"volume change\s*[:=]\s*({_FLOAT})", re.I), "angstrom^3")
            text = "\n".join(lines)
            section.converged = _optimizer_completed(lines) and _has_terminal_marker(lines)
        elif isinstance(section, TransitionStateSection):
            energies = []
            for idx, line in enumerate(lines):
                match = _IMAGE_ENERGY_RE.search(line)
                if match:
                    value = _number(match.group(2))
                    if value is not None:
                        energies.append((int(match.group(1)), MetricValue.measured(value, "hartree", source_line=idx + 1)))
            section.replica_energies = [row[1] for row in energies]
            section.replica_max_forces = _all_matches(lines, _FORCE_RE, "hartree/bohr")
            if energies:
                vals = [row[1].value for row in energies]
                section.forward_barrier = MetricValue.measured(max(vals) - vals[0], "hartree")
                section.reverse_barrier = MetricValue.measured(max(vals) - vals[-1], "hartree")
                section.path_continuity = MetricValue.measured(len(energies) >= 3, note="At least three ordered image-energy records were detected.")
            if any(re.search(r"(?i)(climbing image[^\r\n]*(?:active|activated|enabled)|CI-NEB[^\r\n]*active)", line) for line in lines):
                section.climbing_image_active = MetricValue.measured(True)
            elif any(re.search(r"(?i)climbing image[^\r\n]*(?:inactive|disabled)", line) for line in lines):
                section.climbing_image_active = MetricValue.measured(False)
            section.dimer_min_curvature = _last_match(lines, re.compile(rf"(?:minimum curvature|lambda_min|lambda min)\s*[:=]\s*({_FLOAT})", re.I), "hartree/bohr^2")
            rotation_done = next((match for line in lines if (match := re.search(r"(?i)dimer[^\r\n]*rotation[^\r\n]*(not converged|converged|failed)", line))), None)
            translation_done = next((match for line in lines if (match := re.search(r"(?i)dimer[^\r\n]*translation[^\r\n]*(not converged|converged|failed)", line))), None)
            section.dimer_rotation_converged = (
                MetricValue.measured(rotation_done.group(1).lower() == "converged")
                if rotation_done else MetricValue.not_printed()
            )
            section.dimer_translation_converged = (
                MetricValue.measured(translation_done.group(1).lower() == "converged")
                if translation_done else MetricValue.not_printed()
            )
            # A transition state is only frequency-confirmed when a completed frequency block reports an imaginary mode.
            freq_section = next((item for item in report.sections if isinstance(item, VibrationalSection)), None)
            if freq_section and freq_section.imaginary_frequency_count.state.value == "MEASURED":
                section.imaginary_frequency_confirmed = MetricValue.measured(freq_section.imaginary_frequency_count.value > 0)
        elif isinstance(section, VibrationalSection):
            progress = re.search(r"(?i)(?:displacements?|finite[- ]difference)\s*[:=]\s*(\d+)\s*(?:/|of)\s*(\d+)", "\n".join(lines))
            if progress:
                done, total = int(progress.group(1)), int(progress.group(2))
                section.finite_difference_progress = MetricValue.measured({"completed": done, "total": total, "fraction": done / total if total else None})
            frequencies: list[tuple[float, int]] = []
            for idx, line in enumerate(lines):
                match = _FREQUENCY_RE.search(line)
                if match:
                    for token in _FLOAT_RE.findall(match.group(1)):
                        val = _number(token)
                        if val is not None:
                            frequencies.append((val, idx + 1))
            if frequencies:
                imaginary = [value for value, _ in frequencies if value < 0]
                real = [value for value, _ in frequencies if value >= 0]
                section.imaginary_frequency_count = MetricValue.measured(len(imaginary), source_line=frequencies[-1][1])
                section.imaginary_frequencies = MetricValue.measured(imaginary, "cm^-1", source_line=frequencies[-1][1])
                if real:
                    section.minimum_real_frequency = MetricValue.measured(min(real), "cm^-1", source_line=frequencies[-1][1])
            section.zpe = _last_match_with_unit(lines, re.compile(rf"(?:zero[- ]point energy|ZPE)(?:\s*\[([^]]+)\])?\s*[:=]\s*({_FLOAT})", re.I), "hartree")
            section.delta_h = _last_match_with_unit(lines, re.compile(rf"(?:delta H|enthalpy correction)(?:\s*\[([^]]+)\])?\s*[:=]\s*({_FLOAT})", re.I), "hartree")
            section.t_delta_s = _last_match_with_unit(lines, re.compile(rf"T\s*delta\s*S(?:\s*\[([^]]+)\])?\s*[:=]\s*({_FLOAT})", re.I), "hartree")
            section.g_corr = _last_match_with_unit(lines, re.compile(rf"(?:G correction|G_corr|Gibbs correction)(?:\s*\[([^]]+)\])?\s*[:=]\s*({_FLOAT})", re.I), "hartree")
        elif isinstance(section, MolecularDynamicsSection):
            _md_values(deck, lines, section)
        elif isinstance(section, EnhancedSamplingSection):
            section.hill_height = _first_block_value(deck, ("WW", "HEIGHT"), float)
            section.hill_width = _first_block_value(deck, ("SCALE", "WIDTH"), float)
            section.configured_hill_count = _block_value(deck, "NT_HILLS", int)
            bias_match = re.search(rf"(?im)^\s*(?:BIAS_FACTOR|BIASFACTOR|WT_BIAS_FACTOR)\s+({_FLOAT})", deck)
            section.wt_bias_factor = (
                MetricValue.measured(_number(bias_match.group(1)), source_line=deck[:bias_match.start()].count("\n") + 1)
                if bias_match and _number(bias_match.group(1)) is not None
                else MetricValue.not_printed("No explicit well-tempered bias factor was declared.")
            )
            section.well_tempered_delta_t = _block_value(deck, "DELTA_T", float)
            cv_values = []
            for idx, line in enumerate(lines):
                match = _CV_RE.search(line)
                if match:
                    val = _number(match.group(1))
                    if val is not None:
                        cv_values.append((val, idx + 1))
            if metadyn_log_texts:
                aux_cv, aux_hills = _metadyn_log_metrics(metadyn_log_texts)
                if aux_cv:
                    cv_values = aux_cv
                if aux_hills:
                    section.hill_count = MetricValue.measured(aux_hills, note="Counted numeric records in companion metadynamics logs.")
            hill_rows = [idx for idx, line in enumerate(lines) if re.search(r"(?i)(hill added|gaussian added|depositing hill)", line)]
            if section.hill_count.state.value != "MEASURED" and hill_rows:
                section.hill_count = MetricValue.measured(len(hill_rows), source_line=hill_rows[-1] + 1)
            elif section.hill_count.state.value != "MEASURED" and re.search(r"(?i)\bMETADYN\b", deck):
                section.hill_count = MetricValue.pending("Metadynamics is configured but no deposited-hill output line or companion HILLS log was found.")
            if cv_values:
                vals = [item[0] for item in cv_values]
                section.cv_coverage_min = MetricValue.measured(min(vals), source_line=cv_values[0][1])
                section.cv_coverage_max = MetricValue.measured(max(vals), source_line=cv_values[-1][1])
                # Count direction reversals after ignoring exact duplicate CV observations.
                direction = [1 if b > a else -1 for a, b in zip(vals, vals[1:]) if b != a]
                recross = sum(1 for a, b in zip(direction, direction[1:]) if a != b)
                section.recrossing_count = MetricValue.measured(recross, source_line=cv_values[-1][1])
            section.fes_drift = _last_match(lines, re.compile(rf"(?:FES drift|free energy surface drift)\s*[:=]\s*({_FLOAT})", re.I), "hartree")
            section.constraint_force_convergence = _last_match(lines, re.compile(rf"(?:constraint force residual|constraint force norm)\s*[:=]\s*({_FLOAT})", re.I), "a.u.")
            cv_block = _named_block_contents(deck, "COLVAR")
            if cv_block is not None:
                section.cv_definitions.append({"raw_declaration": cv_block.strip()[:1000]})
            walls = re.findall(r"(?im)^\s*(?:WALL|WALLS|LOWER_WALLS|UPPER_WALLS)\b.*$", deck)
            section.cv_walls = [{"declaration": value.strip()} for value in walls]
        elif isinstance(section, SpectroscopyResponseSection):
            roots = re.search(r"(?im)^\s*(?:NSTATES|NUMBER OF STATES)\s+(\d+)", deck)
            if roots:
                section.state_count = MetricValue.measured(int(roots.group(1)), source_line=deck[:roots.start()].count("\n") + 1)
            excitations = []
            for idx, line in enumerate(lines):
                match = re.search(rf"(?:Excitation|State)\s*(\d+)[^\r\n]*?({_FLOAT})\s*(?:eV|a\.u\.)?[^\r\n]*?(?:oscillator strength|f)\s*[:=]?\s*({_FLOAT})?", line, re.I)
                if match:
                    excitations.append({"state": int(match.group(1)), "energy": _number(match.group(2)), "oscillator_strength": _number(match.group(3)) if match.group(3) else None, "source_line": idx + 1})
            section.excitations = excitations
            response_status = next((match for line in lines if (match := re.search(r"(?i)(response[^\r\n]*(?:converged|not converged|failed)|linear response (?:converged|failed))", line))), None)
            if response_status:
                section.response_converged = MetricValue.measured(not bool(re.search(r"(?i)(not converged|failed)", response_status.group(0))))
            section.norm_conservation = _last_match(lines, re.compile(rf"(?:norm drift|norm error)\s*[:=]\s*({_FLOAT})", re.I))
            section.charge_conservation = _last_match(lines, re.compile(rf"(?:charge drift|charge conservation error)\s*[:=]\s*({_FLOAT})", re.I))
        elif isinstance(section, MultiReplicaBatchSection):
            states: dict[str, str] = {}
            for idx, line in enumerate(lines):
                match = re.search(r"(?i)(?:replica|walker|bead|task)\s*#?([\w.-]+)[^\r\n]*?\b(complete|completed|failed|running|queued|accepted|rejected)\b", line)
                if match:
                    states[match.group(1)] = match.group(2).upper()
            section.subtask_status_matrix = [{"id": key, "status": value} for key, value in sorted(states.items())]
            trials = len(re.findall(r"(?i)\b(?:accepted|rejected)\b", "\n".join(lines)))
            accepted = len(re.findall(r"(?i)\baccepted\b", "\n".join(lines)))
            if trials:
                section.acceptance_rate = MetricValue.measured(accepted / trials)
            section.bead_statistics = {
                "observed_bead_count": MetricValue.measured(len(re.findall(r"(?i)\bbead\s*#?\d+", "\n".join(lines)))) if re.search(r"(?i)\bbead\s*#?\d+", "\n".join(lines)) else MetricValue.not_printed(),
            }
            section.failure_attribution = [{"line": idx + 1, "text": line.strip()} for idx, line in enumerate(lines) if re.search(r"(?i)\b(?:failed|error|exception)\b", line)]


def parse_cp2k_report(
    output_text: str,
    input_text: str = "",
    *,
    envelope: ReportEnvelope | None = None,
    source_log_path: str | None = None,
    source_input_path: str | None = None,
    metadyn_log_texts: Sequence[str] = (),
) -> CalculationReport:
    """Parse a CP2K stdout/input pair into composable universal report sections."""
    lines = output_text.splitlines()
    task_types = _task_types(output_text, input_text)
    sections = _family_sections(task_types)
    report = CalculationReport(
        envelope=envelope or ReportEnvelope(),
        sections=sections,
        source_engine="CP2K",
        source_log_path=source_log_path,
        source_input_path=source_input_path,
    )
    # Existing watchdog owns runtime pathology inspection; the report stores its state and metrics.
    watchdog = inspect_cp2k_runtime_health(
        output_text,
        expected_multiplicity=int(re.search(r"(?im)^\s*MULTIPLICITY\s+(\d+)", input_text).group(1))
        if re.search(r"(?im)^\s*MULTIPLICITY\s+(\d+)", input_text) else None,
        has_bs=bool(re.search(r"(?i)&BS\b", input_text)),
        job_id=report.envelope.job_id,
    )
    report.envelope.watchdog_status = str(watchdog.status)
    health_metrics = dict(watchdog.metrics)
    energy_rows = []
    for idx, line in enumerate(lines):
        match = _ENERGY_RE.search(line) or _TOTAL_ENERGY_RE.search(line)
        if match:
            val = _number(match.group(1))
            if val is not None:
                energy_rows.append((val, idx + 1))
    if energy_rows:
        report.physics_core.total_energy = MetricValue.measured(energy_rows[-1][0], "hartree", source_line=energy_rows[-1][1])
        if len(energy_rows) >= 2:
            report.physics_core.delta_energy = MetricValue.measured(energy_rows[-1][0] - energy_rows[-2][0], "hartree", source_line=energy_rows[-1][1])
    dispersion = _last_match(lines, _DISPERSION_RE, "hartree")
    report.physics_core.dispersion_energy = dispersion
    report.physics_core.dispersion_declared = bool(re.search(r"(?i)(?:&VDW_POTENTIAL\b|DFTD[23]|DISPERSION_CORRECTION|DISPERSION\s+TRUE)", input_text))
    eps = _block_value(input_text, "EPS_SCF", float)
    report.physics_core.eps_scf = eps
    residual = _last_scf_residual(lines)
    if residual.state.value != "MEASURED" and health_metrics.get("tail_residual") is not None:
        residual = MetricValue.measured(float(health_metrics["tail_residual"]), source_line=None, note="Reused the existing CP2K runtime watchdog's last SCF residual.")
    report.physics_core.last_scf_residual = residual
    rspace = health_metrics.get("rspace_charge_abs_max")
    if rspace is not None:
        report.physics_core.max_rspace_charge = MetricValue.measured(float(rspace), source_line=None, note="Reused the existing CP2K runtime watchdog metric.")
    spin = _last_match(lines, _SPIN_RE)
    report.physics_core.integrated_spin_density = spin
    mult = _block_value(input_text, "MULTIPLICITY", int)
    report.physics_core.target_multiplicity = mult
    report.physics_core.measured_s2 = _s2_match(lines)
    warning_lines: list[int] = []
    warning_summary = _WARNING_SUMMARY_RE.search(output_text)
    if warning_summary:
        warning_count = int(warning_summary.group(1))
        report.physics_core.engine_warning_count = MetricValue.measured(warning_count, source_line=output_text[:warning_summary.start()].count("\n") + 1)
    else:
        warning_lines = [idx + 1 for idx, line in enumerate(lines) if _WARNING_BLOCK_RE.search(line)]
        report.physics_core.engine_warning_count = (
            MetricValue.measured(len(warning_lines), source_line=warning_lines[-1] if warning_lines else None)
            if warning_lines else MetricValue.not_printed("CP2K did not print a warning summary or identifiable warning block.")
        )
    if warning_lines:
        report.physics_core.geometry_health["engine_warning_lines"] = warning_lines
    force = _last_match(lines, _FORCE_RE, "hartree/bohr")
    displacement = _last_match(lines, _DISPLACEMENT_RE, "bohr")
    if force.state.value == "MEASURED":
        report.physics_core.geometry_health["last_max_force"] = force
    if displacement.state.value == "MEASURED":
        report.physics_core.geometry_health["last_max_displacement"] = displacement
    for marker, code, severity, message, priority in (
        (r"(?i)SCF run NOT converged|SCF run failed", "SCF_NOT_CONVERGED", "HIGH", "The output explicitly reports an unconverged SCF cycle.", 12),
        (r"(?i)Cholesky decompose failed|\b(?:NaN|Infinity)\b", "NUMERICAL_FAILURE", "CRITICAL", "The output contains a numerical failure marker.", 5),
    ):
        match = re.search(marker, output_text)
        if match:
            report.add_alert(code, severity, message, source_line=output_text[:match.start()].count("\n") + 1, priority=priority)
    report.completion_marker_seen = _has_terminal_marker(lines)
    scf_done = False
    for line in lines:
        if _SCF_DONE_RE.search(line):
            scf_done = True
        if _SCF_FAILED_RE.search(line):
            scf_done = False
    optimizer_expected = any(item in task_types for item in ("GEO_OPT", "CELL_OPT"))
    optimizer_done = _optimizer_completed(lines)
    report.converged = report.completion_marker_seen and scf_done and (not optimizer_expected or optimizer_done)
    if not report.completion_marker_seen:
        report.status = "INCOMPLETE"
        report.envelope.gating_status = "PENDING"
        report.envelope.current_action = "CONTINUE_MONITORING"
    elif report.converged:
        report.status = "COMPLETED_CONVERGED"
        report.envelope.gating_status = "PASS_WITH_WARNINGS" if report.alerts else "PASS"
        report.envelope.current_action = "REVIEW_AND_ARCHIVE"
    else:
        report.status = "COMPLETED_NOT_CONVERGED"
        report.envelope.gating_status = "BLOCKED"
        report.envelope.current_action = "BLOCK_DOWNSTREAM_AND_INSPECT"
    if "BAND" in task_types and not any(isinstance(item, VibrationalSection) for item in sections):
        report.add_alert("BAND_TS_IMAGINARY_FREQUENCY_UNCONFIRMED", "MEDIUM",
                         "BAND/NEB output has no VIBRATIONAL_ANALYSIS section to confirm the transition-state imaginary mode.", priority=40)
    _fill_sections(report, task_types, input_text, lines, metadyn_log_texts)
    vib = next((item for item in report.sections if isinstance(item, VibrationalSection)), None)
    if vib is not None and vib.imaginary_frequency_count.state.value == "MEASURED":
        for section in report.sections:
            if isinstance(section, TransitionStateSection):
                section.imaginary_frequency_confirmed = MetricValue.measured(vib.imaginary_frequency_count.value > 0)
    if report.envelope.job_id is None and watchdog.job_id:
        report.envelope.job_id = str(watchdog.job_id)
    # __post_init__ runs before sections are populated; rerun invariant warnings after parse.
    if report.physics_core.dispersion_declared and report.physics_core.dispersion_energy.state.value == "NOT_PRINTED":
        report.add_alert("D3_DISPERSION_ENERGY_NOT_PRINTED", "HIGH",
                         "Dispersion is declared by the input, but no measured dispersion-energy line was found.", priority=10)
    elif input_text.strip() and not report.physics_core.dispersion_declared and report.physics_core.dispersion_energy.state.value == "MEASURED":
        report.add_alert("D3_DISPERSION_DECLARATION_MISSING", "HIGH",
                         "The output reports a dispersion contribution, but the supplied input deck does not declare a dispersion method.", priority=10)
    for section in report.sections:
        if isinstance(section, EnhancedSamplingSection) and section.recrossing_count.state.value == "MEASURED" and section.recrossing_count.value == 0:
            report.add_alert("METADYN_ZERO_RECROSSING", "HIGH",
                             "The collective variable has zero observed recrossings; sampling reversibility is not demonstrated.", priority=15)
    return report


__all__ = ["parse_cp2k_report"]
