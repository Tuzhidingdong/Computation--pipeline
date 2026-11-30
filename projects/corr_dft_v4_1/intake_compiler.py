"""Schema-first TOML intake for CORR DFT v4.1.

This adapter emits the existing Project Manifest v1.0.0.  It does not create
CalculationPlans, model structures, approvals, Artifacts, or execution jobs.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping
import hashlib
import json
import math
import re
import tomllib

from pipeline_contracts.plan_compiler import CompilationResult
from pipeline_contracts.plan_compiler.manifest import (
    _normalise_field_value,
    _normalise_label,
    build_project_manifest,
)
from .plan_compiler import _aliases, _compare_profile_value, _flatten_profile
from .plan_rules import load_v41_profile

PROJECT_ID = "corr_dft_v4_1"
INTAKE_SCHEMA_VERSION = "1.0.0"
_PENDING_WORDS = {"", "tbd", "pending", "unknown", "not_provided", "not-applicable-yet"}
_ARRAY_TABLE_PATHS = {
    "tasks.WP1.fragment_spin_candidates",
    "structure.atoms",
    "structure.bonds",
}
_DECISION_TABLES = {
    "wp1_orientation_scope": {"per_catalyst", "across_both_systems"},
    "wp1_fragment_spin_count": {"retain_all_candidates", "select_explicit_candidates"},
}
_UNIT_BY_FIELD = {
    "cutoff_ry": "Ry",
    "rel_cutoff_ry": "Ry",
    "cell_angstrom": "Å",
    "vacuum_angstrom": "Å",
    "lattice_constant_angstrom": "Å",
    "temperature_k": "K",
    "smearing_temperature_k": "K",
    "force_threshold_ev_per_angstrom": "eV/Å",
    "energy_tolerance_ha": "Ha",
    "eps_scf_geometry_optimization_ha": "Ha",
    "eps_scf_local_hessian_force_ha": "Ha",
    "displacement_angstrom": "Å",
}

_ROOT_KEYS = {"project", "research_scope", "systems", "method", "tasks", "structure", "decisions"}
_TABLE_KEYS = {
    "project": {"project_id", "schema_version", "plan_version", "scientific_role", "model_type", "model_family"},
    "research_scope": {"purpose", "not_in_scope"},
    "method": {
        "engine", "xc", "exchange_correlation", "dispersion", "basis_set", "pseudopotential",
        "cutoff_ry", "rel_cutoff_ry", "periodicity", "poisson_solver", "cell_angstrom",
        "vacuum_angstrom", "spin_polarized", "hessian_method",
    },
    "method.scf": {
        "eps_scf_geometry_optimization_ha", "eps_scf_local_hessian_force_ha",
        "max_cycles", "added_mos",
    },
    "method.smearing": {"method", "temperature_k"},
    "method.mixing": {"method", "alpha"},
    "method.optimization": {
        "force_threshold_ev_per_angstrom", "energy_tolerance_ha", "max_steps",
        "optimizer", "constraints",
    },
    "structure": {
        "model_type", "model_family", "shape", "element", "lattice_constant_angstrom",
        "vacuum_angstrom", "shape_parameters", "donor_atom_ids", "formal_charge",
        "multiplicity_candidates", "construction_constraints", "atoms", "bonds",
    },
    "decisions": set(_DECISION_TABLES),
    "decisions.wp1_orientation_scope": {"decision", "confirmed_by", "rationale", "evidence_refs"},
    "decisions.wp1_fragment_spin_count": {
        "decision", "confirmed_by", "rationale", "evidence_refs", "selected_candidate_ids",
    },
}
_SYSTEM_KEYS = {"chemical_formula", "atom_count", "total_charge", "electron_count",
                "cluster", "support", "complete_model"}
_MODEL_SCOPE_KEYS = {"chemical_formula", "atom_count", "total_charge", "electron_count", "multiplicities"}
_TASK_COMMON_KEYS = {"task", "count", "depends_on", "inputs", "outputs", "resources", "scope_limits"}
_TASK_WP1_KEYS = _TASK_COMMON_KEYS | {
    "orientation_count", "orientation_scope", "fragment_spin_candidate_count",
    "summary_single_point_count", "retained_candidates_min", "retained_candidates_max",
    "fragment_spin_candidates",
}
_SPIN_CANDIDATE_KEYS = {"candidate_id", "fragment_id", "system_id", "model_scope", "multiplicity"}
_ATOM_KEYS = {"atom_id", "element", "formal_charge"}
_BOND_KEYS = {"atom_id_1", "atom_id_2", "bond_kind", "bond_order", "donor_atom_id", "metal_atom_id"}

_NUMERIC_KEYS = {
    "atom_count", "total_charge", "electron_count", "formal_charge", "bond_order",
    "cutoff_ry", "rel_cutoff_ry", "vacuum_angstrom", "lattice_constant_angstrom",
    "temperature_k", "smearing_temperature_k", "alpha", "force_threshold_ev_per_angstrom",
    "energy_tolerance_ha", "eps_scf_geometry_optimization_ha",
    "eps_scf_local_hessian_force_ha", "max_cycles", "added_mos", "max_steps",
    "orientation_count", "fragment_spin_candidate_count", "summary_single_point_count",
    "retained_candidates_min", "retained_candidates_max", "count", "multiplicity",
}
_INTEGER_KEYS = {
    "atom_count", "max_cycles", "added_mos", "max_steps", "orientation_count",
    "fragment_spin_candidate_count", "summary_single_point_count", "retained_candidates_min",
    "retained_candidates_max", "count", "multiplicity",
}
_STRING_KEYS = {
    "project_id", "schema_version", "plan_version", "scientific_role", "model_type",
    "model_family", "purpose", "engine", "xc", "exchange_correlation", "dispersion",
    "basis_set", "pseudopotential", "periodicity", "poisson_solver", "spin_polarized",
    "hessian_method", "method", "optimizer", "constraints", "task", "orientation_scope",
    "chemical_formula", "system_id", "candidate_id", "fragment_id", "model_scope",
    "atom_id", "element", "atom_id_1", "atom_id_2", "bond_kind", "donor_atom_id",
    "metal_atom_id", "shape", "formal_charge", "decision", "confirmed_by", "rationale",
}
_STRING_ARRAY_KEYS = {
    "not_in_scope", "depends_on", "inputs", "outputs", "scope_limits", "donor_atom_ids",
    "construction_constraints", "donor_atom_ids", "evidence_refs", "selected_candidate_ids",
}
_NUMBER_ARRAY_KEYS = {"cell_angstrom", "multiplicities", "multiplicity_candidates"}
_BOOLEAN_KEYS = {"spin_polarized"}
_OBJECT_ARRAY_KEYS = {"fragment_spin_candidates", "atoms", "bonds"}
_MAPPING_KEYS = {"resources", "shape_parameters"}

class IntakeValidationError(ValueError):
    """A TOML syntax, schema, type, enum, or unit error with a source locator."""

    def __init__(self, message: str, *, field_path: str | None = None,
                 line: int | None = None, code: str = "INTAKE_SCHEMA_ERROR"):
        self.field_path = field_path
        self.line = line
        self.code = code
        locator = f"line {line}" if line else "no source line"
        path = f" [{field_path}]" if field_path else ""
        super().__init__(f"{code}{path} ({locator}): {message}")


def _pending(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().casefold() in _PENDING_WORDS
    if isinstance(value, (list, tuple)):
        return not value or all(_pending(item) for item in value)
    if isinstance(value, Mapping):
        return not value or all(_pending(item) for item in value.values())
    return False


def _header_parts(value: str) -> list[str]:
    return [quoted or plain for quoted, plain in
            re.findall(r'"([^"]+)"|([A-Za-z0-9_-]+)', value)]


def _source_lines(text: str) -> tuple[dict[str, int], dict[int, str]]:
    """Index table headers and assignments without reparsing TOML semantics."""
    path_lines: dict[str, int] = {}
    lines = {i: line for i, line in enumerate(text.splitlines(), start=1)}
    current: list[str] = []
    counters: dict[str, int] = defaultdict(int)
    for number, raw in lines.items():
        header = re.match(r"^\s*(\[\[?)(.+?)(\]\]?)\s*(?:#.*)?$", raw)
        if header:
            parts = _header_parts(header.group(2).strip())
            if not parts:
                continue
            base = ".".join(parts)
            if header.group(1) == "[[":
                index = counters[base]
                counters[base] += 1
                current = parts + [f"[{index}]"]
                path_lines[".".join(current)] = number
            else:
                current = parts
                path_lines[".".join(current)] = number
            continue
        assignment = re.match(r"^\s*([A-Za-z0-9_-]+)\s*=", raw)
        if assignment:
            key = ".".join(current + [assignment.group(1)])
            path_lines[key] = number
    return path_lines, lines


def _line_for(path: str, path_lines: Mapping[str, int]) -> int | None:
    candidate = path
    while candidate:
        if candidate in path_lines:
            return path_lines[candidate]
        if "." in candidate:
            candidate = candidate.rsplit(".", 1)[0]
        else:
            candidate = ""
        candidate = re.sub(r"\[\d+\]$", "", candidate)
    return None


def _deep_get(mapping: Mapping[str, Any], path: str) -> Any:
    value: Any = mapping
    for part in path.split("."):
        if not isinstance(value, Mapping) or part not in value:
            return _MISSING
        value = value[part]
    return value


_MISSING = object()


def _validate_leaf(value: Any, path: str, line: int | None) -> None:
    if _pending(value):
        return
    leaf = path.rsplit(".", 1)[-1]
    leaf = re.sub(r"\[\d+\]$", "", leaf)
    if leaf in _NUMERIC_KEYS:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            expected_unit = _UNIT_BY_FIELD.get(leaf)
            detail = (f"must be a numeric scalar in {expected_unit}; do not append unit text"
                      if expected_unit else "must be a numeric scalar")
            raise IntakeValidationError(detail, field_path=path, line=line,
                                         code="INTAKE_TYPE_OR_UNIT_ERROR")
        if isinstance(value, float) and not math.isfinite(value):
            raise IntakeValidationError("NaN and infinity are not valid scientific values",
                                         field_path=path, line=line, code="INTAKE_TYPE_ERROR")
        if leaf in _INTEGER_KEYS and not isinstance(value, int):
            raise IntakeValidationError("must be an integer", field_path=path, line=line,
                                         code="INTAKE_TYPE_ERROR")
        return
    if leaf in _BOOLEAN_KEYS:
        if not isinstance(value, bool):
            raise IntakeValidationError("must be a TOML boolean", field_path=path,
                                         line=line, code="INTAKE_TYPE_ERROR")
        return
    if leaf in _STRING_KEYS:
        if not isinstance(value, str):
            raise IntakeValidationError("must be a TOML string", field_path=path,
                                         line=line, code="INTAKE_TYPE_ERROR")
        return
    if leaf in _STRING_ARRAY_KEYS:
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise IntakeValidationError("must be an array of strings", field_path=path,
                                         line=line, code="INTAKE_TYPE_ERROR")
        return
    if leaf in _NUMBER_ARRAY_KEYS:
        if (not isinstance(value, list) or
                any(isinstance(item, bool) or not isinstance(item, (int, float)) or
                    not math.isfinite(float(item)) for item in value)):
            unit = _UNIT_BY_FIELD.get(leaf, "the unit declared by the field name")
            raise IntakeValidationError(f"must be an array of numeric values in {unit}",
                                         field_path=path, line=line,
                                         code="INTAKE_TYPE_OR_UNIT_ERROR")
        return


def _validate_table(data: Any, path: str, path_lines: Mapping[str, int]) -> None:
    line = _line_for(path, path_lines)
    if not isinstance(data, Mapping):
        raise IntakeValidationError("must be a TOML table", field_path=path,
                                     line=line, code="INTAKE_TYPE_ERROR")
    if path == "":
        allowed = _ROOT_KEYS
    elif path in _TABLE_KEYS:
        allowed = _TABLE_KEYS[path]
    elif path == "systems":
        for system_id, system in data.items():
            if not isinstance(system_id, str) or not system_id.strip():
                raise IntakeValidationError("system table name must be a non-empty ID",
                                             field_path="systems", line=line)
            _validate_table(system, f"systems.{system_id}", path_lines)
        return
    elif path.startswith("systems.") and path.count(".") == 1:
        allowed = _SYSTEM_KEYS
    elif re.fullmatch(r"systems\.[^.]+\.(cluster|support|complete_model)", path):
        allowed = _MODEL_SCOPE_KEYS
    elif path == "tasks":
        for wp, task in data.items():
            if wp not in {f"WP{i}" for i in range(1, 6)}:
                raise IntakeValidationError("only WP1 through WP5 are declared for CORR v4.1",
                                             field_path=f"tasks.{wp}", line=line,
                                             code="INTAKE_UNKNOWN_FIELD")
            _validate_table(task, f"tasks.{wp}", path_lines)
        return
    elif re.fullmatch(r"tasks\.WP[1-5]", path):
        allowed = _TASK_WP1_KEYS if path.endswith("WP1") else _TASK_COMMON_KEYS
    elif path in {"decisions.wp1_orientation_scope", "decisions.wp1_fragment_spin_count"}:
        allowed = _TABLE_KEYS[path]
    else:
        raise IntakeValidationError("unknown TOML table", field_path=path, line=line,
                                     code="INTAKE_UNKNOWN_FIELD")

    if path == "" and "project" not in data:
        raise IntakeValidationError("required [project] table is missing", field_path="project",
                                     line=None, code="INTAKE_REQUIRED_TABLE_MISSING")

    unknown = sorted(set(data) - set(allowed))
    if unknown:
        key = unknown[0]
        field_path = f"{path}.{key}" if path else key
        raise IntakeValidationError("unknown field; add it to the intake schema before use",
                                     field_path=field_path,
                                     line=_line_for(field_path, path_lines) or line,
                                     code="INTAKE_UNKNOWN_FIELD")

    for key, value in data.items():
        field_path = f"{path}.{key}" if path else key
        if field_path in _TABLE_KEYS:
            _validate_table(value, field_path, path_lines)
        elif path == "systems" or path == "tasks":
            continue
        elif re.fullmatch(r"systems\.[^.]+\.(cluster|support|complete_model)", field_path):
            _validate_table(value, field_path, path_lines)
        elif field_path in {"systems"}:
            _validate_table(value, field_path, path_lines)
        elif field_path in {"tasks"}:
            _validate_table(value, field_path, path_lines)
        elif field_path in {"structure.atoms", "structure.bonds",
                            "tasks.WP1.fragment_spin_candidates"}:
            if not isinstance(value, list):
                raise IntakeValidationError("must be an array of inline tables",
                                             field_path=field_path,
                                             line=_line_for(field_path, path_lines),
                                             code="INTAKE_TYPE_ERROR")
            allowed_rows = (_ATOM_KEYS if field_path == "structure.atoms" else
                            _BOND_KEYS if field_path == "structure.bonds" else _SPIN_CANDIDATE_KEYS)
            for index, row in enumerate(value):
                row_path = f"{field_path}[{index}]"
                if not isinstance(row, Mapping):
                    raise IntakeValidationError("array item must be an inline table",
                                                 field_path=row_path,
                                                 line=_line_for(field_path, path_lines),
                                                 code="INTAKE_TYPE_ERROR")
                extra = sorted(set(row) - allowed_rows)
                if extra:
                    raise IntakeValidationError("unknown inline-table field",
                                                 field_path=f"{row_path}.{extra[0]}",
                                                 line=_line_for(field_path, path_lines),
                                                 code="INTAKE_UNKNOWN_FIELD")
                for child, child_value in row.items():
                    _validate_leaf(child_value, f"{row_path}.{child}",
                                   _line_for(field_path, path_lines))
                if field_path == "tasks.WP1.fragment_spin_candidates":
                    scope = row.get("model_scope")
                    if not _pending(scope) and scope not in {"cluster", "support", "complete_model"}:
                        raise IntakeValidationError(
                            "model_scope must be cluster, support, or complete_model",
                            field_path=f"{row_path}.model_scope",
                            line=_line_for(field_path, path_lines),
                            code="INTAKE_ENUM_ERROR",
                        )
        elif field_path in {"structure.shape_parameters", "tasks.WP1.resources",
                            "tasks.WP2.resources", "tasks.WP3.resources",
                            "tasks.WP4.resources", "tasks.WP5.resources"}:
            if not isinstance(value, Mapping):
                raise IntakeValidationError("must be a TOML inline table",
                                             field_path=field_path,
                                             line=_line_for(field_path, path_lines),
                                             code="INTAKE_TYPE_ERROR")
            for child, child_value in value.items():
                if isinstance(child_value, Mapping) or (
                    isinstance(child_value, list) and any(isinstance(x, (Mapping, list)) for x in child_value)
                ):
                    raise IntakeValidationError("shape/resource values must be scalar or flat scalar arrays",
                                                 field_path=f"{field_path}.{child}",
                                                 line=_line_for(field_path, path_lines),
                                                 code="INTAKE_TYPE_ERROR")
        else:
            _validate_leaf(value, field_path, _line_for(field_path, path_lines))

    if path == "project":
        project_id = data.get("project_id")
        if project_id != PROJECT_ID:
            raise IntakeValidationError(
                f"project_id must be {PROJECT_ID!r}",
                field_path="project.project_id", line=_line_for("project.project_id", path_lines),
                code="INTAKE_PROJECT_ID_ERROR",
            )
        version = data.get("schema_version")
        if not _pending(version) and version != INTAKE_SCHEMA_VERSION:
            raise IntakeValidationError(
                f"schema_version must be {INTAKE_SCHEMA_VERSION!r}",
                field_path="project.schema_version",
                line=_line_for("project.schema_version", path_lines),
                code="INTAKE_SCHEMA_VERSION_ERROR",
            )
    if path == "project":
        if not isinstance(data.get("schema_version"), str) or data.get("schema_version") != INTAKE_SCHEMA_VERSION:
            raise IntakeValidationError(
                f"schema_version must be {INTAKE_SCHEMA_VERSION!r}",
                field_path="project.schema_version",
                line=_line_for("project.schema_version", path_lines),
                code="INTAKE_SCHEMA_VERSION_ERROR",
            )
    if path == "tasks.WP1":
        scope = data.get("orientation_scope")
        if not _pending(scope) and scope not in _DECISION_TABLES["wp1_orientation_scope"]:
            raise IntakeValidationError(
                "orientation_scope must be per_catalyst or across_both_systems",
                field_path="tasks.WP1.orientation_scope",
                line=_line_for("tasks.WP1.orientation_scope", path_lines),
                code="INTAKE_ENUM_ERROR",
            )
    if path == "method":
        periodicity = data.get("periodicity")
        if not _pending(periodicity) and str(periodicity).upper() not in {"NONE", "XYZ", "XY", "XZ", "YZ"}:
            raise IntakeValidationError("periodicity must be NONE, XYZ, XY, XZ, or YZ",
                                         field_path="method.periodicity",
                                         line=_line_for("method.periodicity", path_lines),
                                         code="INTAKE_ENUM_ERROR")
    if path == "decisions":
        for decision_id, decision in data.items():
            if decision_id not in _DECISION_TABLES:
                raise IntakeValidationError("unknown owner-decision section",
                                             field_path=f"decisions.{decision_id}",
                                             line=line, code="INTAKE_UNKNOWN_FIELD")


def _expected_field_specs() -> dict[str, dict[str, str]]:
    specs: dict[str, dict[str, str]] = {}

    def add(path: str, description: str, unit: str = "—", stage: str = "Task 1 / planning") -> None:
        specs[path] = {"description": description, "unit": unit, "required_stage": stage}

    add("project.scientific_role", "项目在本研究中的科学角色")
    add("project.model_type", "目标模型类型")
    add("project.model_family", "目标模型家族")
    add("research_scope.purpose", "研究目的或待回答问题")
    add("research_scope.not_in_scope", "明确禁止或不纳入的研究范围")
    for system_id in ("Cu-20", "SnCu-20"):
        base = f"systems.{system_id}"
        add(f"{base}.chemical_formula", "系统/完整模型化学式")
        add(f"{base}.atom_count", "系统原子总数", "atoms")
        add(f"{base}.total_charge", "系统总电荷", "e")
        add(f"{base}.electron_count", "系统价电子总数", "electrons")
        for scope, label in (("cluster", "金属簇"), ("support", "载体"), ("complete_model", "完整模型")):
            p = f"{base}.{scope}"
            for key, desc, unit in (
                ("chemical_formula", f"{label}化学式", "—"),
                ("atom_count", f"{label}原子数", "atoms"),
                ("total_charge", f"{label}总电荷", "e"),
                ("electron_count", f"{label}价电子数", "electrons"),
                ("multiplicities", f"{label}允许考虑的自旋多重度", "2S+1"),
            ):
                add(f"{p}.{key}", desc, unit, "结构清单 / ModelRecipe planning")
    for key, desc, unit in (
        ("engine", "计算引擎及接口", "—"), ("xc", "交换-相关泛函", "—"),
        ("exchange_correlation", "交换-相关泛函别名（与xc不可同时矛盾）", "—"),
        ("dispersion", "色散修正", "—"), ("basis_set", "基组", "—"),
        ("pseudopotential", "赝势/势函数", "—"), ("cutoff_ry", "平面波截断能", "Ry"),
        ("rel_cutoff_ry", "相对截断能", "Ry"), ("periodicity", "周期性边界条件", "—"),
        ("poisson_solver", "Poisson求解器", "—"), ("cell_angstrom", "盒子/晶胞边长", "Å"),
        ("vacuum_angstrom", "真空层厚度", "Å"), ("spin_polarized", "是否自旋极化", "boolean"),
        ("hessian_method", "Hessian/振动方法", "—"),
    ):
        add(f"method.{key}", desc, unit, "方法参数审查")
    for key, desc, unit in (
        ("eps_scf_geometry_optimization_ha", "几何优化SCF收敛阈值", "Ha"),
        ("eps_scf_local_hessian_force_ha", "局部Hessian力SCF收敛阈值", "Ha"),
        ("max_cycles", "最大SCF循环数", "cycles"), ("added_mos", "额外分子轨道数", "MOs"),
    ):
        add(f"method.scf.{key}", desc, unit, "方法参数审查")
    for key, desc, unit in (("method", "展宽方法", "—"), ("temperature_k", "展宽温度", "K")):
        add(f"method.smearing.{key}", desc, unit, "方法参数审查")
    for key, desc, unit in (("method", "SCF混合方法", "—"), ("alpha", "混合系数", "—")):
        add(f"method.mixing.{key}", desc, unit, "方法参数审查")
    for key, desc, unit in (
        ("force_threshold_ev_per_angstrom", "几何优化力阈值", "eV/Å"),
        ("energy_tolerance_ha", "几何优化能量阈值", "Ha"), ("max_steps", "最大优化步数", "steps"),
        ("optimizer", "几何优化器", "—"), ("constraints", "优化约束", "—"),
    ):
        add(f"method.optimization.{key}", desc, unit, "方法参数审查")
    for wp in range(1, 6):
        base = f"tasks.WP{wp}"
        stage = f"WP{wp} planning / downstream phase"
        for key, desc, unit in (
            ("task", "工作包目标与任务描述", "—"), ("count", "该工作包显式任务数量", "count"),
            ("depends_on", "依赖的其他工作包", "WP IDs"), ("inputs", "输入文件/数据/Artifact", "—"),
            ("outputs", "预期输出及交付物", "—"), ("resources", "CPU/内存/队列/时限等资源", "—"),
            ("scope_limits", "该工作包的边界和禁止事项", "—"),
        ):
            add(f"{base}.{key}", desc, unit, stage)
    for key, desc, unit in (
        ("orientation_count", "WP1 docking orientation数量", "orientations"),
        ("orientation_scope", "15个orientation的统计范围", "per_catalyst | across_both_systems"),
        ("fragment_spin_candidate_count", "独立片段自旋候选总数", "candidates"),
        ("summary_single_point_count", "WP1摘要中的单点计算数量", "calculations"),
        ("retained_candidates_min", "每个催化剂保留候选下限", "candidates"),
        ("retained_candidates_max", "每个催化剂保留候选上限", "candidates"),
        ("fragment_spin_candidates", "明确逐项声明的片段/自旋候选清单", "records"),
    ):
        add(f"tasks.WP1.{key}", desc, unit, "WP1 planning")
    for key, desc, unit in (
        ("model_type", "结构构建目标类型", "—"), ("model_family", "结构构建目标家族", "—"),
        ("shape", "几何形状/晶体形貌", "—"), ("element", "单元素簇元素符号", "元素符号"),
        ("lattice_constant_angstrom", "晶格常数", "Å"), ("vacuum_angstrom", "真空尺寸", "Å"),
        ("shape_parameters", "形貌专属参数", "—"), ("donor_atom_ids", "显式配位供体原子ID", "atom IDs"),
        ("formal_charge", "模型形式电荷", "e"), ("multiplicity_candidates", "自旋多重度候选", "2S+1"),
        ("construction_constraints", "三维构建约束", "—"), ("atoms", "显式原子ID、元素和形式电荷", "records"),
        ("bonds", "显式共价键/配位键、键级和供体关系", "records"),
    ):
        add(f"structure.{key}", desc, unit, "ModelRecipe / topology review")
    for table in _DECISION_TABLES:
        base = f"decisions.{table}"
        add(f"{base}.decision", "Owner明确作出的WP1决策", "enum", "Owner decision")
        add(f"{base}.confirmed_by", "决策确认者", "string", "Owner decision")
        add(f"{base}.rationale", "决策理由", "text", "Owner decision")
        add(f"{base}.evidence_refs", "支持该决策的TOML字段路径", "field paths", "Owner decision")
    add("decisions.wp1_fragment_spin_count.selected_candidate_ids",
        "被Owner明确选中的片段/自旋候选ID", "candidate IDs", "Owner decision")
    return specs


FIELD_SPECS = _expected_field_specs()


def _flatten_fields(value: Any, prefix: str = ""):
    if isinstance(value, Mapping):
        if not value:
            yield prefix, {}
            return
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            yield from _flatten_fields(child, path)
    elif isinstance(value, list) and prefix in _ARRAY_TABLE_PATHS:
        if not value:
            yield prefix, []
            return
        for index, item in enumerate(value):
            if isinstance(item, Mapping):
                for key, child in item.items():
                    yield from _flatten_fields(child, f"{prefix}[{index}].{key}")
            else:
                yield f"{prefix}[{index}]", item
    else:
        yield prefix, value


def _field_context(path: str, data: Mapping[str, Any]) -> tuple[str, dict, str | None]:
    clean = re.sub(r"\[\d+\]", "", path)
    parts = clean.split(".")
    context: dict[str, Any] = {}
    category_field = parts[-1]
    unit = _UNIT_BY_FIELD.get(category_field)
    if parts[0] == "systems" and len(parts) >= 3:
        system_id = parts[1]
        context["system_id"] = system_id
        if len(parts) >= 4 and parts[2] in {"cluster", "support", "complete_model"}:
            scope = parts[2]
            context["model_scope"] = scope
            if category_field == "chemical_formula":
                category_field = "motif" if scope == "support" else "formula"
            elif category_field == "electron_count":
                category_field = "valence_electrons"
            elif category_field == "total_charge":
                category_field = "charge"
        else:
            context["model_scope"] = "complete_model"
            if category_field == "chemical_formula":
                category_field = "formula"
            elif category_field == "electron_count":
                category_field = "valence_electrons"
            elif category_field == "total_charge":
                category_field = "charge"
        return category_field, context, unit
    if parts[0] == "tasks" and len(parts) >= 3:
        context["work_package"] = parts[1]
        if "fragment_spin_candidates" in path:
            match = re.search(r"fragment_spin_candidates\[(\d+)\]", path)
            if match:
                index = int(match.group(1))
                rows = (((data.get("tasks") or {}).get(parts[1]) or {}).get("fragment_spin_candidates") or [])
                if index < len(rows) and isinstance(rows[index], Mapping):
                    row = rows[index]
                    for key in ("system_id", "model_scope", "fragment_id", "candidate_id"):
                        if row.get(key) not in (None, ""):
                            context[key] = row[key]
        if category_field == "fragment_spin_candidate_count":
            category_field = "candidate_count"
        elif category_field == "summary_single_point_count":
            category_field = "single_point_count"
        elif category_field == "orientation_count":
            category_field = "orientation_count"
        return category_field, context, unit
    if parts[0] == "method":
        if category_field == "exchange_correlation":
            category_field = "xc"
        return category_field, context, unit
    if parts[0] == "research_scope":
        if category_field == "purpose":
            category_field = "research_question"
        elif category_field == "not_in_scope":
            category_field = "prohibited_constraint"
        return category_field, context, unit
    if parts[0] == "structure":
        context["model_scope"] = "construction_target"
        aliases = {
            "shape": "geometry_shape",
            "shape_parameters": "geometry_parameters",
            "lattice_constant_angstrom": "geometry_lattice_constant",
            "vacuum_angstrom": "geometry_vacuum",
            "donor_atom_ids": "donor_atoms",
            "formal_charge": "charge",
            "multiplicity_candidates": "multiplicities",
            "construction_constraints": "topology_constraints",
            "atoms": "atom_topology",
            "bonds": "bond_topology",
        }
        return aliases.get(category_field, category_field), context, unit
    return category_field, context, unit


def _make_source(path: str, line: int | None, filename: str, raw_line: str | None) -> dict:
    record = f"{filename}#field={path}" + (f";line={line}" if line else "")
    return {
        "record": record,
        "line": line,
        "field_path": path,
        "file_name": filename,
        "source_type": "toml_intake",
    }


def _profile_path_scope(path: str) -> tuple[str | None, str | None, str | None]:
    parts = path.split(".")
    system_id = parts[1] if len(parts) > 2 and parts[0] == "systems" else None
    work_package = parts[1] if len(parts) > 2 and parts[0] == "tasks" else None
    model_scope = None
    if ".cluster." in path or path.endswith(".cluster") or "cluster_" in path:
        model_scope = "cluster"
    elif ".support." in path or "support_" in path or path.endswith(".support"):
        model_scope = "support"
    elif ".complete_model." in path or any(
        token in path for token in ("complete_formula", "complete_atom_count", "complete_model_multiplicities")
    ):
        model_scope = "complete_model"
    elif system_id and len(parts) == 3:
        model_scope = "complete_model"
    return system_id, work_package, model_scope


def _profile_claims(claims: list[dict], profile_path: str) -> list[dict]:
    aliases = _aliases(profile_path)
    leaf = _normalise_label(profile_path.rsplit(".", 1)[-1].split("[", 1)[0])
    if leaf in {"support_multiplicities", "complete_model_multiplicities"}:
        aliases.add("multiplicities")
    if leaf == "explicit_valence_electrons":
        aliases.update({"electron_count", "valence_electrons"})
    if leaf == "support_atom_count":
        aliases.add("atom_count")
    if leaf == "complete_atom_count":
        aliases.add("atom_count")
    system_id, work_package, model_scope = _profile_path_scope(profile_path)
    matches = []
    for claim in claims:
        if _normalise_label(str(claim.get("field") or "")) not in aliases:
            continue
        context = claim.get("context") or {}
        if system_id and str(context.get("system_id") or "").casefold() != system_id.casefold():
            continue
        if work_package and str(context.get("work_package") or "").casefold() != work_package.casefold():
            continue
        if model_scope and str(context.get("model_scope") or "").casefold() != model_scope.casefold():
            continue
        matches.append(claim)
    return matches


def _claim_value_for_profile(claim: Mapping[str, Any], profile_path: str) -> Any:
    value = claim.get("value")
    index = re.search(r"\[(\d+)\]$", profile_path)
    if index and isinstance(value, (list, tuple)):
        position = int(index.group(1))
        if position >= len(value):
            return _MISSING
        value = value[position]
    unit = claim.get("unit")
    if unit and isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value} {unit}"
    return value


def _profile_reconciliation(manifest: dict, profile: dict, claims: list[dict],
                            pending_paths: set[str], decisions: list[dict]) -> tuple[dict, list[dict]]:
    field_provenance: dict[str, dict] = {}
    reconciliation: list[dict] = []
    for path, value in _flatten_profile(profile):
        matches = _profile_claims(claims, path)
        ids = list(dict.fromkeys(
            evidence_id for claim in matches for evidence_id in claim.get("evidence_ids", [])
        ))
        values = [_claim_value_for_profile(claim, path) for claim in matches]
        unique = {_normalise_field_value(item) for item in values if item is not _MISSING}
        system_id, work_package, _ = _profile_path_scope(path)
        decision_status = None
        if path == "tasks.WP1.orientation_scope":
            decision_status = next((x["status"] for x in decisions
                                    if x["decision_id"] == "wp1_orientation_scope"), None)
        elif "spin" in path.casefold() and path.startswith("tasks.WP1"):
            decision_status = next((x["status"] for x in decisions
                                    if x["decision_id"] == "wp1_fragment_spin_count"), None)

        profile_present = not _pending(value)
        intake_present = bool(matches and any(item is not _MISSING and not _pending(item)
                                              for item in values))
        if decision_status == "PENDING" and (path == "tasks.WP1.orientation_scope" or "spin" in path.casefold()):
            status = "owner_decision_pending"
        elif len(unique) > 1:
            status = "intake_conflict"
        elif profile_present and intake_present:
            compared = {
                _compare_profile_value(value, str(item), path)
                for item in values if item is not _MISSING and not _pending(item)
            }
            status = ("intake_consistent" if compared == {"consistent"}
                      else "intake_conflict" if "conflict" in compared else "needs_review")
        elif profile_present:
            status = "profile_only"
        elif intake_present:
            status = "intake_only"
        else:
            status = "both_missing"

        docx_status = "intake_evidence" if intake_present else (
            "unresolved" if path in pending_paths else "absent"
        )
        field_provenance[path] = {
            "status": "profile",
            "source_kind": "profile",
            "source_path": "projects/corr_dft_v4_1/project_profile.json",
            "profile_field": path,
            "evidence_ids": [],
            "reconciliation_status": status,
        }
        reconciliation.append({
            "field": path,
            "profile_value": value,
            "profile_source": "projects/corr_dft_v4_1/project_profile.json",
            "docx_status": docx_status,
            "docx_evidence_ids": ids,
            "docx_values": [item for item in values if item is not _MISSING],
            "status": status,
            "intake_source_type": "toml_intake",
            "system_id": system_id,
            "work_package": work_package,
        })
    return field_provenance, reconciliation


def _decision_records(data: Mapping[str, Any], path_lines: Mapping[str, int],
                      lines: Mapping[int, str], filename: str, source_sha: str,
                      evidence: list[dict], evidence_by_path: dict[str, list[str]]) -> list[dict]:
    records = []
    decisions = data.get("decisions") or {}
    for decision_id, allowed in _DECISION_TABLES.items():
        raw = decisions.get(decision_id) if isinstance(decisions, Mapping) else None
        raw = raw if isinstance(raw, Mapping) else {}
        path = f"decisions.{decision_id}"
        own_evidence = []
        for key in sorted(_TABLE_KEYS[path]):
            field_path = f"{path}.{key}"
            value = raw.get(key, _MISSING)
            if value is _MISSING or _pending(value):
                continue
            line = _line_for(field_path, path_lines)
            evidence_id = f"intake-decision-{len(evidence) + 1:06d}"
            raw_line = lines.get(line) if line else None
            evidence.append({
                "evidence_id": evidence_id,
                "source": _make_source(field_path, line, filename, raw_line),
                "block_kind": "paragraph",
                "text": raw_line or f"{field_path} = {value!r}",
                "source_type": "toml_intake",
                "source_sha256": source_sha,
            })
            evidence_by_path.setdefault(field_path, []).append(evidence_id)
            own_evidence.append(evidence_id)
        decision = raw.get("decision", "")
        confirmed_by = raw.get("confirmed_by", "")
        rationale = raw.get("rationale", "")
        cited_paths = raw.get("evidence_refs", [])
        cited_ids = []
        invalid_citations = []
        if isinstance(cited_paths, list):
            for cited_path in cited_paths:
                if isinstance(cited_path, str) and evidence_by_path.get(cited_path):
                    cited_ids.extend(evidence_by_path[cited_path])
                else:
                    invalid_citations.append(str(cited_path))
        valid_decision = (
            isinstance(decision, str) and decision in allowed
            and isinstance(confirmed_by, str) and bool(confirmed_by.strip())
            and isinstance(rationale, str) and bool(rationale.strip())
            and bool(cited_ids) and not invalid_citations
        )
        status = "OWNER_CONFIRMED" if valid_decision else "PENDING"
        records.append({
            "decision_id": decision_id,
            "decision": decision,
            "confirmed_by": confirmed_by,
            "rationale": rationale,
            "evidence_refs": list(dict.fromkeys(own_evidence + cited_ids)),
            "cited_field_paths": list(cited_paths) if isinstance(cited_paths, list) else [],
            "invalid_evidence_paths": invalid_citations,
            "selected_candidate_ids": list(raw.get("selected_candidate_ids") or []),
            "source_document_sha256": source_sha,
            "source_type": "toml_intake",
            "status": status,
            "approval_granted": False,
            "requires_user_approval": True,
        })
    return records


def _claim_metadata(path: str, data: Mapping[str, Any]) -> tuple[str, dict, str | None]:
    return _field_context(path, data)


def _make_claim(path: str, value: Any, evidence_id: str, line: int | None,
                filename: str, raw_line: str | None, data: Mapping[str, Any]) -> dict:
    field, context, unit = _claim_metadata(path, data)
    return {
        "claim_id": "intake-" + hashlib.sha256(path.encode("utf-8")).hexdigest()[:16],
        "field": field,
        "label": path,
        "value": value,
        "unit": unit,
        "status": "requires_confirmation",
        "evidence_id": evidence_id,
        "evidence_ids": [evidence_id],
        "source": _make_source(path, line, filename, raw_line),
        "source_text": raw_line or f"{path} = {value!r}",
        "source_type": "toml_intake",
        "source_sha256": None,
        "intake_field_path": path,
        "context": context,
    }


def _table_evidence(path: str, data: Mapping[str, Any], path_lines: Mapping[str, int],
                    lines: Mapping[int, str], filename: str, source_sha: str,
                    evidence: list[dict], evidence_by_path: dict[str, list[str]]) -> str | None:
    line = _line_for(path, path_lines)
    if line is None:
        return None
    evidence_id = f"intake-table-{len(evidence) + 1:06d}"
    raw_line = lines.get(line, "")
    evidence.append({
        "evidence_id": evidence_id,
        "source": _make_source(path, line, filename, raw_line),
        "block_kind": "paragraph",
        "text": raw_line,
        "source_type": "toml_intake",
        "source_sha256": source_sha,
    })
    evidence_by_path.setdefault(path, []).append(evidence_id)
    return evidence_id


def _conflicts(claims: list[dict]) -> list[dict]:
    grouped: dict[tuple, list[dict]] = defaultdict(list)
    for claim in claims:
        context = claim.get("context") or {}
        key = (
            _normalise_label(str(claim.get("field") or "")),
            _normalise_label(str(context.get("system_id") or "")),
            _normalise_label(str(context.get("work_package") or "")),
            _normalise_label(str(context.get("model_scope") or "")),
            _normalise_label(str(context.get("fragment_id") or "")),
        )
        grouped[key].append(claim)
    diagnostics = []
    for (field, system_id, wp, model_scope, fragment_id), items in grouped.items():
        value_groups: dict[str, list[dict]] = defaultdict(list)
        for item in items:
            value_groups[_normalise_field_value(item.get("value"))].append(item)
        if len(value_groups) <= 1:
            continue
        evidence_ids = list(dict.fromkeys(
            evidence_id for item in items for evidence_id in item.get("evidence_ids", [])
        ))
        diagnostics.append({
            "code": "INTAKE_FIELD_CONFLICT",
            "severity": "error",
            "field": items[0].get("field"),
            "field_path": [item.get("intake_field_path") for item in items],
            "message": "同一科学字段在相同系统/工作包/模型范围内出现不同值；全部证据已保留，未自动择一。",
            "scope": {
                "system_id": system_id or None,
                "work_package": wp or None,
                "model_scope": model_scope or None,
                "fragment_id": fragment_id or None,
            },
            "evidence_ids": evidence_ids,
            "conflicting_values": [
                {
                    "normalised_value": value,
                    "raw_values": [item.get("value") for item in group],
                    "evidence_ids": [eid for item in group for eid in item.get("evidence_ids", [])],
                    "source_paths": [item.get("intake_field_path") for item in group],
                }
                for value, group in value_groups.items()
            ],
            "blocks_execution": False,
        })
    return diagnostics


def compile_v41_intake(intake_path: str | Path, *,
                       profile_path: str | Path | None = None) -> CompilationResult:
    """Compile a CORR v4.1 TOML intake into the existing Project Manifest."""
    source = Path(intake_path).expanduser().resolve(strict=True)
    source_bytes = source.read_bytes()
    try:
        text = source_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise IntakeValidationError("input must be UTF-8 TOML", line=exc.start,
                                     code="INTAKE_ENCODING_ERROR") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        line = getattr(exc, "lineno", None)
        column = getattr(exc, "colno", None)
        detail = str(exc)
        if column:
            detail = f"{detail} (column {column})"
        raise IntakeValidationError(detail, line=line, code="INTAKE_TOML_SYNTAX_ERROR") from exc
    if not isinstance(data, Mapping):
        raise IntakeValidationError("TOML root must be a table", code="INTAKE_TYPE_ERROR")

    path_lines, lines = _source_lines(text)
    _validate_table(data, "", path_lines)
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    profile_file = Path(profile_path).expanduser().resolve(strict=True) if profile_path else (
        Path(__file__).with_name("project_profile.json")
    )
    profile_bytes = profile_file.read_bytes()
    profile = json.loads(profile_bytes.decode("utf-8"))
    profile_sha = hashlib.sha256(profile_bytes).hexdigest()
    if profile.get("project_id") != PROJECT_ID:
        raise IntakeValidationError("Project Profile project_id does not match CORR v4.1",
                                     code="INTAKE_PROFILE_ID_ERROR")

    manifest = build_project_manifest([], project_id=PROJECT_ID)
    manifest["project"].update({
        "project_id": PROJECT_ID,
        "plan_version": (data.get("project") or {}).get("plan_version"),
        "source_format": "toml",
        "profile_version": profile.get("schema_version"),
        "intake_schema_version": INTAKE_SCHEMA_VERSION,
    })
    manifest["source_document"] = {
        "file_name": source.name,
        "size_bytes": len(source_bytes),
        "sha256": source_sha,
        "parser": "projects.corr_dft_v4_1.intake_compiler.tomllib",
        "intake_source": {
            "source_type": "toml_intake",
            "format": "TOML",
            "schema_version": INTAKE_SCHEMA_VERSION,
            "sha256": source_sha,
            "line_count": len(text.splitlines()),
        },
    }

    evidence: list[dict] = []
    evidence_by_path: dict[str, list[str]] = {}
    claims: list[dict] = []
    field_provenance: dict[str, dict] = {}
    unresolved: list[dict] = []
    pending_paths: set[str] = set()

    # Each named system/model-scope and work package receives a locator for its
    # TOML table header. Those are source identities, not Profile-derived facts.
    system_header_ids = {}
    systems_data = data.get("systems") if isinstance(data.get("systems"), Mapping) else {}
    for system_id in systems_data:
        system_header_ids[system_id] = _table_evidence(
            f"systems.{system_id}", data, path_lines, lines, source.name,
            source_sha, evidence, evidence_by_path,
        )
    task_header_ids = {}
    tasks_data = data.get("tasks") if isinstance(data.get("tasks"), Mapping) else {}
    for wp in tasks_data:
        task_header_ids[wp] = _table_evidence(
            f"tasks.{wp}", data, path_lines, lines, source.name,
            source_sha, evidence, evidence_by_path,
        )

    flattened = dict(_flatten_fields(data))
    for field_path in FIELD_SPECS:
        if field_path not in flattened:
            value = _deep_get(data, field_path)
            flattened[field_path] = None if value is _MISSING else value

    skip_prefixes = ("decisions.",)
    for field_path, value in flattened.items():
        if not field_path or field_path.startswith(skip_prefixes):
            continue
        if field_path in {"project.project_id", "project.schema_version"}:
            continue
        if _pending(value):
            spec = FIELD_SPECS.get(field_path, {})
            line = _line_for(field_path, path_lines)
            reason = (
                "TOML字段为空；没有把TBD/空值当作科学数据，也没有用Profile值补入Manifest。"
                if line else
                "TOML未声明该字段；没有从Profile或其他来源推断补值。"
            )
            record = {
                "field": field_path.rsplit(".", 1)[-1],
                "field_path": field_path,
                "status": "pending",
                "reason": reason,
                "required_stage": spec.get("required_stage", "planning / review"),
                "source_type": "toml_intake",
                "source_line": line,
                "blocks_execution": False,
            }
            unresolved.append(record)
            pending_paths.add(field_path)
            field_provenance[field_path] = {
                "status": "unresolved", "source_kind": "unresolved",
                "evidence_ids": [], "raw_values": [],
                "reason": reason, "required_stage": record["required_stage"],
            }
            continue
        line = _line_for(field_path, path_lines)
        raw_line = lines.get(line) if line else None
        evidence_id = f"intake-field-{len(evidence) + 1:06d}"
        source_record = _make_source(field_path, line, source.name, raw_line)
        evidence.append({
            "evidence_id": evidence_id,
            "source": source_record,
            "block_kind": "paragraph",
            "text": raw_line or f"{field_path} = {value!r}",
            "source_type": "toml_intake",
            "source_sha256": source_sha,
            "original_field_name": field_path.rsplit(".", 1)[-1],
            "parsed_value": value,
            "unit": _UNIT_BY_FIELD.get(field_path.rsplit(".", 1)[-1]),
        })
        evidence_by_path.setdefault(field_path, []).append(evidence_id)
        claim = _make_claim(field_path, value, evidence_id, line, source.name, raw_line, data)
        claim["source_sha256"] = source_sha
        claims.append(claim)
        field_provenance[field_path] = {
            "status": "toml_intake", "source_kind": "toml_intake",
            "evidence_ids": [evidence_id], "raw_values": [value],
            "source_path": field_path, "source_sha256": source_sha,
            "unit": claim.get("unit"),
        }

    # Attach the exact table-header evidence to Manifest grouping records.
    systems = []
    models = []
    for system_id, system_data in systems_data.items():
        system_evidence = [system_header_ids.get(system_id)] if system_header_ids.get(system_id) else []
        system_claims = [item for item in claims
                         if (item.get("context") or {}).get("system_id") == system_id]
        system_evidence.extend(eid for item in system_claims for eid in item.get("evidence_ids", []))
        systems.append({
            "system_id": system_id,
            "evidence_ids": list(dict.fromkeys(system_evidence)),
            "source_type": "toml_intake",
            "source_path": f"systems.{system_id}",
        })
        for scope in ("cluster", "support", "complete_model"):
            scope_path = f"systems.{system_id}.{scope}"
            scope_claims = [item for item in system_claims
                            if (item.get("context") or {}).get("model_scope") == scope]
            props: dict[str, list[dict]] = {}
            for item in scope_claims:
                props.setdefault(item["field"], []).append({
                    "value": item.get("value"),
                    "unit": item.get("unit"),
                    "evidence_ids": item.get("evidence_ids", []),
                    "status": item.get("status"),
                    "source": item.get("source"),
                })
            scope_header = _table_evidence(
                scope_path, data, path_lines, lines, source.name,
                source_sha, evidence, evidence_by_path,
            )
            evidence_ids = list(dict.fromkeys(
                ([scope_header] if scope_header else [])
                + [eid for item in scope_claims for eid in item.get("evidence_ids", [])]
            ))
            models.append({
                "model_id": f"{system_id}:{scope}",
                "system_id": system_id,
                "model_scope": scope,
                "properties": props,
                "evidence_ids": evidence_ids,
                "source_type": "toml_intake",
                "source_path": scope_path,
            })

    tasks = []
    for wp, task_data in tasks_data.items():
        task_claims = [item for item in claims
                       if (item.get("context") or {}).get("work_package") == wp]
        header_id = task_header_ids.get(wp)
        content_blocks = []
        for item in task_claims:
            content_blocks.append({
                "text": item.get("source_text", ""),
                "evidence_id": (item.get("evidence_ids") or [None])[0],
                "source": item.get("source"),
                "block_kind": "paragraph",
            })
        task_evidence = list(dict.fromkeys(
            ([header_id] if header_id else [])
            + [eid for item in task_claims for eid in item.get("evidence_ids", [])]
        ))
        task = {
            "work_package": wp,
            "title": task_data.get("task") if isinstance(task_data, Mapping) else None,
            "content_blocks": content_blocks,
            "evidence_ids": task_evidence,
            "source_type": "toml_intake",
        }
        for key in ("count", "depends_on", "inputs", "outputs", "resources", "scope_limits"):
            if isinstance(task_data, Mapping) and key in task_data:
                task[key] = task_data[key]
        if wp == "WP1":
            for key in ("orientation_count", "orientation_scope", "fragment_spin_candidate_count",
                        "summary_single_point_count", "retained_candidates_min",
                        "retained_candidates_max", "fragment_spin_candidates"):
                if key in task_data:
                    task[key] = task_data[key]
        tasks.append(task)

    # Method fields are exposed in the original Manifest method structure as well
    # as in Claims, so the existing Manifest adapter can consume both projections.
    method_claims = [item for item in claims
                     if item.get("intake_field_path", "").startswith("method.")]
    method: dict[str, dict] = {}
    for item in method_claims:
        key = item["field"]
        entry = method.setdefault(key, {"values": [], "evidence_ids": [], "claims": []})
        entry["values"].append(item.get("value"))
        entry["evidence_ids"].extend(item.get("evidence_ids", []))
        entry["claims"].append({
            "value": item.get("value"), "label": item.get("label"),
            "evidence_ids": item.get("evidence_ids", []),
            "source": item.get("source"), "source_text": item.get("source_text"),
            "status": item.get("status"), "unit": item.get("unit"),
        })
    for entry in method.values():
        entry["evidence_ids"] = list(dict.fromkeys(entry["evidence_ids"]))

    task_count_claims = [
        {"work_package": (item.get("context") or {}).get("work_package"),
         "field": item.get("field"), "value": item.get("value"),
         "unit": item.get("unit"), "evidence_ids": item.get("evidence_ids", []),
         "source": item.get("source"), "status": item.get("status")}
        for item in claims
        if (item.get("context") or {}).get("work_package")
        and item.get("field") in {
            "orientation_count", "candidate_count", "single_point_count", "count",
            "retained_candidates_min", "retained_candidates_max",
        }
    ]
    scientific_constraints = [
        {"field": item["field"], "value": item.get("value"),
         "evidence_ids": item.get("evidence_ids", []), "source": item.get("source"),
         "source_text": item.get("source_text"), "status": item.get("status")}
        for item in claims
        if item.get("field") in {"prohibited_constraint", "topology_constraints"}
    ]

    # Keep complete construction input in a normal model summary, not a new
    # geometry object or a Builder-specific side channel.
    structure_claims = [item for item in claims
                        if item.get("intake_field_path", "").startswith("structure.")]
    if structure_claims:
        structure_props: dict[str, list[dict]] = {}
        for item in structure_claims:
            structure_props.setdefault(item["field"], []).append({
                "value": item.get("value"), "unit": item.get("unit"),
                "evidence_ids": item.get("evidence_ids", []),
                "source": item.get("source"), "status": item.get("status"),
            })
        models.append({
            "model_id": "corr_dft_v4_1:construction_target",
            "model_scope": "construction_target",
            "properties": structure_props,
            "evidence_ids": list(dict.fromkeys(
                eid for item in structure_claims for eid in item.get("evidence_ids", [])
            )),
            "source_type": "toml_intake",
            "source_path": "structure",
        })

    diagnostics = _conflicts(claims)
    conflict_paths = {
        path for diagnostic in diagnostics for path in diagnostic.get("field_path", [])
    }
    for path in conflict_paths:
        if path in field_provenance:
            field_provenance[path] = {
                **field_provenance[path], "status": "toml_intake",
                "source_kind": "toml_intake", "reconciliation_status": "intake_conflict",
            }

    decisions = _decision_records(
        data, path_lines, lines, source.name, source_sha, evidence, evidence_by_path,
    )
    decision_pending = [
        {
            "field": f"decisions.{item['decision_id']}",
            "field_path": f"decisions.{item['decision_id']}",
            "status": "pending" if item["status"] == "PENDING" else "owner_confirmed",
            "reason": ("Owner决策、确认人、理由及有效证据引用尚未全部提供。"
                       if item["status"] == "PENDING" else
                       "已记录Owner决策；该记录不等于模型批准或执行授权。"),
            "blocks_execution": False,
            "source_type": "toml_intake",
        }
        for item in decisions
    ]
    unresolved.extend(decision_pending)
    pending_paths.update(item["field_path"] for item in decision_pending
                         if item["status"] == "pending")

    manifest["systems"] = systems
    manifest["models"] = models
    manifest["method"] = method
    manifest["tasks"] = tasks
    manifest["task_count_claims"] = task_count_claims
    manifest["scientific_constraints"] = scientific_constraints
    manifest["claims"] = claims
    manifest["evidence"] = evidence
    manifest["field_provenance"] = field_provenance
    manifest["unresolved_structured_fields"] = unresolved
    manifest["unresolved_definitions"] = [
        {
            "field": item.get("field"),
            "field_path": item.get("field_path"),
            "reason": item.get("reason"),
            "status": item.get("status"),
            "source_line": item.get("source_line"),
            "required_stage": item.get("required_stage"),
        }
        for item in unresolved
    ]
    manifest["intake_decision_records"] = decisions
    manifest["intake_schema_version"] = INTAKE_SCHEMA_VERSION
    manifest["diagnostics"] = diagnostics
    manifest["profile_overlay"] = {
        "source_kind": "profile",
        "profile_source": "projects/corr_dft_v4_1/project_profile.json",
        "profile_version": profile.get("schema_version"),
        "profile_sha256": profile_sha,
        "values": profile,
    }
    profile_fields, reconciliation = _profile_reconciliation(
        manifest, profile, claims, pending_paths, decisions,
    )
    manifest["profile_field_provenance"] = profile_fields
    manifest["profile_reconciliation"] = reconciliation
    # Missing scientific fields and unresolved Owner decisions are review data,
    # not a global compile-time execution gate.
    manifest["compilation_status"] = "NEEDS_REVIEW"
    return CompilationResult(manifest, None, tuple(diagnostics))


__all__ = ["INTAKE_SCHEMA_VERSION", "IntakeValidationError", "FIELD_SPECS",
           "compile_v41_intake"]
