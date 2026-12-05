"""Tests for the declarative CP2K physics and comparability contracts."""
import json
from pathlib import Path

import pytest

from pipeline_contracts.cp2k_comparability import (
    ComparisonGroupContract,
    check_group_comparability,
    classify_cp2k_system,
    load_cp2k_physics_rules,
    resolve_comparison_group_policy,
)

ROOT = Path(__file__).resolve().parents[1]


def _base_target(target_id, role, system_type, elements, *, box=(20.0, 20.0, 20.0), diameter=5.0):
    elements = list(elements)
    return {
        "target_id": target_id,
        "role": role,
        "system_type": system_type,
        "elements": elements,
        "xc": {"functional": "PBE"},
        "dispersion": {"model": "D3(BJ)"},
        "basis": {"by_element": {element: f"DZVP-{element}" for element in elements}},
        "potential": {"by_element": {element: f"GTH-PBE-{element}" for element in elements}},
        "numerics": {
            "cutoff_ry": 600,
            "rel_cutoff_ry": 60,
            "ngrids": 5,
            "eps_default": 1.0e-12,
        },
        "scf": {
            "method": "DIAGONALIZATION",
            "eps_scf": 1.0e-7,
            "smearing": {
                "enabled": True,
                "method": "FERMI_DIRAC",
                "temperature_k": 300.0,
            },
        },
        "electronic_state": {"spin_treatment": "UKS"},
        "energy": {"quantity": "ELECTRONIC_TOTAL_ENERGY"},
        "electrostatics": {
            "periodic": "NONE",
            "psolver": "MT",
            "dipole_correction": "OFF",
        },
        "kpoints": {"mesh": [1, 1, 1]},
        "cell": {
            "box_lengths_angstrom": list(box),
            "effective_diameter_angstrom": diameter,
            "vacuum_margin_angstrom": 6.0,
        },
        "resources": {"mpi_ranks": 16, "nodes": 1, "memory_per_rank_mb": 4000},
    }


def _adsorption_targets():
    substrate = _base_target(
        "Cu13", "substrate", "isolated_cluster_metal", ["Cu"], box=(22, 22, 22), diameter=7.0
    )
    gas = _base_target(
        "H2CCO", "gas_adsorbate", "isolated_molecule_closed_shell", ["H", "C", "O"],
        box=(16, 16, 16), diameter=4.0,
    )
    complex_target = _base_target(
        "Cu13-H2CCO", "adsorbed_complex", "isolated_cluster_metal", ["Cu", "H", "C", "O"],
        box=(24, 24, 24), diameter=8.0,
    )
    return [substrate, gas, complex_target]


def _complete_pathway_targets(path_method="CI-NEB"):
    targets = [
        _base_target("IS", "IS", "periodic_slab_metal", ["Cu"]),
        _base_target("FS", "FS", "periodic_slab_metal", ["Cu"]),
        _base_target("path", path_method, "periodic_slab_metal", ["Cu"]),
        _base_target("TS", "TS", "periodic_slab_metal", ["Cu"]),
    ]
    for target in targets:
        target["electrostatics"] = {
            "periodic": "XY", "psolver": "MT", "dipole_correction": "Z_DIPOLE"
        }
        target["geometry"] = {"periodic_supercell_angstrom": [[12, 0, 0], [0, 12, 0], [0, 0, 24]]}
        target["transition_state"] = {
            "path_method": path_method,
            "path_parameters": (
                {"image_count": 7, "spring_constant": 0.05, "endpoint_constraints": "same-relaxed-endpoints"}
                if path_method == "CI-NEB" else {"dimer_separation_angstrom": 0.01, "rotation_tolerance": 1.0e-3}
            ),
        }
        if path_method == "CI-NEB":
            target["transition_state"].update({
                "image_count": 7,
                "spring_constant": 0.05,
                "endpoint_constraints": "same-relaxed-endpoints",
            })
    return targets


