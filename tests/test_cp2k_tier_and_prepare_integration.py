from __future__ import annotations

import pytest

from pipeline_contracts.input_backends.cp2k import refine_cp2k_generated_input
from pipeline_contracts.input_generation_tiers import build_input_generation_tiers
from pipeline_contracts.prepared_input import (
    PreparedInputHandoffError,
    validate_prepared_input_handoff,
)


def _context(symbols, positions, *, target_id="molecule", comparison_group=None):
    return {
        "atom_count": len(symbols),
        "elements": list(symbols),
        "target_id": target_id,
        "boundary_conditions": "NONE",
        "center_coordinates": True,
        "system_type": "isolated_molecule_closed_shell",
        "cell": {
            "a": 30.0, "b": 30.0, "c": 30.0,
            "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
        },
        "positions": [list(point) for point in positions],
        "charge": 0,
        "multiplicity": 1,
        "comparison_group": comparison_group,
        "resources": {"total_mem_gb": 16.0, "mpi_ranks": 64},
        "base_parameters": {
            "cutoff_ry": 500,
            "rel_cutoff_ry": 60,
            "scf": {"method": "DIAGONALIZATION", "eps_scf": 1.0e-6, "max_scf": 120},
            "smearing": None,
            "poisson_solver": "MT",
            "poisson_periodicity": "NONE",
            "max_opt_steps": 200,
            "max_force_hartree_per_bohr": 4.5e-4,
        },
    }


def _initial_deck(*, smearing=False):
    smear = (
        "      &SMEAR ON\n"
        "        METHOD FERMI_DIRAC\n"
        "        ELECTRONIC_TEMPERATURE 300\n"
        "      &END SMEAR\n"
        if smearing else ""
    )
    return (
        "&GLOBAL\n  RUN_TYPE GEO_OPT\n&END GLOBAL\n"
        "&FORCE_EVAL\n  METHOD QS\n  &DFT\n"
        "    CUTOFF 500\n    REL_CUTOFF 60\n"
        "    &SCF\n      EPS_SCF 1.0E-6\n"
        "      &DIAGONALIZATION\n        ALGORITHM STANDARD\n      &END DIAGONALIZATION\n"
        f"{smear}"
        "    &END SCF\n"
        "    &POISSON\n      PERIODIC NONE\n      PSOLVER MT\n    &END POISSON\n"
        "  &END DFT\n  &SUBSYS\n    &CELL\n"
        "      ABC 30 30 30\n      PERIODIC NONE\n    &END CELL\n"
        "  &END SUBSYS\n&END FORCE_EVAL\n"
    )


def _geometry(context):
    return {
        "elements": list(context["elements"]),
        "positions": [list(point) for point in context["positions"]],
        "atom_count": context["atom_count"],
        "cell": dict(context["cell"]),
        "boundary_conditions": "NONE",
        "system_type": "isolated_molecule_closed_shell",
        "charge": 0,
        "multiplicity": 1,
        "center_coordinates": True,
        "psolver": "MT",
    }


def _assert_independent_tier_advice(catalog):
    assert list(catalog["tiers"]) == ["Fast", "Balanced", "High-Accuracy"]
    for tier_name, tier in catalog["tiers"].items():
        assert tier["advisor"]["status"] == "PASS_AFTER_REWRITE", (tier_name, tier["advisor"])
        assert tier["advisor"]["revision_count"] == 1
        assert tier["scf_method"] == "OT"
        assert "&OT" in tier["advisor"]["draft"]
        assert "&DIAGONALIZATION" not in tier["advisor"]["draft"]
        # Advisor output is a recommendation, not a silent mutation of the
        # Plan-derived preset. The prepare-inputs phase applies it to the deck.
        assert all(tier["parameters"]["cell"][axis] == 30.0 for axis in ("a", "b", "c"))
        box = tier["resource_estimate"]["recommended_box_angstrom"]
        assert box and all(12.0 <= value <= 15.0 for value in box)
        assert 8 <= tier["resource_estimate"]["recommended_mpi_ranks"] <= 16
        assert tier["resource_estimate"]["memory_gb_per_rank"] >= 1.0
        assert tier["resource_estimate"]["mt_fft_volume_factor"] == 8
        assert "MT × 8" in tier["resource_estimate"]["fft_grid_label"]
        assert tier["resource_estimate"]["fft_grid_points"] > 0
        assert tier["resource_estimate"]["base_grid_shape"]
        assert tier["resource_estimate"]["fft_grid_shape"]
        assert tier["resource_estimate"]["energy_comparability_lock_status"] == (
            "NO_CROSS_TASK_ENERGY_CONSTRAINT"
        )


