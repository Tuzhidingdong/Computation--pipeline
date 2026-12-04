"""Deterministic Fast/Balanced/High-Accuracy CP2K input-generation presets.

Presets are relative proposals derived only from the frozen CalculationPlan and
resolved structure. They do not create scientific approval or execution consent.
"""
from __future__ import annotations

import math
import re
from copy import deepcopy
from typing import Any, Mapping

INPUT_GENERATION_TIER_SCHEMA_VERSION = "1.0.0"
INPUT_GENERATION_TIERS = ("Fast", "Balanced", "High-Accuracy")

_OVERRIDE_LIMITS = {
    "cutoff_ry": (50, 3000, True),
    "rel_cutoff_ry": (10, 1000, True),
    "eps_scf": (1e-12, 1e-2, False),
    "max_scf": (10, 5000, True),
    "max_opt_steps": (10, 5000, True),
    "max_force_hartree_per_bohr": (1e-10, 1e-1, False),
    "vacuum_margin_angstrom": (3.0, 40.0, False),
    "cell_a_angstrom": (5.0, 1000.0, False),
    "cell_b_angstrom": (5.0, 1000.0, False),
    "cell_c_angstrom": (5.0, 1000.0, False),
}


def _finite_number(
    value: Any, label: str, *, minimum: float, maximum: float,
    integer: bool = False,
) -> float | int:
    if isinstance(value, bool):
        raise ValueError(label + " must be numeric, not boolean")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(label + " must be numeric") from exc
    if not math.isfinite(number) or number < minimum or number > maximum:
        raise ValueError(
            label + " must be finite and within [" + str(minimum) + ", " + str(maximum) + "]"
        )
    if integer:
        if not number.is_integer():
            raise ValueError(label + " must be an integer")
        return int(number)
    return number


def _geometry_summary(system: Mapping[str, Any]) -> dict[str, Any]:
    cell = system.get("cell")
    positions = system.get("positions")
    boundary = str(system.get("boundary_conditions") or "NONE").upper()
    coordinates_centered = system.get("center_coordinates") is True
    if not isinstance(cell, Mapping) or not isinstance(positions, (list, tuple)) or not positions:
        return {
            "cell": dict(cell or {}) if isinstance(cell, Mapping) else {},
            "spans": None, "vacuum_margin_angstrom": None,
            "non_periodic_axes": [], "orthogonal": False,
        }
    try:
        lengths = [float(cell[key]) for key in ("a", "b", "c")]
        angles = [float(cell[key]) for key in ("alpha", "beta", "gamma")]
        coordinates = [[float(item) for item in point[:3]] for point in positions]
    except (KeyError, TypeError, ValueError, OverflowError, IndexError):
        return {
            "cell": dict(cell), "spans": None,
            "vacuum_margin_angstrom": None, "non_periodic_axes": [],
            "orthogonal": False,
        }
    if any(not math.isfinite(value) or value <= 0 for value in lengths):
        return {
            "cell": dict(cell), "spans": None,
            "vacuum_margin_angstrom": None, "non_periodic_axes": [],
            "orthogonal": False,
        }
    flat_coordinates = [value for point in coordinates for value in point]
    if any(not math.isfinite(value) for value in angles + flat_coordinates):
        return {
            "cell": dict(cell), "spans": None,
            "vacuum_margin_angstrom": None, "non_periodic_axes": [],
            "orthogonal": False,
        }
    periodic = set() if boundary == "NONE" else set(boundary)
    non_periodic_axes = [
        index for index, axis in enumerate("XYZ") if axis not in periodic
    ]
    spans = [
        max(point[index] for point in coordinates) - min(point[index] for point in coordinates)
        for index in range(3)
    ]
    orthogonal = all(abs(angle - 90.0) <= 1e-6 for angle in angles)
    margin = None
    if orthogonal and coordinates_centered and non_periodic_axes:
        gaps = [(lengths[index] - spans[index]) / 2.0 for index in non_periodic_axes]
        if all(gap >= 0 for gap in gaps):
            margin = min(gaps)
    return {
        "cell": {
            **dict(cell), "a": lengths[0], "b": lengths[1], "c": lengths[2],
        },
        "spans": spans,
        "vacuum_margin_angstrom": margin,
        "non_periodic_axes": non_periodic_axes,
        "orthogonal": orthogonal,
        "coordinates_centered": coordinates_centered,
    }


