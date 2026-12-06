"""Crystal-semantic conversion for ASE cluster constructor length scales."""
from __future__ import annotations

import math


def resolve_ase_lattice_constant_angstrom(
    scale_value_angstrom: float,
    *,
    scale_meaning: str,
    lattice_structure: str | None = None,
) -> float:
    """Convert a declared length meaning into the lattice constant ASE expects."""
    if isinstance(scale_value_angstrom, bool) or not isinstance(scale_value_angstrom, (int, float)):
        raise ValueError("scale_value_angstrom must be a positive finite number")
    value = float(scale_value_angstrom)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("scale_value_angstrom must be a positive finite number")

    meaning = str(scale_meaning).strip().upper()
    structure = str(lattice_structure or "").strip().lower()
    if meaning in {"FCC_LATTICE_CONSTANT", "BCC_LATTICE_CONSTANT", "SC_LATTICE_CONSTANT"}:
        required = meaning.split("_", 1)[0].lower()
        if structure and structure != required:
            raise ValueError(f"{meaning} conflicts with lattice_structure={structure!r}")
        return value
    if meaning != "NEAREST_NEIGHBOR_DISTANCE":
        raise ValueError(f"unsupported scale_meaning: {scale_meaning!r}")
    if structure not in {"fcc", "bcc", "sc"}:
        raise ValueError("nearest_neighbor_distance requires lattice_structure='fcc', 'bcc', or 'sc'")

    factor = {"fcc": math.sqrt(2.0), "bcc": 2.0 / math.sqrt(3.0), "sc": 1.0}[structure]
    return value * factor
