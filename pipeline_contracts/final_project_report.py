"""Gate and assemble a provenance-first final Project report.

This module deliberately adds no Artifact registry and no scientific parser.
It consumes frozen plan metadata, Data_analysis-verified Artifact records, and
subtask results whose quality status and source Artifact lineage are explicit.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
import shutil
from pathlib import Path
import uuid
from typing import Any, Mapping, Sequence

from .calculation_plan import CalculationPlan
from .data_analysis_artifact_readback import read_data_analysis_artifact
from .project_result_delivery import (
    ArtifactObjectRef,
    ProjectResultDeliveryRequest,
    RegisteredVisualizationExecutor,
    ResultDeliveryError,
    VisualizationRequest,
    _ensure_directory,
    _normalise_receipt,
    _register_derived,
    _safe_component,
    _verify_artifact,
    _write_new,
)

FINAL_REPORT_CONTRACT_ID = "final-project-report"
FINAL_REPORT_CONTRACT_VERSION = "1.0.0"
BLOCKED_WAITING_FOR_SUBTASKS = "BLOCKED_WAITING_FOR_SUBTASKS"
PARTIAL_INTERIM_REPORT = "PARTIAL_INTERIM_REPORT"
FULL_REPORT = "FULL_REPORT"
SCIENTIFIC_REVIEW_STATUS = "NOT_ASSESSED"
_UNDECLARED = "[未在已验证输入中声明]"
_HARTREE_TO_EV = 27.211386245988
_PASS_STATES = {"PASS", "PASSED", "ACCEPTED", "QUALIFIED"}
_COMPLETED_STATES = {"COMPLETED"}


class FinalProjectReportError(ValueError):
    """Raised when report inputs cannot be verified or violate the contract."""


@dataclass(frozen=True)
class FinalReportGateDecision:
    status: str
    allowed: bool
    report_mode: str | None
    missing_subtasks: tuple[Mapping[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "allowed": self.allowed,
            "report_mode": self.report_mode,
            "missing_subtasks": [dict(item) for item in self.missing_subtasks],
        }


@dataclass(frozen=True)
class FinalProjectReportRequest:
    project_id: str
    project_run_id: str
    all_tasks_completed: bool
    explicit_user_request: bool
    subtasks: tuple[Mapping[str, Any], ...]
    calculation_plan: Mapping[str, Any]
    calculation_plan_frozen: bool
    analysis_receipt: Mapping[str, Any]
    input_deck_parameters: Mapping[str, Any] = field(default_factory=dict)
    requested_visualizations: tuple[VisualizationRequest, ...] = ()

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "FinalProjectReportRequest":
        if not isinstance(value, Mapping):
            raise FinalProjectReportError("final report request must be a mapping")
        plan_value = value.get("calculation_plan")
        if isinstance(plan_value, CalculationPlan):
            plan = plan_value.as_dict()
        elif hasattr(plan_value, "as_dict") and callable(plan_value.as_dict):
            plan = plan_value.as_dict()
        elif isinstance(plan_value, Mapping):
            plan = dict(plan_value)
        else:
            raise FinalProjectReportError("calculation_plan must be a frozen CalculationPlan or mapping")
        metadata = plan.get("metadata") if isinstance(plan.get("metadata"), Mapping) else {}
        frozen = value.get(
            "calculation_plan_frozen",
            metadata.get("frozen") is True
            or str(metadata.get("freeze_status", "")).upper() == "FROZEN",
        )
        if type(frozen) is not bool:
            raise FinalProjectReportError("calculation_plan_frozen must be a boolean")
        tasks = value.get("subtasks", ())
        if not isinstance(tasks, (list, tuple)) or any(not isinstance(item, Mapping) for item in tasks):
            raise FinalProjectReportError("subtasks must be a sequence of task mappings")
        visualizations = value.get("requested_visualizations", ())
        if not isinstance(visualizations, (list, tuple)):
            raise FinalProjectReportError("requested_visualizations must be a sequence")
        parsed_visualizations = tuple(
            item if isinstance(item, VisualizationRequest) else VisualizationRequest.from_mapping(item)
            for item in visualizations
        )
        analysis_receipt = value.get("analysis_receipt")
        if not isinstance(analysis_receipt, Mapping):
            raise FinalProjectReportError("analysis_receipt must be a mapping")
        deck = value.get("input_deck_parameters") or {}
        if not isinstance(deck, Mapping):
            raise FinalProjectReportError("input_deck_parameters must be a mapping")
        return cls(
            project_id=str(value.get("project_id") or ""),
            project_run_id=str(value.get("project_run_id") or ""),
            all_tasks_completed=value.get("all_tasks_completed") is True,
            explicit_user_request=value.get("explicit_user_request") is True,
            subtasks=tuple(dict(item) for item in tasks),
            calculation_plan=plan,
            calculation_plan_frozen=frozen,
            analysis_receipt=dict(analysis_receipt),
            input_deck_parameters=dict(deck),
            requested_visualizations=parsed_visualizations,
        )


@dataclass(frozen=True)
class FinalProjectReportResult:
    status: str
    report_mode: str | None
    gate: FinalReportGateDecision
    deliverables: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    visualization_artifacts: tuple[Mapping[str, Any], ...] = ()
    visualization_bundle: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_id": FINAL_REPORT_CONTRACT_ID,
            "contract_version": FINAL_REPORT_CONTRACT_VERSION,
            "status": self.status,
            "report_mode": self.report_mode,
            "gate": self.gate.to_dict(),
            "deliverables": {key: dict(value) for key, value in self.deliverables.items()},
            "visualization_artifacts": [dict(item) for item in self.visualization_artifacts],
            "visualization_bundle": dict(self.visualization_bundle),
            "warnings": list(self.warnings),
        }


def _first_value(mapping: Mapping[str, Any], names: Sequence[str]) -> Any:
    for name in names:
        value = mapping.get(name)
        if value is not None and value != "":
            return value
    return None


def _task_status(task: Mapping[str, Any]) -> str:
    value = _first_value(task, ("status", "task_status", "slurm_terminal_state", "slurm_state", "state"))
    return str(value or "MISSING").strip().upper()


def _quality_mapping(task: Mapping[str, Any]) -> Mapping[str, Any]:
    for key in ("qc", "quality_check", "quality", "qc_result"):
        value = task.get(key)
        if isinstance(value, Mapping):
            return value
    parsed = task.get("parsed_results")
    if isinstance(parsed, Mapping):
        for key in ("qc", "quality_check"):
            value = parsed.get(key)
            if isinstance(value, Mapping):
                return value
    return {}


def _quality_status(task: Mapping[str, Any]) -> str:
    qc = _quality_mapping(task)
    value = _first_value(qc, ("status", "result", "outcome"))
    if value is None:
        value = _first_value(task, ("quality_status", "qc_status", "quality_check_status"))
    return str(value or "MISSING").strip().upper()


def _task_complete_and_passed(task: Mapping[str, Any]) -> bool:
    return _task_status(task) in _COMPLETED_STATES and _quality_status(task) in _PASS_STATES


def _task_label(task: Mapping[str, Any], index: int) -> str:
    return str(_first_value(task, ("task_id", "id", "subtask_id")) or f"subtask-{index + 1}")


def _missing_task_entries(subtasks: Sequence[Mapping[str, Any]]) -> tuple[Mapping[str, Any], ...]:
    missing: list[Mapping[str, Any]] = []
    for index, task in enumerate(subtasks):
        if not _task_complete_and_passed(task):
            status = _task_status(task)
            qc_status = _quality_status(task)
            reasons = []
            if status not in _COMPLETED_STATES:
                reasons.append(f"task status is {status}")
            if qc_status not in _PASS_STATES:
                reasons.append(f"quality status is {qc_status}")
            missing.append({
                "task_id": _task_label(task, index),
                "status": status,
                "quality_status": qc_status,
                "reason": "; ".join(reasons),
            })
    if not subtasks:
        missing.append({
            "task_id": "[子任务清单未提供]",
            "status": "MISSING",
            "quality_status": "MISSING",
            "reason": "no subtask records were supplied",
        })
    return tuple(missing)


def evaluate_final_report_gate(
    *,
    all_tasks_completed: bool,
    explicit_user_request: bool,
    subtasks: Sequence[Mapping[str, Any]],
) -> FinalReportGateDecision:
    """Allow a full report only for an explicitly complete, QC-passed task set.

    An explicit user request permits an interim report, which is always labelled
    PARTIAL_INTERIM_REPORT and carries the exact missing-subtask list.
    """
    task_rows = tuple(item for item in subtasks if isinstance(item, Mapping))
    missing = _missing_task_entries(task_rows)
    if all_tasks_completed is True and task_rows and not missing:
        return FinalReportGateDecision(
            status="ALLOWED",
            allowed=True,
            report_mode=FULL_REPORT,
            missing_subtasks=(),
        )
    if explicit_user_request is True:
        return FinalReportGateDecision(
            status="ALLOWED_PARTIAL",
            allowed=True,
            report_mode=PARTIAL_INTERIM_REPORT,
            missing_subtasks=missing,
        )
    return FinalReportGateDecision(
        status=BLOCKED_WAITING_FOR_SUBTASKS,
        allowed=False,
        report_mode=None,
        missing_subtasks=missing,
    )


def _json_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _flatten_mapping(mapping: Mapping[str, Any]) -> list[tuple[str, Any]]:
    flattened: list[tuple[str, Any]] = []
    for key, value in mapping.items():
        flattened.append((str(key), value))
        if isinstance(value, Mapping):
            flattened.extend(_flatten_mapping(value))
    return flattened


def _normalise_key(value: str) -> str:
    return "".join(character.lower() for character in value if character.isalnum())


_CP2K_METHOD_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("软件及版本", ("cp2k_version", "software_version", "program_version", "version")),
    ("DFT 泛函", ("functional", "xc_functional", "exchange_correlation", "xc")),
    ("色散校正", ("dispersion_correction", "dispersion", "vdw_method", "vdw")),
    ("基组", ("basis_set", "basis_sets", "orbital_basis", "basis")),
    ("赝势", ("pseudopotential", "pseudo_potential", "potential_file", "potential")),
    ("平面波截断能 CUTOFF", ("cutoff", "cutoff_ry", "cutoff_ev", "plane_wave_cutoff")),
    ("相对截断能 REL_CUTOFF", ("rel_cutoff", "relative_cutoff", "rel_cutoff_ry")),
    ("SCF 收敛判据", ("eps_scf", "scf_tolerance", "scf_convergence", "convergence_criteria")),
    ("展宽参数", ("smearing", "smearing_width", "electronic_temperature", "fermi_dirac")),
    ("混合参数", ("mixing", "mixing_parameter", "alpha", "broyden_mixing")),
    ("晶胞参数", ("cell", "cell_parameters", "lattice", "lattice_vectors", "abc")),
    ("边界条件与 Poisson 求解器", ("periodicity", "boundary_conditions", "poisson_solver", "poisson", "mt")),
    ("几何优化器设置", ("optimizer", "optimization", "geometry_optimizer", "geo_opt")),
)
_ORCA_METHOD_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("软件及版本", ("software_version", "program_version", "version")),
    ("任务类型", ("task_type", "operation", "calculation_type")),
    ("分子电荷", ("charge", "molecular_charge")),
    ("自旋多重度", ("multiplicity", "spin_multiplicity")),
    ("DFT 泛函", ("functional", "xc_functional", "exchange_correlation", "xc")),
    ("色散校正", ("dispersion_correction", "dispersion", "dispersion_model")),
    ("基组", ("basis_set", "basis", "orbital_basis")),
    ("溶剂化模型", ("solvation_model", "solvation", "solvent_model")),
    ("积分网格", ("grid", "defgrid", "integration_grid")),
    ("RI/RIJCOSX 近似", ("ri_approximation", "ri", "rijcosx", "ri_jk")),
    ("辅助基组", ("aux_basis", "auxiliary_basis", "jaux_basis", "caux_basis")),
    ("收敛判据", ("convergence_criteria", "convergence")),
    ("热化学温度", ("temperature", "thermochemistry_temperature")),
    ("热化学压力", ("pressure", "thermochemistry_pressure")),
    ("准谐低频截断", ("low_frequency_cutoff", "quasi_harmonic_cutoff")),
    ("波函数导出与电子结构分析", ("orca_2mkl", "molden_export", "population_analysis", "bond_order_analysis", "analysis_modules")),
)
_LAMMPS_METHOD_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("软件及版本", ("software_version", "version", "lammps_version")),
    ("力场家族", ("force_field_family", "family")),
    ("势函数文件", ("potential_files", "potential_file_hashes", "files")),
    ("LAMMPS 单位制", ("units", "unit_style")),
    ("原子类型与边界条件", ("atom_style", "boundary", "periodicity", "boundary_conditions")),
    ("模拟盒尺寸", ("box_dimensions", "simulation_box", "box_size", "cell")),
    ("系综与控温/控压", ("ensemble", "thermostat", "barostat")),
    ("时间步长", ("timestep",)),
    ("截断半径", ("pair_cutoff", "pair_style_cutoff")),
    ("长程静电求解器", ("kspace_style", "long_range_solver")),
    ("长程求解精度", ("kspace_accuracy", "kspace_tolerance", "ewald_accuracy")),
    ("能量最小化能量容差", ("etol", "energy_tolerance")),
    ("能量最小化力容差", ("ftol", "force_tolerance")),
    ("最大迭代数/评估数", ("maxiter", "maxeval", "maximum_iterations", "maximum_evaluations")),
    ("模拟总步数", ("run_steps", "steps", "total_steps")),
    ("平衡步数", ("equilibration_steps", "equil_steps")),
    ("生产/采样步数", ("production_steps", "sampling_steps")),
    ("编译包", ("required_packages", "packages")),
)


def _detect_methods_engine(plan: Mapping[str, Any], sources: Sequence[Mapping[str, Any]]) -> str:
    method = plan.get("method") if isinstance(plan.get("method"), Mapping) else {}
    execution = plan.get("execution") if isinstance(plan.get("execution"), Mapping) else {}
    metadata = plan.get("metadata") if isinstance(plan.get("metadata"), Mapping) else {}
    explicit_values = [
        method.get("engine_name"),
        plan.get("engine_name"),
        execution.get("engine_name"),
        metadata.get("engine_name"),
        *(source.get("engine_name") for source in sources),
    ]
    for candidate in explicit_values:
        value = str(candidate or "").strip().casefold()
        if not value:
            continue
        if "orca" in value:
            return "orca"
        if "lammps" in value:
            return "lammps"
        if "cp2k" in value:
            return "cp2k"
        raise FinalProjectReportError(
            f"unsupported engine_name {candidate!r}; refusing CP2K field-table fallback"
        )

    # Legacy CP2K plans may identify the executable using software/backend fields.
    candidates: list[Any] = []
    for source in sources:
        for key in ("engine", "software", "software_name", "program"):
            candidates.append(source.get(key))
    candidates.extend((execution.get("backend"), plan.get("software"), plan.get("software_name")))
    for candidate in candidates:
        value = str(candidate or "").casefold()
        if "orca" in value:
            return "orca"
        if "lammps" in value:
            return "lammps"
        if "cp2k" in value:
            return "cp2k"
    return "cp2k"

_METHOD_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("软件及版本", ("cp2k_version", "software_version", "program_version", "version")),
    ("DFT 泛函", ("functional", "xc_functional", "exchange_correlation", "xc")),
    ("色散校正", ("dispersion_correction", "dispersion", "vdw_method", "vdw")),
    ("基组", ("basis_set", "basis_sets", "orbital_basis", "basis")),
    ("赝势", ("pseudopotential", "pseudo_potential", "potential_file", "potential")),
    ("平面波截断能 CUTOFF", ("cutoff", "cutoff_ry", "cutoff_ev", "plane_wave_cutoff")),
    ("相对截断能 REL_CUTOFF", ("rel_cutoff", "relative_cutoff", "rel_cutoff_ry")),
    ("SCF 收敛判据", ("eps_scf", "scf_tolerance", "scf_convergence", "convergence_criteria")),
    ("展宽参数", ("smearing", "smearing_width", "electronic_temperature", "fermi_dirac")),
    ("混合参数", ("mixing", "mixing_parameter", "alpha", "broyden_mixing")),
    ("晶胞参数", ("cell", "cell_parameters", "lattice", "lattice_vectors", "abc")),
    ("边界条件与 Poisson 求解器", ("periodicity", "boundary_conditions", "poisson_solver", "poisson", "mt")),
    ("几何优化器设置", ("optimizer", "optimization", "geometry_optimizer", "geo_opt")),
)


def _method_sources(
    plan: Mapping[str, Any],
    deck: Mapping[str, Any],
    artifacts: Sequence[Any],
    trusted_results: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    sources: list[Mapping[str, Any]] = []
    if deck:
        sources.append(deck)
    for key in ("method", "structure", "execution"):
        value = plan.get(key)
        if isinstance(value, Mapping):
            sources.append(value)
    for item in artifacts:
        record = item.record if hasattr(item, "record") else {}
        if isinstance(record, Mapping):
            sources.append(record)
            provenance = record.get("provenance")
            if isinstance(provenance, Mapping):
                sources.append(provenance)
    sources.extend(trusted_results)
    return sources


def _extract_method_value(sources: Sequence[Mapping[str, Any]], aliases: Sequence[str]) -> Any:
    wanted = {_normalise_key(alias) for alias in aliases}
    for source in sources:
        for key, value in _flatten_mapping(source):
            if _normalise_key(key) in wanted and value is not None and value != "":
                return value
    return None


def _build_methods_markdown(
    *,
    report_mode: str,
    plan: Mapping[str, Any],
    sources: Sequence[Mapping[str, Any]],
    missing_subtasks: Sequence[Mapping[str, Any]],
) -> str:
    title_suffix = f" — {PARTIAL_INTERIM_REPORT}" if report_mode == PARTIAL_INTERIM_REPORT else ""
    engine_name = _detect_methods_engine(plan, sources)
    fields = {
        "cp2k": _CP2K_METHOD_FIELDS,
        "orca": _ORCA_METHOD_FIELDS,
        "lammps": _LAMMPS_METHOD_FIELDS,
    }[engine_name]
    lines = [
        f"# 计算方法章节草稿{title_suffix}",
        "",
        f"- Report mode: {report_mode}",
        f"- Engine: {engine_name.upper()}",
        f"- Calculation plan: {plan.get('plan_id') or _UNDECLARED}",
        f"- Scientific review: {SCIENTIFIC_REVIEW_STATUS}",
        "",
        "以下内容仅整理冻结方案、显式输入 deck 参数及 Data_analysis 已验证记录中出现的信息；未声明字段不作默认补全。",
        "",
        "| 方法项目 | 已验证记录中的值 |",
        "|---|---|",
    ]
    for label, aliases in fields:
        value = _extract_method_value(sources, aliases)
        lines.append(f"| {label} | {_json_value(value) if value is not None else _UNDECLARED} |")
    if missing_subtasks:
        lines += ["", "## 缺失子任务", ""]
        for item in missing_subtasks:
            lines.append(f"- {item.get('task_id')}: {item.get('reason')}")
    lines += [
        "",
        "## 方法信息边界",
        "",
        "本章节是基于已验证元数据形成的草稿。缺失字段表示当前输入/记录未声明，不代表采用任何软件默认值。",
    ]
    citation_spec: dict[str, Any] = {}
    for source in sources:
        citation_spec.update(source)
    citation_spec["engine_name"] = engine_name
    from .method_citations import resolve_method_citations
    resolved = resolve_method_citations(engine_name, citation_spec)
    if resolved["citation_numbers"]:
        lines += ["", "已解析的软件与方法学文献编号：" + ", ".join(resolved["citation_numbers"].values()) + "。"]
    lines += ["", resolved["references_markdown"].rstrip()]
    if resolved["unresolved_citations"]:
        lines += ["", "## Citations requiring author action", ""]
        lines.extend(f"- {item}" for item in resolved["unresolved_citations"])
    lines.append("")
    return "\n".join(lines)



def _parsed_result(task: Mapping[str, Any]) -> Mapping[str, Any]:
    for key in ("parsed_results", "analysis_result", "results", "result"):
        value = task.get(key)
        if isinstance(value, Mapping):
            return value
    return {}


def _artifact_ids_from_value(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, str) and value.strip():
        found.append(value.strip())
    elif isinstance(value, Mapping):
        nested = value.get("object_ref")
        if isinstance(nested, Mapping):
            candidate = nested.get("object_id")
            if candidate:
                found.append(str(candidate))
        candidate = value.get("artifact_id") or value.get("object_id")
        if candidate:
            found.append(str(candidate))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.extend(_artifact_ids_from_value(item))
    return found


def _task_artifact_ids(task: Mapping[str, Any]) -> list[str]:
    result = _parsed_result(task)
    values: list[str] = []
    for source in (task, result):
        for key in ("result_artifact_ids", "artifact_ids", "source_artifact_ids", "artifact_id", "source_artifact_id"):
            if key in source:
                values.extend(_artifact_ids_from_value(source.get(key)))
    return list(dict.fromkeys(values))


def _lookup_value(sources: Sequence[Mapping[str, Any]], aliases: Sequence[str]) -> Any:
    wanted = {_normalise_key(alias) for alias in aliases}
    for source in sources:
        for key, value in source.items():
            if _normalise_key(str(key)) in wanted and value is not None and value != "":
                return value
    return None


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _subtask_rows(
    subtasks: Sequence[Mapping[str, Any]],
    known_artifact_ids: set[str],
) -> tuple[list[dict[str, Any]], list[Mapping[str, Any]]]:
    rows: list[dict[str, Any]] = []
    trusted_results: list[Mapping[str, Any]] = []
    for index, task in enumerate(subtasks):
        parsed = _parsed_result(task)
        linked_ids = _task_artifact_ids(task)
        linked_verified = bool(linked_ids) and all(item in known_artifact_ids for item in linked_ids)
        trusted = _quality_status(task) in _PASS_STATES and linked_verified
        if trusted:
            trusted_results.append(parsed)
        result_sources = [parsed] if trusted else []
        energy_ha = _finite_number(_lookup_value(result_sources, (
            "total_energy_ha", "total_energy_hartree", "energy_ha", "energy_hartree", "total_energy_h",
        )))
        energy_ev = _finite_number(_lookup_value(result_sources, (
            "total_energy_ev", "energy_ev",
        )))
        if energy_ev is None and energy_ha is not None:
            energy_ev = energy_ha * _HARTREE_TO_EV
        if energy_ha is None and energy_ev is not None:
            energy_ha = energy_ev / _HARTREE_TO_EV
        scf_steps = _lookup_value(result_sources, ("scf_steps", "scf_step_count", "number_of_scf_steps"))
        optimization_steps = _lookup_value(result_sources, (
            "optimization_steps", "geometry_optimization_steps", "geo_opt_steps", "optimization_step_count",
        ))
        convergence = _lookup_value(result_sources, (
            "convergence_status", "scf_convergence_status", "converged", "scf_converged",
        ))
        if isinstance(convergence, bool):
            convergence = "CONVERGED" if convergence else "NOT_CONVERGED"
        if convergence is not None:
            convergence = str(convergence)
        cp2k_version = _lookup_value(result_sources, ("cp2k_version", "software_version", "program_version"))
        if cp2k_version is None and trusted:
            cp2k_version = _lookup_value([task], ("cp2k_version", "software_version"))
        qc = _quality_mapping(task)
        qc_grade = _first_value(qc, ("grade", "quality_grade", "level"))
        if qc_grade is None:
            qc_grade = _first_value(task, ("quality_grade", "qc_grade"))
        rows.append({
            "task_id": _task_label(task, index),
            "system": _first_value(task, ("system", "system_name", "structure_id")) or (
                _first_value(parsed, ("system", "system_name")) if trusted else None
            ),
            "spin_multiplicity": _first_value(task, ("spin_multiplicity", "multiplicity")) or (
                _first_value(parsed, ("spin_multiplicity", "multiplicity")) if trusted else None
            ),
            "calculation_type": _first_value(task, ("calculation_type", "calculation", "operation")),
            "slurm_terminal_state": _first_value(task, ("slurm_terminal_state", "slurm_state", "state", "status")),
            "quality_grade": qc_grade or _quality_status(task),
            "cp2k_version": cp2k_version,
            "total_energy_ha": energy_ha,
            "total_energy_ev": energy_ev,
            "scf_steps": scf_steps,
            "optimization_steps": optimization_steps,
            "convergence_status": convergence,
            "result_trusted": trusted,
            "artifact_ids": linked_ids,
        })
    return rows, trusted_results


def _artifact_provenance_rows(artifacts: Sequence[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in artifacts:
        reference = item.reference
        rows.append({
            "artifact_id": reference.object_id,
            "role": reference.role,
            "format_id": reference.format_id,
            "size_bytes": reference.size_bytes,
            "sha256": reference.sha256,
            "parent_artifact_ids": list(reference.parent_artifact_ids or ()),
        })
    return rows


def _write_workbook(
    path: Path,
    *,
    project_id: str,
    project_run_id: str,
    generated_at: str,
    report_mode: str,
    completed_count: int,
    total_count: int,
    missing_subtasks: Sequence[Mapping[str, Any]],
    task_rows: Sequence[Mapping[str, Any]],
    provenance_rows: Sequence[Mapping[str, Any]],
) -> None:
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise FinalProjectReportError("openpyxl is required to generate project_results_summary.xlsx") from exc
    workbook = Workbook()
    overview = workbook.active
    overview.title = "Overview"
    overview.append(["Field", "Value"])
    overview_rows = [
        ("Project ID", project_id),
        ("Run ID", project_run_id),
        ("Generated At", generated_at),
        ("Plan Completion", f"{completed_count}/{total_count}"),
        ("Report Mode", report_mode),
        ("Scientific Review", SCIENTIFIC_REVIEW_STATUS),
        ("Missing Subtasks", "; ".join(str(item.get("task_id")) for item in missing_subtasks) or "None"),
    ]
    for row in overview_rows:
        overview.append(list(row))

    subtask_sheet = workbook.create_sheet("Subtask_Results")
    subtask_headers = [
        "task_id", "system", "spin_multiplicity", "calculation_type",
        "slurm_terminal_state", "quality_grade", "cp2k_version",
        "total_energy_ha", "total_energy_ev", "scf_steps",
        "optimization_steps", "convergence_status",
    ]
    subtask_sheet.append(subtask_headers)
    for row in task_rows:
        subtask_sheet.append([row.get(header) for header in subtask_headers])
    subtask_sheet.freeze_panes = "A2"
    if task_rows:
        subtask_sheet.auto_filter.ref = subtask_sheet.dimensions

    provenance_sheet = workbook.create_sheet("Artifact_Provenance")
    provenance_headers = [
        "artifact_id", "role", "format_id", "size_bytes", "sha256", "parent_artifact_ids",
    ]
    provenance_sheet.append(provenance_headers)
    for row in provenance_rows:
        provenance_sheet.append([
            row.get("artifact_id"), row.get("role"), row.get("format_id"),
            row.get("size_bytes"), row.get("sha256"),
            json.dumps(row.get("parent_artifact_ids") or [], ensure_ascii=False),
        ])
    provenance_sheet.freeze_panes = "A2"
    if provenance_rows:
        provenance_sheet.auto_filter.ref = provenance_sheet.dimensions
    workbook.save(path)
    workbook.close()


def _build_conclusions(
    *,
    report_mode: str,
    rows: Sequence[Mapping[str, Any]],
    missing_subtasks: Sequence[Mapping[str, Any]],
) -> str:
    title_suffix = f" — {PARTIAL_INTERIM_REPORT}" if report_mode == PARTIAL_INTERIM_REPORT else ""
    lines = [
        f"# 计算结论章节草稿{title_suffix}",
        "",
        f"- Report mode: {report_mode}",
        f"- scientific_review: {SCIENTIFIC_REVIEW_STATUS}",
        "",
        "## 已验真子任务记录",
        "",
    ]
    trusted_rows = [row for row in rows if row.get("result_trusted")]
    if trusted_rows:
        lines += [
            "| 子任务 | 体系 | 自旋多重度 | 总能量 (Ha) | 总能量 (eV) | SCF/收敛 |",
            "|---|---|---:|---:|---:|---|",
        ]
        for row in trusted_rows:
            energy_ha = row.get("total_energy_ha")
            energy_ev = row.get("total_energy_ev")
            lines.append(
                f"| {row.get('task_id')} | {row.get('system') or '未记录'} | "
                f"{row.get('spin_multiplicity') if row.get('spin_multiplicity') is not None else '未记录'} | "
                f"{energy_ha if energy_ha is not None else '未记录'} | "
                f"{energy_ev if energy_ev is not None else '未记录'} | "
                f"{row.get('convergence_status') or '未记录'} |"
            )
    else:
        lines.append("当前没有同时满足质检通过且关联到已验证源 Artifact 的解析结果可用于结论。")
    nonconverged = [
        row for row in trusted_rows
        if str(row.get("convergence_status") or "").strip().upper() in {"NOT_CONVERGED", "FAILED", "UNCONVERGED"}
    ]
    if nonconverged:
        lines += ["", "## 未收敛记录", ""]
        for row in nonconverged:
            lines.append(f"- {row.get('task_id')}：记录的收敛状态为 {row.get('convergence_status')}。")
    if missing_subtasks:
        lines += ["", "## 对结论完整性的限制", ""]
        for item in missing_subtasks:
            lines.append(f"- {item.get('task_id')}：{item.get('reason')}。")
    else:
        lines += ["", "## 对结论完整性的限制", "", "- 门控输入声明所有子任务均已完成且质检通过。"]
    lines += [
        "",
        "## 科学解释边界",
        "",
        "- 不同组成、不同电荷态或不同计算设置下的总能量不应直接排序为稳定性结论；本草稿仅报告源记录中的数值。",
        "- 未提供的能量、收敛状态、结构归属和物理解释均不作推断。",
        f"- scientific_review: {SCIENTIFIC_REVIEW_STATUS}；本草稿不替代人工科学审稿或 Owner 批准。",
        "",
    ]
    return "\n".join(lines)


def _artifact_summary(item: Any) -> dict[str, Any]:
    reference = item.reference
    return {
        "artifact_id": reference.object_id,
        "object_ref": reference.to_object_ref(),
        "role": reference.role,
        "format_id": reference.format_id,
        "size_bytes": reference.size_bytes,
        "sha256": reference.sha256,
        "parent_artifact_ids": list(reference.parent_artifact_ids or ()),
        "verified_readback": True,
    }


def _run_visualizations(
    *,
    requests: Sequence[VisualizationRequest],
    executor: RegisteredVisualizationExecutor | None,
    verified_artifacts: Mapping[str, Any],
    output_dir: Path,
    data_analysis_api: Any,
    project_root: Path,
    delivery_request: ProjectResultDeliveryRequest,
    operation_context: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    records: list[dict[str, Any]] = []
    registered: list[dict[str, Any]] = []
    if not requests:
        return records, registered
    if executor is None or not callable(getattr(executor, "list_registered_operations", None)):
        for request in requests:
            records.append({
                "operation_id": request.operation_id,
                "operation_version": request.operation_version,
                "status": "VISUALIZATION_CAPABILITY_UNAVAILABLE",
                "reason": "no registered visualization executor/catalog is available; no chart was generated",
            })
        return records, registered
    try:
        catalog = executor.list_registered_operations()
    except Exception as exc:
        catalog = ()
        catalog_error = f"{type(exc).__name__}: {exc}"
    else:
        catalog_error = ""
    descriptors = {
        str(item.get("operation_id")): item
        for item in catalog
        if isinstance(item, Mapping) and item.get("operation_id")
    }
    visual_dir = output_dir / "visualizations"
    _ensure_directory(project_root, visual_dir)
    pdos_group_counts: dict[str, int] = {}
    for request in requests:
        if request.operation_id == "dft.pdos.plot":
            group = str(request.parameters.get("plot_group") or "pdos")
            pdos_group_counts[group] = pdos_group_counts.get(group, 0) + 1
    for request in requests:
        descriptor = descriptors.get(request.operation_id)
        if (
            descriptor is None
            or descriptor.get("status") != "implemented"
            or descriptor.get("delivery_kind") not in {"visualization", "export"}
            or (
                descriptor.get("operation_version")
                and descriptor.get("operation_version") != request.operation_version
            )
        ):
            records.append({
                "operation_id": request.operation_id,
                "operation_version": request.operation_version,
                "status": "VISUALIZATION_CAPABILITY_UNAVAILABLE",
                "reason": (
                    catalog_error or "requested operation is not registered as an implemented visualization/export"
                ),
            })
            continue
        missing_ids = [item for item in request.input_artifact_ids if item not in verified_artifacts]
        if missing_ids:
            records.append({
                "operation_id": request.operation_id,
                "operation_version": request.operation_version,
                "status": "VISUALIZATION_CAPABILITY_UNAVAILABLE",
                "reason": f"input Artifacts are not in the verified report scope: {missing_ids}",
            })
            continue
        try:
            execution_parameters = dict(request.parameters)
            execution_parameters["source_artifact_ids"] = list(request.input_artifact_ids)
            execution_parameters["_project_root"] = str(project_root)
            execution = executor.execute(
                descriptor,
                input_paths=[verified_artifacts[item].path for item in request.input_artifact_ids],
                output_dir=visual_dir,
                parameters=execution_parameters,
            )
            if not isinstance(execution, Mapping):
                raise FinalProjectReportError("registered renderer returned a non-object result")

            # Enforce the publication Source Data contract on every plot.
            # The executor's claim is never trusted without a second canonical
            # Data_analysis read-back here.
            source_data_rows = execution.get("source_data_artifacts") or ()
            verified_source_data: list[dict[str, Any]] = []
            if isinstance(source_data_rows, (list, tuple)):
                for source_item in source_data_rows:
                    if not isinstance(source_item, Mapping):
                        continue
                    source_id = source_item.get("source_data_artifact_id") or source_item.get("artifact_id")
                    source_sha = source_item.get("source_data_sha256") or source_item.get("sha256")
                    source_format = source_item.get("source_data_format") or source_item.get("format_id")
                    if not (isinstance(source_id, str) and source_id
                            and isinstance(source_sha, str) and len(source_sha) == 64
                            and isinstance(source_format, str) and source_format):
                        continue
                    source_readback = read_data_analysis_artifact(
                        source_id, project_root=project_root, api=data_analysis_api,
                        expected_sha256=source_sha,
                    )
                    if not source_readback.verified or source_readback.format_id != source_format:
                        raise FinalProjectReportError(
                            f"Source Data Artifact {source_id} failed independent format/hash read-back"
                        )
                    if not set(request.input_artifact_ids).issubset(set(source_readback.parent_artifact_ids)):
                        raise FinalProjectReportError(
                            f"Source Data Artifact {source_id} does not retain all selected source parents"
                        )
                    verified_source_data.append({
                        "source_data_artifact_id": source_readback.artifact_id,
                        "source_data_sha256": source_readback.sha256,
                        "source_data_format": source_readback.format_id,
                        "verified_readback": True,
                        "readback": source_readback.to_receipt(),
                    })
            missing_source_warning = None
            if not verified_source_data:
                missing_source_warning = {
                    "code": "MISSING_PLOT_SOURCE_DATA",
                    "message": "plot completed without a registered, independently verified companion Source Data Artifact; journal-grade reproducibility is not satisfied",
                }

            # DFT plotting operations register their own Data_analysis Artifacts.
            # Verify the complete parent chain and Provider-read-back bytes; do
            # not register a second copy or flatten Cube's intermediate lineage.
            provider_artifacts = execution.get("registered_artifacts")
            if provider_artifacts is not None:
                if not isinstance(provider_artifacts, (list, tuple)) or not provider_artifacts:
                    raise FinalProjectReportError("Data_analysis registered_artifacts must be a non-empty array")
                summaries: list[dict[str, Any]] = []
                verified_chain: dict[str, Any] = {}

                def verify_chain(artifact_id: str, active: set[str]) -> set[str]:
                    if artifact_id in active:
                        raise FinalProjectReportError(f"Data_analysis Artifact lineage cycle detected: {artifact_id}")
                    if artifact_id in verified_chain:
                        return set(verified_chain[artifact_id]["ancestors"])
                    readback = read_data_analysis_artifact(
                        artifact_id,
                        project_root=project_root,
                        api=data_analysis_api,
                    )
                    if not readback.verified:
                        raise FinalProjectReportError(f"Data_analysis Artifact read-back failed: {artifact_id}")
                    ancestors: set[str] = set()
                    for parent_id in readback.parent_artifact_ids:
                        ancestors.add(parent_id)
                        ancestors.update(verify_chain(parent_id, active | {artifact_id}))
                    verified_chain[artifact_id] = {"readback": readback, "ancestors": ancestors}
                    return set(ancestors)

                for item in provider_artifacts:
                    artifact_id = (
                        item if isinstance(item, str)
                        else item.get("artifact_id") or item.get("object_id")
                        if isinstance(item, Mapping) else None
                    )
                    if not isinstance(artifact_id, str) or not artifact_id:
                        raise FinalProjectReportError("Data_analysis registered visualization Artifact ID is missing")
                    ancestors = verify_chain(artifact_id, set())
                    if not set(request.input_artifact_ids).issubset(ancestors):
                        raise FinalProjectReportError(
                            f"Data_analysis visualization Artifact {artifact_id} does not retain all selected source parents"
                        )
                    readback = verified_chain[artifact_id]["readback"]
                    if isinstance(item, Mapping):
                        expected_sha = item.get("sha256")
                        if expected_sha and str(expected_sha).lower() != readback.sha256.lower():
                            raise FinalProjectReportError(
                                f"Data_analysis visualization Artifact SHA-256 descriptor mismatch: {artifact_id}"
                            )
                    record = dict(readback.record)
                    summary = {
                        "artifact_id": readback.artifact_id,
                        "object_ref": {
                            "object_type": "DataAnalysisArtifact",
                            "object_id": readback.artifact_id,
                            "schema_version": readback.schema_version,
                            "sha256": readback.sha256,
                        },
                        "role": str(record.get("role") or "figure"),
                        "format_id": readback.format_id,
                        "size_bytes": readback.size_bytes,
                        "sha256": readback.sha256,
                        "parent_artifact_ids": list(readback.parent_artifact_ids),
                        "verified_readback": True,
                        "readback": readback.to_receipt(),
                    }
                    visual_qa_report = item.get("visual_qa_report") if isinstance(item, Mapping) else None
                    if isinstance(visual_qa_report, Mapping):
                        summary["visual_qa_report"] = dict(visual_qa_report)
                        if item.get("visual_qa_report_artifact_id"):
                            summary["visual_qa_report_artifact_id"] = str(item["visual_qa_report_artifact_id"])
                    if request.operation_id == "dft.pdos.plot" and request.parameters.get("plot_group"):
                        original_name = str(record.get("original_name") or "")
                        suffix = Path(original_name).suffix.lower()
                        if suffix not in {".png", ".svg"}:
                            suffix = ".svg" if readback.format_id.casefold() in {"svg", "svg_image", "svg_document"} else ".png"
                        alias_stem = str(request.parameters["plot_group"])
                        if pdos_group_counts.get(alias_stem, 0) > 1:
                            task_group = str(request.parameters.get("subtask_group") or "")
                            alias_stem += "__" + hashlib.sha256(task_group.encode("utf-8")).hexdigest()[:8]
                        alias_name = alias_stem + suffix
                        alias_path = visual_dir / alias_name
                        shutil.copyfile(readback.resolved_path, alias_path)
                        summary["output_alias"] = alias_name
                    summaries.append(summary)
                    registered.append(summary)
                plot_warnings = list(execution.get("warnings") or ())
                if missing_source_warning:
                    plot_warnings.append(missing_source_warning)
                records.append({
                    "operation_id": request.operation_id,
                    "operation_version": request.operation_version,
                    "status": "COMPLETED" if verified_source_data else "COMPLETED_WITH_WARNINGS",
                    "artifacts": summaries,
                    "source_data_artifacts": verified_source_data,
                    **({
                        "source_data_artifact_id": verified_source_data[0]["source_data_artifact_id"],
                        "source_data_sha256": verified_source_data[0]["source_data_sha256"],
                        "source_data_format": verified_source_data[0]["source_data_format"],
                    } if len(verified_source_data) == 1 else {}),
                    "warnings": plot_warnings,
                })
                continue

            outputs = execution.get("outputs", ())
            if not isinstance(outputs, (list, tuple)) or not outputs:
                raise FinalProjectReportError("registered renderer returned no output files")
            summaries = []
            for output in outputs:
                if not isinstance(output, Mapping) or not output.get("path") or not output.get("format_id"):
                    raise FinalProjectReportError("renderer output requires path and format_id")
                path = Path(str(output["path"])).expanduser().resolve(strict=True)
                path.relative_to(visual_dir.resolve(strict=True))
                if not path.is_file() or path.is_symlink():
                    raise FinalProjectReportError("renderer output is not a regular file inside its output directory")
                parents = execution.get("source_artifact_ids") or list(request.input_artifact_ids)
                if not isinstance(parents, (list, tuple)) or not parents or any(
                    parent not in verified_artifacts for parent in parents
                ):
                    raise FinalProjectReportError("renderer parentage must use verified input Artifact IDs")
                artifact = _register_derived(
                    data_analysis_api,
                    project_root,
                    path,
                    source_artifact_ids=parents,
                    format_id=str(output["format_id"]),
                    role=str(output.get("role") or "figure"),
                    request=delivery_request,
                    operation={
                        **dict(operation_context),
                        "operation_id": request.operation_id,
                        "operation_version": request.operation_version,
                        "parameters": dict(request.parameters),
                    },
                    warnings=execution.get("warnings") or (),
                )
                summary = _artifact_summary(artifact)
                summaries.append(summary)
                registered.append(summary)
            plot_warnings = list(execution.get("warnings") or ())
            if missing_source_warning:
                plot_warnings.append(missing_source_warning)
            records.append({
                "operation_id": request.operation_id,
                "operation_version": request.operation_version,
                "status": "COMPLETED" if verified_source_data else "COMPLETED_WITH_WARNINGS",
                "artifacts": summaries,
                "source_data_artifacts": verified_source_data,
                **({
                    "source_data_artifact_id": verified_source_data[0]["source_data_artifact_id"],
                    "source_data_sha256": verified_source_data[0]["source_data_sha256"],
                    "source_data_format": verified_source_data[0]["source_data_format"],
                } if len(verified_source_data) == 1 else {}),
                "warnings": plot_warnings,
            })
        except Exception as exc:
            records.append({
                "operation_id": request.operation_id,
                "operation_version": request.operation_version,
                "status": "VISUALIZATION_RENDER_FAILED",
                "reason": f"{type(exc).__name__}: {exc}",
            })
    return records, registered


def generate_final_project_report(
    request: FinalProjectReportRequest | Mapping[str, Any],
    *,
    data_analysis_api: Any,
    project_root: str | Path,
    visualization_executor: RegisteredVisualizationExecutor | None = None,
    auto_discover_visualizations: bool = False,
) -> FinalProjectReportResult:
    """Generate and register the four-piece final or explicitly interim report.

    All original ArtifactRefs are verified through the same resolver, canonical
    record and byte-hash checks used by project_result_delivery.py. Every newly
    registered report Artifact is independently read back by that module's
    registration helper and then verified once more before being returned.
    """
    selected = (
        request if isinstance(request, FinalProjectReportRequest)
        else FinalProjectReportRequest.from_mapping(request)
    )
    gate = evaluate_final_report_gate(
        all_tasks_completed=selected.all_tasks_completed,
        explicit_user_request=selected.explicit_user_request,
        subtasks=selected.subtasks,
    )
    if not gate.allowed:
        return FinalProjectReportResult(
            status=BLOCKED_WAITING_FOR_SUBTASKS,
            report_mode=None,
            gate=gate,
        )
    if not selected.project_id.strip() or not selected.project_run_id.strip():
        raise FinalProjectReportError("project_id and project_run_id are required")
    if not selected.calculation_plan_frozen:
        raise FinalProjectReportError("a frozen CalculationPlan is required; no report was generated")
    root = Path(project_root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise FinalProjectReportError("Data_analysis project_root must be an existing directory")
    if not selected.calculation_plan:
        raise FinalProjectReportError("frozen CalculationPlan is empty")

    try:
        receipt = _normalise_receipt(selected.analysis_receipt)
    except ResultDeliveryError as exc:
        raise FinalProjectReportError(f"analysis receipt is invalid: {exc}") from exc
    if str(receipt.get("status", "")).lower() != "completed":
        raise FinalProjectReportError("Data_analysis AnalysisRun must be completed")
    qc = receipt.get("qc")
    if not isinstance(qc, Mapping) or str(qc.get("status", "")).upper() not in _PASS_STATES:
        raise FinalProjectReportError("Data_analysis AnalysisRun QC must be explicitly passed")
    if receipt.get("blocking_reasons"):
        raise FinalProjectReportError("Data_analysis AnalysisRun contains blocking reasons")
    if not receipt.get("derived_artifacts"):
        raise FinalProjectReportError("Data_analysis receipt contains no registered result Artifacts")

    delivery_request = ProjectResultDeliveryRequest(
        project_id=selected.project_id,
        project_run_id=selected.project_run_id,
        analysis_receipt=selected.analysis_receipt,
    )
    input_refs = tuple(
        ArtifactObjectRef.from_mapping(item, role="input")
        for item in receipt["consumed_input_artifacts"]
    )
    output_refs = tuple(
        ArtifactObjectRef.from_mapping(item, role="output")
        for item in receipt["derived_artifacts"]
    )
    verified_inputs = tuple(
        _verify_artifact(data_analysis_api, root, item, delivery_request)
        for item in input_refs
    )
    verified_outputs = tuple(
        _verify_artifact(data_analysis_api, root, item, delivery_request)
        for item in output_refs
    )
    verified_all = (*verified_inputs, *verified_outputs)
    verified_by_id = {item.reference.object_id: item for item in verified_all}
    if len(verified_by_id) != len(verified_all):
        raise FinalProjectReportError("duplicate Artifact IDs in verified report inputs")
    if not verified_by_id:
        raise FinalProjectReportError("no Data_analysis Artifacts were verified")

    task_rows, trusted_results = _subtask_rows(selected.subtasks, set(verified_by_id))
    plan = dict(selected.calculation_plan)
    metadata = plan.get("metadata") if isinstance(plan.get("metadata"), Mapping) else {}
    frozen_in_plan = (
        metadata.get("frozen") is True
        or str(metadata.get("freeze_status", "")).upper() == "FROZEN"
    )
    if not (selected.calculation_plan_frozen is True or frozen_in_plan):
        raise FinalProjectReportError("CalculationPlan freeze evidence is missing")
    plan_digest = hashlib.sha256(
        json.dumps(plan, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    operation_context = {
        "contract_id": FINAL_REPORT_CONTRACT_ID,
        "contract_version": FINAL_REPORT_CONTRACT_VERSION,
        "project_id": selected.project_id,
        "project_run_id": selected.project_run_id,
        "report_mode": gate.report_mode,
        "calculation_plan_sha256": plan_digest,
        "generated_at": generated_at,
    }
    output_dir = (
        root / "data" / "derived" / "final-project-reports"
        / f"{_safe_component(selected.project_id)}-{_safe_component(selected.project_run_id)}-{uuid.uuid4().hex[:8]}"
    )
    _ensure_directory(root, output_dir)

    visualization_requests = list(selected.requested_visualizations)
    default_request_builder = getattr(visualization_executor, "build_default_requests", None)
    if auto_discover_visualizations and callable(default_request_builder):
        task_ids_by_artifact: dict[str, str] = {}
        for task in selected.subtasks:
            task_id = str(task.get("task_id") or task.get("id") or "")
            for artifact_id in _task_artifact_ids(task):
                if task_id:
                    task_ids_by_artifact.setdefault(artifact_id, task_id)
        discovered = default_request_builder(
            verified_by_id,
            task_ids_by_artifact=task_ids_by_artifact,
            project_root=root,
        )
        existing_keys = {
            (item.operation_id, tuple(item.input_artifact_ids))
            for item in visualization_requests
        }
        for item in discovered:
            key = (item.operation_id, tuple(item.input_artifact_ids))
            if key not in existing_keys:
                visualization_requests.append(item)
                existing_keys.add(key)

    visual_records, visual_artifacts = _run_visualizations(
        requests=visualization_requests,
        executor=visualization_executor,
        verified_artifacts=verified_by_id,
        output_dir=output_dir,
        data_analysis_api=data_analysis_api,
        project_root=root,
        delivery_request=delivery_request,
        operation_context=operation_context,
    )
    if not visualization_requests:
        visual_status = "NOT_REQUESTED"
    elif any(item["status"] in {"COMPLETED", "COMPLETED_WITH_WARNINGS"} for item in visual_records):
        visual_status = "COMPLETED_WITH_WARNINGS" if any(
            item["status"] == "COMPLETED_WITH_WARNINGS" for item in visual_records
        ) else "COMPLETED"
    else:
        visual_status = "VISUALIZATION_CAPABILITY_UNAVAILABLE"

    source_ids = [item.reference.object_id for item in verified_all]
    method_sources = _method_sources(
        plan, selected.input_deck_parameters, verified_all, trusted_results
    )
    methods_markdown = _build_methods_markdown(
        report_mode=str(gate.report_mode),
        plan=plan,
        sources=method_sources,
        missing_subtasks=gate.missing_subtasks,
    )
    provenance_rows = _artifact_provenance_rows(verified_all)
    provenance_rows.extend({
        "artifact_id": item["artifact_id"],
        "role": item["role"],
        "format_id": item["format_id"],
        "size_bytes": item["size_bytes"],
        "sha256": item["sha256"],
        "parent_artifact_ids": item["parent_artifact_ids"],
    } for item in visual_artifacts)
    source_data_artifacts = [
        dict(source_item)
        for visual_record in visual_records
        for source_item in (visual_record.get("source_data_artifacts") or ())
        if isinstance(source_item, Mapping)
    ]
    provenance_rows.extend({
        "artifact_id": item["source_data_artifact_id"],
        "role": "plot_source_data",
        "format_id": item["source_data_format"],
        "sha256": item["source_data_sha256"],
        "parent_artifact_ids": list(item.get("readback", {}).get("parent_artifact_ids") or ()),
    } for item in source_data_artifacts)
    conclusions_markdown = _build_conclusions(
        report_mode=str(gate.report_mode),
        rows=task_rows,
        missing_subtasks=gate.missing_subtasks,
    )
    visualization_manifest = {
        "contract_id": FINAL_REPORT_CONTRACT_ID,
        "contract_version": FINAL_REPORT_CONTRACT_VERSION,
        "project_id": selected.project_id,
        "project_run_id": selected.project_run_id,
        "generated_at": generated_at,
        "report_mode": gate.report_mode,
        "status": visual_status,
        "requests": visual_records,
        "registered_visualization_artifacts": visual_artifacts,
        "registered_source_data_artifacts": source_data_artifacts,
        "unavailable_status": "VISUALIZATION_CAPABILITY_UNAVAILABLE",
        "note": "No chart is represented as generated unless a registered renderer produced and registered its output.",
    }

    methods_path = output_dir / "computational_methods.md"
    workbook_path = output_dir / "project_results_summary.xlsx"
    visualization_path = output_dir / "visualization_bundle.json"
    conclusions_path = output_dir / "scientific_conclusions.md"
    _write_new(methods_path, methods_markdown.encode("utf-8"))
    _write_workbook(
        workbook_path,
        project_id=selected.project_id,
        project_run_id=selected.project_run_id,
        generated_at=generated_at,
        report_mode=str(gate.report_mode),
        completed_count=sum(1 for task in selected.subtasks if _task_complete_and_passed(task)),
        total_count=len(selected.subtasks),
        missing_subtasks=gate.missing_subtasks,
        task_rows=task_rows,
        provenance_rows=provenance_rows,
    )
    _write_new(
        visualization_path,
        (json.dumps(visualization_manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8"),
    )
    _write_new(conclusions_path, conclusions_markdown.encode("utf-8"))

    deliverable_specs = (
        ("computational_methods.md", methods_path, "markdown", "computational_methods"),
        ("project_results_summary.xlsx", workbook_path, "xlsx", "results_workbook"),
        ("visualization_bundle", visualization_path, "json", "visualization_bundle"),
        ("scientific_conclusions.md", conclusions_path, "markdown", "scientific_conclusions"),
    )
    deliverables: dict[str, dict[str, Any]] = {}
    for name, path, format_id, role in deliverable_specs:
        registered = _register_derived(
            data_analysis_api,
            root,
            path,
            source_artifact_ids=source_ids,
            format_id=format_id,
            role=role,
            request=delivery_request,
            operation={
                **operation_context,
                "operation_id": "final_project_report.generate",
                "operation_version": FINAL_REPORT_CONTRACT_VERSION,
                "deliverable": name,
            },
            warnings=(
                ["Interim report: missing subtasks are listed and conclusions are provisional."]
                if gate.report_mode == PARTIAL_INTERIM_REPORT else ()
            ),
        )
        # A second independent pass guards against mutation after the registration helper returned.
        _verify_artifact(data_analysis_api, root, registered.reference, delivery_request)
        deliverables[name] = _artifact_summary(registered)

    return FinalProjectReportResult(
        status=PARTIAL_INTERIM_REPORT if gate.report_mode == PARTIAL_INTERIM_REPORT else "COMPLETED",
        report_mode=gate.report_mode,
        gate=gate,
        deliverables=deliverables,
        visualization_artifacts=tuple(visual_artifacts),
        visualization_bundle=visualization_manifest,
        warnings=tuple(
            str(item.get("reason") or "; ".join(
                str(warning.get("message") or warning.get("code") or warning)
                if isinstance(warning, Mapping) else str(warning)
                for warning in (item.get("warnings") or ())
            ) or item.get("status"))
            for item in visual_records
            if item.get("status") != "COMPLETED"
        ),
    )