@pytest.mark.parametrize(
    ("symbols", "positions", "target_id"),
    [
        (["H", "H"], [[-0.37, 0.0, 0.0], [0.37, 0.0, 0.0]], "H2"),
        (
            ["H", "C", "C", "O", "H"],
            [
                [-1.9, 0.0, 0.0], [-0.7, 0.0, 0.0], [0.6, 0.0, 0.0],
                [1.8, 0.0, 0.0], [-2.5, 0.8, 0.0],
            ],
            "H2CCO",
        ),
    ],
)
def test_independent_h2_and_h2cco_tiers_and_prepare_advisor_close_the_loop(
    symbols, positions, target_id,
):
    context = _context(symbols, positions, target_id=target_id)
    catalog = build_input_generation_tiers(context)
    _assert_independent_tier_advice(catalog)

    prepared = refine_cp2k_generated_input(
        _initial_deck(),
        geometry=_geometry(context),
        resources=context["resources"],
        group_policy=catalog["comparison"]["advisor_group_policy"],
        comparison_group_id=catalog["comparison"]["group_id"],
    )
    assert prepared["status"] == "PASS_AFTER_REWRITE"
    assert prepared["owner_decision_required"] is False
    assert prepared["cp2k_advisor_receipt"]["revision_count"] == 1
    assert prepared["cp2k_advisor_receipt"]["comparison_group_id"] == "standalone_single_target"
    assert prepared["cp2k_advisor_receipt"]["rewrite_before_summary"]["metrics"]["mt_fft_volume_factor"] == 8
    assert prepared["cp2k_advisor_receipt"]["rewrite_after_summary"]["passed"] is True
    assert "&OT" in prepared["draft"]
    assert "&DIAGONALIZATION" not in prepared["draft"]
    assert all(12.0 <= value <= 15.0 for value in _cell_from_deck(prepared["draft"]))
    assert prepared["resources"]["mpi_ranks"] in range(8, 17)


def _cell_from_deck(deck):
    import re

    match = re.search(r"(?im)^\s*ABC\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)", deck)
    assert match
    return [float(value) for value in match.groups()]


def _adsorption_group():
    targets = [
        {
            "target_id": "Cu13", "role": "substrate",
            "system_type": "isolated_cluster_metal",
            "elements": ["Cu"] * 13, "atom_count": 13, "periodic": False, "is_metal": True,
        },
        {
            "target_id": "H2CCO", "role": "gas_adsorbate",
            "system_type": "isolated_molecule_closed_shell",
            "elements": ["H", "C", "C", "O", "H"], "atom_count": 5, "periodic": False,
        },
        {
            "target_id": "Cu13-H2CCO", "role": "adsorbed_complex",
            "system_type": "isolated_cluster_metal",
            "elements": ["Cu"] * 13 + ["H", "C", "C", "O", "H"],
            "atom_count": 18, "periodic": False, "is_metal": True,
        },
    ]
    for target in targets:
        elements = list(target["elements"])
        target.update({
            "xc": {"functional": "PBE"},
            "dispersion": {"model": "D3(BJ)"},
            "basis": {"by_element": {element: "DZVP-MOLOPT-SR-GTH" for element in sorted(set(elements))}},
            "potential": {"by_element": {element: "GTH-PBE-q" + ("11" if element == "Cu" else "4") for element in sorted(set(elements))}},
            "numerics": {
                "cutoff_ry": 500, "rel_cutoff_ry": 60,
                "ngrids": 5, "eps_default": 1.0e-12,
            },
            "scf": {
                "method": "DIAGONALIZATION", "eps_scf": 1.0e-6,
                "smearing": {"enabled": True, "method": "FERMI_DIRAC", "temperature_k": 300.0},
            },
            "electronic_state": {"spin_treatment": "UKS"},
            "energy": {"quantity": "ELECTRONIC_TOTAL_ENERGY"},
            "electrostatics": {"periodic": "NONE", "psolver": "MT", "dipole_correction": "OFF"},
            "kpoints": {"mesh": [1, 1, 1]},
            "cell": {
                "box_lengths_angstrom": [22, 22, 22],
                "effective_diameter_angstrom": 7.0,
                "vacuum_margin_angstrom": 6.0,
            },
            "resources": {"mpi_ranks": 16, "nodes": 1, "memory_per_rank_mb": 4000},
        })
        if target["target_id"] == "H2CCO":
            target["cell"] = {
                "box_lengths_angstrom": [16, 16, 16],
                "effective_diameter_angstrom": 4.0,
                "vacuum_margin_angstrom": 6.0,
            }
        elif target["target_id"] == "Cu13-H2CCO":
            target["cell"] = {
                "box_lengths_angstrom": [24, 24, 24],
                "effective_diameter_angstrom": 8.0,
                "vacuum_margin_angstrom": 6.0,
            }
    return {
        "group_type": "adsorption_cycle",
        "group_id": "Cu13-H2CCO-adsorption",
        "target_specs": targets,
    }


