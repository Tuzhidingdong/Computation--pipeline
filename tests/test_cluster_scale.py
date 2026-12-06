from __future__ import annotations

import math

import pytest

from pipeline_contracts.cluster_scale import (
    nearest_neighbor_scale_validation_report,
    resolve_ase_lattice_constant_angstrom,
    resolve_ase_nearest_neighbor_distance_angstrom,
)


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


@pytest.mark.parametrize(
    ("lattice_constant", "lattice_structure", "expected"),
    [
        (3.615, "fcc", 3.615 / math.sqrt(2.0)),
        (3.00, "bcc", 3.00 * math.sqrt(3.0) / 2.0),
        (2.40, "sc", 2.40),
    ],
)
def test_lattice_constant_round_trips_to_first_shell_nearest_neighbor(
    lattice_constant, lattice_structure, expected
):
    assert resolve_ase_nearest_neighbor_distance_angstrom(
        lattice_constant, lattice_structure=lattice_structure
    ) == pytest.approx(expected)


def test_nearest_neighbor_scale_validation_reports_mismatch_and_tolerance():
    passed = nearest_neighbor_scale_validation_report(2.56, 2.56)
    assert passed["status"] == "PASS"
    failed = nearest_neighbor_scale_validation_report(1.28, 2.56, tolerance_angstrom=0.01)
    assert failed["status"] == "FAIL"
    assert failed["observed_nearest_neighbor_distance_angstrom"] == pytest.approx(1.28)
    assert failed["expected_nearest_neighbor_distance_angstrom"] == pytest.approx(2.56)
    assert failed["absolute_difference_angstrom"] == pytest.approx(1.28)


def test_nearest_neighbor_scale_validation_fails_when_no_pair_is_observable():
    report = nearest_neighbor_scale_validation_report(None, 2.56)
    assert report["status"] == "FAIL"
    assert report["observed_nearest_neighbor_distance_angstrom"] is None