def _runtime_estimate(atom_count: int, tier: str, boundary: str) -> dict[str, str]:
    if atom_count <= 20:
        size_context = "小型体系（1–20 原子）"
    elif atom_count <= 100:
        size_context = "中型体系（21–100 原子）"
    elif atom_count <= 300:
        size_context = "大型体系（101–300 原子）"
    else:
        size_context = "超大型体系（>300 原子）"
    boundary_context = (
        "有限团簇 / 非周期"
        if boundary == "NONE"
        else "完全周期"
        if boundary == "XYZ"
        else "部分周期（表面 / 线 / 片层等）"
    )
    ranges = {
        "Fast": "预计低于 Balanced（仅定性趋势）",
        "Balanced": "比较基准（约 1.0×）",
        "High-Accuracy": "预计高于 Balanced（仅定性趋势）",
    }
    return {
        "system_size_context": size_context,
        "boundary_context": boundary_context,
        "relative_to_balanced": ranges[tier],
        "absolute_estimate": "不可估算：缺少同类历史耗时与实际资源配置",
        "basis": "仅表示参数档位的定性成本方向，不是排队或墙钟时间承诺",
    }


def build_input_generation_tiers(system_context: Mapping[str, Any]) -> dict[str, Any]:
    """Build reproducible tier proposals from a frozen-plan baseline."""
    if not isinstance(system_context, Mapping):
        raise ValueError("system_context must be an object")
    atom_count = system_context.get("atom_count")
    if isinstance(atom_count, bool) or not isinstance(atom_count, int) or atom_count < 1:
        raise ValueError("atom_count must be a positive integer")

    elements = system_context.get("elements") or []
    if isinstance(elements, Mapping):
        element_counts = {}
        for key, value in elements.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError("element composition counts must be positive integers")
            element_counts[str(key)] = value
    elif isinstance(elements, (list, tuple, set)):
        element_counts: dict[str, int] = {}
        for value in elements:
            symbol = str(value).strip()
            if symbol:
                element_counts[symbol] = element_counts.get(symbol, 0) + 1
    else:
        raise ValueError("elements must be a list, set or element-count mapping")
    if sum(element_counts.values()) != atom_count:
        raise ValueError("element composition count must equal atom_count")
    boundary = str(system_context.get("boundary_conditions") or "").upper()
    if boundary not in {"NONE", "X", "Y", "Z", "XY", "XZ", "YZ", "XYZ"}:
        raise ValueError(
            "boundary_conditions must explicitly declare CP2K NONE/X/Y/Z/XY/XZ/YZ/XYZ"
        )
    explicit_type = str(system_context.get("system_type") or "").strip()
    system_type = explicit_type or (
        "finite_cluster" if boundary == "NONE"
        else "periodic_bulk" if boundary == "XYZ"
        else "periodic_slab_or_wire"
    )
    size_class = (
        "small (1–20 atoms)" if atom_count <= 20
        else "medium (21–100 atoms)" if atom_count <= 100
        else "large (101–300 atoms)" if atom_count <= 300
        else "very_large (>300 atoms)"
    )
    target_id_value = system_context.get("target_id")
    target_id = str(target_id_value).strip() if target_id_value is not None else None
    if target_id_value is not None and not target_id:
        raise ValueError("target_id must be a non-empty identifier when provided")

    source = system_context.get("base_parameters")
    if not isinstance(source, Mapping):
        raise ValueError("base_parameters must come from the frozen CalculationPlan")
    scf = source.get("scf") if isinstance(source.get("scf"), Mapping) else {}
    cutoff = _finite_number(
        source.get("cutoff_ry"), "base cutoff_ry",
        minimum=50, maximum=3000, integer=True,
    )
    rel_cutoff = _finite_number(
        source.get("rel_cutoff_ry"), "base rel_cutoff_ry",
        minimum=10, maximum=1000, integer=True,
    )
    eps_scf = _finite_number(
        scf.get("eps_scf", source.get("eps_scf")), "base eps_scf",
        minimum=1e-12, maximum=1e-2,
    )
    max_scf = _finite_number(
        scf.get("max_scf", source.get("max_scf")), "base max_scf",
        minimum=10, maximum=5000, integer=True,
    )
    if rel_cutoff > cutoff:
        raise ValueError("frozen-plan rel_cutoff_ry cannot exceed cutoff_ry")
    max_opt_steps_raw = source.get("max_opt_steps")
    max_force_raw = source.get("max_force_hartree_per_bohr")
    max_opt_steps = None if max_opt_steps_raw is None else _finite_number(
        max_opt_steps_raw, "base max_opt_steps",
        minimum=10, maximum=5000, integer=True,
    )
    max_force = None if max_force_raw is None else _finite_number(
        max_force_raw, "base max_force_hartree_per_bohr",
        minimum=1e-10, maximum=1e-1,
    )
    geometry = _geometry_summary(system_context)
    base_cell = dict(geometry["cell"])
    baseline = {
        "cutoff_ry": int(cutoff),
        "rel_cutoff_ry": int(rel_cutoff),
        "eps_scf": float(eps_scf),
        "max_scf": int(max_scf),
        "max_opt_steps": max_opt_steps,
        "max_force_hartree_per_bohr": max_force,
        "vacuum_margin_angstrom": geometry["vacuum_margin_angstrom"],
        "cell": base_cell,
    }
    tier_specs = {
        "Fast": {
            "cutoff_factor": 0.9, "eps_factor": 10.0, "scf_factor": 0.75,
            "steps_factor": 0.75, "force_factor": 2.0,
            "tradeoff": "更快探索；较低网格精度与较宽松 SCF/几何优化收敛",
        },
        "Balanced": {
            "cutoff_factor": 1.0, "eps_factor": 1.0, "scf_factor": 1.0,
            "steps_factor": 1.0, "force_factor": 1.0,
            "tradeoff": "保持冻结 Plan 基准；默认推荐用于常规正式计算",
        },
        "High-Accuracy": {
            "cutoff_factor": 1.2, "eps_factor": 0.1, "scf_factor": 1.5,
            "steps_factor": 1.5, "force_factor": 0.5,
            "tradeoff": "更高网格精度与更严格收敛；通常需要更长计算时间",
        },
    }
    tiers: dict[str, Any] = {}
    for name, spec in tier_specs.items():
        tier_cutoff = min(
            3000, max(50, int(round(int(cutoff) * spec["cutoff_factor"])))
        )
        tier_rel_cutoff = min(
            1000, max(10, int(round(int(rel_cutoff) * spec["cutoff_factor"])))
        )
        tier_rel_cutoff = min(tier_rel_cutoff, tier_cutoff)
        parameters = {
            "cutoff_ry": tier_cutoff,
            "rel_cutoff_ry": tier_rel_cutoff,
            "eps_scf": max(1e-12, min(1e-2, float(eps_scf) * spec["eps_factor"])),
            "max_scf": min(5000, max(10, int(round(int(max_scf) * spec["scf_factor"])))),
            "max_opt_steps": (
                None if max_opt_steps is None
                else min(5000, max(10, int(round(int(max_opt_steps) * spec["steps_factor"]))))
            ),
            "max_force_hartree_per_bohr": (
                None if max_force is None
                else min(1e-1, float(max_force) * spec["force_factor"])
            ),
            "vacuum_margin_angstrom": geometry["vacuum_margin_angstrom"],
            "cell": deepcopy(base_cell),
        }
        unresolved = []
        if parameters["vacuum_margin_angstrom"] is None and boundary != "XYZ":
            unresolved.append(
                "真空边距无法从当前结构/盒子可靠计算；需要手动给出"
            )
        if parameters["max_opt_steps"] is None:
            unresolved.append("冻结 CalculationPlan 未提供最大几何优化步数")
        if parameters["max_force_hartree_per_bohr"] is None:
            unresolved.append("冻结 CalculationPlan 未提供几何优化力收敛判据")
        tiers[name] = {
            "parameters": parameters,
            "scf_method": str(scf.get("method") or source.get("scf_method") or "UNRESOLVED"),
            "tradeoff": spec["tradeoff"],
            "estimated_runtime": _runtime_estimate(atom_count, name, boundary),
            "unresolved_fields": unresolved,
            "recommended": name == "Balanced",
        }
    return {
        "schema_version": INPUT_GENERATION_TIER_SCHEMA_VERSION,
        "system": {
            "atom_count": atom_count,
            "elements": sorted(element_counts),
            "element_counts": dict(sorted(element_counts.items())),
            "boundary_conditions": boundary,
            "system_type": system_type,
            "size_class": size_class,
            **({"target_id": target_id} if target_id is not None else {}),
        },
        "baseline_parameters": baseline,
        "tiers": tiers,
        "allowed_overrides": {
            key: {
                "minimum": bounds[0], "maximum": bounds[1],
                "integer": bounds[2],
            }
            for key, bounds in _OVERRIDE_LIMITS.items()
        },
        "limitations": [
            "倍率是确定性的比较建议，不替代体系专属收敛测试或文献/赝势要求。",
            "绝对耗时须由同类历史任务和实际资源配置估算；无此证据时不伪造小时数。",
            "缺失的真空边距、优化步数或力判据保持未解析，不从经验默认值补齐。",
        ],
    }


