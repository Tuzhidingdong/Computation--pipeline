"""Generic hard gate for unphysically short interatomic distances."""
from __future__ import annotations

import math
from typing import Any, Sequence

DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM = 0.75


def minimum_interatomic_distance_report(
    positions_angstrom: Sequence[Sequence[float]],
    *,
    species: Sequence[str] | None = None,
    atom_ids: Sequence[str] | None = None,
    min_interatomic_distance_angstrom: float = DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM,
) -> dict[str, Any]:
    """Measure every distinct atom pair and report all pairs below a hard cutoff."""
    threshold = min_interatomic_distance_angstrom
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise ValueError("min_interatomic_distance_angstrom must be a positive finite number")
    threshold = float(threshold)
    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("min_interatomic_distance_angstrom must be a positive finite number")

    rows = list(positions_angstrom)
    positions: list[tuple[float, float, float]] = []
    for index, row in enumerate(rows):
        try:
            if isinstance(row, (str, bytes)) or len(row) != 3:
                raise ValueError
            coords = tuple(float(value) for value in row)
        except (TypeError, ValueError):
            raise ValueError(f"positions_angstrom[{index}] must contain exactly three numeric coordinates") from None
        if not all(math.isfinite(value) for value in coords):
            raise ValueError(f"positions_angstrom[{index}] contains a non-finite coordinate")
        positions.append(coords)

    count = len(positions)
    if species is not None and len(species) != count:
        raise ValueError("species length must match positions_angstrom")
    if atom_ids is not None and len(atom_ids) != count:
        raise ValueError("atom_ids length must match positions_angstrom")
    labels = [str(value) for value in atom_ids] if atom_ids is not None else [f"atom-{i}" for i in range(count)]
    elements = [str(value) for value in species] if species is not None else ["?"] * count

    closest: dict[str, Any] | None = None
    overlaps: list[dict[str, Any]] = []
    for left in range(count):
        x1, y1, z1 = positions[left]
        for right in range(left + 1, count):
            x2, y2, z2 = positions[right]
            distance = math.sqrt((x1 - x2) ** 2 + (y1 - y2) ** 2 + (z1 - z2) ** 2)
            pair = {
                "atom_indices": [left, right],
                "atom_ids": [labels[left], labels[right]],
                "elements": [elements[left], elements[right]],
                "distance_angstrom": distance,
                "minimum_distance_angstrom": threshold,
            }
            if closest is None or distance < closest["distance_angstrom"]:
                closest = pair
            if distance < threshold:
                overlaps.append({**pair, "status": "FAIL"})

    return {
        "status": "FAIL" if overlaps else "PASS",
        "min_interatomic_distance_angstrom": threshold,
        "atom_count": count,
        "observed_minimum_distance_angstrom": closest["distance_angstrom"] if closest is not None else None,
        "closest_pair": closest,
        "overlapping_pairs": overlaps,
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
        f"< {float(row.get('minimum_distance_angstrom', float('nan'))):.6f} Å"
        for row in rows
    )
