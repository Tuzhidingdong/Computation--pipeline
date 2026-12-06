from __future__ import annotations

import pytest

from pipeline_contracts.interatomic_distance import minimum_interatomic_distance_report


def test_minimum_interatomic_distance_reports_the_exact_overlapping_pair():
    report = minimum_interatomic_distance_report(
        [[0.0, 0.0, 0.0], [0.0, 0.0, 0.4828]],
        species=["Cu", "O"],
        atom_ids=["cu-0", "o-36"],
    )
    assert report["status"] == "FAIL"
    assert report["overlapping_pairs"][0]["atom_ids"] == ["cu-0", "o-36"]
    assert report["overlapping_pairs"][0]["distance_angstrom"] == pytest.approx(0.4828)
    assert report["overlapping_pairs"][0]["minimum_distance_angstrom"] == pytest.approx(0.75)


def test_minimum_interatomic_distance_cutoff_is_parameterizable_and_strict():
    positions = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.4828]]
    assert minimum_interatomic_distance_report(
        positions, min_interatomic_distance_angstrom=0.4
    )["status"] == "PASS"
    assert minimum_interatomic_distance_report(
        [[0.0, 0.0, 0.0], [0.0, 0.0, 0.75]],
    )["status"] == "PASS"
