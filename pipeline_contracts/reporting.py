"""Universal, engine-neutral calculation reporting contracts and deterministic renderers."""
from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
import math
from pathlib import Path
import re
import types
from typing import Any, Mapping, Sequence, Union, get_args, get_origin, get_type_hints


class TriggerMode(str, Enum):
    MONITORING_SNAPSHOT = "MONITORING_SNAPSHOT"
    MANUAL_INSPECTION = "MANUAL_INSPECTION"
    TERMINAL_SUMMARY = "TERMINAL_SUMMARY"
    INCIDENT_GATE_REPORT = "INCIDENT_GATE_REPORT"


class MetricState(str, Enum):
    MEASURED = "MEASURED"
    NOT_PRINTED = "NOT_PRINTED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    PENDING_INCOMPLETE = "PENDING_INCOMPLETE"


@dataclass(frozen=True)
class MetricValue:
    """A measured value or explicit non-measurement state; never infer zero."""
    state: MetricState
    value: Any = None
    unit: str | None = None
    source_step: int | None = None
    source_line: int | None = None
    note: str | None = None

    def __post_init__(self) -> None:
        state = MetricState(self.state)
        object.__setattr__(self, "state", state)
        if state is MetricState.MEASURED:
            if self.value is None:
                raise ValueError("MEASURED MetricValue requires a non-null value")
            if isinstance(self.value, float) and not math.isfinite(self.value):
                raise ValueError("MEASURED MetricValue cannot contain NaN or infinity")
        elif self.value is not None:
            raise ValueError(f"{state.value} MetricValue must not carry a value")
        if self.source_step is not None and self.source_step < 0:
            raise ValueError("source_step must be non-negative")
        if self.source_line is not None and self.source_line < 1:
            raise ValueError("source_line is a 1-based line number")

    @classmethod
    def measured(cls, value: Any, unit: str | None = None, *,
                 source_step: int | None = None, source_line: int | None = None,
                 note: str | None = None) -> "MetricValue":
        return cls(MetricState.MEASURED, value, unit, source_step, source_line, note)

    @classmethod
    def not_printed(cls, note: str | None = None) -> "MetricValue":
        return cls(MetricState.NOT_PRINTED, note=note)

    @classmethod
    def not_applicable(cls, note: str | None = None) -> "MetricValue":
        return cls(MetricState.NOT_APPLICABLE, note=note)

    @classmethod
    def pending(cls, note: str | None = None) -> "MetricValue":
        return cls(MetricState.PENDING_INCOMPLETE, note=note)


