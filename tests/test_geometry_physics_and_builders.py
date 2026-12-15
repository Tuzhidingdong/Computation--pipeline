from __future__ import annotations

import numpy as np
import pytest

from pipeline_contracts.interatomic_distance import (
    geometry_health_report,
    minimum_interatomic_distance_report,
)
from pipeline_contracts.model_plugins.structure.coordination_complex import (
    _coordination_geometry_report,
    _placement_clash_pairs,
    _repair_placement_clashes,
)
from pipeline_contracts.model_plugins.structure.controlled_docking import (
    _pair_constraints_pass,
    _repair_mild_covalent_contacts,
)
from pipeline_contracts.model_plugins.structure.supported_cluster import (
    _support_surface_normal,
    adsorb_on_supported_cluster,
)


def test_minimum_image_detects_cross_boundary_overlap_in_periodic_cell():
    report = minimum_interatomic_distance_report(
        [[0.2, 0.0, 0.0], [9.8, 0.0, 0.0]],
        species=["Cu", "Cu"],
        cell=[[10.0, 0.0, 0.0], [0.0, 10.0, 0.0], [0.0, 0.0, 10.0]],
        pbc=(True, True, True),
    )
    assert report["status"] == "FAIL"
    assert report["observed_minimum_distance_angstrom"] == pytest.approx(0.4)
    assert report["closest_pair"]["minimum_image_displacement_angstrom"] == pytest.approx([-0.4, 0.0, 0.0])


def test_covalent_radius_threshold_rejects_cu_clash_but_allows_real_bonds():
    pytest.importorskip("ase")
    cu_cu = minimum_interatomic_distance_report(
        [[0.0, 0.0, 0.0], [0.85, 0.0, 0.0]],
        species=["Cu", "Cu"],
        covalent_scale=0.65,
    )
    h_h = minimum_interatomic_distance_report(
        [[0.0, 0.0, 0.0], [0.74, 0.0, 0.0]],
        species=["H", "H"],
        covalent_scale=0.65,
    )
    o_h = minimum_interatomic_distance_report(
        [[0.0, 0.0, 0.0], [0.96, 0.0, 0.0]],
        species=["O", "H"],
        covalent_scale=0.65,
    )
    assert cu_cu["status"] == "FAIL"
    assert cu_cu["overlapping_pairs"][0]["minimum_distance_angstrom"] > 0.85
    assert h_h["status"] == "PASS"
    assert o_h["status"] == "PASS"


def test_geometry_health_reports_explicit_long_bonds_isolated_atoms_and_vacuum():
    pytest.importorskip("ase")
    report = geometry_health_report(
        [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 0.0, 2.0]],
        species=["C", "C", "O"],
        atom_ids=["c0", "c1", "o0"],
        cell=[[12.0, 0.0, 0.0], [0.0, 12.0, 0.0], [0.0, 0.0, 18.0]],
        pbc=(False, False, False),
        bonds=[(0, 1)],
        vacuum_axes=[2],
    )
    assert report["long_bonds"][0]["atom_ids"] == ["c0", "c1"]
    assert report["minimum_net_vacuum_layer_thickness_angstrom"] == pytest.approx(16.0)
    assert report["isolated_atoms"]


def test_support_normal_uses_top_surface_outward_direction_on_thick_tilted_carrier():
    support = []
    for z_offset in (0.0, -1.4, -2.8):
        for x in (-1.0, 0.0, 1.0):
            for y in (-1.0, 0.0, 1.0):
                support.append([x, y, z_offset + 0.06 * x - 0.04 * y])
    support = np.asarray(support, dtype=float)
    cluster = np.asarray([[0.0, 0.0, 4.0]])
    normal, surface_projection = _support_surface_normal(support, cluster)
    expected = np.asarray([-0.06, 0.04, 1.0], dtype=float)
    expected /= np.linalg.norm(expected)
    assert float(np.dot(normal, expected)) > 0.995
    assert float(np.dot(normal, cluster.mean(axis=0) - support.mean(axis=0))) > 0.0
    assert surface_projection > float(np.quantile(support @ normal, 0.90)) - 1.0e-8


def test_support_normal_selects_exposed_layer_on_many_layer_carrier():
    support = []
    for z_offset in (0.0, -1.4, -2.8, -4.2, -5.6, -7.0):
        for x in (-1.0, 0.0, 1.0):
            for y in (-1.0, 0.0, 1.0):
                support.append([x, y, z_offset + 0.06 * x - 0.04 * y])
    support = np.asarray(support, dtype=float)
    cluster = np.asarray([[0.0, 0.0, 4.0]])
    normal, surface_projection = _support_surface_normal(support, cluster)
    expected = np.asarray([-0.06, 0.04, 1.0], dtype=float)
    expected /= np.linalg.norm(expected)
    assert float(np.dot(normal, expected)) > 0.995
    exposed_projection = float(np.max(support @ expected))
    assert surface_projection == pytest.approx(exposed_projection, abs=1.0e-8)


