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



def _comparison_context(system_context, comparison_group, group_policy):
    """Resolve system class and a serializable policy for the CP2K advisor."""
    from .cp2k_comparability import (
        check_group_comparability, classify_cp2k_system,
        resolve_comparison_group_policy,
    )

    boundary = str(system_context.get("boundary_conditions") or "NONE").upper()
    elements = system_context.get("elements") or []
    if isinstance(elements, Mapping):
        element_list = [str(symbol) for symbol, count in elements.items() for _ in range(int(count))]
    else:
        element_list = [str(symbol) for symbol in elements]
    raw_type = str(system_context.get("system_type") or "").strip()
    known_types = {
        "isolated_molecule_closed_shell", "isolated_molecule_open_shell",
        "isolated_cluster_metal", "periodic_slab_metal",
        "periodic_bulk_insulator", "periodic_bulk_metal",
    }
    system_spec = {
        "elements": element_list,
        "atom_count": int(system_context.get("atom_count") or len(element_list)),
        "periodic": boundary != "NONE",
        "pbc": boundary,
        "multiplicity": system_context.get("multiplicity", 1),
        "charge": system_context.get("charge", 0),
        "is_metal": system_context.get("is_metal"),
        "is_cluster": system_context.get("is_cluster"),
        "system_kind": (
            raw_type if raw_type in known_types else
            "finite_cluster" if raw_type in {"finite_cluster", "cluster"} else
            "molecule" if raw_type in {"molecule", "isolated_molecule"} else
            "slab" if raw_type in {"periodic_slab", "slab", "surface"} else
            "bulk" if raw_type in {"periodic_bulk", "bulk"} else ""
        ),
    }
    if raw_type in known_types:
        system_spec["system_type"] = raw_type
    classification = classify_cp2k_system(system_spec)

    group_value = comparison_group
    if group_value is None:
        group_value = system_context.get("comparison_group")
    group_mapping = dict(group_value) if isinstance(group_value, Mapping) else {}
    group_type = (
        str(group_mapping.get("group_type") or group_mapping.get("type") or group_mapping.get("name") or "")
        if group_mapping else str(group_value or "")
    ) or "standalone_single_target"
    group_id = str(
        group_mapping.get("group_id") or group_mapping.get("id")
        or (group_policy.get("group_id") if isinstance(group_policy, Mapping) else "")
        or group_type
    )
    targets = group_mapping.get("target_specs", group_mapping.get("targets"))
    if not isinstance(targets, (list, tuple)):
        targets = system_context.get("comparison_target_specs")
    if not isinstance(targets, (list, tuple)):
        targets = [{
            "target_id": str(system_context.get("target_id") or "current-target"),
            "role": str(system_context.get("target_role") or "target"),
            "system_type": classification.get("system_type", raw_type or "unknown"),
            "elements": element_list,
            "atom_count": len(element_list),
            "periodic": boundary != "NONE",
            "is_metal": system_context.get("is_metal"),
            "multiplicity": system_context.get("multiplicity", 1),
        }]

    selected_policy = group_policy
    if selected_policy is not None and callable(getattr(selected_policy, "to_dict", None)):
        selected_policy = selected_policy.to_dict()
    if isinstance(selected_policy, Mapping):
        contract = dict(selected_policy)
        contract.setdefault("group_type", group_type)
        contract.setdefault("group_id", group_id)
        contract.setdefault("group_locked_fields", list(contract.get("locked_fields") or []))
    else:
        contract = resolve_comparison_group_policy(group_type, targets, group_id=group_id).to_dict()

    scf_policy = contract.get("scf_policy") if isinstance(contract.get("scf_policy"), Mapping) else {}
    locked_fields = list(contract.get("group_locked_fields") or contract.get("locked_fields") or [])
    advisor_policy = dict(contract)
    advisor_policy["locked_fields"] = locked_fields
    uniform_solver = scf_policy.get("uniform_method")
    if uniform_solver:
        advisor_policy["locked_solver"] = str(uniform_solver).upper()
        advisor_policy["lock_solver"] = True
    uniform_smearing = scf_policy.get("uniform_smearing")
    if isinstance(uniform_smearing, Mapping):
        advisor_policy["locked_smearing"] = True
        advisor_policy["lock_smearing"] = True
        advisor_policy["uniform_smearing"] = dict(uniform_smearing)
    elif any(str(field).startswith("scf.smearing.") for field in locked_fields):
        advisor_policy["lock_smearing"] = True
        advisor_policy["locked_smearing"] = True
    group_kind = str(contract.get("group_type") or group_type)
    comparability_check = check_group_comparability(contract, targets)
    comparison_owner_options = []
    if comparability_check.get("status") != "PASS":
        for conflict in list(comparability_check.get("conflicts") or []) + list(comparability_check.get("scientific_tradeoffs") or []):
            comparison_owner_options.append({
                "decision": "scientific_comparability",
                "field": conflict.get("field"),
                "issue": conflict.get("reason") or conflict.get("kind") or "Comparison-group contract is unresolved.",
                "options": [conflict.get("suggestion") or "Resolve the declared group-locked field consistently across every member."],
            })
    resolved_lock_status = (
        "NO_CROSS_TASK_ENERGY_CONSTRAINT" if group_kind == "standalone_single_target"
        else "OWNER_DECISION_REQUIRED" if comparability_check.get("status") != "PASS"
        else "LOCKED"
    )
    return {
        "classification": classification,
        "group_contract": contract,
        "advisor_group_policy": advisor_policy,
        "group_id": str(contract.get("group_id") or group_id),
        "group_type": group_kind,
        "locked_fields": locked_fields,
        "lock_status": resolved_lock_status,
        "comparability_check": comparability_check,
        "comparison_owner_options": comparison_owner_options,
    }