@dataclass
class ReportEnvelope:
    trigger_mode: TriggerMode = TriggerMode.TERMINAL_SUMMARY
    job_id: str | None = None
    job_name: str | None = None
    scheduler: dict[str, Any] = field(default_factory=dict)
    pipeline_commit_sha: str | None = None
    input_sha256: str | None = None
    parent_continuation_sha256: str | None = None
    watchdog_status: str = "UNKNOWN"
    correction_attempt: int = 0
    correction_budget: int = 0
    gating_status: str = "UNASSESSED"
    current_action: str = "INSPECT"
    generated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    input_artifacts: list[dict[str, Any]] = field(default_factory=list)
    output_artifacts: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.trigger_mode = TriggerMode(self.trigger_mode)
        if isinstance(self.correction_attempt, bool) or self.correction_attempt < 0:
            raise ValueError("correction_attempt must be a non-negative integer")
        if isinstance(self.correction_budget, bool) or self.correction_budget < 0:
            raise ValueError("correction_budget must be a non-negative integer")
        for name in ("input_sha256", "parent_continuation_sha256"):
            value = getattr(self, name)
            if value is not None:
                if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
                    raise ValueError(f"{name} must be a 64-character SHA-256 when provided")
                setattr(self, name, value.lower())
        if self.pipeline_commit_sha is not None:
            if not isinstance(self.pipeline_commit_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?", self.pipeline_commit_sha):
                raise ValueError("pipeline_commit_sha must be a 40- or 64-character Git commit SHA")
            self.pipeline_commit_sha = self.pipeline_commit_sha.lower()


@dataclass
class PhysicsCoreSection:
    total_energy: MetricValue = field(default_factory=MetricValue.not_printed)
    delta_energy: MetricValue = field(default_factory=MetricValue.not_printed)
    dispersion_energy: MetricValue = field(default_factory=MetricValue.not_printed)
    eps_scf: MetricValue = field(default_factory=MetricValue.not_printed)
    last_scf_residual: MetricValue = field(default_factory=MetricValue.not_printed)
    max_rspace_charge: MetricValue = field(default_factory=MetricValue.not_printed)
    integrated_spin_density: MetricValue = field(default_factory=MetricValue.not_printed)
    target_multiplicity: MetricValue = field(default_factory=MetricValue.not_printed)
    measured_s2: MetricValue = field(default_factory=MetricValue.not_printed)
    key_population_summary: dict[str, Any] = field(default_factory=dict)
    engine_warning_count: MetricValue = field(default_factory=MetricValue.not_printed)
    geometry_health: dict[str, Any] = field(default_factory=dict)
    dispersion_declared: bool = False


@dataclass
class StaticSinglePointSection:
    family: str = "STATIC_SINGLE_POINT"
    task_types: list[str] = field(default_factory=list)
    energy_components: dict[str, MetricValue] = field(default_factory=dict)
    center_coordinates_disabled: MetricValue = field(default_factory=MetricValue.not_printed)
    centroid_translation_vector: MetricValue = field(default_factory=MetricValue.not_printed)
    sp_geo_energy_difference: MetricValue = field(default_factory=MetricValue.not_printed)


@dataclass
class OptimizationSection:
    family: str = "OPTIMIZATION"
    task_types: list[str] = field(default_factory=list)
    force_convergence_matrix: list[dict[str, Any]] = field(default_factory=list)
    displacement_convergence_matrix: list[dict[str, Any]] = field(default_factory=list)
    rms_force_convergence_matrix: list[dict[str, Any]] = field(default_factory=list)
    rms_force: MetricValue = field(default_factory=MetricValue.not_printed)
    trust_radius: MetricValue = field(default_factory=MetricValue.not_printed)
    single_step_walltime: MetricValue = field(default_factory=MetricValue.not_printed)
    cell_pressure: MetricValue = field(default_factory=MetricValue.not_printed)
    stress_tensor: MetricValue = field(default_factory=MetricValue.not_printed)
    cell_parameters: MetricValue = field(default_factory=MetricValue.not_printed)
    volume_change: MetricValue = field(default_factory=MetricValue.not_printed)
    converged: bool = False


@dataclass
class TransitionStateSection:
    family: str = "TRANSITION_STATE"
    task_types: list[str] = field(default_factory=list)
    replica_energies: list[MetricValue] = field(default_factory=list)
    replica_max_forces: list[MetricValue] = field(default_factory=list)
    climbing_image_active: MetricValue = field(default_factory=MetricValue.not_printed)
    forward_barrier: MetricValue = field(default_factory=MetricValue.not_printed)
    reverse_barrier: MetricValue = field(default_factory=MetricValue.not_printed)
    path_continuity: MetricValue = field(default_factory=MetricValue.not_printed)
    dimer_min_curvature: MetricValue = field(default_factory=MetricValue.not_printed)
    dimer_rotation_converged: MetricValue = field(default_factory=MetricValue.not_printed)
    dimer_translation_converged: MetricValue = field(default_factory=MetricValue.not_printed)
    imaginary_frequency_confirmed: MetricValue = field(default_factory=MetricValue.not_printed)


@dataclass
class VibrationalSection:
    family: str = "VIBRATIONAL_ANALYSIS"
    task_types: list[str] = field(default_factory=list)
    finite_difference_progress: MetricValue = field(default_factory=MetricValue.not_printed)
    imaginary_frequency_count: MetricValue = field(default_factory=MetricValue.not_printed)
    imaginary_frequencies: MetricValue = field(default_factory=MetricValue.not_printed)
    minimum_real_frequency: MetricValue = field(default_factory=MetricValue.not_printed)
    zpe: MetricValue = field(default_factory=MetricValue.not_printed)
    delta_h: MetricValue = field(default_factory=MetricValue.not_printed)
    t_delta_s: MetricValue = field(default_factory=MetricValue.not_printed)
    g_corr: MetricValue = field(default_factory=MetricValue.not_printed)
    # Explicit thermochemistry aliases used by engines that print absolute H/G.
    enthalpy: MetricValue = field(default_factory=MetricValue.not_printed)
    gibbs_free_energy: MetricValue = field(default_factory=MetricValue.not_printed)


@dataclass
class MolecularDynamicsSection:
    family: str = "MOLECULAR_DYNAMICS"
    task_types: list[str] = field(default_factory=list)
    ensemble: MetricValue = field(default_factory=MetricValue.not_printed)
    timestep: MetricValue = field(default_factory=MetricValue.not_printed)
    simulated_duration: MetricValue = field(default_factory=MetricValue.not_printed)
    mean_temperature: MetricValue = field(default_factory=MetricValue.not_printed)
    temperature_fluctuation: MetricValue = field(default_factory=MetricValue.not_printed)
    mean_pressure: MetricValue = field(default_factory=MetricValue.not_printed)
    pressure_fluctuation: MetricValue = field(default_factory=MetricValue.not_printed)
    conserved_quantity_drift: MetricValue = field(default_factory=MetricValue.not_printed)
    scf_extrapolation_quality: MetricValue = field(default_factory=MetricValue.not_printed)
    structure_integrity: MetricValue = field(default_factory=MetricValue.not_printed)
    thermo_series: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class EnhancedSamplingSection:
    family: str = "ENHANCED_SAMPLING"
    task_types: list[str] = field(default_factory=list)
    cv_definitions: list[dict[str, Any]] = field(default_factory=list)
    cv_walls: list[dict[str, Any]] = field(default_factory=list)
    hill_height: MetricValue = field(default_factory=MetricValue.not_printed)
    hill_width: MetricValue = field(default_factory=MetricValue.not_printed)
    hill_count: MetricValue = field(default_factory=MetricValue.not_printed)
    configured_hill_count: MetricValue = field(default_factory=MetricValue.not_printed)
    wt_bias_factor: MetricValue = field(default_factory=MetricValue.not_printed)
    well_tempered_delta_t: MetricValue = field(default_factory=MetricValue.not_printed)
    cv_coverage_min: MetricValue = field(default_factory=MetricValue.not_printed)
    cv_coverage_max: MetricValue = field(default_factory=MetricValue.not_printed)
    recrossing_count: MetricValue = field(default_factory=MetricValue.not_printed)
    fes_drift: MetricValue = field(default_factory=MetricValue.not_printed)
    constraint_force_convergence: MetricValue = field(default_factory=MetricValue.not_printed)


@dataclass
class SpectroscopyResponseSection:
    family: str = "SPECTROSCOPY_RESPONSE"
    task_types: list[str] = field(default_factory=list)
    state_count: MetricValue = field(default_factory=MetricValue.not_printed)
    excitations: list[dict[str, Any]] = field(default_factory=list)
    response_converged: MetricValue = field(default_factory=MetricValue.not_printed)
    norm_conservation: MetricValue = field(default_factory=MetricValue.not_printed)
    charge_conservation: MetricValue = field(default_factory=MetricValue.not_printed)
    response_range: MetricValue = field(default_factory=MetricValue.not_printed)
    extension_data: dict[str, Any] = field(default_factory=dict)


@dataclass
class MultiReplicaBatchSection:
    family: str = "MULTI_REPLICA_BATCH"
    task_types: list[str] = field(default_factory=list)
    subtask_status_matrix: list[dict[str, Any]] = field(default_factory=list)
    acceptance_rate: MetricValue = field(default_factory=MetricValue.not_printed)
    bead_statistics: dict[str, MetricValue] = field(default_factory=dict)
    failure_attribution: list[dict[str, Any]] = field(default_factory=list)


FamilySection = Union[
    StaticSinglePointSection, OptimizationSection, TransitionStateSection,
    VibrationalSection, MolecularDynamicsSection, EnhancedSamplingSection,
    SpectroscopyResponseSection, MultiReplicaBatchSection,
]


@dataclass
class ReportAlert:
    code: str
    severity: str
    message: str
    source_line: int | None = None
    priority: int = 50


@dataclass
class CalculationReport:
    schema_version: str = "1.0.0"
    envelope: ReportEnvelope = field(default_factory=ReportEnvelope)
    physics_core: PhysicsCoreSection = field(default_factory=PhysicsCoreSection)
    sections: list[FamilySection] = field(default_factory=list)
    alerts: list[ReportAlert] = field(default_factory=list)
    completion_marker_seen: bool = False
    converged: bool = False
    status: str = "INCOMPLETE"
    source_engine: str = "UNKNOWN"
    source_log_path: str | None = None
    source_input_path: str | None = None
    engine_version: str | None = None

    def __post_init__(self) -> None:
        if self.converged and not self.completion_marker_seen:
            self.converged = False
        if self.physics_core.dispersion_declared and self.physics_core.dispersion_energy.state is MetricState.NOT_PRINTED:
            self.add_alert(
                "D3_DISPERSION_ENERGY_NOT_PRINTED", "HIGH",
                "Dispersion is declared by the input, but no measured dispersion-energy line was found.",
                priority=10,
            )
        for section in self.sections:
            if isinstance(section, TransitionStateSection) and any(
                task in {"BAND", "NEB"} for task in section.task_types
            ) and section.imaginary_frequency_confirmed.state is not MetricState.MEASURED:
                self.add_alert(
                    "BAND_TS_IMAGINARY_FREQUENCY_UNCONFIRMED", "MEDIUM",
                    "The BAND/NEB path has no measured vibrational confirmation of a transition-state imaginary mode.",
                    priority=40,
                )
            if isinstance(section, EnhancedSamplingSection):
                recross = section.recrossing_count
                if recross.state is MetricState.MEASURED and recross.value == 0:
                    self.add_alert(
                        "METADYN_ZERO_RECROSSING", "HIGH",
                        "The collective variable has zero observed recrossings; sampling reversibility is not demonstrated.",
                        priority=15,
                    )

    def add_alert(self, code: str, severity: str, message: str, *,
                  source_line: int | None = None, priority: int = 50) -> None:
        if not any(item.code == code for item in self.alerts):
            self.alerts.append(ReportAlert(code, severity, message, source_line, priority))
        self.alerts.sort(key=lambda item: (item.priority, item.code))

    @property
    def family_names(self) -> list[str]:
        return [section.family for section in self.sections]


def _serialize(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, MetricValue):
        return {
            "state": value.state.value, "value": _serialize(value.value),
            "unit": value.unit, "source_step": value.source_step,
            "source_line": value.source_line, "note": value.note,
        }
    if is_dataclass(value):
        return {item.name: _serialize(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, Mapping):
        return {str(key): _serialize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize(item) for item in value]
    return value


def report_to_dict(report: CalculationReport) -> dict[str, Any]:
    return _serialize(report)


def _type_schema(annotation: Any) -> dict[str, Any]:
    origin, args = get_origin(annotation), get_args(annotation)
    if annotation is Any:
        return {}
    if annotation is MetricValue:
        return {"$ref": "#/$defs/MetricValue"}
    if origin in (list, Sequence):
        return {"type": "array", "items": _type_schema(args[0] if args else Any)}
    if origin in (dict, Mapping):
        return {"type": "object", "additionalProperties": _type_schema(args[1] if len(args) > 1 else Any)}
    if origin in (Union, types.UnionType):
        members = [arg for arg in args if arg is not type(None)]
        if len(members) == 1 and len(members) != len(args):
            return {"anyOf": [_type_schema(members[0]), {"type": "null"}]}
        return {"anyOf": [_type_schema(arg) for arg in args]}
    if annotation is str:
        return {"type": "string"}
    if annotation is bool:
        return {"type": "boolean"}
    if annotation is int:
        return {"type": "integer"}
    if annotation is float:
        return {"type": "number"}
    return {}


def report_json_schema() -> dict[str, Any]:
    """Export Draft 2020-12 JSON Schema from the report dataclasses."""
    models = (
        ReportEnvelope, PhysicsCoreSection, StaticSinglePointSection,
        OptimizationSection, TransitionStateSection, VibrationalSection,
        MolecularDynamicsSection, EnhancedSamplingSection,
        SpectroscopyResponseSection, MultiReplicaBatchSection,
        ReportAlert, CalculationReport,
    )
    definitions: dict[str, Any] = {
        "MetricValue": {
            "type": "object",
            "properties": {
                "state": {"type": "string", "enum": [state.value for state in MetricState]},
                "value": {"type": ["number", "string", "boolean", "array", "object", "null"]},
                "unit": {"type": ["string", "null"]},
                "source_step": {"type": ["integer", "null"], "minimum": 0},
                "source_line": {"type": ["integer", "null"], "minimum": 1},
                "note": {"type": ["string", "null"]},
            },
            "required": ["state", "value"],
            "additionalProperties": False,
            "allOf": [
                {"if": {"properties": {"state": {"const": "MEASURED"}}},
                 "then": {"properties": {"value": {"not": {"type": "null"}}}}},
                {"if": {"properties": {"state": {"enum": ["NOT_PRINTED", "NOT_APPLICABLE", "PENDING_INCOMPLETE"]}}},
                 "then": {"properties": {"value": {"type": "null"}}}},
            ],
        },
    }
    for model in models:
        props = {}
        hints = get_type_hints(model)
        for item in fields(model):
            annotation = hints.get(item.name, item.type)
            if item.name == "trigger_mode":
                props[item.name] = {"type": "string", "enum": [mode.value for mode in TriggerMode]}
            else:
                props[item.name] = _type_schema(annotation)
        definitions[model.__name__] = {"type": "object", "properties": props, "additionalProperties": False}
    definitions["FamilySection"] = {
        "oneOf": [{"$ref": "#/$defs/" + cls.__name__} for cls in (
            StaticSinglePointSection, OptimizationSection, TransitionStateSection,
            VibrationalSection, MolecularDynamicsSection, EnhancedSamplingSection,
            SpectroscopyResponseSection, MultiReplicaBatchSection,
        )]
    }
    definitions["CalculationReport"] = {
        "type": "object",
        "properties": {
            "schema_version": {"type": "string"},
            "envelope": {"$ref": "#/$defs/ReportEnvelope"},
            "physics_core": {"$ref": "#/$defs/PhysicsCoreSection"},
            "sections": {"type": "array", "items": {"$ref": "#/$defs/FamilySection"}},
            "alerts": {"type": "array", "items": {"$ref": "#/$defs/ReportAlert"}},
            "completion_marker_seen": {"type": "boolean"},
            "converged": {"type": "boolean"},
            "status": {"type": "string"},
            "source_engine": {"type": "string"},
            "source_log_path": {"type": ["string", "null"]},
            "source_input_path": {"type": ["string", "null"]},
            "engine_version": {"type": ["string", "null"]},
        },
        "required": ["schema_version", "envelope", "physics_core", "sections", "alerts",
                     "completion_marker_seen", "converged", "status", "source_engine"],
        "additionalProperties": False,
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://github.com/Tuzhidingdong/Computation--pipeline/schemas/universal_calculation_report.schema.json",
        "title": "Universal Calculation Report",
        "description": "Engine-neutral, four-state scientific calculation report.",
        "$ref": "#/$defs/CalculationReport",
        "$defs": definitions,
    }


def export_json_schema(path: str | Path) -> Path:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report_json_schema(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return destination


def _ascii_safe_markdown(value: str) -> str:
    """Keep generated Markdown portable across Windows consoles and legacy readers."""
    replacements = str.maketrans({
        "—": "--", "–": "-", "−": "-", "Δ": "Delta ",
        "⟨": "<", "⟩": ">", "²": "^2", "³": "^3",
        "’": "'", "‘": "'", "“": '"', "”": '"',
        "…": "...", "≤": "<=", "≥": ">=", "±": "+/-",
        "×": "x", "·": "*", "Å": "angstrom", "°": " deg",
    })
    translated = value.translate(replacements)
    return translated.encode("ascii", "backslashreplace").decode("ascii")


def _metric_text(value: MetricValue) -> str:
    if value.state is MetricState.MEASURED:
        suffix = f" {value.unit}" if value.unit else ""
        return f"{value.value}{suffix}"
    return value.state.value + (f" -- {value.note}" if value.note else "")


def _optimization_steps(section: OptimizationSection) -> list[int]:
    observed = {
        int(row["step"])
        for matrix in (section.force_convergence_matrix, section.rms_force_convergence_matrix, section.displacement_convergence_matrix)
        for row in matrix
        if isinstance(row.get("step"), int) and row["step"] > 0
    }
    return sorted(observed)


def _last_optimization_metric(rows: list[dict[str, Any]], key: str, fallback: MetricValue | None = None) -> MetricValue:
    for row in reversed(rows):
        value = row.get(key)
        if isinstance(value, MetricValue):
            return value
    return fallback or MetricValue.not_printed("No matching optimization summary value was parsed.")


def _section_metric_rows(section: FamilySection) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    optimization = isinstance(section, OptimizationSection)
    matrix_fields = {"force_convergence_matrix", "rms_force_convergence_matrix", "displacement_convergence_matrix"}
    for item in fields(section):
        value = getattr(section, item.name)
        if item.name in {"family", "task_types"} or (optimization and item.name in matrix_fields | {"rms_force", "converged"}):
            continue
        if isinstance(value, MetricValue):
            rows.append((item.name, _metric_text(value)))
        elif value not in (None, [], {}):
            rows.append((item.name, json.dumps(_serialize(value), ensure_ascii=False) if isinstance(value, (list, dict)) else str(value)))
    if optimization:
        steps = _optimization_steps(section)
        rows.extend([
            ("Completed optimization steps", str(len(steps)) if steps else "NOT_PRINTED"),
            ("Final max gradient", _metric_text(_last_optimization_metric(section.force_convergence_matrix, "max_force"))),
            ("Final RMS gradient (rms_force)", _metric_text(_last_optimization_metric(section.rms_force_convergence_matrix, "rms_force", section.rms_force))),
            ("Final max step size", _metric_text(_last_optimization_metric(section.displacement_convergence_matrix, "max_displacement"))),
            ("Final RMS step size", _metric_text(_last_optimization_metric(section.displacement_convergence_matrix, "rms_displacement"))),
            ("Convergence target met", "YES" if section.converged else "NO"),
        ])
    return rows

def _render_report_body(report: CalculationReport, detail: str) -> list[str]:
    core = report.physics_core
    lines = [
        f"# Calculation report -- {report.envelope.job_name or report.envelope.job_id or 'unnamed job'}",
        "",
        f"- Trigger mode: {report.envelope.trigger_mode.value}",
        f"- Status: **{report.status}** | converged: **{str(report.converged).lower()}**",
        f"- Engine / family: {report.source_engine} / {', '.join(report.family_names) or 'UNCLASSIFIED'}",
        f"- Job ID: {report.envelope.job_id or 'NOT_PRINTED'}",
        f"- Scheduler: {json.dumps(report.envelope.scheduler, ensure_ascii=False, sort_keys=True) if report.envelope.scheduler else 'NOT_PRINTED'}",
        f"- Pipeline commit: {report.envelope.pipeline_commit_sha or 'UNKNOWN'}",
        f"- Input SHA-256: {report.envelope.input_sha256 or 'NOT_AVAILABLE'}",
        f"- Parent continuation SHA-256: {report.envelope.parent_continuation_sha256 or 'NOT_APPLICABLE'}",
        f"- Watchdog: {report.envelope.watchdog_status} | correction budget: {report.envelope.correction_attempt}/{report.envelope.correction_budget}",
        f"- Gate: **{report.envelope.gating_status}** | action: {report.envelope.current_action}",
        "",
        "## Physics core",
        "",
    ]
    core_values = [
        ("Total energy", core.total_energy), ("Delta E", core.delta_energy),
        ("Dispersion energy", core.dispersion_energy), ("EPS_SCF", core.eps_scf),
        ("Last SCF residual", core.last_scf_residual),
        ("Max |r-space charge|", core.max_rspace_charge),
        ("Integrated spin density", core.integrated_spin_density),
        ("Target multiplicity", core.target_multiplicity), ("Measured <S^2>", core.measured_s2),
        ("Engine warning count", core.engine_warning_count),
    ]
    for label, metric in core_values:
        lines.append(f"- {label}: {_metric_text(metric)}")
    if core.key_population_summary:
        lines.append("- Key population summary: " + json.dumps(_serialize(core.key_population_summary), ensure_ascii=False, sort_keys=True))
    if core.geometry_health:
        lines.append("- Geometry health: " + json.dumps(_serialize(core.geometry_health), ensure_ascii=False, sort_keys=True))
    if detail == "snapshot":
        lines.extend(["", "## Family sections", ""])
        lines.append("- " + (", ".join(report.family_names) if report.family_names else "No family section detected"))
    else:
        sections_to_render = report.sections
        if detail == "incident":
            incident_codes = {alert.code for alert in report.alerts}
            relevant = set()
            if any(code.startswith("D3_") for code in incident_codes):
                relevant.add("STATIC_SINGLE_POINT")
            if any("BAND" in code or "TS" in code for code in incident_codes):
                relevant.update({"TRANSITION_STATE", "VIBRATIONAL_ANALYSIS"})
            if any("METADYN" in code for code in incident_codes):
                relevant.add("ENHANCED_SAMPLING")
            if any("OPT" in code or "GEOMETRY" in code for code in incident_codes):
                relevant.add("OPTIMIZATION")
            if not relevant:
                relevant = set(report.family_names)
            sections_to_render = [item for item in report.sections if item.family in relevant]
        for section in sections_to_render:
            lines.extend(["", f"## {section.family}"])
            if section.task_types:
                lines.append("- Task types: " + ", ".join(section.task_types))
            for label, value in _section_metric_rows(section):
                lines.append(f"- {label}: {value}")
    if report.alerts:
        lines.extend(["", "## Alerts"])
        for alert in report.alerts:
            suffix = f" (line {alert.source_line})" if alert.source_line else ""
            lines.append(f"- **[{alert.severity}] {alert.code}**{suffix}: {alert.message}")
    elif detail != "snapshot":
        lines.extend(["", "## Alerts", "- No parser or reporting alerts."])
    lines.extend(["", "## Provenance", ""])
    for item in report.envelope.input_artifacts:
        lines.append(f"- Input artifact: {item.get('path', 'unknown')} -- SHA-256 {item.get('sha256', 'UNKNOWN')}")
    for item in report.envelope.output_artifacts:
        lines.append(f"- Output artifact: {item.get('path', 'unknown')} -- SHA-256 {item.get('sha256', 'UNKNOWN')}")
    return lines


def render_markdown(report: CalculationReport) -> str:
    mode = report.envelope.trigger_mode
    detail = "snapshot" if mode is TriggerMode.MONITORING_SNAPSHOT else "full"
    if mode is TriggerMode.INCIDENT_GATE_REPORT:
        detail = "incident"
    return _ascii_safe_markdown("\n".join(_render_report_body(report, detail)).rstrip() + "\n")


def render_batch_markdown(reports: Sequence[CalculationReport]) -> str:
    ordered = sorted(reports, key=lambda item: (
        item.envelope.job_id or item.envelope.job_name or "",
        item.source_engine, ",".join(item.family_names),
    ))
    lines = [
        "# Calculation batch inspection", "",
        "| JobID | Job | Family | Status | Step | Energy (Ha) | Dispersion (Ha) | Max grad | RMS grad | Alerts | Gate |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for report in ordered:
        job_id = report.envelope.job_id or "NOT_PRINTED"
        job = report.envelope.job_name or (Path(report.source_log_path).name if report.source_log_path else "unnamed")
        families = ", ".join(report.family_names) or "UNCLASSIFIED"
        optimization = next((item for item in report.sections if isinstance(item, OptimizationSection)), None)
        if optimization is None:
            step, max_gradient, rms_gradient = "--", MetricValue.not_printed(), MetricValue.not_printed()
        else:
            observed_steps = _optimization_steps(optimization)
            step = str(observed_steps[-1]) if observed_steps else "--"
            max_gradient = _last_optimization_metric(optimization.force_convergence_matrix, "max_force")
            rms_gradient = _last_optimization_metric(optimization.rms_force_convergence_matrix, "rms_force", optimization.rms_force)
        alerts = ", ".join(alert.code for alert in report.alerts) if report.alerts else "0"
        cells = [
            job_id, job, families, report.status, step,
            _metric_text(report.physics_core.total_energy), _metric_text(report.physics_core.dispersion_energy),
            _metric_text(max_gradient), _metric_text(rms_gradient), alerts, report.envelope.gating_status,
        ]
        escaped = [str(value).replace("|", r"\|").replace("\n", " ") for value in cells]
        lines.append("| " + " | ".join(escaped) + " |")
    lines.extend(["", f"Total jobs: {len(ordered)}"])
    return _ascii_safe_markdown("\n".join(lines) + "\n")

def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_report_artifacts(reports: Sequence[CalculationReport], output_dir: str | Path) -> dict[str, Any]:
    """Write report.json and report.md with a terminal SHA-256 receipt."""
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)
    json_path, markdown_path = target / "report.json", target / "report.md"
    if len(reports) == 1:
        payload: Any = report_to_dict(reports[0])
        markdown = render_markdown(reports[0])
    else:
        payload = {"schema_version": "1.0.0", "reports": [report_to_dict(item) for item in reports]}
        markdown = render_batch_markdown(reports)
    manifest_path = target / "report.sha256.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    json_digest = sha256_file(json_path)
    markdown += "\n## Generated artifacts and SHA-256\n\n"
    markdown += f"- {json_path.resolve()} -- SHA-256: {json_digest}\n"
    markdown += f"- {markdown_path.resolve()} -- SHA-256: see {manifest_path.resolve()} (self-hash is intentionally not embedded)\n"
    markdown += f"- {manifest_path.resolve()} -- contains SHA-256 receipts for report.json and report.md\n"
    markdown = _ascii_safe_markdown(markdown)
    markdown_path.write_text(markdown, encoding="utf-8")
    markdown_digest = sha256_file(markdown_path)
    manifest = {
        "schema_version": "1.0.0",
        "artifacts": [
            {"path": str(json_path.resolve()), "sha256": json_digest},
            {"path": str(markdown_path.resolve()), "sha256": markdown_digest},
        ],
        "manifest_note": "The manifest does not hash itself; it provides non-recursive receipts for report.json and report.md.",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "report_json": str(json_path.resolve()),
        "report_json_sha256": json_digest,
        "report_markdown": str(markdown_path.resolve()),
        "report_markdown_sha256": markdown_digest,
        "sha256_manifest": str(manifest_path.resolve()),
        "sha256_manifest_sha256": sha256_file(manifest_path),
        "job_count": len(reports),
    }


__all__ = [
    "TriggerMode", "MetricState", "MetricValue", "ReportEnvelope",
    "PhysicsCoreSection", "StaticSinglePointSection", "OptimizationSection",
    "TransitionStateSection", "VibrationalSection", "MolecularDynamicsSection",
    "EnhancedSamplingSection", "SpectroscopyResponseSection",
    "MultiReplicaBatchSection", "ReportAlert", "CalculationReport",
    "report_to_dict", "report_json_schema", "export_json_schema",
    "render_markdown", "render_batch_markdown", "sha256_file",
    "write_report_artifacts",
]