def test_supported_cluster_builder_honours_anchor_orientation_vector():
    pytest.importorskip("ase")
    from ase import Atoms

    support = []
    for z_offset in (0.0, -1.4, -2.8):
        for x in (-1.0, 0.0, 1.0):
            for y in (-1.0, 0.0, 1.0):
                support.append([x, y, z_offset + 0.06 * x - 0.04 * y])
    positions = support + [[0.0, 0.0, 4.0]]
    atoms = Atoms(symbols=["Cu"] * len(positions), positions=positions)
    atoms.set_array("role", np.asarray(["support"] * len(support) + ["cluster"], dtype="U16"))
    result = adsorb_on_supported_cluster(
        atoms,
        {
            "symbols": ["O", "H"],
            "positions_angstrom": [[0.0, 0.0, 0.0], [0.0, 0.0, 1.0]],
            "anchor_index": 0,
            "orientation_vector": [0.0, 0.0, 1.0],
        },
        required_site_classes={"top": 1},
        max_candidates=1,
        bond_length_angstrom=1.6,
    )
    candidate = result.candidates[0]
    anchor_index = len(atoms)
    direction = candidate.atoms.positions[anchor_index + 1] - candidate.atoms.positions[anchor_index]
    direction /= np.linalg.norm(direction)
    normal, _ = _support_surface_normal(np.asarray(support), np.asarray([[0.0, 0.0, 4.0]]))
    assert float(np.dot(direction, normal)) > 0.995
    assert candidate.normal_lift_angstrom >= 0.0
    assert candidate.atoms.positions[:len(atoms)] == pytest.approx(atoms.positions)


def test_docking_repels_mild_radius_overlap_and_returns_safe_contact():
    pytest.importorskip("ase")
    support = {
        "species": ["C"],
        "arrays": {"atom_id": ["s0"]},
    }
    cluster = {
        "species": ["C"],
        "arrays": {"atom_id": ["c0"]},
    }
    support_positions = np.asarray([[0.0, 0.0, 0.0]])
    initial = np.asarray([[0.5, 0.0, 0.0]])
    adjusted, translation = _repair_mild_covalent_contacts(
        support, cluster, support_positions, initial, None, 0.65
    )
    passes, violations = _pair_constraints_pass(
        support, cluster, support_positions, adjusted, [], None, 0.65
    )
    assert translation > 0.0
    assert translation <= 0.6
    assert passes
    assert not violations
    assert np.linalg.norm(adjusted[0] - support_positions[0]) >= 0.65 * 1.52 - 1.0e-8


def test_coordination_builder_repels_ligand_clashes_without_moving_metal_donor_core():
    pytest.importorskip("ase")
    provenance = [
        {"output_atom_id": "M:m0", "placement_id": "M", "role": "metal", "element": "Cu"},
        {"output_atom_id": "L1:n0", "placement_id": "L1", "role": "ligand", "element": "N"},
        {"output_atom_id": "L1:c0", "placement_id": "L1", "role": "ligand", "element": "C"},
        {"output_atom_id": "L2:o0", "placement_id": "L2", "role": "ligand", "element": "O"},
        {"output_atom_id": "L2:c0", "placement_id": "L2", "role": "ligand", "element": "C"},
    ]
    edges = [
        {"metal_placement_id": "M", "metal_atom_id": "m0", "ligand_placement_id": "L1", "ligand_atom_id": "n0"},
        {"metal_placement_id": "M", "metal_atom_id": "m0", "ligand_placement_id": "L2", "ligand_atom_id": "o0"},
    ]
    positions = np.asarray([
        [0.0, 0.0, 0.0],
        [2.0, 0.0, 0.0],
        [2.0, 1.2, 0.0],
        [0.0, 2.0, 0.0],
        [2.3, 1.45, 0.1],
    ])
    before = positions.copy()
    initial = _placement_clash_pairs(positions, provenance, edges)
    repaired, report = _repair_placement_clashes(positions, provenance, edges)
    assert initial
    assert report["status"] == "PASS"
    assert not _placement_clash_pairs(repaired, provenance, edges)
    assert repaired[0] == pytest.approx(before[0])
    assert repaired[1] == pytest.approx(before[1])
    assert repaired[3] == pytest.approx(before[3])
    geometry = _coordination_geometry_report(repaired, provenance, edges)
    assert geometry["status"] == "PASS"
    assert all(row["status"] == "PASS" for row in geometry["metal_donor_bonds"])
    assert all(row["status"] == "PASS" for row in geometry["coordination_angles"])
