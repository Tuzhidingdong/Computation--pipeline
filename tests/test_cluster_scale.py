from __future__ import annotations

import math

import pytest

from pipeline_contracts.cluster_scale import resolve_ase_lattice_constant_angstrom


@pytest.mark.parametrize(
    ("distance", "lattice_structure", "expected"),
    [
        (2.56, "fcc", 2.56 * math.sqrt(2.0)),
        (2.50, "bcc", 2.50 * 2.0 / math.sqrt(3.0)),
        (2.40, "sc", 2.40),
    ],
)
def test_nearest_neighbor_distance_is_converted_by_declared_crystal_system(
    distance, lattice_structure, expected
):
    assert resolve_ase_lattice_constant_angstrom(
        distance,
        scale_meaning="nearest_neighbor_distance",
        lattice_structure=lattice_structure,
    ) == pytest.approx(expected)


def test_fcc_lattice_constant_is_passed_through_without_rescaling():
    assert resolve_ase_lattice_constant_angstrom(
        3.615,
        scale_meaning="fcc_lattice_constant",
        lattice_structure="fcc",
    ) == pytest.approx(3.615)


def test_nearest_neighbor_semantics_require_an_explicit_crystal_system():
    with pytest.raises(ValueError, match="lattice_structure"):
        resolve_ase_lattice_constant_angstrom(
            2.56, scale_meaning="nearest_neighbor_distance"
        )
