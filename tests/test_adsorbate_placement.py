from __future__ import annotations

import json
import math

import pytest

from pipeline_contracts import place_adsorbate_on_site
from pipeline_contracts.coordination_motifs import bond_angle_degrees, distance


def _slab():
    xy = [(-1.0, -1.0), (0.0, -1.0), (1.0, -1.0),
          (-1.0, 0.0), (0.0, 0.0), (1.0, 0.0),
          (-1.0, 1.0), (0.0, 1.0), (1.0, 1.0)]
    coords = [(x, y, 0.0) for x, y in xy]
    coords.extend((x, y, -2.0) for x, y in xy)
    return ["Cu"] * len(coords), coords


def _place(sites):
    symbols, coords = _slab()
    return place_adsorbate_on_site(
        symbols, coords, site_indices=sites,
        adsorbate_atoms={
            "symbols": ["O", "H"],
            "coords": [(0.0, 0.0, 0.0), (0.0, 0.0, 1.0)],
            "bonds": [(0, 1)],
        },
        anchor_indices=[0], clearance_target_angstrom=0.0,
        max_normal_lift_angstrom=0.0,
    )


@pytest.mark.parametrize(
    ("sites", "site_type"),
    [([4], "top"), ([4, 5], "bridge"), ([4, 5, 7], "hollow")],
)
def test_site_normals_point_outward_for_top_bridge_and_hollow(sites, site_type):
    result = _place(sites)
    assert result["site_type"] == site_type
    assert result["normal_source"] == "automatic"
    assert result["normal_vector"][2] > 0.99
    assert math.sqrt(sum(value * value for value in result["normal_vector"])) == pytest.approx(1.0)


def test_substrate_is_rigid_and_adsorbate_internal_geometry_is_preserved():
    symbols, substrate = _slab()
    scale = 1.0 / math.sqrt(3.0)
    ligand = [
        (0.0, 0.0, 0.0),
        (scale, scale, scale),
        (scale, -scale, -scale),
        (-scale, scale, -scale),
    ]
    original_distances = {
        (i, j): distance(ligand[i], ligand[j])
        for i in range(len(ligand)) for j in range(i + 1, len(ligand))
    }
    original_angle = bond_angle_degrees(ligand[1], ligand[0], ligand[2])
    before_substrate = {
        (i, j): distance(substrate[i], substrate[j])
        for i in range(len(substrate)) for j in range(i + 1, len(substrate))
    }
    result = place_adsorbate_on_site(
        symbols, substrate, site_indices=[4],
        adsorbate_atoms={
            "symbols": ["C", "H", "H", "H"],
            "coords": ligand,
            "bonds": [(0, 1), (0, 2), (0, 3)],
        },
        anchor_indices=[0], clearance_target_angstrom=0.0,
        max_normal_lift_angstrom=0.0,
    )
    offset = len(substrate)
    for (i, j), expected in original_distances.items():
        actual = distance(result["coords"][offset + i], result["coords"][offset + j])
        assert actual == pytest.approx(expected, abs=1e-12)
    actual_angle = bond_angle_degrees(
        result["coords"][offset + 1],
        result["coords"][offset],
        result["coords"][offset + 2],
    )
    assert actual_angle == pytest.approx(original_angle, abs=1e-10)
    for (i, j), expected in before_substrate.items():
        actual = distance(result["coords"][i], result["coords"][j])
        assert abs(actual - expected) < 1e-12


@pytest.mark.parametrize(
    ("symbols", "coords", "bonds", "anchor", "expected_angle"),
    [
        (
            ["C", "H", "H", "H"],
            [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0),
             (-0.5, math.sqrt(3.0) / 2.0, 0.0),
             (-0.5, -math.sqrt(3.0) / 2.0, 0.0)],
            [(0, 1), (0, 2), (0, 3)], 0, 120.0,
        ),
        (
            ["C", "H", "H", "H", "H"],
            [(0.0, 0.0, 0.0),
             (1 / math.sqrt(3), 1 / math.sqrt(3), 1 / math.sqrt(3)),
             (1 / math.sqrt(3), -1 / math.sqrt(3), -1 / math.sqrt(3)),
             (-1 / math.sqrt(3), 1 / math.sqrt(3), -1 / math.sqrt(3)),
             (-1 / math.sqrt(3), -1 / math.sqrt(3), 1 / math.sqrt(3))],
            [(0, 1), (0, 2), (0, 3), (0, 4)], 0, 109.4712206,
        ),
        (
            ["C", "O", "C"],
            [(-1.2, 0.0, 0.0), (0.0, 0.0, 0.0), (1.2, 0.0, 0.0)],
            [(0, 1), (1, 2)], 1, 180.0,
        ),
    ],
)
def test_sp2_sp3_and_linear_geometries_are_not_hand_reconstructed(
    symbols, coords, bonds, anchor, expected_angle
):
    substrate_symbols, substrate_coords = _slab()
    result = place_adsorbate_on_site(
        substrate_symbols, substrate_coords, site_indices=[4],
        adsorbate_atoms={"symbols": symbols, "coords": coords, "bonds": bonds},
        anchor_indices=[anchor], normal_vector=(0, 0, 1),
        clearance_target_angstrom=0.0, max_normal_lift_angstrom=0.0,
    )
    offset = len(substrate_symbols)
    if expected_angle == 180.0:
        angle = bond_angle_degrees(
            result["coords"][offset], result["coords"][offset + 1],
            result["coords"][offset + 2],
        )
    else:
        angle = bond_angle_degrees(
            result["coords"][offset + 1], result["coords"][offset],
            result["coords"][offset + 2],
        )
    assert angle == pytest.approx(expected_angle, abs=1e-5)