def _advisor_geometry(system_context):
    base = system_context.get("base_parameters")
    base = base if isinstance(base, Mapping) else {}
    method = system_context.get("method")
    method = method if isinstance(method, Mapping) else {}
    band_gap = system_context.get(
        "band_gap_ev",
        system_context.get("band_gap", method.get("band_gap_ev", method.get("band_gap"))),
    )
    strict_diagonalization = (
        system_context.get("strict_diagonalization") is True
        or base.get("strict_diagonalization") is True
        or method.get("strict_diagonalization") is True
    )
    return {
        "cell": deepcopy(system_context.get("cell")),
        "positions": deepcopy(system_context.get("positions") or []),
        "elements": deepcopy(system_context.get("elements") or []),
        "atom_count": system_context.get("atom_count"),
        "boundary_conditions": str(system_context.get("boundary_conditions") or "NONE").upper(),
        "system_type": str(system_context.get("system_type") or method.get("system_type") or ""),
        "charge": system_context.get("charge", method.get("charge", 0)),
        "multiplicity": system_context.get("multiplicity", method.get("multiplicity", 1)),
        "closed_shell": system_context.get("closed_shell", method.get("closed_shell")),
        "is_metallic": system_context.get("is_metal", method.get("is_metal")),
        "band_gap_ev": band_gap,
        "strict_diagonalization": strict_diagonalization,
        "psolver": str(base.get("poisson_solver") or method.get("poisson_solver") or "MT"),
    }


def _advisor_preview_deck(parameters, scf_method, base_parameters, comparison, boundary_conditions='NONE'):
    """Build a non-executable deterministic deck fragment for a tier audit."""
    cell = parameters.get("cell") if isinstance(parameters.get("cell"), Mapping) else {}
    lengths = [float(cell.get(axis, 30.0)) for axis in ("a", "b", "c")]
    method = str(scf_method or "UNRESOLVED").upper()
    if method not in {"OT", "DIAGONALIZATION"}:
        method = "DIAGONALIZATION"
    solver = (
        "&OT\n      MINIMIZER DIIS\n      &END OT" if method == "OT"
        else "&DIAGONALIZATION\n        ALGORITHM STANDARD\n      &END DIAGONALIZATION"
    )
    group_policy = comparison.get("advisor_group_policy") if isinstance(comparison, Mapping) else {}
    scf_policy = group_policy.get("scf_policy", {}) if isinstance(group_policy, Mapping) else {}
    smear = base_parameters.get("smearing")
    if not isinstance(smear, Mapping):
        smear = scf_policy.get("uniform_smearing")
    smear_block = ""
    if isinstance(smear, Mapping) and bool(smear.get("enabled", True)):
        smear_block = (
            "      &SMEAR ON\n"
            f"        METHOD {str(smear.get('method') or 'FERMI_DIRAC')}\n"
            f"        ELECTRONIC_TEMPERATURE {float(smear.get('temperature_k') or 300.0):g}\n"
            "      &END SMEAR\n"
        )
    return (
        "&GLOBAL\n  RUN_TYPE ENERGY\n&END GLOBAL\n"
        "&FORCE_EVAL\n  &DFT\n"
        f"    CUTOFF {float(parameters.get('cutoff_ry') or 500):g}\n"
        f"    REL_CUTOFF {float(parameters.get('rel_cutoff_ry') or 60):g}\n"
        "    &SCF\n"
        f"      EPS_SCF {float(parameters.get('eps_scf') or 1e-6):.8g}\n"
        f"      {solver}\n{smear_block}"
        "    &END SCF\n"
        "    &POISSON\n"
        f"      PERIODIC {str(base_parameters.get('poisson_periodicity') or boundary_conditions)}\n"
        f"      PSOLVER {str(base_parameters.get('poisson_solver') or 'MT')}\n"
        "    &END POISSON\n"
        "  &END DFT\n  &SUBSYS\n    &CELL\n"
        f"      ABC {lengths[0]:g} {lengths[1]:g} {lengths[2]:g}\n"
        f"      PERIODIC {str(boundary_conditions or 'NONE')}\n    &END CELL\n"
        "  &END SUBSYS\n&END FORCE_EVAL\n"
    )