def test_rules_json_is_valid_and_exposes_five_group_templates():
    data = load_cp2k_physics_rules()
    json.loads((ROOT / "pipeline_contracts/scientific_planning/dft_profiles/cp2k_physics_hpc_rules.json").read_text(encoding="utf-8"))
    assert data["ruleset_id"] == "cp2k-physics-hpc-and-energy-comparability"
    assert set(data["comparison_groups"]) == {
        "adsorption_cycle",
        "transition_state_pathway",
        "implicit_solvation",
        "thermochemistry_vib",
        "standalone_single_target",
    }


def test_classifies_closed_shell_open_shell_cluster_slab_and_bulk_insulator():
    closed = classify_cp2k_system({
        "system_kind": "molecule", "periodic": False, "elements": ["C", "H", "O"],
        "atom_count": 5, "multiplicity": 1,
    })
    open_shell = classify_cp2k_system({
        "system_kind": "molecule", "periodic": False, "elements": ["O"],
        "atom_count": 1, "multiplicity": 3,
    })
    cluster = classify_cp2k_system({
        "system_kind": "finite_cluster", "periodic": False, "elements": ["Cu"],
        "atom_count": 13, "is_metal": True,
    })
    slab = classify_cp2k_system({
        "system_kind": "slab", "periodic": "XY", "dimensionality": "2D", "is_metal": True,
    })
    bulk = classify_cp2k_system({
        "system_kind": "bulk", "periodic": "XYZ", "is_metal": False, "elements": ["Si"],
    })

    assert closed["system_type"] == "isolated_molecule_closed_shell"
    assert closed["scf"]["method"] == "OT"
    assert open_shell["system_type"] == "isolated_molecule_open_shell"
    assert open_shell["scf"]["spin_treatment"].startswith("UKS")
    assert cluster["system_type"] == "isolated_cluster_metal"
    assert cluster["scf"]["method"] == "DIAGONALIZATION"
    assert cluster["scf"]["smearing"]["enabled"] is True
    assert slab["system_type"] == "periodic_slab_metal"
    assert bulk["system_type"] == "periodic_bulk_insulator"



def test_metal_bearing_finite_target_is_not_guessed_to_be_a_cluster_without_geometry_evidence():
    result = classify_cp2k_system({"elements": ["Cu"], "atom_count": 1, "is_metal": True})
    assert result["status"] == "UNRESOLVED"
    molecule = classify_cp2k_system({
        "system_kind": "molecule", "elements": ["Cu", "C"], "atom_count": 7,
        "is_metal": True,
    })
    assert molecule["status"] == "UNRESOLVED"

def test_unknown_classification_fails_closed_instead_of_guessing():
    result = classify_cp2k_system({"name": "not enough scientific metadata"})
    composition_only = classify_cp2k_system({"elements": ["C", "H", "O"], "atom_count": 5})
    assert result["status"] == "UNRESOLVED"
    assert result["system_type"] == "unknown"
    assert composition_only["status"] == "UNRESOLVED"
    assert composition_only["system_type"] == "unknown"


def test_adsorption_cycle_Cu13_H2CCO_defaults_to_one_metal_safe_group_scf_policy():
    targets = _adsorption_targets()
    contract = resolve_comparison_group_policy("adsorption_cycle", targets, group_id="Cu13-H2CCO")
    assert isinstance(contract, ComparisonGroupContract)
    assert contract.scf_policy["resolved_group_default"] == "DIAGONALIZATION_WITH_UNIFORM_SMEAR"
    assert contract.scf_policy["uniform_method"] == "DIAGONALIZATION"
    report = check_group_comparability(contract, targets)
    assert report["status"] == "PASS", report
    assert report["target_roles"]["H2CCO"] == "gas_adsorbate"
    assert "resources.mpi_ranks" in report["target_adaptive_fields"]