def test_azimuth_scan_rotates_tail_away_from_a_sidewall_protrusion():
    symbols, coords = _slab()
    target_anchor_height = 1.5
    angle = math.radians(-26.5650511771)
    expected_tail = (math.sin(angle), 0.0, math.cos(angle) + target_anchor_height)
    symbols.append("Cu")
    coords.append(expected_tail)
    adsorbate = {
        "symbols": ["O", "C", "H"],
        "coords": [(0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 1.0)],
        "bonds": [(0, 1), (0, 2)],
    }
    baseline = place_adsorbate_on_site(
        symbols, coords, site_indices=[4], adsorbate_atoms=adsorbate,
        anchor_indices=[0], normal_vector=(0, 0, 1),
        bond_length_angstrom=target_anchor_height,
        azimuth_step_degrees=360.0, clearance_target_angstrom=0.1,
        max_normal_lift_angstrom=0.0,
    )
    scanned = place_adsorbate_on_site(
        symbols, coords, site_indices=[4], adsorbate_atoms=adsorbate,
        anchor_indices=[0], normal_vector=(0, 0, 1),
        bond_length_angstrom=target_anchor_height,
        azimuth_step_degrees=15.0, clearance_target_angstrom=0.1,
        max_normal_lift_angstrom=0.0,
    )
    assert baseline["minimum_nonbonded_clearance_angstrom"] == pytest.approx(0.0, abs=1e-8)
    assert scanned["minimum_nonbonded_clearance_angstrom"] > 0.2
    assert scanned["selected_azimuth_degrees"] != 0.0
    assert scanned["azimuth_scan_count"] == 24


def test_tight_and_unusual_geometry_is_returned_without_a_new_hard_gate():
    symbols, coords = _slab()
    result = place_adsorbate_on_site(
        symbols, coords, site_indices=[4],
        adsorbate_atoms={
            "symbols": ["O", "H"],
            "coords": [(0.0, 0.0, 0.0), (0.01, 0.0, 0.0)],
            "bonds": [(0, 1)],
        },
        anchor_indices=[0], normal_vector=(0, 0, 1),
        bond_length_angstrom=0.1, clearance_target_angstrom=100.0,
        max_normal_lift_angstrom=0.0, include_advisory_card=True,
    )
    assert result["status"] == "CONSTRUCTED"
    assert result["clearance_target_reached"] is False
    assert result["advisory_card"]["hard_block"] is False
    assert result["advisory_card"]["hard_blocks"] == []
    json.dumps(result, allow_nan=False)


def test_double_anchor_bridge_preserves_anchor_pair_geometry():
    symbols, substrate = _slab()
    ligand_coords = [(0.0, 0.0, 0.0), (1.4, 0.0, 0.0), (1.9, 0.8, 0.0)]
    result = place_adsorbate_on_site(
        symbols, substrate, site_indices=[4, 5],
        adsorbate_atoms={
            "symbols": ["N", "N", "C"], "coords": ligand_coords,
            "bonds": [(0, 1), (1, 2)],
        },
        anchor_indices=[0, 1], clearance_target_angstrom=0.0,
        max_normal_lift_angstrom=0.0,
    )
    offset = len(symbols)
    assert result["site_type"] == "bridge"
    assert distance(result["coords"][offset], result["coords"][offset + 1]) == pytest.approx(1.4, abs=1e-12)
    assert len(result["anchor_site_distances"]) == 2


def test_optional_pre_relax_is_explicitly_reported():
    symbols, substrate = _slab()
    result = place_adsorbate_on_site(
        symbols, substrate, site_indices=[4],
        adsorbate_atoms={
            "symbols": ["O", "H"], "coords": [(0, 0, 0), (0, 0, 1)],
            "bonds": [(0, 1)],
        },
        anchor_indices=[0], pre_relax=True,
        clearance_target_angstrom=0.0, max_normal_lift_angstrom=0.0,
    )
    assert result["pre_relax"]["requested"] is True
    assert result["pre_relax"]["applied"] is True


def test_smiles_path_uses_existing_rdkit_etkdgv3_embedding_when_available():
    pytest.importorskip("rdkit")
    symbols, substrate = _slab()
    result = place_adsorbate_on_site(
        symbols, substrate, site_indices=[4], adsorbate_smiles="CO",
        anchor_indices=[1], clearance_target_angstrom=0.0,
        max_normal_lift_angstrom=0.0,
    )
    assert result["input_source"] == "adsorbate_smiles"
    assert result["adsorbate_embedding_method"].startswith("etkdgv3")


def test_coincident_double_anchors_return_best_effort_without_geometry_gate():
    symbols, substrate = _slab()
    result = place_adsorbate_on_site(
        symbols, substrate, site_indices=[4, 5],
        adsorbate_atoms={
            "symbols": ["O", "N", "C"],
            "coords": [(0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)],
            "bonds": [(1, 2)],
        },
        anchor_indices=[0, 1], clearance_target_angstrom=0.0,
        max_normal_lift_angstrom=0.0,
    )
    offset = len(symbols)
    assert result["status"] == "CONSTRUCTED"
    assert distance(result["coords"][offset], result["coords"][offset + 1]) == pytest.approx(0.0, abs=1e-12)
    json.dumps(result, allow_nan=False)
