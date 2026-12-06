"""Crystal-semantic conversion for ASE cluster constructor length scales."""
from __future__ import annotations

import math

DEFAULT_NEAREST_NEIGHBOR_DISTANCE_TOLERANCE_ANGSTROM = 1e-5


def _positive_finite_length(value: float, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a positive finite number")
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{field} must be a positive finite number")
    return result


def resolve_ase_nearest_neighbor_distance_angstrom(
    lattice_constant_angstrom: float,
    *,
    lattice_structure: str,
) -> float:
    """Convert an ASE lattice constant into its crystal-system first-shell distance."""
    lattice = _positive_finite_length(lattice_constant_angstrom, "lattice_constant_angstrom")
    structure = str(lattice_structure).strip().lower()
    factor = {
        "fcc": 1.0 / math.sqrt(2.0),
        "bcc": math.sqrt(3.0) / 2.0,
        "sc": 1.0,
    }.get(structure)
    if factor is None:
        raise ValueError("lattice_structure must be explicitly fcc, bcc, or sc")
    return lattice * factor


def nearest_neighbor_scale_validation_report(
    observed_minimum_distance_angstrom: float | None,
    expected_nearest_neighbor_distance_angstrom: float,
    *,
    tolerance_angstrom: float = DEFAULT_NEAREST_NEIGHBOR_DISTANCE_TOLERANCE_ANGSTROM,
) -> dict[str, float | str | None]:
    """Compare the generated first-shell minimum with the declared scale semantics."""
    expected = _positive_finite_length(
        expected_nearest_neighbor_distance_angstrom,
        "expected_nearest_neighbor_distance_angstrom",
    )
    if isinstance(tolerance_angstrom, bool) or not isinstance(tolerance_angstrom, (int, float)):
        raise ValueError("tolerance_angstrom must be a finite non-negative number")
    tolerance = float(tolerance_angstrom)
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("tolerance_angstrom must be a finite non-negative number")
    observed = None
    difference = None
    passed = False
    if observed_minimum_distance_angstrom is not None:
        observed = _positive_finite_length(
            observed_minimum_distance_angstrom,
            "observed_minimum_distance_angstrom",
        )
        difference = abs(observed - expected)
        passed = difference <= tolerance
    return {
        "status": "PASS" if passed else "FAIL",
        "expected_nearest_neighbor_distance_angstrom": expected,
        "observed_nearest_neighbor_distance_angstrom": observed,
        "absolute_difference_angstrom": difference,
        "tolerance_angstrom": tolerance,
    }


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