def test_energy_quantity_is_a_required_group_locked_convention():
    targets = _adsorption_targets()
    targets[2]["energy"]["quantity"] = "FREE_ENERGY"
    contract = resolve_comparison_group_policy("adsorption_cycle", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["field"] == "energy.quantity" for item in report["conflicts"])

def test_adsorption_cycle_allows_closed_shell_gas_molecule_ot_without_smearing():
    targets = _adsorption_targets()
    gas = targets[1]
    gas["atom_count"] = 5
    gas["multiplicity"] = 1
    gas["electrostatics"]["periodic"] = "NONE"
    gas["scf"]["method"] = "OT"
    gas["scf"]["smearing"] = {"enabled": False, "method": "NONE", "temperature_k": 0.0}
    contract = resolve_comparison_group_policy("adsorption_cycle", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "PASS", report["conflicts"]
    assert any(
        item["code"] == "VARIATIONAL_EQUIVALENT_CLOSED_SHELL_OT"
        and "H2CCO" in item["target_ids"]
        for item in report["warnings"]
    )
    assert report["target_roles"]["H2CCO"] == "gas_adsorbate"


def test_strict_diagonalization_disables_molecular_ot_exception():
    targets = _adsorption_targets()
    targets[1]["atom_count"] = 5
    targets[1]["multiplicity"] = 1
    targets[1]["electrostatics"]["periodic"] = "NONE"
    targets[1]["strict_diagonalization"] = True
    targets[1]["scf"]["method"] = "DIAGONALIZATION"
    targets[1]["scf"]["smearing"] = {
        "enabled": True, "method": "FERMI_DIRAC", "temperature_k": 300.0,
    }
    contract = resolve_comparison_group_policy("adsorption_cycle", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "PASS", report
    assert not any(
        "H2CCO" in item.get("target_ids", [])
        for item in report["warnings"]
        if item.get("code") == "VARIATIONAL_EQUIVALENT_CLOSED_SHELL_OT"
    )


def test_controlled_OT_acceleration_requires_single_point_equivalence_receipt():
    targets = _adsorption_targets()
    for target in targets:
        target["scf"]["method"] = "OT"
        target["scf"]["controlled_ot_acceleration"] = True
    contract = resolve_comparison_group_policy("adsorption_cycle", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "PASS", report
    assert any(item["code"] == "SINGLE_POINT_ENERGY_EQUIVALENCE" for item in report["validation_requirements"])


def test_basis_and_pseudopotential_are_locked_per_shared_element_not_per_entire_composition():
    targets = _adsorption_targets()
    targets[1]["basis"]["by_element"]["C"] = "TZVP-C"
    contract = resolve_comparison_group_policy("adsorption_cycle", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["field"] == "basis.by_element" for item in report["conflicts"])
    assert "potential.by_element" in contract.group_locked_fields



def test_pseudopotential_is_locked_for_each_shared_element():
    targets = _adsorption_targets()
    targets[2]["potential"]["by_element"]["Cu"] = "GTH-PBE-q17"
    contract = resolve_comparison_group_policy("adsorption_cycle", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["field"] == "potential.by_element" for item in report["conflicts"])

def test_target_adaptive_resources_and_compact_box_lengths_may_differ_when_converged():
    targets = _adsorption_targets()
    targets[0]["resources"]["mpi_ranks"] = 96
    targets[1]["resources"]["nodes"] = 2
    targets[1]["cell"]["box_lengths_angstrom"] = [15, 16, 17]
    targets[1]["cell"]["effective_diameter_angstrom"] = 4.0
    contract = resolve_comparison_group_policy("adsorption_cycle", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "PASS", report


def test_MT_box_below_density_extent_bound_is_a_scientific_tradeoff_conflict():
    targets = _adsorption_targets()
    targets[1]["cell"]["box_lengths_angstrom"] = [13, 13, 13]
    targets[1]["cell"]["effective_diameter_angstrom"] = 5.0
    contract = resolve_comparison_group_policy("adsorption_cycle", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "SCIENTIFIC_TRADEOFF_CONFLICT"
    assert any(item["kind"] == "VACUUM_BOX_BELOW_DENSITY_BOUND" for item in report["scientific_tradeoffs"])


def test_transition_state_pathway_requires_IS_FS_and_one_CINEB_or_DIMER_path():
    targets = _complete_pathway_targets()
    contract = resolve_comparison_group_policy("transition_state_pathway", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "PASS", report
    assert report["target_roles"]["IS"] == "initial_state"
    assert report["target_roles"]["FS"] == "final_state"
    assert report["target_roles"]["path"] == "path_method"


@pytest.mark.parametrize("path_method", ["CI-NEB", "DIMER"])
def test_transition_state_pathway_locks_kmesh_across_IS_FS_path_and_TS(path_method):
    targets = _complete_pathway_targets(path_method)
    targets[2]["kpoints"]["mesh"] = [5, 5, 1]
    contract = resolve_comparison_group_policy("transition_state_pathway", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["field"] == "kpoints.mesh" for item in report["conflicts"])


def test_transition_state_pathway_locks_periodic_supercell_across_all_states():
    targets = _complete_pathway_targets()
    targets[3]["geometry"]["periodic_supercell_angstrom"][2][2] = 26
    contract = resolve_comparison_group_policy("transition_state_pathway", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["field"] == "geometry.periodic_supercell_lattice_angstrom" for item in report["conflicts"])


def test_transition_state_path_method_cannot_mix_CINEB_and_DIMER_within_one_group():
    targets = _complete_pathway_targets("CI-NEB")
    dimer = _complete_pathway_targets("DIMER")[2]
    dimer["target_id"] = "dimer-replica"
    targets.insert(3, dimer)
    contract = resolve_comparison_group_policy("transition_state_pathway", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["field"] == "transition_state.path_method" for item in report["conflicts"])


@pytest.mark.parametrize("path_method,remove_field", [
    ("CI-NEB", "spring_constant"),
    ("DIMER", "path_parameters"),
])
def test_transition_state_pathway_requires_method_specific_path_controls(path_method, remove_field):
    targets = _complete_pathway_targets(path_method)
    if remove_field == "path_parameters":
        targets[2]["transition_state"].pop("path_parameters")
    else:
        targets[2]["transition_state"].pop(remove_field)
    contract = resolve_comparison_group_policy("transition_state_pathway", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["kind"] == "MISSING_PATH_METHOD_FIELD" for item in report["conflicts"])


def _sccs_target(target_id, role, enabled):
    target = _base_target(target_id, role, "isolated_molecule_closed_shell", ["C", "H", "O"])
    target["sccs"] = {
        "enabled": enabled,
        "relative_permittivity": 78.4,
        "method": "ANDREUSSI",
        "alpha": 0.0,
        "beta": 0.0,
        "gamma": 0.0,
        "delta_rho": 2.0e-5,
        "derivative_method": "FFT",
        "core_fill": False,
        "core_fill_spread": 0.5,
        "eps_sccs": 1.0e-8,
        "eps_scf": 0.5,
        "method_parameters": {},
        "core_fill_kind": {},
    }
    target["energy"] = {
        "quantity": "ELECTRONIC_TOTAL_ENERGY",
        "reference_electronic_method": "PBE-D3(BJ)/GTH-DZVP",
    }
    return target


def test_implicit_solvation_locks_electronic_baseline_and_SCCS_role_parameters():
    gas = _sccs_target("gas", "gas_reference", False)
    liquid_1 = _sccs_target("solvated-a", "solvated_target", True)
    liquid_2 = _sccs_target("solvated-b", "solvated_target", True)
    contract = resolve_comparison_group_policy("implicit_solvation", [gas, liquid_1, liquid_2])
    report = check_group_comparability(contract, [gas, liquid_1, liquid_2])
    assert report["status"] == "PASS", report
    liquid_2["sccs"]["relative_permittivity"] = 80.0
    report = check_group_comparability(contract, [gas, liquid_1, liquid_2])
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["field"] == "sccs.relative_permittivity" for item in report["conflicts"])
    liquid_2["sccs"]["method_parameters"] = {"SAA_ANDREUSSI": {"RHO_MIN": 2.0e-4}}
    report = check_group_comparability(contract, [gas, liquid_1, liquid_2])
    assert any(item["field"] == "sccs.method_parameters" for item in report["conflicts"])


def _vib_target(target_id, role):
    target = _base_target(target_id, role, "isolated_molecule_closed_shell", ["C", "H", "O"])
    target["energy"] = {
        "quantity": "ELECTRONIC_TOTAL_ENERGY",
        "reference_electronic_method": "PBE-D3(BJ)/GTH-DZVP",
        "reference_geometry_policy": "same-optimized-geometry-sha",
    }
    if role in {"vibrational_analysis", "frequency", "frequencies", "hessian"}:
        target["vib"] = {
            "displacement_angstrom": 0.005,
            "frozen_atom_policy": "none-for-isolated-molecule",
        }
        target["thermochemistry"] = {"temperature_k": 298.15, "pressure_pa": 100000.0}
    return target


def test_thermochemistry_vib_locks_DX_temperature_pressure_freeze_policy_and_energy_reference():
    targets = [
        _vib_target("optimized-a", "optimized_structure"),
        _vib_target("optimized-b", "optimized_structure"),
        _vib_target("frequency-a", "vibrational_analysis"),
        _vib_target("frequency-b", "frequency"),
        _vib_target("energy-a", "electronic_reference"),
    ]
    contract = resolve_comparison_group_policy("thermochemistry_vib", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "PASS", report
    targets[3]["vib"]["displacement_angstrom"] = 0.01
    report = check_group_comparability(contract, targets)
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["field"] == "vib.displacement_angstrom" for item in report["conflicts"])


@pytest.mark.parametrize("field,value", [
    ("thermochemistry.temperature_k", 310.0),
    ("thermochemistry.pressure_pa", 101325.0),
    ("vib.frozen_atom_policy", "freeze-substrate-only"),
])
def test_thermochemistry_group_locks_temperature_pressure_and_frozen_atom_policy(field, value):
    targets = [
        _vib_target("optimized", "optimized_structure"),
        _vib_target("frequency-a", "vibrational_analysis"),
        _vib_target("frequency-b", "frequency"),
        _vib_target("reference", "electronic_reference"),
    ]
    top, child = field.split(".")
    targets[2][top][child] = value
    contract = resolve_comparison_group_policy("thermochemistry_vib", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["field"] == field for item in report["conflicts"])


def test_thermochemistry_reference_energy_method_must_match_vibrational_member():
    targets = [
        _vib_target("optimized", "optimized_structure"),
        _vib_target("frequency", "vibrational_analysis"),
        _vib_target("reference", "electronic_reference"),
    ]
    targets[2]["energy"]["reference_electronic_method"] = "different-functional-or-basis"
    contract = resolve_comparison_group_policy("thermochemistry_vib", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["field"] == "energy.reference_electronic_method" for item in report["conflicts"])


def test_standalone_single_target_has_no_cross_task_energy_locking():
    contract = resolve_comparison_group_policy("standalone_single_target")
    report = check_group_comparability(contract, [{"target_id": "one-independent-run", "role": "target"}])
    assert report["status"] == "PASS"
    assert report["group_locked_fields"] == []
    assert report["warnings"][0]["code"] == "NO_CROSS_TASK_ENERGY_CONSTRAINT"


def test_incomplete_adsorption_cycle_reports_missing_semantic_role():
    targets = _adsorption_targets()[:2]
    contract = resolve_comparison_group_policy("adsorption_cycle", targets)
    report = check_group_comparability(contract, targets)
    assert report["status"] == "LOCKED_FIELD_MISMATCH"
    assert any(item["kind"] == "MISSING_REQUIRED_ROLE" for item in report["conflicts"])
