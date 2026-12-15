"""Deterministic CP2K input health checks and one-pass draft refinement.

The advisor is deliberately non-fatal: it returns diagnostics and, when useful,
one structured rewrite proposal. It never grants scientific approval or execution
authorization. The module has no dependencies outside the Python standard library.
"""
from __future__ import annotations

import inspect
import math
import re
from copy import deepcopy
from typing import Any, Callable, Mapping, Sequence
from .cp2k_input_policy import resolve_scf_strategy
from .cp2k_ast_builder import parse_to_ast, upsert_section, upsert_keyword, remove_section, serialize_ast
from .cp2k_coordinate_guard import (
    center_cp2k_coordinates,
    center_cp2k_coordinates_ast,
    center_geometry_coordinates,
    coordinate_bounds,
    ensure_center_coordinates,
    ensure_center_coordinates_ast,
    has_topology_center_coordinates,
    parse_cp2k_coordinates,
)

BOHR_TO_ANGSTROM = 0.529177210903
_COMPLEX_BYTES = 16
_GB = 1_000_000_000

_ATOMIC_NUMBERS = {
    "H": 1, "He": 2, "Li": 3, "Be": 4, "B": 5, "C": 6, "N": 7,
    "O": 8, "F": 9, "Ne": 10, "Na": 11, "Mg": 12, "Al": 13,
    "Si": 14, "P": 15, "S": 16, "Cl": 17, "Ar": 18, "K": 19,
    "Ca": 20, "Sc": 21, "Ti": 22, "V": 23, "Cr": 24, "Mn": 25,
    "Fe": 26, "Co": 27, "Ni": 28, "Cu": 29, "Zn": 30,
    "Ga": 31, "Ge": 32, "As": 33, "Se": 34, "Br": 35, "Kr": 36,
    "Rb": 37, "Sr": 38, "Y": 39, "Zr": 40, "Nb": 41, "Mo": 42,
    "Ag": 47, "Cd": 48, "Sn": 50, "I": 53, "Pt": 78, "Au": 79,
}


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _positive_int(value: Any, default: int | None = None) -> int | None:
    number = _number(value)
    if number is None or number <= 0 or not number.is_integer():
        return default
    return int(number)


def _draft_text(draft: Any) -> str:
    if isinstance(draft, str):
        return draft
    if isinstance(draft, Mapping):
        for key in ("input_text", "cp2k_input", "text", "deck", "content"):
            value = draft.get(key)
            if isinstance(value, str):
                return value
        nested = draft.get("input")
        if isinstance(nested, str):
            return nested
        if isinstance(nested, Mapping):
            for key in ("text", "content", "input_text"):
                if isinstance(nested.get(key), str):
                    return nested[key]
    return ""


def _replace_draft_text(draft: Any, text: str) -> Any:
    if isinstance(draft, str):
        return text
    if isinstance(draft, Mapping):
        result = deepcopy(dict(draft))
        for key in ("input_text", "cp2k_input", "text", "deck", "content"):
            if isinstance(result.get(key), str):
                result[key] = text
                return result
        nested = result.get("input")
        if isinstance(nested, str):
            result["input"] = text
            return result
        if isinstance(nested, Mapping):
            nested_copy = dict(nested)
            for key in ("text", "content", "input_text"):
                if isinstance(nested_copy.get(key), str):
                    nested_copy[key] = text
                    result["input"] = nested_copy
                    return result
        result["input_text"] = text
        return result
    return text


def _parse_cell_from_deck(text: str) -> list[float] | None:
    match = re.search(
        r"(?im)^\s*ABC\s+([-+\d.eE]+)\s+([-+\d.eE]+)\s+([-+\d.eE]+)",
        text,
    )
    if match:
        values = [_number(value) for value in match.groups()]
        if all(value is not None and value > 0 for value in values):
            return [float(value) for value in values]
    vectors = []
    for axis in "ABC":
        vector_match = re.search(
            rf"(?im)^\s*{axis}\s+([-+\d.eE]+)\s+([-+\d.eE]+)\s+([-+\d.eE]+)",
            text,
        )
        if not vector_match:
            vectors = []
            break
        vector = [_number(value) for value in vector_match.groups()]
        if any(value is None for value in vector):
            vectors = []
            break
        vectors.append(math.sqrt(sum(float(value) ** 2 for value in vector)))
    return vectors if len(vectors) == 3 and all(value > 0 for value in vectors) else None


def _cell_lengths(geometry: Mapping[str, Any], text: str) -> list[float] | None:
    cell = geometry.get("cell")
    values: list[Any] | None = None
    if isinstance(cell, Mapping):
        if all(key in cell for key in ("a", "b", "c")):
            values = [cell["a"], cell["b"], cell["c"]]
        elif isinstance(cell.get("abc"), (list, tuple)):
            values = list(cell["abc"][:3])
        elif all(key in cell for key in ("A", "B", "C")):
            values = []
            for key in ("A", "B", "C"):
                vector = cell[key]
                if not isinstance(vector, (list, tuple)) or len(vector) < 3:
                    values = None
                    break
                components = [_number(item) for item in vector[:3]]
                if any(item is None for item in components):
                    values = None
                    break
                values.append(math.sqrt(sum(float(item) ** 2 for item in components)))
    elif isinstance(cell, (list, tuple)) and len(cell) >= 3:
        values = list(cell[:3])
    if values is not None:
        parsed = [_number(value) for value in values]
        if all(value is not None and value > 0 for value in parsed):
            return [float(value) for value in parsed]
    return _parse_cell_from_deck(text)


def _coordinates_and_symbols(geometry: Mapping[str, Any]) -> tuple[list[list[float]], list[str]]:
    coordinates: list[list[float]] = []
    symbols: list[str] = []
    raw_positions = geometry.get("positions", geometry.get("coordinates"))
    raw_symbols = geometry.get("elements", geometry.get("symbols", geometry.get("atom_symbols")))
    if isinstance(raw_positions, (list, tuple)):
        for item in raw_positions:
            if isinstance(item, Mapping):
                xyz = [item.get(axis) for axis in ("x", "y", "z")]
                symbol = item.get("element", item.get("symbol"))
            elif isinstance(item, (list, tuple)) and len(item) >= 3:
                xyz = list(item[:3])
                symbol = None
                if len(item) >= 4 and isinstance(item[0], str):
                    symbol, xyz = item[0], list(item[1:4])
            else:
                continue
            values = [_number(value) for value in xyz]
            if all(value is not None for value in values):
                coordinates.append([float(value) for value in values])
            if symbol:
                symbols.append(str(symbol))
    if not coordinates and isinstance(geometry.get("atoms"), (list, tuple)):
        for atom in geometry["atoms"]:
            if not isinstance(atom, Mapping):
                continue
            position = atom.get("position", atom.get("coordinates"))
            if isinstance(position, (list, tuple)) and len(position) >= 3:
                values = [_number(value) for value in position[:3]]
                if all(value is not None for value in values):
                    coordinates.append([float(value) for value in values])
            symbol = atom.get("element", atom.get("symbol"))
            if symbol:
                symbols.append(str(symbol))
    if not symbols:
        if isinstance(raw_symbols, (list, tuple)):
            symbols = [str(value) for value in raw_symbols]
        elif isinstance(raw_symbols, Mapping):
            for symbol, count in raw_symbols.items():
                number = _positive_int(count, 0) or 0
                symbols.extend([str(symbol)] * number)
    return coordinates, symbols


