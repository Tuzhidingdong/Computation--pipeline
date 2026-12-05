"""Deterministic coordinate centering and finite-cell guards for CP2K decks."""
from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence


_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?"
_ATOM_LINE = re.compile(
    rf"^(?P<prefix>[ \t]*)(?P<label>\S+)\s+(?P<x>{_NUMBER})\s+(?P<y>{_NUMBER})\s+(?P<z>{_NUMBER})(?P<tail>.*)$"
)


def parse_cp2k_cell(text: str) -> list[float] | None:
    section = re.search(
        r"(?ims)^[ \t]*&CELL\b[^\n]*\n(?P<body>.*?)^[ \t]*&END\s+CELL\b",
        text,
    )
    if not section:
        return None
    body = section.group("body")
    abc = re.search(rf"(?im)^[ \t]*ABC\s+({_NUMBER})\s+({_NUMBER})\s+({_NUMBER})", body)
    if abc:
        values = [float(value) for value in abc.groups()]
        return values if all(math.isfinite(value) and value > 0 for value in values) else None
    lengths = []
    for axis in "ABC":
        match = re.search(
            rf"(?im)^[ \t]*{axis}\s+({_NUMBER})\s+({_NUMBER})\s+({_NUMBER})", body
        )
        if not match:
            return None
        vector = [float(value) for value in match.groups()]
        lengths.append(math.sqrt(sum(value * value for value in vector)))
    return lengths if all(value > 0 and math.isfinite(value) for value in lengths) else None


def _coord_section(text: str):
    return re.search(
        r"(?ims)^(?P<indent>[ \t]*)&COORD\b(?P<header>[^\n]*)\n"
        r"(?P<body>.*?)^(?P<endindent>[ \t]*)&END\s+COORD\b(?P<endtail>[^\n]*)(?:\n|$)",
        text,
    )


def parse_cp2k_coordinates(text: str) -> list[list[float]]:
    section = _coord_section(text)
    if not section:
        return []
    points = []
    for line in section.group("body").splitlines():
        match = _ATOM_LINE.match(line)
        if not match:
            continue
        try:
            point = [float(match.group(axis)) for axis in ("x", "y", "z")]
        except ValueError:
            continue
        if all(math.isfinite(value) for value in point):
            points.append(point)
    return points


def coordinate_bounds(
    coordinates: Sequence[Sequence[float]], cell: Sequence[float], margin: float = 2.0
) -> dict[str, Any]:
    if not coordinates:
        raise ValueError("CP2K &COORD contains no explicit atom coordinates")
    if len(cell) != 3 or any(not math.isfinite(float(value)) or float(value) <= 0 for value in cell):
        raise ValueError("CP2K &CELL must have three positive finite axis lengths")
    lower = [max(0.0, float(margin))] * 3
    upper = [float(value) - max(0.0, float(margin)) for value in cell]
    minimum = [min(float(point[axis]) for point in coordinates) for axis in range(3)]
    maximum = [max(float(point[axis]) for point in coordinates) for axis in range(3)]
    outside = [
        "ABC"[axis]
        for axis in range(3)
        if lower[axis] >= upper[axis]
        or minimum[axis] <= lower[axis] + 1e-8
        or maximum[axis] >= upper[axis] - 1e-8
    ]
    return {
        "minimum_angstrom": minimum,
        "maximum_angstrom": maximum,
        "allowed_minimum_angstrom": lower,
        "allowed_maximum_angstrom": upper,
        "vacuum_margin_angstrom": float(margin),
        "outside_axes": outside,
        "inside": not outside,
    }


def _center(points: Sequence[Sequence[float]], cell: Sequence[float]):
    centroid = [
        sum(float(point[axis]) for point in points) / len(points)
        for axis in range(3)
    ]
    shift = [float(cell[axis]) / 2.0 - centroid[axis] for axis in range(3)]
    return [
        [float(point[axis]) + shift[axis] for axis in range(3)]
        for point in points
    ]


def _fmt(value: float) -> str:
    return f"{value:.8f}".rstrip("0").rstrip(".")


def center_cp2k_coordinates(text: str, cell: Sequence[float]) -> str:
    """Translate all explicit &COORD atoms so their centroid is at cell/2."""
    section = _coord_section(text)
    if not section:
        return text
    records = []
    for line in section.group("body").splitlines():
        match = _ATOM_LINE.match(line)
        if not match:
            continue
        try:
            xyz = [float(match.group(axis)) for axis in ("x", "y", "z")]
        except ValueError:
            continue
        if all(math.isfinite(value) for value in xyz):
            records.append((match, xyz))
    if not records:
        return text
    centered = iter(_center([item[1] for item in records], cell))
    new_lines = []
    for line in section.group("body").splitlines():
        match = _ATOM_LINE.match(line)
        if match:
            try:
                [float(match.group(axis)) for axis in ("x", "y", "z")]
                xyz = next(centered)
                line = (
                    match.group("prefix") + match.group("label") + " "
                    + " ".join(_fmt(value) for value in xyz) + match.group("tail")
                )
            except (ValueError, StopIteration):
                pass
        new_lines.append(line)
    block = (
        section.group("indent") + "&COORD" + section.group("header") + "\n"
        + "\n".join(new_lines) + "\n"
        + section.group("endindent") + "&END COORD" + section.group("endtail")
    )
    return text[:section.start()] + block + text[section.end():]


