from __future__ import annotations

import numpy as np
import pytest
from ase import Atoms

from pipeline_contracts.model_plugins.structure.core import ase_structure_mapping
from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY


def _support():
    return {
        "species": ["X", "X", "X"],
        "positions_angstrom": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        "arrays": {
            "atom_id": ["s0", "s1", "s2"],
            "fragment_id": ["support-fragment"] * 3,
            "source_tag": ["surface"] * 3,
        },
        "cell_angstrom": [[12.0, 0.0, 0.0], [0.0, 12.0, 0.0], [0.0, 0.0, 12.0]],
        "periodic_boundary_conditions": [False, False, False],
    }


def _cluster():
    return {
        "species": ["Y", "Y"],
        "positions_angstrom": [[0.0, 0.0, 0.0], [0.0, 0.5, 0.0]],
        "arrays": {
            "atom_id": ["c0", "c1"],
            "fragment_id": ["cluster-fragment", "cluster-fragment"],
            "source_tag": ["cluster"] * 2,
        },
    }


def _topology():
    return {
        "scope": {"role": ["support", "cluster"]},
        "bonds": [
            {"atom1_id": "s0", "atom2_id": "s1", "distance_range_angstrom": [0.9, 1.1]},
            {"atom1_id": "s0", "atom2_id": "s2", "distance_range_angstrom": [0.9, 1.1]},
            {"atom1_id": "c0", "atom2_id": "c1", "distance_range_angstrom": [0.45, 0.55]},
        ],
        "new_bond_cutoffs_angstrom": {"X-Y": 0.75},
    }


class _MockCalculator:
    def get_potential_energy(self, structure=None):
        return -1.0


def _mock_relaxer(structure, *, calculator, fmax, max_steps):
    assert calculator is not None
    assert fmax == pytest.approx(0.05)
    assert max_steps == 40
    updated = dict(structure)
    updated["positions_angstrom"] = (
        np.asarray(updated["positions_angstrom"], dtype=float) + [0.01, 0.0, 0.0]
    ).tolist()
    return updated, {
        "energy_ev": -1.0,
        "max_force_ev_per_angstrom": 0.01,
        "converged": True,
        "optimizer": "test-mock-relaxer",
    }


def _supported_cluster() -> Atoms:
    support_xy = [(x, y, 0.0) for x in (-4.0, 0.0, 4.0) for y in (-4.0, 0.0, 4.0)]
    cluster = [
        (0.0, 0.0, 1.8),
        (2.4, 0.0, 3.0),
        (-2.4, 0.0, 3.0),
        (0.0, 0.0, 4.8),
    ]
    atoms = Atoms(
        symbols=["C"] * (len(support_xy) + len(cluster)),
        positions=support_xy + cluster,
        cell=[30.0, 30.0, 30.0],
        pbc=False,
    )
    atoms.set_array("role", np.asarray(["support"] * 9 + ["cluster"] * 4, dtype="U16"))
    atoms.set_array("fragment_id", np.asarray(["support"] * 9 + ["cu13_cluster"] * 4, dtype="U16"))
    atoms.set_array("atom_id", np.asarray([f"atom-{i}" for i in range(len(atoms))], dtype="U16"))
    return atoms


def test_registry_invokes_rigid_docking_then_mock_mace_relaxation():
    docked = MODEL_PLUGIN_REGISTRY.invoke(
        "dock_finite_cluster_on_support",
        {
            "support_structure": _support(),
            "cluster_structure": _cluster(),
            "n_candidates": 2,
            "distance_range_angstrom": [2.5, 4.5],
            "random_seed": 20261205,
            "max_attempts_per_candidate": 1000,
        },
    )
    assert docked["candidate_count"] == 2

    relaxed = MODEL_PLUGIN_REGISTRY.invoke(
        "pre_relax_and_filter_candidates",
        {
            "candidate_set": docked,
            "topology": _topology(),
            "calculator": _MockCalculator(),
            "relaxer": _mock_relaxer,
            "fmax": 0.05,
            "max_steps": 40,
            "n_keep": 2,
            "selection_policy": "structural_diversity",
            "topology_failure_policy": "reject",
        },
    )
    assert relaxed["relaxation_performed"] is True
    assert relaxed["selected_candidate_count"] >= 1
    assert all(item["topology_preserved"] for item in relaxed["selected_candidates"])
    assert all(item["max_force_ev_per_angstrom"] <= 0.05 for item in relaxed["selected_candidates"])