def _effective_diameter(coordinates: Sequence[Sequence[float]]) -> float | None:
    if len(coordinates) < 2:
        return 0.0 if coordinates else None
    # The bounding-box diagonal is a deterministic upper bound on molecular extent.
    spans = [
        max(point[axis] for point in coordinates) - min(point[axis] for point in coordinates)
        for axis in range(3)
    ]
    return math.sqrt(sum(span * span for span in spans))


def _is_isolated(geometry: Mapping[str, Any], text: str) -> bool:
    boundary = str(
        geometry.get("boundary_conditions", geometry.get("periodic", "")) or ""
    ).upper()
    system_type = str(geometry.get("system_type", "")).lower()
    return (
        boundary == "NONE"
        or system_type in {"finite_cluster", "molecule", "isolated_molecule"}
        or bool(re.search(r"\bPERIODIC\s+NONE\b", text, re.IGNORECASE))
    )


def _closed_shell_nonmetal(geometry: Mapping[str, Any], symbols: Sequence[str]) -> bool:
    if (
        geometry.get("closed_shell") is False
        or geometry.get("is_metallic") is True
        or geometry.get("is_metal") is True
        or geometry.get("open_shell") is True
        or geometry.get("uks") is True
    ):
        return False
    multiplicity = _positive_int(
        geometry.get("multiplicity", geometry.get("spin_multiplicity", 1)), 1
    ) or 1
    if multiplicity != 1 or not symbols:
        return False
    unpaired = _number(geometry.get("unpaired_electrons"))
    if unpaired is not None and unpaired > 0:
        return False
    band_gap = _number(geometry.get("band_gap_ev", geometry.get("band_gap")))
    if band_gap is not None and band_gap <= 0.5:
        return False
    normalized_symbols = [str(symbol).strip().capitalize() for symbol in symbols]
    if any(not symbol for symbol in normalized_symbols):
        return False
    # Prefer the maintained periodic-table classifier so heavy main-group
    # nonmetals are not rejected by an arbitrary atomic-number cutoff.
    try:
        from pymatgen.core import Element
        if any(Element(symbol).is_metal for symbol in normalized_symbols):
            return False
    except Exception:
        nonmetal_symbols = {
            "H", "He", "B", "C", "N", "O", "F", "Ne",
            "Si", "P", "S", "Cl", "Ar", "Ge", "As", "Se", "Br", "Kr",
            "Sb", "Te", "I", "Xe", "At", "Rn", "Ts", "Og",
        }
        if any(symbol not in nonmetal_symbols for symbol in normalized_symbols):
            return False
    atomic_numbers = [_ATOMIC_NUMBERS.get(symbol) for symbol in normalized_symbols]
    if any(number is None for number in atomic_numbers):
        return False
    system_type = str(geometry.get("system_type") or "").casefold()
    finite_cluster = system_type in {"finite_cluster", "finite metal cluster", "cluster"}
    if finite_cluster and (band_gap is None or band_gap <= 0.5):
        return False
    charge = _number(geometry.get("charge", 0)) or 0.0
    electron_count = sum(int(number) for number in atomic_numbers if number is not None) - charge
    return abs(electron_count - round(electron_count)) < 1e-8 and int(round(electron_count)) % 2 == 0


def _solver_locked(group_policy: Any) -> tuple[bool, str | None, bool, str | None]:
    """Return solver lock/value and smearing lock/value from varied policy shapes."""
    if not isinstance(group_policy, Mapping):
        return False, None, False, None
    nested = group_policy.get("locked")
    locked_map = nested if isinstance(nested, Mapping) else {}
    locked_fields = group_policy.get("locked_fields", ())
    if isinstance(locked_fields, str):
        locked_fields = [locked_fields]
    normalized_fields = {str(value).lower() for value in locked_fields} if isinstance(locked_fields, (list, tuple, set)) else set()

    solver_value = (
        locked_map.get("solver") or locked_map.get("scf_solver")
        or group_policy.get("locked_solver") or group_policy.get("required_solver")
        or group_policy.get("scf_solver")
    )
    direct_solver = group_policy.get("solver")
    solver_is_locked = bool(
        solver_value
        or group_policy.get("lock_solver") is True
        or group_policy.get("solver_locked") is True
        or {"solver", "scf_solver", "scf.method"} & normalized_fields
    )
    if not solver_value and solver_is_locked:
        solver_value = direct_solver or group_policy.get("method")

    smear_value = locked_map.get("smearing", group_policy.get("locked_smearing"))
    smear_is_locked = bool(
        "smearing" in locked_map
        or "locked_smearing" in group_policy
        or group_policy.get("lock_smearing") is True
        or "smearing" in normalized_fields
    )
    if smear_is_locked and smear_value is None:
        smear_value = True
    return (
        solver_is_locked,
        str(solver_value).upper() if solver_value else None,
        smear_is_locked,
        str(smear_value) if smear_value is not None else None,
    )


def _resource_values(resources: Mapping[str, Any]) -> tuple[float | None, int | None, str, str]:
    memory_key = next(
        (key for key in ("total_mem_gb", "total_memory_gb", "memory_gb", "mem_gb") if key in resources),
        "total_mem_gb",
    )
    rank_key = next(
        (key for key in ("mpi_ranks", "ranks", "ntasks", "num_mpi_ranks") if key in resources),
        "mpi_ranks",
    )
    memory = _number(resources.get(memory_key))
    if memory is not None and memory <= 0:
        memory = None
    ranks = _positive_int(resources.get(rank_key))
    return memory, ranks, memory_key, rank_key


