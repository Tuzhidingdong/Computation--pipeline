"""Physical-scale interatomic geometry diagnostics with optional periodic boundaries."""
from __future__ import annotations

import itertools
import math
from typing import Any, Sequence

import numpy as np

DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM = 0.75
DEFAULT_COVALENT_SCALE = 0.65


def covalent_radii_for_species(species: Sequence[str]) -> np.ndarray:
    """Return ASE standard covalent radii across the periodic table."""
    try:
        from ase.data import atomic_numbers, covalent_radii, vdw_radii
    except ImportError as exc:
        raise RuntimeError("ASE is required for element-dependent covalent-radius checks") from exc
    values: list[float] = []
    for raw_symbol in species:
        symbol = str(raw_symbol).strip()
        if not symbol:
            raise ValueError("species entries must be non-empty element symbols")
        symbol = symbol[0].upper() + symbol[1:].lower()
        if symbol not in atomic_numbers:
            raise ValueError(f"unknown chemical element symbol: {raw_symbol!r}")
        number = int(atomic_numbers[symbol])
        radius = float(covalent_radii[number])
        if not math.isfinite(radius) or radius <= 0.0:
            vdw_value = vdw_radii[number]
            vdw = float(vdw_value) if vdw_value is not None else float("nan")
            if not math.isfinite(vdw) or vdw <= 0.0:
                raise ValueError(f"no covalent-radius data available for element {symbol}")
            # A fallback for elements without a standardized single-bond radius.
            radius = 0.55 * vdw
        values.append(radius)
    return np.asarray(values, dtype=float)


def _validated_cell_pbc(
    cell: Sequence[Sequence[float]] | None,
    pbc: Sequence[bool] | None,
) -> tuple[np.ndarray | None, tuple[bool, bool, bool]]:
    flags_raw = (False, False, False) if pbc is None else tuple(pbc)
    if len(flags_raw) != 3 or any(not isinstance(value, (bool, np.bool_)) for value in flags_raw):
        raise ValueError("pbc must be a three-boolean tuple")
    flags = tuple(bool(value) for value in flags_raw)
    if cell is None:
        if any(flags):
            raise ValueError("cell is required when any periodic boundary is enabled")
        return None, flags
    matrix = np.asarray(cell, dtype=float)
    if matrix.shape != (3, 3) or not np.isfinite(matrix).all():
        raise ValueError("cell must be a finite 3 x 3 lattice matrix")
    if np.linalg.matrix_rank(matrix) != 3:
        raise ValueError("cell must be a full-rank 3 x 3 lattice matrix")
    return matrix, flags


def _minimum_image_displacement(
    delta: np.ndarray,
    cell: np.ndarray | None,
    pbc: tuple[bool, bool, bool],
) -> np.ndarray:
    """Find the shortest image in the periodic lattice subspace, including skew cells."""
    if cell is None or not any(pbc):
        return np.asarray(delta, dtype=float)
    periodic_rows = cell[np.asarray(pbc, dtype=bool)]
    coefficients = np.asarray(delta, dtype=float) @ np.linalg.pinv(periodic_rows)
    residual = np.asarray(delta, dtype=float) - coefficients @ periodic_rows
    rounded = np.rint(coefficients).astype(int)
    best = np.asarray(delta, dtype=float) - rounded @ periodic_rows
    best_norm = float(np.linalg.norm(best))
    smallest_singular = float(np.linalg.svd(periodic_rows, compute_uv=False)[-1])
    if smallest_singular <= 1.0e-12:
        raise ValueError("periodic cell vectors must be linearly independent")
    radius = (best_norm + float(np.linalg.norm(residual))) / smallest_singular + 1.0e-10
    ranges = [
        range(math.ceil(float(value) - radius), math.floor(float(value) + radius) + 1)
        for value in coefficients
    ]
    if math.prod(len(values) for values in ranges) > 100_000:
        raise ValueError("periodic cell is too ill-conditioned for a bounded minimum-image search")
    for image in itertools.product(*ranges):
        trial = np.asarray(delta, dtype=float) - np.asarray(image, dtype=float) @ periodic_rows
        trial_norm = float(np.linalg.norm(trial))
        if trial_norm < best_norm:
            best, best_norm = trial, trial_norm
    return best