def validate_input_generation_overrides(
    tier: Mapping[str, Any],
    overrides: Mapping[str, Any] | None,
    *,
    system_context: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply a strict allow-list of explicit parameter overrides to one tier."""
    if not isinstance(tier, Mapping) or not isinstance(tier.get("parameters"), Mapping):
        raise ValueError("selected tier configuration is invalid")
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, Mapping):
        raise ValueError("input-generation overrides must be a JSON object")
    unknown = sorted(set(overrides) - set(_OVERRIDE_LIMITS))
    if unknown:
        raise ValueError("unsupported input-generation override(s): " + ", ".join(unknown))

    parameters = deepcopy(dict(tier["parameters"]))
    normalized: dict[str, int | float] = {}
    for key, raw in overrides.items():
        minimum, maximum, integer = _OVERRIDE_LIMITS[key]
        value = _finite_number(
            raw, key, minimum=minimum, maximum=maximum, integer=integer,
        )
        normalized[key] = value
        if key in {"cell_a_angstrom", "cell_b_angstrom", "cell_c_angstrom"}:
            axis = key[5].lower()
            parameters["cell"][axis] = float(value)
        else:
            parameters[key] = value

    if "vacuum_margin_angstrom" in normalized and any(
        key in normalized
        for key in ("cell_a_angstrom", "cell_b_angstrom", "cell_c_angstrom")
    ):
        raise ValueError(
            "vacuum_margin_angstrom conflicts with explicit cell_a/b/c overrides"
        )
    if parameters["rel_cutoff_ry"] > parameters["cutoff_ry"]:
        raise ValueError("rel_cutoff_ry cannot exceed cutoff_ry")
    if any(value is None for value in (
        parameters.get("max_opt_steps"),
        parameters.get("max_force_hartree_per_bohr"),
    )):
        raise ValueError(
            "explicit max_opt_steps and max_force_hartree_per_bohr are required; "
            "supply them as user-selected overrides when absent from the frozen Plan"
        )

    geometry = _geometry_summary(system_context)
    cell_overrides = {
        "cell_a_angstrom", "cell_b_angstrom", "cell_c_angstrom"
    } & set(normalized)
    if ({"vacuum_margin_angstrom"} & set(normalized) or cell_overrides) and (
        geometry["non_periodic_axes"] and not geometry["orthogonal"]
    ):
        raise ValueError(
            "vacuum / cell overrides require an orthogonal cell for non-periodic directions"
        )
    if ({"vacuum_margin_angstrom"} & set(normalized) or cell_overrides) and (
        geometry["non_periodic_axes"] and not geometry["coordinates_centered"]
    ):
        raise ValueError(
            "vacuum / non-periodic cell overrides require center_coordinates=true"
        )
    if "vacuum_margin_angstrom" in normalized:
        if not geometry["non_periodic_axes"] or geometry["spans"] is None:
            raise ValueError(
                "vacuum_margin_angstrom requires resolved coordinates in a non-periodic direction"
            )
        for index in geometry["non_periodic_axes"]:
            axis = "abc"[index]
            parameters["cell"][axis] = float(
                geometry["spans"][index] + 2.0 * normalized["vacuum_margin_angstrom"]
            )
    if geometry["spans"] is not None and geometry["orthogonal"]:
        final_gaps = []
        for index, axis in enumerate("abc"):
            if index in geometry["non_periodic_axes"]:
                gap = (float(parameters["cell"][axis]) - geometry["spans"][index]) / 2.0
                if gap < 3.0:
                    raise ValueError(
                        "cell." + axis + " leaves less than 3.0 angstrom vacuum "
                        "for this non-periodic direction"
                    )
                final_gaps.append(gap)
        if final_gaps:
            parameters["vacuum_margin_angstrom"] = min(final_gaps)
    return {"parameters": parameters, "overrides": normalized}


def resolve_input_generation_selection(
    tier_catalog: Mapping[str, Any],
    selected_tier: str,
    overrides: Mapping[str, Any] | None = None,
    *,
    system_context: Mapping[str, Any],
) -> dict[str, Any]:
    """Resolve a named tier and user overrides into an auditable selection record."""
    if selected_tier not in INPUT_GENERATION_TIERS:
        raise ValueError(
            "input_generation_tier must be one of: " + ", ".join(INPUT_GENERATION_TIERS)
        )
    tiers = tier_catalog.get("tiers") if isinstance(tier_catalog, Mapping) else None
    if not isinstance(tiers, Mapping) or selected_tier not in tiers:
        raise ValueError("tier_catalog is missing the selected tier")
    resolved = validate_input_generation_overrides(
        tiers[selected_tier], overrides, system_context=system_context,
    )
    baseline = deepcopy(dict(tier_catalog.get("baseline_parameters") or {}))
    effective = resolved["parameters"]
    compare_keys = (
        "cutoff_ry", "rel_cutoff_ry", "eps_scf", "max_scf",
        "max_opt_steps", "max_force_hartree_per_bohr",
        "vacuum_margin_angstrom", "cell",
    )
    changed = any(effective.get(key) != baseline.get(key) for key in compare_keys)
    unresolved = list(tiers[selected_tier].get("unresolved_fields") or [])
    if effective.get("max_opt_steps") is not None:
        unresolved = [
            item for item in unresolved
            if "最大几何优化步数" not in item
        ]
    if effective.get("max_force_hartree_per_bohr") is not None:
        unresolved = [
            item for item in unresolved
            if "几何优化力收敛判据" not in item
        ]
    if unresolved:
        raise ValueError(
            "input-generation tier still has unresolved scientific settings: "
            + "; ".join(unresolved)
        )
    return {
        "schema_version": INPUT_GENERATION_TIER_SCHEMA_VERSION,
        "selected_tier": selected_tier,
        "baseline_parameters": baseline,
        "preset_parameters": deepcopy(dict(tiers[selected_tier]["parameters"])),
        "overrides": resolved["overrides"],
        "effective_parameters": effective,
        "system": deepcopy(dict(tier_catalog.get("system") or {})),
        "estimated_runtime": deepcopy(dict(tiers[selected_tier].get("estimated_runtime") or {})),
        "unresolved_fields": unresolved,
        "requires_scientific_revalidation": bool(changed),
        "scientific_approval": "NOT_GRANTED_BY_TIER_SELECTION",
        "execution_authorization": "NOT_GRANTED_BY_TIER_SELECTION",
    }


def apply_cp2k_optimization_parameters(
    input_text: str, effective_parameters: Mapping[str, Any],
) -> str:
    """Patch only explicit GEO_OPT convergence values into a generated CP2K deck."""
    if not isinstance(input_text, str) or not isinstance(effective_parameters, Mapping):
        raise ValueError("input_text and effective_parameters must be valid")
    requested = {}
    if effective_parameters.get("max_opt_steps") is not None:
        requested["MAX_ITER"] = int(effective_parameters["max_opt_steps"])
    if effective_parameters.get("max_force_hartree_per_bohr") is not None:
        requested["MAX_FORCE"] = format(
            float(effective_parameters["max_force_hartree_per_bohr"]), ".8g"
        )
    if not requested:
        return input_text

    start = re.search(r"(?im)^\s*&GEO_OPT(?:\s|$)[^\r\n]*", input_text)
    if start is None:
        raise ValueError(
            "CP2K input has no &GEO_OPT section for selected optimization overrides"
        )
    end = re.search(
        r"(?im)^\s*&END\s+GEO_OPT\b[^\r\n]*", input_text[start.end():]
    )
    if end is None:
        raise ValueError("CP2K &GEO_OPT section is not closed")
    end_finish = start.end() + end.end()
    block = input_text[start.start():end_finish]
    for key, value in requested.items():
        pattern = re.compile(r"(?im)^(\s*)" + key + r"\s+\S+[^\r\n]*$")
        match = pattern.search(block)
        replacement = (match.group(1) if match else "      ") + key + " " + str(value)
        if match:
            block = block[:match.start()] + replacement + block[match.end():]
        else:
            close = re.search(
                r"(?im)^\s*&END\s+GEO_OPT\b[^\r\n]*$", block
            )
            if close is None:
                raise ValueError("CP2K &GEO_OPT closing marker disappeared")
            block = block[:close.start()] + replacement + "\n" + block[close.start():]
    return input_text[:start.start()] + block + input_text[end_finish:]


__all__ = [
    "INPUT_GENERATION_TIER_SCHEMA_VERSION",
    "INPUT_GENERATION_TIERS",
    "build_input_generation_tiers",
    "validate_input_generation_overrides",
    "resolve_input_generation_selection",
    "apply_cp2k_optimization_parameters",
]