def test_registry_invokes_site_adsorption_derivation_fixed_grid_and_hessian_mask():
    parent = _supported_cluster()
    adsorbed = MODEL_PLUGIN_REGISTRY.invoke(
        "adsorb_on_supported_cluster",
        {
            "structure": ase_structure_mapping(parent),
            "adsorbate_template": {
                "symbols": ["C", "H"],
                "positions_angstrom": [[0.0, 0.0, 0.0], [0.0, 0.0, 1.0]],
                "anchor_index": 0,
                "orientation_vector": [0.0, 0.0, 1.0],
            },
            "required_site_classes": ["top", "edge"],
            "max_candidates": 2,
            "bond_length_angstrom": 1.8,
        },
    )
    assert len(adsorbed["candidates"]) == 2
    assert {item["site_class"] for item in adsorbed["candidates"]} == {"top", "edge"}

    structure = adsorbed["candidates"][0]["structure"]
    arrays = structure["arrays"]
    arrays["fragment_id"][-2:] = ["adsorbate", "adsorbate"]
    adsorbate_indices = [
        index for index, role in enumerate(arrays["role"]) if role == "adsorbate"
    ]
    derived = MODEL_PLUGIN_REGISTRY.invoke(
        "derive_adsorbate_variant",
        {
            "optimized_structure": structure,
            "adsorbate_indices": adsorbate_indices,
            "target_atom": adsorbate_indices[0],
            "functional_group": {
                "symbols": ["H"],
                "positions_angstrom": [[0.0, 0.0, 0.0]],
                "anchor_index": 0,
                "orientation_vector": [0.0, 0.0, 1.0],
            },
            "bond_length_angstrom": 1.09,
            "bond_angle_degrees": 120.0,
        },
    )
    assert derived["status"] == "DERIVED_VARIANT_READY"

    final_structure = derived["structure"]
    final_arrays = final_structure["arrays"]
    final_arrays["fragment_id"][-1] = "adsorbate"
    # The generic 30/34 Å cell selector requires an already-positioned
    # source geometry; preserve relative geometry while moving this fixture
    # into the non-periodic cell before invoking the slicer.
    final_structure["positions_angstrom"] = [
        [coordinate + 15.0 for coordinate in position]
        for position in final_structure["positions_angstrom"]
    ]
    fragments = MODEL_PLUGIN_REGISTRY.invoke(
        "slice_fragments_fixed_grid",
        {
            "structure": final_structure,
            "group_by": "fragment_id",
            "grid_parameters": {"cutoff_ry": 500.0, "relative_cutoff_ry": 60.0},
            "include_groups": ["support", "cu13_cluster", "adsorbate"],
            "cell_angstrom": [30.0, 30.0, 30.0],
        },
    )
    assert set(fragments["fragments"]) == {"support", "cu13_cluster", "adsorbate"}
    assert all(
        fragment["cp2k_input_contract"]["center_coordinates"] is False
        for fragment in fragments["fragments"].values()
    )
    assert len({
        fragment["cp2k_input_contract"]["grid_lock_sha256"]
        for fragment in fragments["fragments"].values()
    }) == 1
    assert all(
        fragment["cp2k_input_contract"]["cell_angstrom"] == [
            [30.0, 0.0, 0.0], [0.0, 30.0, 0.0], [0.0, 0.0, 30.0]
        ]
        for fragment in fragments["fragments"].values()
    )

    # The alternate declared cell can be selected without moving any atoms.
    fragments_34 = MODEL_PLUGIN_REGISTRY.invoke(
        "slice_fragments_fixed_grid",
        {
            "structure": final_structure,
            "group_by": "fragment_id",
            "grid_parameters": {"cutoff_ry": 500.0, "relative_cutoff_ry": 60.0},
            "include_groups": ["support", "cu13_cluster", "adsorbate"],
            "cell_angstrom": [34.0, 34.0, 34.0],
        },
    )
    for fragment_id, fragment in fragments_34["fragments"].items():
        assert fragment["cp2k_input_contract"]["cell_angstrom"] == [
            [34.0, 0.0, 0.0], [0.0, 34.0, 0.0], [0.0, 0.0, 34.0]
        ]
        expected_indices = fragment["source_indices"]
        assert fragment["structure"]["positions_angstrom"] == [
            final_structure["positions_angstrom"][index] for index in expected_indices
        ]

    mask = MODEL_PLUGIN_REGISTRY.invoke(
        "export_sub_hessian_mask",
        {"structure": final_structure, "adsorbate_role": "adsorbate"},
    )
    assert mask["status"] == "SUB_HESSIAN_MASK_EXPORTED"
    assert mask["variable_atom_indices"]