def _solver_from_draft(draft, fallback):
    raw = draft if isinstance(draft, str) else (
        draft.get("input_text", "") if isinstance(draft, Mapping) else ""
    )
    text = str(raw)
    if "&OT" in text.upper() or re.search(r"(?im)^\s*(?:SCF_)?METHOD\s+OT\b", text):
        return "OT"
    if "&DIAGONALIZATION" in text.upper() or re.search(
        r"(?im)^\s*(?:SCF_)?METHOD\s+DIAGONALIZATION\b", text
    ):
        return "DIAGONALIZATION"
    return str(fallback or "UNRESOLVED").upper()


def build_input_generation_tiers(
    system_context: Mapping[str, Any],
    *,
    comparison_group: str | Mapping[str, Any] | None = None,
    group_policy: Any = None,
    resources: Mapping[str, Any] | None = None,
    draft_factory: Any = None,
) -> dict[str, Any]:
    """Build reproducible tier proposals from a frozen-plan baseline."""
    if not isinstance(system_context, Mapping):
        raise ValueError("system_context must be an object")
    from .cp2k_input_advisor import refine_cp2k_draft_once

    comparison = _comparison_context(system_context, comparison_group, group_policy)
    resource_context = deepcopy(dict(resources or system_context.get("resources") or {}))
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
    operation = str(source.get("operation") or system_context.get("operation") or "cp2k.geo_opt").strip()
    if operation not in {"cp2k.geo_opt", "cp2k.energy", "cp2k.vibrational_analysis"}:
        raise ValueError(f"unsupported CP2K tier operation: {operation!r}")
    is_geo_opt = operation == "cp2k.geo_opt"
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
        "operation": operation,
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
            "operation": operation,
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
        if is_geo_opt and parameters["max_opt_steps"] is None:
            unresolved.append("冻结 CalculationPlan 未提供最大几何优化步数")
        if is_geo_opt and parameters["max_force_hartree_per_bohr"] is None:
            unresolved.append("冻结 CalculationPlan 未提供几何优化力收敛判据")
        base_solver = str(scf.get("method") or source.get("scf_method") or "UNRESOLVED")
        locked_values = {}
        locked_fields = set(str(item) for item in comparison["locked_fields"])
        if "numerics.cutoff_ry" in locked_fields:
            parameters["cutoff_ry"] = int(cutoff)
            locked_values["cutoff_ry"] = int(cutoff)
        if "numerics.rel_cutoff_ry" in locked_fields:
            parameters["rel_cutoff_ry"] = int(rel_cutoff)
            locked_values["rel_cutoff_ry"] = int(rel_cutoff)
        if "scf.eps_scf" in locked_fields:
            parameters["eps_scf"] = float(eps_scf)
            locked_values["eps_scf"] = float(eps_scf)
        if "scf.method" in locked_fields:
            base_solver = str(comparison["advisor_group_policy"].get("locked_solver") or base_solver).upper()
            locked_values["scf_method"] = base_solver
        factory = draft_factory or system_context.get("cp2k_draft_factory")
        if callable(factory):
            draft = factory(
                tier=name, parameters=deepcopy(parameters), system_context=system_context,
                comparison_group=deepcopy(comparison["group_contract"]),
                resources=deepcopy(resource_context),
            )
        else:
            supplied_draft = system_context.get("cp2k_draft")
            draft = deepcopy(supplied_draft) if supplied_draft is not None else _advisor_preview_deck(
                parameters, base_solver, source, comparison,
                boundary_conditions=boundary,
            )
        advisor_geometry_context = _advisor_geometry(system_context)
        advisor_result = refine_cp2k_draft_once(
            draft, advisor_geometry_context, resource_context,
            group_policy=comparison["advisor_group_policy"],
        )
        advisor = (
            dict(advisor_result) if isinstance(advisor_result, Mapping) else {
                "status": "NEEDS_OWNER_DECISION",
                "draft": draft,
                "geometry": advisor_geometry_context,
                "resources": resource_context,
                "owner_options": [],
                "audit_after": {},
                "audit_before": {},
                "diagnostics": ["CP2K Advisor did not return a verified result mapping."],
            }
        )
        effective_draft = advisor.get("draft", draft)
        effective_geometry = (
            advisor.get("geometry")
            if isinstance(advisor.get("geometry"), Mapping)
            else advisor_geometry_context
        )
        effective_cell = effective_geometry.get("cell")
        # Keep the preset parameter object frozen to the Plan-derived tier. The
        # advisor's compact finite box is a target-adaptive recommendation shown
        # separately in resource_estimate and applied only to the actual deck
        # during prepare-inputs, where its receipt is persisted.
        solver = _solver_from_draft(effective_draft, base_solver)
        audit_after = advisor.get("audit_after")
        audit_before = advisor.get("audit_before")
        advisor_metrics = (
            dict(audit_after.get("metrics") or {})
            if isinstance(audit_after, Mapping) else {}
        )
        if not advisor_metrics:
            advisor_metrics = (
                dict(audit_before.get("metrics") or {})
                if isinstance(audit_before, Mapping) else {}
            )
        revised_resources = advisor.get("resources") if isinstance(advisor.get("resources"), Mapping) else resource_context
        revised_ranks = next(
            (revised_resources.get(key) for key in ("mpi_ranks", "ranks", "ntasks", "num_mpi_ranks")
             if revised_resources.get(key) is not None), None,
        )
        total_memory = next(
            (revised_resources.get(key) for key in ("total_mem_gb", "total_memory_gb", "memory_gb", "mem_gb")
             if revised_resources.get(key) is not None), None,
        )
        memory_per_rank = (
            float(total_memory) / int(revised_ranks)
            if total_memory is not None and revised_ranks not in (None, 0) else None
        )
        cell_lengths = None
        if isinstance(effective_cell, Mapping) and all(key in effective_cell for key in ("a", "b", "c")):
            cell_lengths = [float(effective_cell[key]) for key in ("a", "b", "c")]
        else:
            cell_lengths = advisor_metrics.get("cell_angstrom")
        fft_shape = advisor_metrics.get("fft_grid_shape")
        base_grid = advisor_metrics.get("base_grid_shape")
        fft_label = None
        if advisor_metrics.get("fft_grid_points") is not None:
            factor = int(advisor_metrics.get("mt_fft_volume_factor") or 1)
            fft_label = (
                f"{advisor_metrics.get('fft_grid_points')} points (MT × 8)"
                if factor == 8 else f"{advisor_metrics.get('fft_grid_points')} points"
            )
        decision_status = str(advisor.get("status") or "NEEDS_OWNER_DECISION")
        owner_options = list(advisor.get("owner_options") or []) + deepcopy(comparison["comparison_owner_options"])
        owner_decision_required = (
            decision_status == "NEEDS_OWNER_DECISION"
            or comparison["comparability_check"].get("status") != "PASS"
        )
        tiers[name] = {
            "parameters": parameters,
            "scf_method": solver,
            "tradeoff": spec["tradeoff"],
            "estimated_runtime": _runtime_estimate(atom_count, name, boundary),
            "unresolved_fields": unresolved,
            "recommended": name == "Balanced",
            "advisor": deepcopy(advisor),
            "group_locked_parameters": locked_values,
            "resource_estimate": {
                "recommended_box_angstrom": cell_lengths,
                "base_grid_shape": base_grid,
                "fft_grid_shape": fft_shape,
                "fft_grid_points": advisor_metrics.get("fft_grid_points"),
                "fft_grid_label": fft_label,
                "mt_fft_volume_factor": advisor_metrics.get("mt_fft_volume_factor", 1),
                "recommended_mpi_ranks": revised_ranks,
                "total_memory_gb": total_memory,
                "memory_gb_per_rank": memory_per_rank,
                "scf_solver": solver,
                "energy_comparability_lock_status": comparison["lock_status"],
            },
            "owner_decision_required": owner_decision_required,
            "owner_options": deepcopy(owner_options),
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
        "comparison": {
            "group_id": comparison["group_id"],
            "group_type": comparison["group_type"],
            "lock_status": comparison["lock_status"],
            "group_locked_fields": deepcopy(comparison["locked_fields"]),
            "target_adaptive_fields": deepcopy(comparison["group_contract"].get("target_adaptive_fields") or []),
            "group_contract": deepcopy(comparison["group_contract"]),
            "advisor_group_policy": deepcopy(comparison["advisor_group_policy"]),
            "system_classification": deepcopy(comparison["classification"]),
            "comparability_check": deepcopy(comparison["comparability_check"]),
            "owner_options": deepcopy(comparison["comparison_owner_options"]),
        },
        "resources": resource_context,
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
    operation = str(
        parameters.get("operation")
        or (system_context.get("base_parameters") or {}).get("operation")
        or system_context.get("operation")
        or "cp2k.geo_opt"
    )
    optimizer_overrides = {"max_opt_steps", "max_force_hartree_per_bohr"} & set(overrides)
    if operation != "cp2k.geo_opt" and optimizer_overrides:
        raise ValueError(
            "GEO_OPT-only overrides are not valid for " + operation
        )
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
    if operation == "cp2k.geo_opt" and any(value is None for value in (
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
    operation = str(effective.get("operation") or baseline.get("operation") or "cp2k.geo_opt")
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
        "operation": operation,
        "baseline_parameters": baseline,
        "preset_parameters": deepcopy(dict(tiers[selected_tier]["parameters"])),
        "overrides": resolved["overrides"],
        "effective_parameters": effective,
        "system": deepcopy(dict(tier_catalog.get("system") or {})),
        "estimated_runtime": deepcopy(dict(tiers[selected_tier].get("estimated_runtime") or {})),
        "advisor": deepcopy(dict(tiers[selected_tier].get("advisor") or {})),
        "resource_estimate": deepcopy(dict(tiers[selected_tier].get("resource_estimate") or {})),
        "comparison": deepcopy(dict(tier_catalog.get("comparison") or {})),
        "owner_decision_required": bool(tiers[selected_tier].get("owner_decision_required")),
        "owner_options": deepcopy(list(tiers[selected_tier].get("owner_options") or [])),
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
    start = re.search(r"(?im)^\s*&GEO_OPT(?:\s|$)[^\r\n]*", input_text)
    if start is None:
        if requested:
            raise ValueError(
                "CP2K input has no &GEO_OPT section for selected optimization overrides"
            )
        return input_text
    end = re.search(
        r"(?im)^\s*&END\s+GEO_OPT\b[^\r\n]*", input_text[start.end():]
    )
    if end is None:
        if requested:
            raise ValueError("CP2K &GEO_OPT section is not closed")
        return input_text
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
    patched = input_text[:start.start()] + block + input_text[end_finish:]

    # A GEO_OPT run must emit the converged coordinates as a retrievable
    # artifact, even when no explicit convergence override was requested.
    # Reuse an existing &PRINT section instead of creating a duplicate one.
    if not re.search(r"(?im)^\s*&TRAJECTORY\b", patched):
        motion = re.search(r"(?im)^\s*&MOTION(?:\s|$)[^\r\n]*", patched)
        if motion is None:
            raise ValueError("CP2K input has no &MOTION section for the trajectory print")
        motion_close = re.search(
            r"(?im)^\s*&END\s+MOTION\b[^\r\n]*", patched[motion.end():]
        )
        if motion_close is None:
            raise ValueError("CP2K &MOTION section is not closed")
        motion_end = motion.end() + motion_close.start()
        motion_body = patched[motion.end():motion_end]
        trajectory_block = (
            "    &TRAJECTORY\n"
            "      FORMAT XYZ\n"
            "      FILENAME optimized_structure.xyz\n"
            "      &EACH\n"
            "        GEO_OPT 1\n"
            "      &END EACH\n"
            "    &END TRAJECTORY\n"
        )
        existing_print = re.search(r"(?im)^\s*&PRINT(?:\s|$)[^\r\n]*", motion_body)
        if existing_print is not None:
            print_close = re.search(
                r"(?im)^\s*&END\s+PRINT\b[^\r\n]*", motion_body[existing_print.end():]
            )
            if print_close is None:
                raise ValueError("CP2K &PRINT section is not closed")
            insert_at = motion.end() + existing_print.end() + print_close.start()
            insertion = trajectory_block
        else:
            insert_at = motion_end
            insertion = "  &PRINT\n" + trajectory_block + "  &END PRINT\n"
        patched = patched[:insert_at] + insertion + patched[insert_at:]
    return patched


__all__ = [
    "INPUT_GENERATION_TIER_SCHEMA_VERSION",
    "INPUT_GENERATION_TIERS",
    "build_input_generation_tiers",
    "validate_input_generation_overrides",
    "resolve_input_generation_selection",
    "apply_cp2k_optimization_parameters",
]