def test_adsorption_group_keeps_hamiltonian_locks_but_allows_molecular_ot():
    positions = [
        [-1.9, 0.0, 0.0], [-0.7, 0.0, 0.0], [0.6, 0.0, 0.0],
        [1.8, 0.0, 0.0], [-2.5, 0.8, 0.0],
    ]
    group = _adsorption_group()
    context = _context(["H", "C", "C", "O", "H"], positions, target_id="H2CCO", comparison_group=group)
    catalog = build_input_generation_tiers(context)
    comparison = catalog["comparison"]

    assert comparison["group_type"] == "adsorption_cycle"
    assert comparison["group_id"] == "Cu13-H2CCO-adsorption"
    assert comparison["lock_status"] == "LOCKED"
    assert "numerics.cutoff_ry" in comparison["group_locked_fields"]
    assert "numerics.rel_cutoff_ry" in comparison["group_locked_fields"]
    assert "xc.functional" in comparison["group_locked_fields"]
    assert "basis.by_element" in comparison["group_locked_fields"]
    assert "scf.method" in comparison["group_locked_fields"]

    for tier_name, tier in catalog["tiers"].items():
        assert tier["advisor"]["status"] == "PASS_AFTER_REWRITE", tier_name
        assert tier["advisor"]["revision_count"] == 1
        assert tier["scf_method"] == "OT"
        deck = tier["advisor"]["draft"]
        assert "&OT" in deck
        assert "MINIMIZER DIIS" in deck
        assert "PRECONDITIONER FULL_ALL" in deck
        assert "&OUTER_SCF" in deck
        assert "&DIAGONALIZATION" not in deck
        assert "&SMEAR" not in deck
        assert "ADDED_MOS" not in deck
        assert tier["group_locked_parameters"] == {
            "cutoff_ry": 500,
            "rel_cutoff_ry": 60,
            "eps_scf": pytest.approx(1.0e-6),
            "scf_method": "DIAGONALIZATION",
        }
        box = tier["resource_estimate"]["recommended_box_angstrom"]
        assert box and all(12.0 <= value <= 15.0 for value in box)
        assert 8 <= tier["resource_estimate"]["recommended_mpi_ranks"] <= 16
        assert tier["resource_estimate"]["memory_gb_per_rank"] >= 1.0
        assert tier["resource_estimate"]["energy_comparability_lock_status"] == "LOCKED"

    prepared = refine_cp2k_generated_input(
        _initial_deck(smearing=True),
        geometry=_geometry(context),
        resources=context["resources"],
        group_policy=comparison["advisor_group_policy"],
        comparison_group_id=comparison["group_id"],
    )
    assert prepared["status"] == "PASS_AFTER_REWRITE"
    assert prepared["cp2k_advisor_receipt"]["comparison_group_id"] == "Cu13-H2CCO-adsorption"
    assert "&OT" in prepared["draft"]
    assert "&DIAGONALIZATION" not in prepared["draft"]
    assert "&SMEAR" not in prepared["draft"]
    assert "ADDED_MOS" not in prepared["draft"]
    assert all(12.0 <= value <= 15.0 for value in _cell_from_deck(prepared["draft"]))
    assert prepared["resources"]["mpi_ranks"] in range(8, 17)


def test_hardware_ceiling_returns_owner_decision_without_rewriting_or_raising():
    context = _context(["H", "H"], [[-0.37, 0.0, 0.0], [0.37, 0.0, 0.0]], target_id="H2")
    prepared = refine_cp2k_generated_input(
        _initial_deck(),
        geometry=_geometry(context),
        resources={"total_mem_gb": 0.1, "mpi_ranks": 64},
        group_policy=None,
        comparison_group_id="standalone-single-H2",
    )
    assert prepared["status"] == "NEEDS_OWNER_DECISION"
    assert prepared["owner_decision_required"] is True
    assert prepared["cp2k_advisor_receipt"]["revision_count"] <= 1
    assert prepared["draft"] == _initial_deck()
    assert prepared["cp2k_advisor_receipt"]["owner_options"]


def test_prepared_handoff_refuses_owner_decision_receipt():
    handoff = {
        "schema_version": "1.0.0",
        "project_run_id": "run", "task_id": "task", "stage_id": "stage",
        "plan_id": "plan", "plan_path": "plan.json",
        "structure_artifact_id": "structure", "input_artifact_id": "input",
        "input_resolved_path": "input.inp",
        "data_analysis_project_root": "project",
        "backend_id": "ucas", "resource_profile": "cpu-small",
        "plan_sha256": "a" * 64, "plan_file_sha256": "a" * 64,
        "structure_sha256": "a" * 64, "input_sha256": "a" * 64,
        "input_artifact_record_sha256": "a" * 64,
        "preparation_report_sha256": "a" * 64,
        "resource_profile_sha256": "a" * 64,
        "cp2k_advisor_receipt": {"status": "NEEDS_OWNER_DECISION", "revision_count": 1},
    }
    with pytest.raises(PreparedInputHandoffError, match="passing CP2K advisor receipt"):
        validate_prepared_input_handoff(handoff)


