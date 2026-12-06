from __future__ import annotations

from copy import deepcopy
import sys

import numpy as np
import pytest

from pipeline_contracts.model_plugins.structure.controlled_docking import (
    ControlledDockingError,
    OptionalCalculatorUnavailable,
    dock_finite_cluster_on_support,
    pre_relax_and_filter_candidates,
    _ase_relax,
)
from pipeline_contracts.model_plugins.structure.operation_policy import load_operation_descriptor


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
        "positions_angstrom": [[0.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        "arrays": {
            "atom_id": ["c0", "c1"],
            "fragment_id": ["cluster-fragment", "cluster-fragment"],
            "source_tag": ["adsorbate"] * 2,
        },
    }


def _topology():
    return {
        "scope": {"role": ["support", "cluster"]},
        "bonds": [
            {"atom1_id": "s0", "atom2_id": "s1", "distance_range_angstrom": [0.9, 1.1]},
            {"atom1_id": "s0", "atom2_id": "s2", "distance_range_angstrom": [0.9, 1.1]},
            {"atom1_id": "c0", "atom2_id": "c1", "distance_range_angstrom": [0.95, 1.05]},
        ],
        "new_bond_cutoffs_angstrom": {"X-Y": 0.75},
    }


class MockCalculator:
    """Tiny calculator double used without ASE, MACE, or pretrained weights."""

    def __init__(self, energy_ev: float = -1.0):
        self.energy_ev = energy_ev
        self.calls = 0

    def get_potential_energy(self, structure=None):
        self.calls += 1
        return self.energy_ev



def _mock_relaxer(structure, *, calculator, fmax, max_steps):
    assert isinstance(calculator, MockCalculator)
    assert fmax == pytest.approx(0.05)
    assert max_steps == 40
    calculator.get_potential_energy(structure)
    updated = deepcopy(structure)
    updated["positions_angstrom"] = (np.asarray(updated["positions_angstrom"]) + [0.01, 0.0, 0.0]).tolist()
    return updated, {
        "energy_ev": calculator.energy_ev,
        "max_force_ev_per_angstrom": 0.01,
        "converged": True,
        "optimizer": "mock-relaxer",
    }


def test_dock_generates_diverse_candidates_and_preserves_fragment_role_arrays():
    result = dock_finite_cluster_on_support(
        _support(),
        _cluster(),
        4,
        distance_range_angstrom=[4.0, 5.0],
        forbidden_pair_min_distance=[
            {"group_a": "role:support", "group_b": "role:cluster", "min_angstrom": 0.9}
        ],
        random_seed=19,
    )

    assert result["status"] == "CANDIDATES_READY_FOR_REVIEW"
    assert result["candidate_count"] == 4
    fingerprints = set()
    for candidate in result["candidates"]:
        structure = candidate["structure"]
        assert structure["arrays"]["fragment_id"] == [
            "support-fragment", "support-fragment", "support-fragment",
            "cluster-fragment", "cluster-fragment",
        ]
        assert structure["arrays"]["role"] == ["support"] * 3 + ["cluster"] * 2
        assert structure["arrays"]["atom_id"] == ["s0", "s1", "s2", "c0", "c1"]
        assert structure["arrays"]["source_tag"] == ["surface"] * 3 + ["adsorbate"] * 2
        fingerprints.add(tuple(np.round(np.asarray(structure["positions_angstrom"])[3:].ravel(), 3)))
    assert len(fingerprints) == 4


def test_dock_applies_generic_group_pair_distance_exclusion():
    result = dock_finite_cluster_on_support(
        _support(), _cluster(), 1,
        distance_range_angstrom=[1.0, 1.1],
        forbidden_pair_min_distance=[
            {"group_a": "role:support", "group_b": "role:cluster", "min_angstrom": 2.0}
        ],
        max_attempts_per_candidate=3,
        minimum_interfragment_distance_angstrom=None,
    )
    assert result["status"] == "NO_VALID_CANDIDATES"
    assert result["candidate_count"] == 0
    assert result["rejected_constraint_attempts"] == result["attempt_count"]


def test_relaxation_uses_mock_calculator_and_keeps_topology_when_preserved():
    docked = dock_finite_cluster_on_support(
        _support(), _cluster(), 3,
        distance_range_angstrom=[4.0, 5.0], random_seed=7,
    )
    calculator = MockCalculator(-5.0)
    result = pre_relax_and_filter_candidates(
        docked,
        topology=_topology(),
        calculator=calculator,
        fmax=0.05,
        max_steps=40,
        n_keep=2,
        relaxer=_mock_relaxer,
    )

    assert result["status"] == "CANDIDATES_FILTERED_REVIEW_ONLY"
    assert result["relaxation_performed"] is True
    assert result["selected_candidate_count"] == 2
    assert calculator.calls == 3
    assert all(item["topology_preserved"] for item in result["selected_candidates"])
    assert result["selection_invariants"]["energy_used_for_selection"] is False
    assert result["selection_invariants"]["energy_sorting"] == "PROHIBITED"
    assert result["parameters"]["optimizer_name"] == "BFGS"
    assert result["parameters"]["maxstep_angstrom"] == pytest.approx(0.05)


def test_new_bond_formation_blocks_candidate_and_marks_topology_false():
    docked = dock_finite_cluster_on_support(
        _support(), _cluster(), 1,
        distance_range_angstrom=[4.0, 4.2], random_seed=11,
    )
    first = deepcopy(docked["candidates"][0])
    second = deepcopy(docked["candidates"][0])
    first["candidate_id"] = "bond-forming"
    second["candidate_id"] = "topology-preserved"
    candidate_set = {**docked, "candidates": [first, second]}
    relaxer_calls = 0

    def bond_forming_relaxer(structure, *, calculator, fmax, max_steps):
        nonlocal relaxer_calls
        relaxer_calls += 1
        updated = deepcopy(structure)
        if relaxer_calls == 1:
            positions = np.asarray(updated["positions_angstrom"], dtype=float)
            # Move the entire cluster rigidly next to one support atom, retaining the cluster's internal geometry.
            cluster_center = positions[3:].mean(axis=0)
            target = positions[0] + np.asarray([0.2, 0.0, 0.0])
            positions[3:] += target - cluster_center
            updated["positions_angstrom"] = positions.tolist()
        return updated, {"energy_ev": -10.0, "max_force_ev_per_angstrom": 0.01, "converged": True}

    result = pre_relax_and_filter_candidates(
        candidate_set,
        topology=_topology(),
        calculator=MockCalculator(),
        fmax=0.05,
        max_steps=10,
        relaxer=bond_forming_relaxer,
        min_interatomic_distance_angstrom=0.01,
    )

    assert result["selected_candidate_count"] == 1
    assert result["status"] == "CANDIDATES_FILTERED_REVIEW_ONLY"
    rejected = next(item for item in result["topology_rejected_candidates"] if item["candidate_id"] == "bond-forming")
    assert rejected["topology_preserved"] is False
    assert rejected["topology_report"]["unexpected_bonds"]


def test_fmax_is_a_real_gate_not_only_a_report_field():
    docked = dock_finite_cluster_on_support(
        _support(), _cluster(), 1,
        distance_range_angstrom=[4.0, 5.0], random_seed=9,
    )
    first = deepcopy(docked["candidates"][0])
    second = deepcopy(docked["candidates"][0])
    first["candidate_id"] = "force-gate-failed"
    second["candidate_id"] = "force-gate-passed"
    candidate_set = {**docked, "candidates": [first, second]}
    relaxer_calls = 0

    def unconverged_relaxer(structure, *, calculator, fmax, max_steps):
        nonlocal relaxer_calls
        relaxer_calls += 1
        if relaxer_calls == 1:
            return structure, {"energy_ev": -99.0, "max_force_ev_per_angstrom": 0.2, "converged": False}
        return structure, {"energy_ev": -1.0, "max_force_ev_per_angstrom": 0.01, "converged": True}

    result = pre_relax_and_filter_candidates(
        candidate_set, topology=_topology(), calculator=MockCalculator(),
        fmax=0.05, max_steps=10, relaxer=unconverged_relaxer,
    )
    assert result["selected_candidate_count"] == 1
    rejected = next(item for item in result["topology_rejected_candidates"] if item["candidate_id"] == "force-gate-failed")
    assert rejected["status"] == "REJECTED_FORCE_GATE"


def test_structural_diversity_does_not_use_energy_to_drop_distinct_geometry():
    base = {
        "species": ["X", "X", "Y", "Y"],
        "positions_angstrom": [[0, 0, 0], [1, 0, 0], [4, 0, 0], [4, 1.0, 0]],
        "arrays": {
            "atom_id": ["s0", "s1", "c0", "c1"],
            "fragment_id": ["support-fragment", "support-fragment", "cluster-fragment", "cluster-fragment"],
            "role": ["support", "support", "cluster", "cluster"],
        },
    }
    near_duplicate = deepcopy(base)
    near_duplicate["positions_angstrom"][3][1] += 0.01
    distinct = deepcopy(base)
    distinct["positions_angstrom"][2:] = [[4, 2.0, 0], [4, 3.0, 0]]
    candidate_set = {
        "candidates": [
            {"candidate_id": "first", "structure": base, "energy_ev": 50.0},
            {"candidate_id": "best-energy", "structure": near_duplicate, "energy_ev": -999.0},
            {"candidate_id": "distinct", "structure": distinct, "energy_ev": 999.0},
        ]
    }
    result = pre_relax_and_filter_candidates(
        candidate_set,
        topology={
            "bonds": [
                {"atom1_id": "s0", "atom2_id": "s1", "distance_range_angstrom": [0.9, 1.1]},
                {"atom1_id": "c0", "atom2_id": "c1", "distance_range_angstrom": [0.95, 1.05]},
            ],
            "new_bond_cutoffs_angstrom": {"X-Y": 0.5},
        },
        n_keep=2,
        rmsd_threshold_angstrom=0.1,
    )
    selected_ids = [item["candidate_id"] for item in result["selected_candidates"]]
    assert selected_ids == ["first", "distinct"]
    assert result["selection_invariants"]["energy_used_for_selection"] is False


def test_mace_is_a_lazy_optional_dependency(monkeypatch):
    monkeypatch.setitem(sys.modules, "mace", None)
    docked = dock_finite_cluster_on_support(_support(), _cluster(), 1, distance_range_angstrom=[4.0, 5.0])
    with pytest.raises(OptionalCalculatorUnavailable, match="optional package 'mace-torch'"):
        pre_relax_and_filter_candidates(
            docked, topology=_topology(), calculator_name="mace_mp", n_keep=1,
        )


def test_energy_policy_is_rejected_instead_of_silently_sorting():
    with pytest.raises(ControlledDockingError, match="energy ranking is not supported"):
        pre_relax_and_filter_candidates(
            {"candidates": []}, topology=_topology(), selection_policy="lowest_energy",
        )


def test_registered_operation_descriptors_expose_generic_interfaces():
    dock = load_operation_descriptor("dock_finite_cluster_on_support")
    relax = load_operation_descriptor("pre_relax_and_filter_candidates")
    assert {item["input_name"] for item in dock["input_contract"]} >= {
        "support_structure", "cluster_structure", "n_candidates", "distance_range_angstrom",
        "forbidden_pair_min_distance", "minimum_interfragment_distance_angstrom",
    }
    assert dock["default_parameters"]["minimum_interfragment_distance_angstrom"]["value"] == pytest.approx(0.8)
    assert {item["input_name"] for item in relax["input_contract"]} >= {
        "candidate_set", "fmax", "selection_policy", "topology",
        "optimizer_name", "maxstep_angstrom", "min_interatomic_distance_angstrom"
    }
    assert {
        key: value["value"] for key, value in relax["default_parameters"].items()
    } == {
        "optimizer_name": "BFGS",
        "maxstep_angstrom": 0.05,
        "min_interatomic_distance_angstrom": 0.75,
    }



def test_structure_capability_schema_accepts_bfgs_and_generic_steric_parameters():
    from pipeline_contracts.model_plugins.structure.structure_plugin_registry import (
        STRUCTURE_PLUGIN_REGISTRY,
    )

    accepted = STRUCTURE_PLUGIN_REGISTRY.resolve_capability(
        "structure.candidate.topology_guarded_relaxation",
        parameters={
            "fmax": 0.05,
            "selection_policy": "structural_diversity",
            "optimizer_name": "BFGS",
            "maxstep_angstrom": 0.05,
            "min_interatomic_distance_angstrom": 0.75,
        },
        platform="win32",
    )
    assert accepted["capability_id"] == "structure.candidate.topology_guarded_relaxation"

    with pytest.raises(ValueError, match="invalid parameters"):
        STRUCTURE_PLUGIN_REGISTRY.resolve_capability(
            "structure.candidate.topology_guarded_relaxation",
            parameters={
                "fmax": 0.05,
                "selection_policy": "structural_diversity",
                "optimizer_name": "BFGS",
                "maxstep_angstrom": 0.0,
                "min_interatomic_distance_angstrom": 0.75,
            },
            platform="win32",
        )


def test_pre_relax_steric_preflight_intercepts_overlapping_pair_before_calculator_factory():
    structure = {
        "species": ["Cu", "O"],
        "positions_angstrom": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.4828]],
        "arrays": {"atom_id": ["cu-0", "o-36"], "fragment_id": ["metal", "ligand"]},
    }
    calls = []

    def calculator_factory():
        calls.append("created")
        return MockCalculator()

    with pytest.raises(ControlledDockingError, match=r"cu-0/o-36.*0.482800"):
        pre_relax_and_filter_candidates(
            {"candidates": [{"candidate_id": "overlap", "structure": structure}]},
            topology={"bonds": [], "new_bond_cutoffs_angstrom": {"default": 1.5}},
            calculator_factory=calculator_factory,
        )

    assert calls == []