def _validated_positions(positions_angstrom: Sequence[Sequence[float]]) -> list[tuple[float, float, float]]:
    rows = list(positions_angstrom)
    positions: list[tuple[float, float, float]] = []
    for index, row in enumerate(rows):
        try:
            if isinstance(row, (str, bytes)) or len(row) != 3:
                raise ValueError
            coords = tuple(float(value) for value in row)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(
                f"positions_angstrom[{index}] must contain exactly three numeric coordinates"
            ) from None
        if not all(math.isfinite(value) for value in coords):
            raise ValueError(f"positions_angstrom[{index}] contains a non-finite coordinate")
        positions.append(coords)
    return positions


def _validated_pair_labels(
    count: int,
    species: Sequence[str] | None,
    atom_ids: Sequence[str] | None,
) -> tuple[list[str], list[str]]:
    if species is not None and len(species) != count:
        raise ValueError("species length must match positions_angstrom")
    if atom_ids is not None and len(atom_ids) != count:
        raise ValueError("atom_ids length must match positions_angstrom")
    labels = [str(value) for value in atom_ids] if atom_ids is not None else [f"atom-{i}" for i in range(count)]
    elements = [str(value) for value in species] if species is not None else ["?"] * count
    return labels, elements


def minimum_interatomic_distance_report(
    positions_angstrom: Sequence[Sequence[float]],
    *,
    species: Sequence[str] | None = None,
    atom_ids: Sequence[str] | None = None,
    min_interatomic_distance_angstrom: float | None = None,
    cell: Sequence[Sequence[float]] | None = None,
    pbc: Sequence[bool] | None = None,
    covalent_scale: float | None = None,
) -> dict[str, Any]:
    """Measure distinct atom pairs using the legacy cutoff or covalent radii.

    Existing calls preserve the original fixed-cutoff behavior.  When
    covalent_scale is supplied, pair thresholds are scale * (r_i + r_j).
    """
    threshold = min_interatomic_distance_angstrom
    if threshold is None:
        threshold = DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM if covalent_scale is None else None
    elif isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise ValueError("min_interatomic_distance_angstrom must be a positive finite number")
    if threshold is not None:
        threshold = float(threshold)
        if not math.isfinite(threshold) or threshold <= 0:
            raise ValueError("min_interatomic_distance_angstrom must be a positive finite number")
    if covalent_scale is not None:
        if isinstance(covalent_scale, bool) or not isinstance(covalent_scale, (int, float)):
            raise ValueError("covalent_scale must be a positive finite number")
        covalent_scale = float(covalent_scale)
        if not math.isfinite(covalent_scale) or not 0.0 < covalent_scale <= 2.0:
            raise ValueError("covalent_scale must be in (0, 2]")
        if species is None:
            raise ValueError("species is required when covalent_scale is enabled")

    positions = _validated_positions(positions_angstrom)
    count = len(positions)
    labels, elements = _validated_pair_labels(count, species, atom_ids)
    lattice, periodic = _validated_cell_pbc(cell, pbc)
    radii = covalent_radii_for_species(elements) if covalent_scale is not None else None

    closest: dict[str, Any] | None = None
    overlaps: list[dict[str, Any]] = []
    for left in range(count):
        for right in range(left + 1, count):
            displacement = _minimum_image_displacement(
                np.asarray(positions[right]) - np.asarray(positions[left]), lattice, periodic
            )
            distance = float(np.linalg.norm(displacement))
            if covalent_scale is not None and radii is not None:
                dynamic_threshold = float(covalent_scale) * float(radii[left] + radii[right])
                pair_threshold = max(threshold, dynamic_threshold) if threshold is not None else dynamic_threshold
            else:
                pair_threshold = float(threshold)
            pair = {
                "atom_indices": [left, right],
                "atom_ids": [labels[left], labels[right]],
                "elements": [elements[left], elements[right]],
                "distance_angstrom": distance,
                "minimum_distance_angstrom": pair_threshold,
                "minimum_image_displacement_angstrom": displacement.tolist(),
            }
            if closest is None or distance < closest["distance_angstrom"]:
                closest = pair
            if distance < pair_threshold:
                overlaps.append({**pair, "status": "FAIL"})

    return {
        "status": "FAIL" if overlaps else "PASS",
        "min_interatomic_distance_angstrom": threshold,
        "covalent_scale": covalent_scale,
        "atom_count": count,
        "periodic_boundary_conditions": list(periodic),
        "cell_angstrom": lattice.tolist() if lattice is not None else None,
        "observed_minimum_distance_angstrom": closest["distance_angstrom"] if closest is not None else None,
        "closest_pair": closest,
        "overlapping_pairs": overlaps,
    }


