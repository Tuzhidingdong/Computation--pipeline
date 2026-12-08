"""Non-blocking chemical advisory card with a minimal fail-crash底线.

Only two conditions are hard blocks: severe atomic coincidence (< 0.5 A) and a
non-periodic box shorter than the molecule. Everything else (uncoordinated
metals, linear hydroxyls, transition-state short bonds, tight interfaces,
box/solver mismatch) is a structured, JSON-serializable **soft advisory**.
Nothing here is a scientific approval or an execution authorization.
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .coordination_motifs import (
    DONOR_ELEMENTS,
    covalent_radius,
    distance,
    hydroxyl_angles,
    is_metal,
    molecular_span,
)

SEVERE_OVERLAP_ANGSTROM = 0.5
LINEAR_HYDROXYL_THRESHOLD_DEGREES = 150.0
INTERFACE_TIGHT_RATIO = 0.90
CN_DISTANCE_FACTOR = 1.15


def _vector(value: Any) -> tuple[float, float, float]:
    if isinstance(value, Mapping):
        raw = (value.get("x"), value.get("y"), value.get("z"))
    else:
        raw = tuple(value)  # type: ignore[arg-type]
    if len(raw) != 3:
        raise ValueError("coordinate must have exactly three components")
    try:
        numbers = [float(component) for component in raw]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("coordinate components must be finite numbers") from exc
    if not all(math.isfinite(number) for number in numbers):
        raise ValueError("coordinate components must be finite numbers")
    return numbers[0], numbers[1], numbers[2]


@dataclass
class StructureAdvisoryCard:
    """Machine-readable, non-blocking chemical check-up for one structure."""

    schema_version: str = "1.0.0"
    advisories: list[dict[str, Any]] = field(default_factory=list)
    hard_blocks: list[dict[str, Any]] = field(default_factory=list)
    coordination_numbers: dict[str, int] = field(default_factory=dict)
    hydroxyl_angles: list[dict[str, Any]] = field(default_factory=list)
    geometry: dict[str, Any] = field(default_factory=dict)
    box_status: dict[str, Any] = field(default_factory=dict)
    advisory_count: int = 0
    hard_block: bool = False
    scientific_approval: str = "NOT_CLAIMED"

    def to_dict(self) -> dict[str, Any]:
        data = {
            "schema_version": self.schema_version,
            "advisories": self.advisories,
            "hard_blocks": self.hard_blocks,
            "coordination_numbers": self.coordination_numbers,
            "hydroxyl_angles": self.hydroxyl_angles,
            "geometry": self.geometry,
            "box_status": self.box_status,
            "advisory_count": len(self.advisories),
            "hard_block": bool(self.hard_blocks),
            "scientific_approval": self.scientific_approval,
        }
        return data

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True,
                          ensure_ascii=False, allow_nan=False)

    def export_preview(self, path: str | Path, *,
                       views: Sequence[str] = ("xy", "xz")) -> bool:
        """Optionally export a two-view projection preview.

        Returns ``False`` (without raising) when matplotlib is unavailable, so
        lightweight CI environments never need a plotting dependency.
        """
        try:
            import matplotlib
            matplotlib.use("Agg", force=True)
            import matplotlib.pyplot as plt
        except Exception:  # pragma: no cover - optional dependency
            return False
        symbols = list(self.geometry.get("symbols") or [])
        coords = list(self.geometry.get("coords") or [])
        if not coords:
            return False
        axes = {"xy": (0, 1), "xz": (0, 2), "yz": (1, 2)}
        selected = [str(view).casefold() for view in views if str(view).casefold() in axes][:2]
        if len(selected) < 2:
            selected = ["xy", "xz"]
        figure, panels = plt.subplots(1, 2, figsize=(10, 5))
        colors = {"H": "lightgray"}
        for panel, view in zip(panels, selected):
            first, second = axes[view]
            for index, (symbol, point) in enumerate(zip(symbols, coords)):
                color = colors.get(symbol, "tab:red" if is_metal(symbol) else "tab:blue")
                panel.scatter(point[first], point[second], c=color, s=28)
                panel.annotate(f"{index}:{symbol}",
                               (point[first], point[second]), fontsize=6)
            panel.set_xlabel(view[0].upper())
            panel.set_ylabel(view[1].upper())
            panel.set_aspect("equal", adjustable="datalim")
            panel.grid(alpha=0.2)
        figure.suptitle("Generic structure advisory preview (two views)")
        figure.tight_layout()
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        figure.savefig(target, dpi=120)
        plt.close(figure)
        return True


def _coordination_numbers(symbols: Sequence[str], coords: Sequence[Any],
                          bonds: Sequence[Any] | None) -> dict[str, int]:
    result: dict[str, int] = {}
    for metal_index, symbol in enumerate(symbols):
        if not is_metal(symbol):
            continue
        contacts: set[int] = set()
        for pair in bonds or ():
            if len(pair) < 2:
                continue
            first, second = int(pair[0]), int(pair[1])
            if first == metal_index:
                contacts.add(second)
            elif second == metal_index:
                contacts.add(first)
        contacts = {
            index for index in contacts
            if 0 <= index < len(symbols)
            and symbols[index] != "H"
            and not is_metal(symbols[index])
        }
        if contacts:
            result[str(metal_index)] = len(contacts)
            continue
        count = 0
        for index, other in enumerate(symbols):
            if index == metal_index or other == "H" or other not in DONOR_ELEMENTS:
                continue
            threshold = (covalent_radius(symbol) + covalent_radius(other)) * CN_DISTANCE_FACTOR
            if distance(coords[metal_index], coords[index]) <= threshold:
                count += 1
        result[str(metal_index)] = count
    return result


def _box_status(box: Mapping[str, Any] | None, span: float,
                poisson_solver: Any) -> dict[str, Any]:
    if not isinstance(box, Mapping):
        return {"status": "NOT_PROVIDED", "periodic": None, "poisson_solver": str(poisson_solver or "")}
    periodic = str(box.get("periodic", box.get("periodicity", "NONE"))).strip().upper()
    lengths: list[float] = []
    for value in (box.get("cell_lengths"), box.get("lengths"),
                  (box.get("cell_length"), box.get("length"))):
        if isinstance(value, (list, tuple)):
            lengths.extend(float(item) for item in value if isinstance(item, (int, float)))
        elif isinstance(value, (int, float)):
            lengths.append(float(value))
        if lengths:
            break
    solver = str(box.get("poisson_solver") or poisson_solver or "WAVELET").strip().upper()
    nonperiodic = periodic in {"NONE", "MOLECULE", "CLUSTER", "ISOLATED"}
    sufficient = all(length >= span for length in lengths) if lengths else None
    status = "MATCHED"
    if nonperiodic and sufficient is False:
        status = "BOX_SMALLER_THAN_MOLECULE"
    elif nonperiodic and solver == "MT" and sufficient and min(lengths) < 2.0 * (span + 4.0):
        status = "MT_BOX_BELOW_PHYSICAL_MINIMUM"
    elif not nonperiodic and solver == "WAVELET":
        status = "NONPERIODIC_SOLVER_WITH_PERIODIC_BOX"
    return {
        "status": status, "periodic": periodic, "poisson_solver": solver,
        "cell_lengths": lengths, "d_max": span,
        "center_coordinates_required": bool(nonperiodic),
    }


def assess_structure(symbols: Sequence[Any], coords: Sequence[Any], *,
                     bonds: Sequence[Any] | None = None,
                     metal_indices: Sequence[int] | None = None,
                     fragment_ids: Sequence[Any] | None = None,
                     box: Mapping[str, Any] | None = None,
                     poisson_solver: Any = None,
                     linear_hydroxyl_threshold: float = LINEAR_HYDROXYL_THRESHOLD_DEGREES,
                     interface_tight_ratio: float = INTERFACE_TIGHT_RATIO) -> StructureAdvisoryCard:
    """Produce a soft advisory card; only the two fundamental crashes are hard."""
    elements = [str(symbol or "").strip().capitalize() for symbol in symbols]
    points = [_vector(point) for point in coords]
    if not elements or len(elements) != len(points):
        raise ValueError("symbols and coords must be non-empty and equal length")
    fragments = [str(item) if item is not None else "" for item in (fragment_ids or ())]
    if not fragments:
        fragments = [""] * len(elements)
    if len(fragments) != len(elements):
        raise ValueError("fragment_ids must match the atom count")
    explicit_metals = {int(index) for index in (metal_indices or ())}
    metals = sorted(index for index, symbol in enumerate(elements)
                    if is_metal(symbol) or index in explicit_metals)
    span_info = molecular_span(points)
    span = float(span_info["d_max"])
    card = StructureAdvisoryCard()
    card.geometry = {"symbols": elements, "coords": points, "metal_indices": metals}
    card.coordination_numbers = _coordination_numbers(elements, points, bonds)
    angles = hydroxyl_angles(elements, points, bonds)
    card.hydroxyl_angles = [
        {"oxygen_index": item["oxygen_index"], "angle_deg": item["angle_deg"]}
        for item in angles
    ]
    card.box_status = _box_status(box, span, poisson_solver)

    for item in angles:
        if item["angle_deg"] > float(linear_hydroxyl_threshold):
            card.advisories.append({
                "code": "LINEAR_HYDROXYL_ADVISORY",
                "severity": "SOFT",
                "atom_indices": [item["heavy_neighbor_index"], item["oxygen_index"],
                                 item["hydrogen_index"]],
                "angle_deg": item["angle_deg"],
                "message": "X-O-H angle exceeds the soft linear-saddle threshold",
                "blocking": False,
            })
    for index, count in sorted(card.coordination_numbers.items(), key=lambda item: int(item[0])):
        if count == 0:
            card.advisories.append({
                "code": "UNCOORDINATED_METAL_ADVISORY", "severity": "SOFT",
                "atom_index": int(index), "coordination_number": 0,
                "message": "Metal centre has no donor contact; verify deliberately unusual coordination",
                "blocking": False,
            })
    ratio = float(interface_tight_ratio)
    for position, first in enumerate(metals):
        for second in metals[position + 1:]:
            if fragments[first] == fragments[second] or not fragments[first] or not fragments[second]:
                continue
            separation = distance(points[first], points[second])
            threshold = (covalent_radius(elements[first]) + covalent_radius(elements[second])) * ratio
            if separation < threshold:
                card.advisories.append({
                    "code": "INTERFACE_TIGHT_ADVISORY", "severity": "SOFT",
                    "atom_indices": [first, second], "distance_angstrom": separation,
                    "threshold_angstrom": threshold,
                    "message": "Cross-fragment metal-metal contact is tighter than the generic covalent threshold",
                    "blocking": False,
                })
    if card.box_status["status"] in {"MT_BOX_BELOW_PHYSICAL_MINIMUM",
                                     "NONPERIODIC_SOLVER_WITH_PERIODIC_BOX"}:
        card.advisories.append({
            "code": "BOX_POISSON_MISMATCH_ADVISORY", "severity": "SOFT",
            "status": card.box_status["status"],
            "message": "Box and Poisson solver are not optimally matched; not a hard failure",
            "blocking": False,
        })

    for first in range(len(points)):
        for second in range(first + 1, len(points)):
            if distance(points[first], points[second]) < SEVERE_OVERLAP_ANGSTROM:
                card.hard_blocks.append({
                    "code": "SEVERE_ATOMIC_COINCIDENCE",
                    "atom_indices": [first, second],
                    "distance_angstrom": distance(points[first], points[second]),
                    "message": "Atomic pair is closer than the universal fail-crash distance",
                    "blocking": True,
                })
    if card.box_status["status"] == "BOX_SMALLER_THAN_MOLECULE":
        card.hard_blocks.append({
            "code": "NONPERIODIC_BOX_SMALLER_THAN_MOLECULE",
            "d_max": span, "cell_lengths": card.box_status["cell_lengths"],
            "message": "A non-periodic box must contain the full molecular envelope",
            "blocking": True,
        })
    card.hard_block = bool(card.hard_blocks)
    return card


__all__ = [
    "StructureAdvisoryCard", "assess_structure",
    "SEVERE_OVERLAP_ANGSTROM", "LINEAR_HYDROXYL_THRESHOLD_DEGREES",
    "INTERFACE_TIGHT_RATIO",
]