@pytest.mark.parametrize("optimizer_name", ["BFGS", "LBFGS", "FIRE"])
def test_ase_optimizer_receives_conservative_maxstep(monkeypatch, optimizer_name):
    pytest.importorskip("ase")
    from ase.calculators.calculator import Calculator, all_changes
    import ase.optimize

    captured = []

    class ZeroForceCalculator(Calculator):
        implemented_properties = ["energy", "forces"]

        def calculate(self, atoms=None, properties=("energy",), system_changes=all_changes):
            super().calculate(atoms, properties, system_changes)
            self.results = {"energy": 0.0, "forces": np.zeros((len(atoms), 3))}

    class CapturingOptimizer:
        def __init__(self, atoms, *, logfile=None, maxstep=None):
            captured.append(maxstep)
            self.atoms = atoms

        def run(self, *, fmax, steps):
            return True

    for name in ("BFGS", "LBFGS", "FIRE"):
        monkeypatch.setattr(ase.optimize, name, CapturingOptimizer)

    structure = {"species": ["Cu"], "positions_angstrom": [[0.0, 0.0, 0.0]]}
    _ase_relax(
        structure, ZeroForceCalculator(), 0.05, 2,
        optimizer_name=optimizer_name, maxstep_angstrom=0.05,
    )
    assert captured == [pytest.approx(0.05)]