def geometry_health_report(
    positions_angstrom: Sequence[Sequence[float]],
    *,
    species: Sequence[str],
    atom_ids: Sequence[str] | None = None,
    cell: Sequence[Sequence[float]] | None = None,
    pbc: Sequence[bool] | None = None,
    covalent_scale: float = DEFAULT_COVALENT_SCALE,
    bonds: Sequence[Sequence[int]] | None = None,
    short_bond_scale: float = 0.75,
    long_bond_scale: float = 1.55,
    isolated_atom_cutoff_angstrom: float = 4.0,
    vacuum_axes: Sequence[int] | Sequence[bool] | None = None,
) -> dict[str, Any]:
    """Report covalent overlaps, explicit short/long bonds, isolated atoms and vacuum.

    Long-bond diagnosis requires explicit connectivity; the helper never guesses
    chemical bonds from proximity.  Isolated-atom and vacuum results are advisory.
    """
    positions = _validated_positions(positions_angstrom)
    count = len(positions)
    labels, elements = _validated_pair_labels(count, species, atom_ids)
    if isinstance(covalent_scale, bool) or not math.isfinite(float(covalent_scale)) or not 0.0 < float(covalent_scale) <= 2.0:
        raise ValueError("covalent_scale must be in (0, 2]")
    if not math.isfinite(float(short_bond_scale)) or float(short_bond_scale) <= 0:
        raise ValueError("short_bond_scale must be finite and positive")
    if not math.isfinite(float(long_bond_scale)) or float(long_bond_scale) <= float(short_bond_scale):
        raise ValueError("long_bond_scale must be finite and exceed short_bond_scale")
    if not math.isfinite(float(isolated_atom_cutoff_angstrom)) or float(isolated_atom_cutoff_angstrom) <= 0:
        raise ValueError("isolated_atom_cutoff_angstrom must be finite and positive")

    lattice, periodic = _validated_cell_pbc(cell, pbc)
    radii = covalent_radii_for_species(elements)
    coords = np.asarray(positions, dtype=float)
    distances = np.full((count, count), np.inf, dtype=float)
    np.fill_diagonal(distances, 0.0)
    overlaps: list[dict[str, Any]] = []
    short_contacts: list[dict[str, Any]] = []
    nearest = np.full(count, np.inf, dtype=float)
    for left in range(count):
        for right in range(left + 1, count):
            vector = _minimum_image_displacement(coords[right] - coords[left], lattice, periodic)
            distance = float(np.linalg.norm(vector))
            distances[left, right] = distances[right, left] = distance
            nearest[left] = min(nearest[left], distance)
            nearest[right] = min(nearest[right], distance)
            radius_sum = float(radii[left] + radii[right])
            cutoff = float(covalent_scale) * radius_sum
            row = {
                "atom_indices": [left, right],
                "atom_ids": [labels[left], labels[right]],
                "elements": [elements[left], elements[right]],
                "distance_angstrom": distance,
                "covalent_contact_threshold_angstrom": cutoff,
            }
            if distance < cutoff:
                overlaps.append({**row, "status": "FAIL"})
            if distance < float(short_bond_scale) * radius_sum:
                short_contacts.append({**row, "status": "SHORT"})

    declared_bonds: list[tuple[int, int]] = []
    for bond_index, raw in enumerate(bonds or ()):
        if isinstance(raw, (str, bytes)) or len(raw) != 2:
            raise ValueError(f"bonds[{bond_index}] must contain two atom indices")
        left, right = raw
        if isinstance(left, bool) or isinstance(right, bool) or not isinstance(left, (int, np.integer)) or not isinstance(right, (int, np.integer)):
            raise ValueError(f"bonds[{bond_index}] atom indices must be integers")
        left, right = int(left), int(right)
        if not 0 <= left < count or not 0 <= right < count or left == right:
            raise ValueError(f"bonds[{bond_index}] contains an invalid atom pair")
        declared_bonds.append((min(left, right), max(left, right)))

    short_bonds: list[dict[str, Any]] = []
    long_bonds: list[dict[str, Any]] = []
    seen_bonds: set[tuple[int, int]] = set()
    for left, right in declared_bonds:
        if (left, right) in seen_bonds:
            raise ValueError(f"duplicate declared bond {labels[left]!r}--{labels[right]!r}")
        seen_bonds.add((left, right))
        distance = float(distances[left, right])
        radius_sum = float(radii[left] + radii[right])
        row = {
            "atom_indices": [left, right],
            "atom_ids": [labels[left], labels[right]],
            "elements": [elements[left], elements[right]],
            "distance_angstrom": distance,
            "reference_covalent_length_angstrom": radius_sum,
        }
        if distance < float(short_bond_scale) * radius_sum:
            short_bonds.append({**row, "status": "SHORT"})
        if distance > float(long_bond_scale) * radius_sum:
            long_bonds.append({**row, "status": "LONG"})

    isolated = [
        {
            "atom_index": index,
            "atom_id": labels[index],
            "element": elements[index],
            "nearest_neighbour_distance_angstrom": float(nearest[index]) if math.isfinite(float(nearest[index])) else None,
            "cutoff_angstrom": float(isolated_atom_cutoff_angstrom),
        }
        for index in range(count)
        if not math.isfinite(float(nearest[index])) or float(nearest[index]) > float(isolated_atom_cutoff_angstrom)
    ]

    vacuum: dict[str, float] = {}
    if vacuum_axes is not None:
        if lattice is None:
            raise ValueError("cell is required when vacuum_axes are declared")
        raw_axes = tuple(vacuum_axes)
        if len(raw_axes) == 3 and all(isinstance(item, (bool, np.bool_)) for item in raw_axes):
            axes = [index for index, enabled in enumerate(raw_axes) if bool(enabled)]
        else:
            axes = list(raw_axes)
        inverse = np.linalg.inv(lattice)
        fractional = coords @ inverse if count else np.empty((0, 3), dtype=float)
        for raw_axis in axes:
            if isinstance(raw_axis, bool) or not isinstance(raw_axis, (int, np.integer)) or not 0 <= int(raw_axis) < 3:
                raise ValueError("vacuum_axes must contain axis indices 0, 1 or 2")
            axis = int(raw_axis)
            perpendicular_height = 1.0 / float(np.linalg.norm(inverse[:, axis]))
            occupied_span = float(np.ptp(fractional[:, axis])) * perpendicular_height if count > 1 else 0.0
            vacuum[str(axis)] = max(0.0, perpendicular_height - occupied_span)

    return {
        "status": "FAIL" if overlaps else "PASS",
        "atom_count": count,
        "covalent_scale": float(covalent_scale),
        "periodic_boundary_conditions": list(periodic),
        "overlapping_pairs": overlaps,
        "short_contacts": short_contacts,
        "short_bonds": short_bonds,
        "long_bonds": long_bonds,
        "isolated_atoms": isolated,
        "net_vacuum_layer_thickness_angstrom": vacuum,
        "minimum_net_vacuum_layer_thickness_angstrom": min(vacuum.values()) if vacuum else None,
        "connectivity_source": "explicit" if bonds is not None else "not_supplied",
    }


def format_interatomic_distance_violations(report: dict[str, Any]) -> str:
    """Format overlap details so failures identify exact atom IDs and distances."""
    rows = report.get("overlapping_pairs") or []
    if not rows:
        return "no interatomic-distance violations"
    return "; ".join(
        f"{'/'.join(str(x) for x in row.get('atom_ids', []))} "
        f"({'-'.join(str(x) for x in row.get('elements', []))}) "
        f"{float(row.get('distance_angstrom', float('nan'))):.6f} Å "
        f"< {float(row.get('minimum_distance_angstrom', row.get('covalent_contact_threshold_angstrom', float('nan')))):.6f} Å"
        for row in rows
    )


__all__ = [
    "DEFAULT_COVALENT_SCALE",
    "DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM",
    "covalent_radii_for_species",
    "format_interatomic_distance_violations",
    "geometry_health_report",
    "minimum_interatomic_distance_report",
]