def _square_mpi_target(
    atom_count: int | None, resources: Mapping[str, Any], *, maximum_ranks: int = 16,
) -> int | None:
    """Choose a DBCSR-friendly square MPI grid within the 64-task resource ceiling."""
    cpus_per_task = _positive_int(resources.get("cpus_per_task"), 1) or 1
    rank_limit = min(int(maximum_ranks), 64 // cpus_per_task)
    if rank_limit < 4:
        return None
    if atom_count is not None and atom_count <= 6:
        candidates = (9, 4)
    else:
        candidates = (16, 9, 4)
    return next((candidate for candidate in candidates if candidate <= rank_limit), None)


def _is_static_energy_task(draft: Any, task_type: Any) -> bool:
    """Identify a true static ENERGY deck, excluding vibrational-analysis base decks."""
    if str(task_type or "").strip().upper() != "ENERGY":
        return False
    text = _draft_text(draft)
    if re.search(r"(?im)^\s*RUN_TYPE\s+VIBRATIONAL_ANALYSIS\b", text):
        return False
    if re.search(r"(?im)^\s*&VIBRATIONAL_ANALYSIS\b", text):
        return False
    return True

def audit_cp2k_draft(
    draft: Any,
    geometry: Mapping[str, Any] | None,
    resources: Mapping[str, Any] | None,
    group_policy: Mapping[str, Any] | None = None,
    task_type: Any = None,
) -> dict[str, Any]:
    """Audit a CP2K draft and return deterministic diagnostics plus rewrite advice.

    ``geometry`` accepts ``cell`` (a/b/c or a three-item sequence), ``positions``
    and ``elements``/``symbols``. ``resources`` accepts total memory in GB and MPI
    ranks. Missing or malformed optional information is reported as unavailable,
    never raised as a fatal input-generation exception.
    """
    geometry_map = geometry if isinstance(geometry, Mapping) else {}
    resource_map = resources if isinstance(resources, Mapping) else {}
    text = _draft_text(draft)
    preserve_absolute_coordinates = _is_static_energy_task(text, task_type)
    diagnostics: list[dict[str, Any]] = []
    advice: list[dict[str, Any]] = []

    cutoff_match = re.search(r"(?im)^\s*CUTOFF\s+([-+\d.eE]+)", text)
    cutoff_ry = _number(cutoff_match.group(1)) if cutoff_match else _number(
        draft.get("cutoff_ry") if isinstance(draft, Mapping) else None
    )
    if cutoff_ry is not None and cutoff_ry <= 0:
        cutoff_ry = None

    cell = _cell_lengths(geometry_map, text)
    coordinates, symbols = _coordinates_and_symbols(geometry_map)
    deck_coordinates = parse_cp2k_coordinates(text)
    if deck_coordinates:
        coordinates = deck_coordinates
    atom_count = _positive_int(geometry_map.get("atom_count"), len(symbols) or len(coordinates))
    d_eff = _effective_diameter(coordinates)
    psolver_match = re.search(r"(?im)^\s*PSOLVER\s+([A-Z0-9_]+)", text)
    psolver = psolver_match.group(1).upper() if psolver_match else str(
        geometry_map.get("psolver", "")
    ).upper()
    periodic_none = _is_isolated(geometry_map, text)
    mt_factor = 8 if psolver == "MT" and periodic_none else 1
    memory_gb, mpi_ranks, memory_key, rank_key = _resource_values(resource_map)
    memory_per_rank = memory_gb / mpi_ranks if memory_gb is not None and mpi_ranks else None

    metrics: dict[str, Any] = {
        "cutoff_ry": cutoff_ry,
        "cell_angstrom": cell,
        "atom_count": atom_count,
        "effective_diameter_angstrom": round(d_eff, 6) if d_eff is not None else None,
        "psolver": psolver or None,
        "periodic_none": periodic_none,
        "mt_fft_volume_factor": mt_factor,
        "mpi_ranks": mpi_ranks,
        "total_mem_gb": memory_gb,
        "available_mem_gb_per_rank": round(memory_per_rank, 6) if memory_per_rank is not None else None,
    }

    grid_spacing = None
    if cutoff_ry is not None and cell is not None:
        # CUTOFF is expressed in Ry: h ~= pi/sqrt(Ecut[Ry]) Bohr.
        grid_spacing = math.pi * BOHR_TO_ANGSTROM / math.sqrt(cutoff_ry)
        shape = [max(1, int(math.ceil(length / grid_spacing))) for length in cell]
        fft_shape = [dimension * (2 if mt_factor == 8 else 1) for dimension in shape]
        base_points = math.prod(shape)
        fft_points = math.prod(fft_shape)
        global_fft_gb = fft_points * _COMPLEX_BYTES / _GB
        per_rank_fft_gb = global_fft_gb / mpi_ranks if mpi_ranks else None
        metrics.update({
            "grid_spacing_angstrom": round(grid_spacing, 6),
            "base_grid_shape": shape,
            "base_grid_points": base_points,
            "fft_grid_shape": fft_shape,
            "fft_grid_points": fft_points,
            "fft_array_gb_global": round(global_fft_gb, 6),
            "fft_array_gb_per_rank": round(per_rank_fft_gb, 6) if per_rank_fft_gb is not None else None,
        })
        if mt_factor == 8:
            diagnostics.append({
                "code": "MT_FFT_VOLUME_X8",
                "severity": "warning",
                "message": (
                    "PSOLVER MT with PERIODIC NONE doubles all three FFT dimensions; "
                    f"FFT volume is {fft_points:,} points (8× the {base_points:,}-point base grid)."
                ),
                "metrics": {"base_grid_points": base_points, "fft_grid_points": fft_points, "volume_factor": 8},
            })
        if memory_per_rank is not None and memory_per_rank < 1.0:
            diagnostics.append({
                "code": "LOW_MEMORY_PER_MPI_RANK",
                "severity": "warning",
                "message": (
                    f"Only {memory_per_rank:.3f} GB is available per MPI rank "
                    f"({memory_gb:.2f} GB total / {mpi_ranks} ranks), below the 1.0 GB/rank safety floor; "
                    "swap pressure and OOM risk are elevated."
                ),
                "metrics": {"available_gb_per_rank": memory_per_rank, "safety_floor_gb": 1.0},
            })
        if per_rank_fft_gb is not None and memory_per_rank is not None and memory_per_rank > 0:
            ratio = per_rank_fft_gb / memory_per_rank
            metrics["fft_array_fraction_of_rank_memory"] = round(ratio, 6)
            if ratio >= 0.8:
                diagnostics.append({
                    "code": "FFT_ARRAY_NEAR_RANK_MEMORY_LIMIT",
                    "severity": "high" if ratio >= 1.0 else "warning",
                    "message": (
                        f"One complex FFT array is about {per_rank_fft_gb:.3f} GB/rank versus "
                        f"{memory_per_rank:.3f} GB/rank available ({ratio:.0%}); "
                        "this excludes other CP2K arrays and runtime overhead."
                    ),
                    "metrics": {"fft_array_gb_per_rank": per_rank_fft_gb, "available_gb_per_rank": memory_per_rank, "fraction": ratio},
                })
    elif cutoff_ry is None:
        diagnostics.append({
            "code": "GRID_ESTIMATE_UNAVAILABLE",
            "severity": "info",
            "message": "CUTOFF in Ry is missing or unavailable; grid and FFT memory estimates were skipped.",
            "metrics": {},
        })
    elif cell is None:
        diagnostics.append({
            "code": "CELL_ESTIMATE_UNAVAILABLE",
            "severity": "info",
            "message": "A positive three-axis cell was not available; grid and FFT memory estimates were skipped.",
            "metrics": {},
        })

    # A compact non-periodic MT/WAVELET box avoids paying for mostly empty space.
    if psolver in {"MT", "WAVELET"} and cell is not None and d_eff is not None and atom_count:
        recommended_size = max(12.0, 2.0 * d_eff + 4.0)
        recommended_size = math.ceil(recommended_size * 2.0) / 2.0
        metrics["recommended_compact_cell_angstrom"] = recommended_size
        if periodic_none and min(cell) > recommended_size * 1.25 and max(cell) - recommended_size >= 5.0:
            target_cell = [recommended_size, recommended_size, recommended_size]
            diagnostics.append({
                "code": "EXCESSIVE_NONPERIODIC_BOX",
                "severity": "warning",
                "message": (
                    f"The {cell[0]:.1f}×{cell[1]:.1f}×{cell[2]:.1f} Å box is oversized for "
                    f"D_eff={d_eff:.2f} Å; a compact cubic box of about {recommended_size:.1f} Å "
                    "is recommended (max(12 Å, 2×D_eff + 4 Å margin))."
                ),
                "metrics": {"current_cell_angstrom": cell, "effective_diameter_angstrom": d_eff, "recommended_cell_angstrom": target_cell},
            })
            advice.append({
                "field": "cell.abc_angstrom",
                "original_value": [round(value, 6) for value in cell],
                "target_value": target_cell,
                "reason": (
                    f"D_eff={d_eff:.2f} Å; max(12 Å, 2×D_eff + 4 Å margin) gives "
                    f"a {recommended_size:.1f} Å compact box, reducing empty-grid/FFT cost."
                ),
                "diagnostic_code": "EXCESSIVE_NONPERIODIC_BOX",
            })

    square_target_ranks = _square_mpi_target(atom_count, resource_map)
    if (
        atom_count is not None and atom_count <= 20
        and mpi_ranks is not None and mpi_ranks >= 32
        and square_target_ranks is not None
    ):
        target_ranks = square_target_ranks
        diagnostics.append({
            "code": "MPI_OVERSUBSCRIBED_FOR_SMALL_SYSTEM",
            "severity": "warning",
            "message": (
                f"{atom_count} atoms on {mpi_ranks} MPI ranks is likely communication-bound; "
                f"recommend {target_ranks} MPI ranks for a square DBCSR process grid."
            ),
            "metrics": {
                "atom_count": atom_count,
                "current_mpi_ranks": mpi_ranks,
                "recommended_mpi_ranks": target_ranks,
                "cpus_per_task": _positive_int(resource_map.get("cpus_per_task"), 1) or 1,
                "maximum_total_tasks": 64,
            },
        })
        advice.append({
            "field": f"resources.{rank_key}",
            "original_value": mpi_ranks,
            "target_value": target_ranks,
            "reason": (
                f"A {atom_count}-atom isolated system is too small to scale efficiently to "
                f"{mpi_ranks} ranks; {target_ranks} is a square MPI grid and keeps "
                "ntasks × cpus_per_task at or below 64."
            ),
            "diagnostic_code": "MPI_OVERSUBSCRIBED_FOR_SMALL_SYSTEM",
        })
    elif memory_per_rank is not None and memory_per_rank < 1.0 and mpi_ranks and mpi_ranks > 16:
        target_ranks = _square_mpi_target(atom_count, resource_map)
        if target_ranks is not None:
            diagnostics.append({
                "code": "MPI_MEMORY_PRESSURE",
                "severity": "warning",
                "message": (
                    f"{memory_per_rank:.3f} GB/rank is below the 1.0 GB/rank floor; "
                    f"recommend {target_ranks} MPI ranks while preserving a square process grid."
                ),
                "metrics": {
                    "current_mpi_ranks": mpi_ranks,
                    "recommended_mpi_ranks": target_ranks,
                    "cpus_per_task": _positive_int(resource_map.get("cpus_per_task"), 1) or 1,
                    "maximum_total_tasks": 64,
                },
            })
            advice.append({
                "field": f"resources.{rank_key}",
                "original_value": mpi_ranks,
                "target_value": target_ranks,
                "reason": (
                    f"Increase memory available to each rank from {memory_per_rank:.3f} GB "
                    "toward at least 1 GB/rank; use a square MPI grid within the 64-task ceiling."
                ),
                "diagnostic_code": "MPI_MEMORY_PRESSURE",
            })

    coordinate_margin = _number(
        geometry_map.get("vacuum_margin_angstrom", geometry_map.get("vacuum_margin"))
    )
    if coordinate_margin is None:
        coordinate_margin = 2.0 if psolver in {"MT", "WAVELET"} and periodic_none else 0.0

    if periodic_none and not preserve_absolute_coordinates and not has_topology_center_coordinates(text):
        diagnostics.append({
            "code": "NONPERIODIC_TOPOLOGY_CENTERING_MISSING",
            "severity": "warning",
            "message": "PERIODIC NONE requires &SUBSYS/&TOPOLOGY/&CENTER_COORDINATES to center finite-system coordinates in the cell.",
            "metrics": {},
        })
        advice.append({
            "field": "subsys.topology.center_coordinates",
            "original_value": False,
            "target_value": True,
            "reason": "Declare CP2K topology coordinate centering for every non-periodic finite-system input.",
            "diagnostic_code": "NONPERIODIC_TOPOLOGY_CENTERING_MISSING",
        })
    if periodic_none and cell is not None and coordinates:
        bounds = coordinate_bounds(coordinates, cell, max(0.0, coordinate_margin))
        metrics["coordinate_bounds"] = bounds
        if not bounds["inside"]:
            if preserve_absolute_coordinates:
                diagnostics.append({
                    "code": "ENERGY_COORDINATES_OUTSIDE_CELL",
                    "severity": "high",
                    "message": "ENERGY coordinates are outside the declared cell/vacuum margin; absolute coordinates were retained. Enlarge or review the cell without translating the source geometry.",
                    "metrics": bounds,
                })
            else:
                diagnostics.append({
                    "code": "NONPERIODIC_COORDINATES_OUTSIDE_CELL",
                    "severity": "high",
                    "message": "One or more Cartesian atom coordinates lie outside &CELL after applying the vacuum margin; center and re-audit before execution.",
                    "metrics": bounds,
                })
                advice.append({
                    "field": "geometry.center_coordinates",
                    "original_value": False,
                    "target_value": True,
                    "reason": "Translate the Cartesian coordinate centroid to the center of the current finite cell, then verify every atom remains inside the vacuum-margin bounds.",
                    "diagnostic_code": "NONPERIODIC_COORDINATES_OUTSIDE_CELL",
                })

    solver_locked, required_solver, smear_locked, smear_value = _solver_locked(group_policy)
    diagonalization = bool(re.search(r"(?im)^\s*&DIAGONALIZATION\b", text)) or bool(
        re.search(r"(?im)^\s*(?:SCF_)?METHOD\s+DIAGONALIZATION\b", text)
    )
    ot_present = bool(re.search(r"(?im)^\s*&OT\b", text)) or bool(
        re.search(r"(?im)^\s*(?:SCF_)?METHOD\s+OT\b", text)
    )
    smear_on = bool(re.search(r"(?im)^\s*&SMEAR\b", text))
    strict_diagonalization = (
        geometry_map.get("strict_diagonalization") is True
        or (isinstance(group_policy, Mapping) and group_policy.get("strict_diagonalization") is True)
    )
    # Band gap is a source-backed geometry fact used by both the molecular OT
    # eligibility test below and the metallic/open-shell branch. Resolve it once
    # before either branch reads it; an absent gap stays None and never guesses.
    band_gap = _number(geometry_map.get("band_gap_ev", geometry_map.get("band_gap")))
    explicit_large_gap = band_gap is not None and band_gap > 0.5
    # Generic system-class policy: molecules and coordination complexes (including
    # open-shell / broken-symmetry declarations) prefer OT with integer occupations.
    # Genuine metals, narrow-gap systems and explicit owner locks keep the
    # DIAGONALIZATION + SMEAR route. No specific system name is consulted.
    scf_strategy = resolve_scf_strategy(geometry_map, {}, group_policy=group_policy)
    policy_ot = (
        scf_strategy.get("status") == "RESOLVED"
        and str(scf_strategy.get("solver") or "").upper() == "OT"
    )
    molecular_ot_eligible = policy_ot or (
        _is_isolated(geometry_map, text)
        and _closed_shell_nonmetal(geometry_map, symbols)
        and ((atom_count is None or atom_count <= 20) or explicit_large_gap)
        and not strict_diagonalization
    )
    prefer_molecular_ot = molecular_ot_eligible
    if molecular_ot_eligible:
        ot_body = re.search(
            r"(?ims)^[ \t]*&OT\b[^\n]*\n(?P<body>.*?)^[ \t]*&END\s+OT\b",
            text,
        )
        ot_configured = bool(
            ot_body
            and re.search(r"(?im)^[ \t]*MINIMIZER\s+\S+\b", ot_body.group("body"))
            and re.search(r"(?im)^[ \t]*PRECONDITIONER\s+\S+\b", ot_body.group("body"))
            and re.search(r"(?im)^[ \t]*&OUTER_SCF\b", text)
        )
        if (
            not ot_configured
            or smear_on
            or re.search(r"(?im)^\s*ADDED_MOS\s+\S+", text)
        ):
            diagnostics.append({
                "code": "VARIATIONAL_EQUIVALENT_CLOSED_SHELL_OT",
                "severity": "recommendation",
                "message": "Closed-shell, large-gap isolated molecule: use variational-equivalent OT with DIIS/FULL_ALL and OUTER_SCF while keeping the comparison-group Hamiltonian fixed.",
                "metrics": {
                    "atom_count": atom_count,
                    "closed_shell": True,
                    "solver_locked": solver_locked,
                    "strict_diagonalization": False,
                    "hamiltonian_preserved": True,
                },
            })
            advice.append({
                "field": "scf.solver",
                "original_value": "OT" if ot_present else "DIAGONALIZATION" if diagonalization else "UNSPECIFIED",
                "target_value": "OT",
                "reason": "A closed-shell large-gap isolated molecule uses variational-equivalent OT while the comparison-group Hamiltonian remains locked; only strict_diagonalization=True disables this route.",
                "diagnostic_code": "VARIATIONAL_EQUIVALENT_CLOSED_SHELL_OT",
            })
        if smear_on:
            diagnostics.append({
                "code": "MOLECULAR_OT_MUST_NOT_USE_SMEARING",
                "severity": "high",
                "message": "The variational-equivalent closed-shell molecular OT route uses integer occupations and must not retain &SMEAR or ADDED_MOS.",
                "metrics": {"smearing_enabled": True},
            })
            advice.append({
                "field": "scf.smearing",
                "original_value": "enabled",
                "target_value": "disabled",
                "reason": "Remove metallic fractional-occupation smearing and ADDED_MOS from the closed-shell molecular OT route.",
                "diagnostic_code": "MOLECULAR_OT_MUST_NOT_USE_SMEARING",
            })
    else:
        multiplicity = _positive_int(
            geometry_map.get("multiplicity", geometry_map.get("spin_multiplicity", 1)), 1
        ) or 1
        atomic_numbers = [_ATOMIC_NUMBERS.get(str(item).strip().capitalize()) for item in symbols]
        metallic_or_open_shell = bool(
            geometry_map.get("is_metallic") is True
            or geometry_map.get("is_metal") is True
            or geometry_map.get("open_shell") is True
            or geometry_map.get("uks") is True
            or multiplicity > 1
            or (_number(geometry_map.get("unpaired_electrons")) or 0) > 0
            or (band_gap is not None and band_gap <= 0.5)
            or any(number is not None and number >= 21 for number in atomic_numbers)
            or "metal" in str(geometry_map.get("system_type") or "").lower()
        )
        if metallic_or_open_shell:
            if not diagonalization:
                diagnostics.append({
                    "code": "METALLIC_OPEN_SHELL_REQUIRES_DIAGONALIZATION",
                    "severity": "high",
                    "message": "Metallic, open-shell or narrow-gap CP2K systems must use DIAGONALIZATION with SMEAR rather than OT.",
                    "metrics": {
                        "multiplicity": multiplicity,
                        "band_gap_ev": band_gap,
                        "is_metallic": geometry_map.get("is_metallic", geometry_map.get("is_metal")),
                        "uks": geometry_map.get("uks"),
                    },
                })
                advice.append({
                    "field": "scf.solver",
                    "original_value": "OT" if ot_present else "UNSPECIFIED",
                    "target_value": "DIAGONALIZATION",
                    "reason": "Metallic/open-shell/narrow-gap systems use the robust diagonalization route with fractional occupations.",
                    "diagnostic_code": "METALLIC_OPEN_SHELL_REQUIRES_DIAGONALIZATION",
                })
            if not smear_on:
                diagnostics.append({
                    "code": "METALLIC_OPEN_SHELL_REQUIRES_SMEARING",
                    "severity": "high",
                    "message": "Metallic, open-shell or narrow-gap CP2K systems require an explicit &SMEAR section.",
                    "metrics": {"recommended_temperature_k": 300},
                })
                advice.append({
                    "field": "scf.smearing",
                    "original_value": "disabled",
                    "target_value": "enabled",
                    "reason": "Enable Fermi-Dirac smearing for metallic/open-shell/narrow-gap systems.",
                    "diagnostic_code": "METALLIC_OPEN_SHELL_REQUIRES_SMEARING",
                })
                advice.append({
                    "field": "scf.added_mos",
                    "original_value": None,
                    "target_value": 100,
                    "reason": "A new SMEAR section must be paired with a positive ADDED_MOS value.",
                    "diagnostic_code": "SMEAR_REQUIRES_ADDED_MOS",
                })
        elif strict_diagonalization and not diagonalization:
            diagnostics.append({
                "code": "STRICT_DIAGONALIZATION_REQUESTED",
                "severity": "warning",
                "message": "strict_diagonalization=True disables the molecular OT exception and requires explicit diagonalization.",
                "metrics": {},
            })
            advice.append({
                "field": "scf.solver",
                "original_value": "OT" if ot_present else "UNSPECIFIED",
                "target_value": "DIAGONALIZATION",
                "reason": "The explicit strict_diagonalization option requires the diagonalization solver.",
                "diagnostic_code": "STRICT_DIAGONALIZATION_REQUESTED",
            })
        elif diagonalization and solver_locked and required_solver == "DIAGONALIZATION":
            diagnostics.append({
                "code": "GROUP_POLICY_SOLVER_PRESERVED",
                "severity": "info",
                "message": "DIAGONALIZATION is locked by the comparison-group policy and the target is not eligible for the closed-shell molecular OT exception.",
                "metrics": {
                    "solver_locked": True,
                    "required_solver": required_solver,
                    "smearing_locked": smear_locked,
                    "smearing_policy": smear_value,
                },
            })

    smear_on_after_advice = smear_on or any(
        item.get("field") == "scf.smearing" and item.get("target_value") == "enabled"
        for item in advice
    )
    added_mos_match = re.search(r"(?im)^\s*ADDED_MOS\s+([-+]?\d+)\b", text)
    added_mos_value = _positive_int(added_mos_match.group(1)) if added_mos_match else None
    if smear_on_after_advice and not molecular_ot_eligible and added_mos_value is None:
        if not any(item.get("field") == "scf.added_mos" for item in advice):
            diagnostics.append({
                "code": "SMEAR_REQUIRES_ADDED_MOS",
                "severity": "high",
                "message": "&SMEAR ON requires a positive ADDED_MOS value; CP2K may abort when this occupation-space setting is missing.",
                "metrics": {"recommended_added_mos": 100},
            })
            advice.append({
                "field": "scf.added_mos",
                "original_value": added_mos_match.group(1) if added_mos_match else None,
                "target_value": 100,
                "reason": "Automatically provide a positive ADDED_MOS value whenever the diagonalization/smearing route is enabled.",
                "diagnostic_code": "SMEAR_REQUIRES_ADDED_MOS",
            })

    metrics["diagnostic_count"] = len(diagnostics)
    metrics["revision_count"] = len(advice)
    needs_revision = bool(advice)
    unresolved_hardware = any(
        item.get("code") in {"LOW_MEMORY_PER_MPI_RANK", "FFT_ARRAY_NEAR_RANK_MEMORY_LIMIT"}
        for item in diagnostics
    )
    unresolved_energy_geometry = any(
        item.get("code") == "ENERGY_COORDINATES_OUTSIDE_CELL"
        for item in diagnostics
    )
    passed = not needs_revision and not unresolved_hardware and not unresolved_energy_geometry
    return {
        "status": "REVISION_REQUIRED" if needs_revision else "NEEDS_OWNER_DECISION" if unresolved_hardware or unresolved_energy_geometry else "PASS",
        "passed": passed,
        "diagnostics": diagnostics,
        "revision_advice": advice,
        "metrics": metrics,
        "group_policy": deepcopy(dict(group_policy)) if isinstance(group_policy, Mapping) else None,
    }


def _format_number(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _ast_key(mapping: Mapping[str, Any], name: str) -> str | None:
    matches = [key for key in mapping if str(key).lstrip("+").casefold() == name.casefold()]
    if len(matches) > 1:
        raise ValueError(f"ambiguous CP2K AST key {name!r}")
    return matches[0] if matches else None


def _ast_render(text: str, edit: Callable[[dict[str, Any]], None]) -> str:
    tree = parse_to_ast(text)
    edit(tree)
    return serialize_ast(tree)


def _rewrite_cell(text: str, target: Sequence[float]) -> str:
    """Update CELL lattice values on the AST while preserving vector directions."""
    desired = [float(value) for value in target]
    if len(desired) != 3 or any(not math.isfinite(value) or value <= 0 for value in desired):
        raise ValueError("cell.abc_angstrom must contain three positive finite lengths")
    def edit(tree: dict[str, Any]) -> None:
        cell = upsert_section(tree, "force_eval.subsys.cell")
        abc_key = _ast_key(cell, "abc")
        if abc_key is not None:
            cell[abc_key] = desired
            return
        for axis, length in zip(("a", "b", "c"), desired):
            key = _ast_key(cell, axis)
            if key is None:
                cell[axis] = [length, 0.0, 0.0] if axis == "a" else (
                    [0.0, length, 0.0] if axis == "b" else [0.0, 0.0, length]
                )
                continue
            vector = cell[key]
            if not isinstance(vector, (list, tuple)) or len(vector) != 3:
                raise ValueError(f"CELL/{axis.upper()} must be a three-component vector")
            numeric = [float(item) for item in vector]
            norm = math.sqrt(sum(item * item for item in numeric))
            if norm <= 0 or not math.isfinite(norm):
                raise ValueError(f"CELL/{axis.upper()} has an invalid vector norm")
            cell[key] = [item * length / norm for item in numeric]
    return _ast_render(text, edit)


def _ensure_ot_configuration(text: str) -> str:
    """Ensure OT and OUTER_SCF are typed sibling sections without text splicing."""
    def edit(tree: dict[str, Any]) -> None:
        scf = upsert_section(tree, "force_eval.dft.scf")
        ot = upsert_section(tree, "force_eval.dft.scf.ot")
        for name, value in (("minimizer", "DIIS"), ("preconditioner", "FULL_ALL")):
            if _ast_key(ot, name) is None:
                upsert_keyword(tree, "force_eval.dft.scf.ot", name, value)
        outer = upsert_section(tree, "force_eval.dft.scf.outer_scf")
        for name, value in (("eps_scf", 1.0e-6), ("max_scf", 20)):
            if _ast_key(outer, name) is None:
                upsert_keyword(tree, "force_eval.dft.scf.outer_scf", name, value)
    return _ast_render(text, edit)


def _remove_smearing(text: str) -> str:
    def edit(tree: dict[str, Any]) -> None:
        remove_section(tree, "force_eval.dft.scf.smear")
        scf = upsert_section(tree, "force_eval.dft.scf")
        for name in ("smear", "added_mos"):
            key = _ast_key(scf, name)
            if key is not None:
                del scf[key]
    return _ast_render(text, edit)


def _ensure_smearing(text: str) -> str:
    def edit(tree: dict[str, Any]) -> None:
        smear = upsert_section(tree, "force_eval.dft.scf.smear", {"_": "ON"})
        for name, value in (("method", "FERMI_DIRAC"), ("electronic_temperature", 300)):
            if _ast_key(smear, name) is None:
                upsert_keyword(tree, "force_eval.dft.scf.smear", name, value)
    return _ast_render(text, edit)


def _rewrite_solver(text: str) -> str:
    def edit(tree: dict[str, Any]) -> None:
        remove_section(tree, "force_eval.dft.scf.diagonalization")
        remove_section(tree, "force_eval.dft.scf.diagonalisation")
        scf = upsert_section(tree, "force_eval.dft.scf")
        for name in ("smear", "added_mos"):
            key = _ast_key(scf, name)
            if key is not None:
                del scf[key]
        ot = upsert_section(tree, "force_eval.dft.scf.ot")
        for name, value in (("minimizer", "DIIS"), ("preconditioner", "FULL_ALL")):
            if _ast_key(ot, name) is None:
                upsert_keyword(tree, "force_eval.dft.scf.ot", name, value)
        outer = upsert_section(tree, "force_eval.dft.scf.outer_scf")
        for name, value in (("eps_scf", 1.0e-6), ("max_scf", 20)):
            if _ast_key(outer, name) is None:
                upsert_keyword(tree, "force_eval.dft.scf.outer_scf", name, value)
    return _ast_render(text, edit)


def _rewrite_solver_diagonalization(text: str, *, enable_smearing: bool = True) -> str:
    def edit(tree: dict[str, Any]) -> None:
        remove_section(tree, "force_eval.dft.scf.ot")
        upsert_section(
            tree,
            "force_eval.dft.scf.diagonalization",
            {"algorithm": "STANDARD"},
            replace=True,
        )
        if enable_smearing:
            smear = upsert_section(tree, "force_eval.dft.scf.smear", {"_": "ON"})
            upsert_keyword(tree, "force_eval.dft.scf.smear", "method", "FERMI_DIRAC")
            upsert_keyword(tree, "force_eval.dft.scf.smear", "electronic_temperature", 300)
            upsert_keyword(tree, "force_eval.dft.scf", "added_mos", 100)
    return _ast_render(text, edit)


def _set_scf_integer_keyword(text: str, key: str, value: int) -> str:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"SCF/{key} requires an integer")
    return _ast_render(text, lambda tree: upsert_keyword(
        tree, "force_eval.dft.scf", key, value
    ))


def _rewrite_cell_ast(tree: dict[str, Any], target: Sequence[float]) -> None:
    desired = [float(value) for value in target]
    if len(desired) != 3 or any(not math.isfinite(value) or value <= 0 for value in desired):
        raise ValueError("cell.abc_angstrom must contain three positive finite lengths")
    cell = upsert_section(tree, "force_eval.subsys.cell")
    abc_key = _ast_key(cell, "abc")
    if abc_key is not None:
        cell[abc_key] = desired
        return
    for axis, length in zip(("a", "b", "c"), desired):
        key = _ast_key(cell, axis)
        if key is None:
            cell[axis] = [length, 0.0, 0.0] if axis == "a" else (
                [0.0, length, 0.0] if axis == "b" else [0.0, 0.0, length]
            )
            continue
        vector = cell[key]
        if not isinstance(vector, (list, tuple)) or len(vector) != 3:
            raise ValueError(f"CELL/{axis.upper()} must be a three-component vector")
        numeric = [float(item) for item in vector]
        norm = math.sqrt(sum(item * item for item in numeric))
        if norm <= 0 or not math.isfinite(norm):
            raise ValueError(f"CELL/{axis.upper()} has an invalid vector norm")
        cell[key] = [item * length / norm for item in numeric]


def _ensure_ot_configuration_ast(tree: dict[str, Any]) -> None:
    ot = upsert_section(tree, "force_eval.dft.scf.ot")
    for name, value in (("minimizer", "DIIS"), ("preconditioner", "FULL_ALL")):
        if _ast_key(ot, name) is None:
            upsert_keyword(tree, "force_eval.dft.scf.ot", name, value)
    outer = upsert_section(tree, "force_eval.dft.scf.outer_scf")
    for name, value in (("eps_scf", 1.0e-6), ("max_scf", 20)):
        if _ast_key(outer, name) is None:
            upsert_keyword(tree, "force_eval.dft.scf.outer_scf", name, value)


def _remove_smearing_ast(tree: dict[str, Any]) -> None:
    remove_section(tree, "force_eval.dft.scf.smear")
    scf = upsert_section(tree, "force_eval.dft.scf")
    for name in ("smear", "added_mos"):
        key = _ast_key(scf, name)
        if key is not None:
            del scf[key]


def _ensure_smearing_ast(tree: dict[str, Any]) -> None:
    smear = upsert_section(tree, "force_eval.dft.scf.smear", {"_": "ON"})
    for name, value in (("method", "FERMI_DIRAC"), ("electronic_temperature", 300)):
        if _ast_key(smear, name) is None:
            upsert_keyword(tree, "force_eval.dft.scf.smear", name, value)


def _rewrite_solver_ast(tree: dict[str, Any]) -> None:
    remove_section(tree, "force_eval.dft.scf.diagonalization")
    scf = upsert_section(tree, "force_eval.dft.scf")
    _remove_smearing_ast(tree)
    ot = upsert_section(tree, "force_eval.dft.scf.ot")
    for name, value in (("minimizer", "DIIS"), ("preconditioner", "FULL_ALL")):
        if _ast_key(ot, name) is None:
            upsert_keyword(tree, "force_eval.dft.scf.ot", name, value)
    outer = upsert_section(tree, "force_eval.dft.scf.outer_scf")
    for name, value in (("eps_scf", 1.0e-6), ("max_scf", 20)):
        if _ast_key(outer, name) is None:
            upsert_keyword(tree, "force_eval.dft.scf.outer_scf", name, value)


def _rewrite_solver_diagonalization_ast(tree: dict[str, Any], *, enable_smearing: bool) -> None:
    remove_section(tree, "force_eval.dft.scf.ot")
    upsert_section(
        tree, "force_eval.dft.scf.diagonalization",
        {"algorithm": "STANDARD"}, replace=True,
    )
    if enable_smearing:
        smear = upsert_section(tree, "force_eval.dft.scf.smear", {"_": "ON"})
        upsert_keyword(tree, "force_eval.dft.scf.smear", "method", "FERMI_DIRAC")
        upsert_keyword(tree, "force_eval.dft.scf.smear", "electronic_temperature", 300)
        upsert_keyword(tree, "force_eval.dft.scf", "added_mos", 100)


def _set_scf_integer_keyword_ast(tree: dict[str, Any], key: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"SCF/{key} requires an integer")
    upsert_keyword(tree, "force_eval.dft.scf", key, value)


def _update_geometry_cell(
    geometry: Any, target: Sequence[float], *, center_coordinates: bool = True
) -> Any:
    if not isinstance(geometry, Mapping):
        return deepcopy(geometry)
    updated = deepcopy(dict(geometry))
    cell = updated.get("cell")
    if isinstance(cell, Mapping):
        next_cell = dict(cell)
        if all(key in next_cell for key in ("a", "b", "c")):
            for key, value in zip(("a", "b", "c"), target):
                next_cell[key] = value
        elif "abc" in next_cell:
            next_cell["abc"] = list(target)
        updated["cell"] = next_cell
    elif isinstance(cell, (list, tuple)):
        updated["cell"] = list(target)
    return center_geometry_coordinates(updated, target) if center_coordinates else updated


def _default_rewriter(
    draft: Any,
    geometry: Mapping[str, Any] | None,
    resources: Mapping[str, Any] | None,
    revision_advice: Sequence[Mapping[str, Any]],
    group_policy: Mapping[str, Any] | None = None,
    task_type: Any = None,
) -> dict[str, Any]:
    revised_text = _draft_text(draft)
    preserve_absolute_coordinates = _is_static_energy_task(revised_text, task_type)
    revised_geometry = deepcopy(dict(geometry)) if isinstance(geometry, Mapping) else geometry
    revised_resources = deepcopy(dict(resources)) if isinstance(resources, Mapping) else {}
    deck_fields = {
        "cell.abc_angstrom", "geometry.center_coordinates",
        "subsys.topology.center_coordinates", "scf.solver",
        "scf.smearing", "scf.added_mos",
    }
    tree = parse_to_ast(revised_text) if any(
        str(item.get("field", "")) in deck_fields for item in revision_advice
    ) else None

    for item in revision_advice:
        field = str(item.get("field", ""))
        target = item.get("target_value")
        if field == "cell.abc_angstrom" and isinstance(target, (list, tuple)) and len(target) == 3:
            assert tree is not None
            desired = [float(value) for value in target]
            _rewrite_cell_ast(tree, desired)
            if not preserve_absolute_coordinates:
                center_cp2k_coordinates_ast(tree, desired)
            revised_geometry = _update_geometry_cell(
                revised_geometry, target, center_coordinates=not preserve_absolute_coordinates,
            )
        elif field == "geometry.center_coordinates" and target is True:
            current_cell = _cell_lengths(revised_geometry or {}, revised_text)
            if current_cell is not None and not preserve_absolute_coordinates:
                assert tree is not None
                center_cp2k_coordinates_ast(tree, current_cell)
                revised_geometry = center_geometry_coordinates(revised_geometry, current_cell)
        elif field == "subsys.topology.center_coordinates" and target is True:
            if not preserve_absolute_coordinates:
                assert tree is not None
                ensure_center_coordinates_ast(tree)
        elif field.startswith("resources."):
            key = field.split(".", 1)[1]
            revised_resources[key] = int(target)
        elif field == "scf.solver" and str(target).upper() == "OT":
            assert tree is not None
            _rewrite_solver_ast(tree)
        elif field == "scf.solver" and str(target).upper() == "DIAGONALIZATION":
            assert tree is not None
            scf = upsert_section(tree, "force_eval.dft.scf")
            enable_smearing = any(
                candidate.get("field") == "scf.smearing"
                and str(candidate.get("target_value")).lower() == "enabled"
                for candidate in revision_advice
            ) or _ast_key(scf, "smear") is not None
            _rewrite_solver_diagonalization_ast(tree, enable_smearing=enable_smearing)
        elif field == "scf.smearing" and str(target).lower() == "enabled":
            assert tree is not None
            _ensure_smearing_ast(tree)
        elif field == "scf.smearing" and str(target).lower() == "disabled":
            assert tree is not None
            _remove_smearing_ast(tree)
        elif field == "scf.added_mos":
            assert tree is not None
            _set_scf_integer_keyword_ast(
                tree, "ADDED_MOS", _positive_int(target, 100) or 100
            )

    if tree is not None:
        revised_text = serialize_ast(tree)
    return {
        "draft": _replace_draft_text(draft, revised_text),
        "geometry": revised_geometry,
        "resources": revised_resources,
    }


def _invoke_rewriter(
    rewriter: Callable[..., Any],
    draft: Any,
    geometry: Mapping[str, Any] | None,
    resources: Mapping[str, Any] | None,
    advice: Sequence[Mapping[str, Any]],
    group_policy: Mapping[str, Any] | None,
    task_type: Any = None,
) -> Any:
    """Call a custom rewriter exactly once, adapting common argument names."""
    canonical = {
        "draft": draft,
        "geometry": geometry,
        "resources": resources,
        "revision_advice": advice,
        "advice": advice,
        "group_policy": group_policy,
        "task_type": task_type,
    }
    try:
        signature = inspect.signature(rewriter)
    except (TypeError, ValueError):
        return rewriter(draft, geometry, resources, advice, group_policy)
    parameters = list(signature.parameters.values())
    if any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters):
        return rewriter(
            draft=draft, geometry=geometry, resources=resources,
            revision_advice=advice, group_policy=group_policy, task_type=task_type,
        )
    kwargs = {
        parameter.name: canonical[parameter.name]
        for parameter in parameters
        if parameter.name in canonical
        and parameter.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    positional_only = [parameter for parameter in parameters if parameter.kind == inspect.Parameter.POSITIONAL_ONLY]
    positional_values = [canonical.get(parameter.name) for parameter in positional_only]
    signature.bind(*positional_values, **kwargs)
    return rewriter(*positional_values, **kwargs)


def _normalise_rewriter_result(
    result: Any,
    original_draft: Any,
    original_geometry: Any,
    original_resources: Any,
) -> tuple[Any, Any, dict[str, Any]]:
    if isinstance(result, Mapping) and any(key in result for key in ("draft", "revised_draft", "resources", "geometry")):
        revised_draft = result.get("draft", result.get("revised_draft", original_draft))
        revised_geometry = result.get("geometry", original_geometry)
        revised_resources = result.get("resources", original_resources)
    elif isinstance(result, tuple) and len(result) in (2, 3):
        revised_draft = result[0]
        revised_resources = result[1]
        revised_geometry = result[2] if len(result) == 3 else original_geometry
    else:
        revised_draft = result
        revised_geometry = original_geometry
        revised_resources = original_resources
    if not isinstance(revised_resources, Mapping):
        revised_resources = original_resources if isinstance(original_resources, Mapping) else {}
    return revised_draft, revised_geometry, deepcopy(dict(revised_resources))


def _owner_options(audit: Mapping[str, Any]) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    for diagnostic in audit.get("diagnostics", []):
        code = diagnostic.get("code")
        if code in {"LOW_MEMORY_PER_MPI_RANK", "FFT_ARRAY_NEAR_RANK_MEMORY_LIMIT", "MPI_MEMORY_PRESSURE"}:
            options.append({
                "decision": "resource_capacity",
                "issue": diagnostic.get("message"),
                "options": [
                    "Use a node with more physical memory while preserving the scientific input.",
                    "Reduce the requested grid/cutoff only after scientific accuracy is explicitly reviewed.",
                    "For a small system, reduce MPI ranks to improve memory per rank and reduce communication overhead.",
                ],
            })
        elif code == "ENERGY_COORDINATES_OUTSIDE_CELL":
            options.append({
                "decision": "single_point_cell_review",
                "issue": diagnostic.get("message"),
                "options": [
                    "Increase the declared simulation cell while preserving every input Cartesian coordinate.",
                    "Review the absolute coordinates and cell geometry before preparing the ENERGY input again.",
                ],
            })
        elif code in {"GROUP_POLICY_SOLVER_PRESERVED", "SMALL_MOLECULE_SOLVER_CHOICE"}:
            options.append({
                "decision": "scientific_comparability",
                "issue": diagnostic.get("message"),
                "options": [
                    "Preserve the comparison-group solver and smearing contract for every member.",
                    "Create a separately approved calculation group before changing solver or occupations.",
                ],
            })
    if not options and audit.get("diagnostics"):
        options.append({
            "decision": "review_remaining_diagnostics",
            "issue": "The one allowed rewrite did not clear every audit item.",
            "options": ["Review the remaining diagnostics and choose a scientifically or operationally justified parameter set."],
        })
    return options


def refine_cp2k_draft_once(
    draft: Any,
    geometry: Mapping[str, Any] | None,
    resources: Mapping[str, Any] | None,
    group_policy: Mapping[str, Any] | None = None,
    rewriter: Callable[..., Any] | None = None,
    task_type: Any = None,
) -> dict[str, Any]:
    """Audit, request at most one deterministic rewrite, and re-audit once.

    A rewrite callback may accept named arguments ``draft``, ``geometry``,
    ``resources``, ``revision_advice`` (or ``advice``), and ``group_policy``. It is
    invoked exactly once. Exceptions and unresolved conditions become an
    ``NEEDS_OWNER_DECISION`` result rather than escaping into the generation flow.
    """
    safe_resources = deepcopy(dict(resources)) if isinstance(resources, Mapping) else {}
    try:
        before = audit_cp2k_draft(
            draft, geometry, safe_resources, group_policy, task_type=task_type,
        )
    except Exception as exc:  # Defensive boundary: an advisor must not kill generation.
        return {
            "status": "NEEDS_OWNER_DECISION",
            "draft": draft,
            "revised_draft": draft,
            "geometry": geometry,
            "resources": safe_resources,
            "audit_before": None,
            "audit_after": None,
            "revision_count": 0,
            "change_summary": [],
            "owner_options": [{"decision": "advisor_input_review", "issue": f"Initial audit could not complete safely: {type(exc).__name__}: {exc}", "options": ["Review the CP2K draft, geometry, and resources before generation continues."]}],
        }

    if before.get("passed"):
        return {
            "status": "PASS",
            "draft": draft,
            "revised_draft": draft,
            "geometry": deepcopy(geometry),
            "resources": safe_resources,
            "audit_before": before,
            "audit_after": before,
            "revision_count": 0,
            "change_summary": [],
            "owner_options": [],
        }

    advice = before.get("revision_advice", [])
    if not advice:
        return {
            "status": "NEEDS_OWNER_DECISION",
            "draft": draft,
            "revised_draft": draft,
            "geometry": deepcopy(geometry),
            "resources": safe_resources,
            "audit_before": before,
            "audit_after": before,
            "revision_count": 0,
            "change_summary": [],
            "owner_options": _owner_options(before),
        }

    selected_rewriter = rewriter or _default_rewriter
    try:
        rewritten = _invoke_rewriter(
            selected_rewriter, draft, geometry, safe_resources, advice, group_policy,
            task_type=task_type,
        )
        revised_draft, revised_geometry, revised_resources = _normalise_rewriter_result(
            rewritten, draft, geometry, safe_resources
        )
    except Exception as exc:  # A failed rewrite becomes a review state, not a fatal pipeline error.
        return {
            "status": "NEEDS_OWNER_DECISION",
            "draft": draft,
            "revised_draft": draft,
            "geometry": deepcopy(geometry),
            "resources": safe_resources,
            "audit_before": before,
            "audit_after": None,
            "revision_count": 1,
            "change_summary": [f"The single rewrite attempt could not be applied: {type(exc).__name__}: {exc}"],
            "owner_options": [{"decision": "rewrite_review", "issue": "The configured rewriter could not produce a safe revised draft.", "options": ["Review the proposed RevisionAdvice and apply an owner-approved edit."]}],
        }

    try:
        after = audit_cp2k_draft(
            revised_draft, revised_geometry, revised_resources, group_policy,
            task_type=task_type,
        )
    except Exception as exc:
        after = {
            "status": "AUDIT_UNAVAILABLE",
            "passed": False,
            "diagnostics": [{"code": "POST_REWRITE_AUDIT_FAILED", "severity": "high", "message": f"Post-rewrite audit could not complete: {type(exc).__name__}: {exc}"}],
            "revision_advice": [],
        }

    change_summary = [
        f"{item.get('field')}: {item.get('original_value')} → {item.get('target_value')} ({item.get('reason')})"
        for item in advice
    ]
    status = "PASS_AFTER_REWRITE" if after.get("passed") else "NEEDS_OWNER_DECISION"
    return {
        "status": status,
        "draft": revised_draft,
        "revised_draft": revised_draft,
        "geometry": revised_geometry,
        "resources": revised_resources,
        "audit_before": before,
        "audit_after": after,
        "revision_advice": advice,
        "revision_count": 1,
        "change_summary": change_summary,
        "owner_options": [] if after.get("passed") else _owner_options(after),
    }


__all__ = ["audit_cp2k_draft", "refine_cp2k_draft_once"]