def _thermochemistry_vib_group():
    targets = []
    for target_id, role in (
        ("optimized", "optimized_structure"),
        ("frequencies", "vibrational_analysis"),
        ("reference", "electronic_reference"),
    ):
        target = {
            "target_id": target_id,
            "role": role,
            "system_type": "isolated_molecule_closed_shell",
            "elements": ["H", "H"],
            "periodic": False,
            "xc": {"functional": "PBE"},
            "dispersion": {"model": "D3(BJ)"},
            "basis": {"by_element": {"H": "DZVP-MOLOPT-SR-GTH"}},
            "potential": {"by_element": {"H": "GTH-PBE-q1"}},
            "numerics": {
                "cutoff_ry": 500, "rel_cutoff_ry": 60,
                "ngrids": 5, "eps_default": 1.0e-12,
            },
            "scf": {
                "method": "OT", "eps_scf": 1.0e-7,
                "smearing": {
                    "enabled": False, "method": "FERMI_DIRAC", "temperature_k": 300.0,
                },
            },
            "electronic_state": {"spin_treatment": "CLOSED_SHELL"},
            "energy": {"quantity": "ELECTRONIC_TOTAL_ENERGY"},
            "electrostatics": {
                "periodic": "NONE", "psolver": "MT", "dipole_correction": "OFF",
            },
            "kpoints": {"mesh": [1, 1, 1]},
            "cell": {
                "box_lengths_angstrom": [20.0, 20.0, 20.0],
                "effective_diameter_angstrom": 2.0,
                "vacuum_margin_angstrom": 6.0,
            },
            "resources": {"mpi_ranks": 16, "nodes": 1, "memory_per_rank_mb": 4000},
        }
        if role in {"vibrational_analysis", "electronic_reference"}:
            target["energy"].update({
                "reference_electronic_method": "PBE-D3(BJ)/GTH-DZVP",
                "reference_geometry_policy": "same-optimized-geometry-sha",
            })
        if role == "vibrational_analysis":
            target["vib"] = {
                "displacement_angstrom": 0.01,
                "frozen_atom_policy": "none-for-isolated-molecule",
            }
            target["thermochemistry"] = {
                "temperature_k": 298.15,
                "pressure_pa": 101325.0,
            }
        targets.append(target)
    return {
        "group_type": "thermochemistry_vib",
        "group_id": "closed-shell-frequency-cycle",
        "target_specs": targets,
    }


def test_vibrational_tiers_preserve_thermochemistry_group_locks_and_closed_shell_ot():
    context = _context(
        ["H", "H"],
        [[-0.37, 0.0, 0.0], [0.37, 0.0, 0.0]],
        target_id="H2-vib",
        comparison_group=_thermochemistry_vib_group(),
    )
    context["base_parameters"]["operation"] = "cp2k.vibrational_analysis"
    context["base_parameters"]["scf"]["method"] = "OT"
    context["base_parameters"].pop("max_opt_steps")
    context["base_parameters"].pop("max_force_hartree_per_bohr")

    catalog = build_input_generation_tiers(context)
    comparison = catalog["comparison"]
    assert comparison["group_type"] == "thermochemistry_vib"
    assert comparison["lock_status"] == "LOCKED"
    assert comparison["comparability_check"]["status"] == "PASS", comparison["comparability_check"]
    assert "numerics.cutoff_ry" in comparison["group_locked_fields"]
    assert "numerics.rel_cutoff_ry" in comparison["group_locked_fields"]
    assert "xc.functional" in comparison["group_locked_fields"]
    assert "dispersion.model" in comparison["group_locked_fields"]
    assert "vib.displacement_angstrom" in comparison["group_locked_fields"]
    assert "thermochemistry.temperature_k" in comparison["group_locked_fields"]
    assert "thermochemistry.pressure_pa" in comparison["group_locked_fields"]

    for tier_name, tier in catalog["tiers"].items():
        assert tier["parameters"]["operation"] == "cp2k.vibrational_analysis"
        assert tier["advisor"]["status"] == "PASS_AFTER_REWRITE", (tier_name, tier["advisor"])
        assert tier["scf_method"] == "OT"
        assert "&OT" in tier["advisor"]["draft"]
        assert "&DIAGONALIZATION" not in tier["advisor"]["draft"]
        assert not any("几何优化" in item for item in tier["unresolved_fields"])
        ranks = tier["resource_estimate"]["recommended_mpi_ranks"]
        assert int(ranks ** 0.5) ** 2 == ranks