def center_geometry_coordinates(geometry: Any, cell: Sequence[float]) -> Any:
    if not isinstance(geometry, Mapping):
        return geometry
    from copy import deepcopy

    updated = deepcopy(dict(geometry))
    key = "positions" if isinstance(updated.get("positions"), (list, tuple)) else "coordinates"
    raw = updated.get(key)
    if isinstance(raw, (list, tuple)) and raw:
        parsed = []
        for item in raw:
            if isinstance(item, Mapping):
                xyz = [item.get(axis) for axis in ("x", "y", "z")]
            elif isinstance(item, (list, tuple)) and len(item) >= 3:
                xyz = list(item[1:4]) if len(item) >= 4 and isinstance(item[0], str) else list(item[:3])
            else:
                parsed = []
                break
            try:
                parsed.append([float(value) for value in xyz])
            except (TypeError, ValueError):
                parsed = []
                break
        if len(parsed) == len(raw):
            centered = _center(parsed, cell)
            next_raw = []
            for item, xyz in zip(raw, centered):
                if isinstance(item, Mapping):
                    next_raw.append({**dict(item), **dict(zip(("x", "y", "z"), xyz))})
                elif len(item) >= 4 and isinstance(item[0], str):
                    next_raw.append([item[0], *xyz, *list(item[4:])])
                else:
                    next_raw.append([*xyz, *list(item[3:])])
            updated[key] = next_raw
    return updated


def ensure_center_coordinates(text: str) -> str:
    """Add the CP2K topology centering subsection under &SUBSYS, idempotently."""
    subsys = re.search(
        r"(?ims)^(?P<indent>[ \t]*)&SUBSYS\b(?P<header>[^\n]*)\n"
        r"(?P<body>.*?)^(?P<endindent>[ \t]*)&END\s+SUBSYS\b(?P<endtail>[^\n]*)(?:\n|$)",
        text,
    )
    if not subsys:
        return text
    body = subsys.group("body")
    if re.search(r"(?im)^[ \t]*&CENTER_COORDINATES\b", body):
        return text
    topology_end = re.search(r"(?im)^([ \t]*)&END\s+TOPOLOGY\b[^\n]*$", body)
    if topology_end:
        indent = topology_end.group(1) + "  "
        insertion = indent + "&CENTER_COORDINATES\n" + indent + "&END CENTER_COORDINATES\n"
        body = body[:topology_end.start()] + insertion + body[topology_end.start():]
    else:
        indent = subsys.group("indent") + "  "
        body += (
            indent + "&TOPOLOGY\n"
            + indent + "  &CENTER_COORDINATES\n"
            + indent + "  &END CENTER_COORDINATES\n"
            + indent + "&END TOPOLOGY\n"
        )
    replacement = (
        subsys.group("indent") + "&SUBSYS" + subsys.group("header") + "\n"
        + body + subsys.group("endindent") + "&END SUBSYS" + subsys.group("endtail")
    )
    return text[:subsys.start()] + replacement + text[subsys.end():]


def validate_cp2k_coordinate_bounds(
    text: str, *, vacuum_margin_angstrom: float = 2.0
) -> dict[str, Any]:
    if not re.search(r"(?i)\bPERIODIC\s+NONE\b", text):
        return {"status": "NOT_APPLICABLE", "passed": True}
    cell = parse_cp2k_cell(text)
    coordinates = parse_cp2k_coordinates(text)
    if cell is None or not coordinates:
        return {
            "status": "BLOCKED",
            "passed": False,
            "reason": "PERIODIC NONE coordinate validation requires explicit orthorhombic &CELL dimensions and explicit &COORD atom coordinates",
        }
    bounds = coordinate_bounds(coordinates, cell, vacuum_margin_angstrom)
    return {
        "status": "PASS" if bounds["inside"] else "FAIL",
        "passed": bounds["inside"],
        "cell_angstrom": cell,
        "atom_count": len(coordinates),
        "coordinate_bounds": bounds,
    }


__all__ = [
    "center_cp2k_coordinates",
    "center_geometry_coordinates",
    "coordinate_bounds",
    "ensure_center_coordinates",
    "parse_cp2k_cell",
    "parse_cp2k_coordinates",
    "validate_cp2k_coordinate_bounds",
]
