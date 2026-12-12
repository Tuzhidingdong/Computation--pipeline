from __future__ import annotations

import pytest

from pipeline_contracts.academic_methods_renderer import (
    ComputationalMethodsSpec,
    MethodsValidationError,
    PhysicalQuantity,
    render_academic_methods,
)


def _complete_spec() -> dict:
    return {
        "software": "CP2K",
        "software_version": "2025.2",
        "functional": "PBE",
        "dispersion_correction": "D3(BJ)",
        "basis_set": "DZVP-MOLOPT",
        "pseudopotential": "GTH",
        "cutoff": PhysicalQuantity(500, "Ry"),
        "rel_cutoff": PhysicalQuantity(60, "Ry"),
        "box_dimensions": PhysicalQuantity([20, 20, 20], "Å"),
        "poisson_solver": "MT",
        "spin_polarized": True,
        "ot_solver": "orbital transformation",
        "ot_preconditioner": "FULL_ALL",
        "ot_line_search": "2PNT",
        "outer_scf": "10 cycles",
        "scf_tolerance": PhysicalQuantity(1.0e-6, "Ha"),
        "max_force": PhysicalQuantity(0.001, "Ha/Bohr"),
        "workflow_modules": [
            "vibrational_analysis", "thermochemistry", "pdos",
            "cdd", "fukui", "mayer",
        ],
        "hessian_scope": "local Sub-Hessian",
        "frozen_basis_strategy": "freeze spectator atoms",
        "finite_displacement": PhysicalQuantity(0.01, "Å"),
        "temperature": PhysicalQuantity(298.15, "K"),
        "pressure": PhysicalQuantity(1.0, "atm"),
        "low_frequency_cutoff": PhysicalQuantity(50, "cm^-1"),
        "descriptors": {"pdos": True, "cdd": True, "fukui": True, "mayer": True},
    }


def test_physical_quantity_requires_dimensionally_valid_units():
    with pytest.raises(MethodsValidationError, match="unit"):
        PhysicalQuantity(500, "").validate("cutoff")
    with pytest.raises(MethodsValidationError, match="invalid unit"):
        PhysicalQuantity(500, "eV").validate("cutoff")
    with pytest.raises(MethodsValidationError, match="numeric"):
        PhysicalQuantity("high", "Ry").validate("cutoff")


def test_missing_unit_on_declared_physical_parameter_fails_closed():
    spec = _complete_spec()
    spec["cutoff"] = {"value": 500}
    with pytest.raises(MethodsValidationError, match="unit is missing"):
        ComputationalMethodsSpec.from_mapping(spec)


def test_core_electronic_structure_fields_are_mandatory():
    with pytest.raises(MethodsValidationError, match="software"):
        render_academic_methods({"functional": "PBE"})


def test_vibrational_modules_require_their_own_physical_settings():
    spec = _complete_spec()
    spec.pop("finite_displacement")
    with pytest.raises(MethodsValidationError, match="finite_displacement"):
        render_academic_methods(spec)


def test_full_methods_renderer_builds_dynamic_publication_paragraphs():
    rendered = render_academic_methods(_complete_spec())

    for token in (
        "CP2K 2025.2", "PBE", "D3(BJ)", "DZVP-MOLOPT", "GTH",
        "500 Ry", "60 Ry", "20, 20, 20 Å", "MT Poisson solver",
        "UKS", "FULL_ALL", "2PNT", "10 cycles", "1e-06 Ha",
        "0.001 Ha/Bohr", "local (partial) Hessian", "0.01 Å",
        "298.15 K", "1 atm", "50 cm⁻¹", r"$G = E_{\text{elec}}",
        r"\varepsilon_d", r"\rho_d(E)", r"\Delta\rho",
        "N+1", "N-1", "Mayer and Fuzzy bond orders", "GTH-corrected",
    ):
        assert token in rendered
    assert "OT OT solver" not in rendered
    assert "orbital transformation (OT) solver" in rendered
    assert "frozen-coordinate/basis strategy" not in rendered
    assert rendered.count("\n\n") >= 3


def test_disabled_descriptor_paragraphs_are_not_invented():
    spec = _complete_spec()
    spec["workflow_modules"] = ["geometry_optimization"]
    spec["descriptors"] = {}
    for key in ("finite_displacement", "temperature", "pressure", "low_frequency_cutoff",
                "hessian_scope", "frozen_basis_strategy"):
        spec.pop(key)
    rendered = render_academic_methods(spec)
    assert "PDOS/LDOS" not in rendered
    assert "Fukui" not in rendered
    assert "charge-density differences" not in rendered



def test_outer_scf_mapping_renders_academic_english_without_python_repr():
    spec = _complete_spec()
    spec["outer_scf"] = {"max_scf": 50}
    rendered = render_academic_methods(spec)
    assert "outer-SCF maximum of 50 iterations" in rendered
    assert "{'max_scf': 50}" not in rendered
    assert "{'max_scf': 50}" not in rendered
    assert '{"max_scf": 50}' not in rendered
    assert "OT OT solver" not in rendered


def test_full_atom_hessian_does_not_claim_frozen_coordinates():
    spec = _complete_spec()
    spec["hessian_scope"] = "full-atom"
    spec["frozen_basis_strategy"] = "all atoms included in the Hessian"
    rendered = render_academic_methods(spec)
    assert "full-atom Hessian with all atomic coordinates included" in rendered
    assert "no coordinates were frozen" in rendered
    assert "partial-and-full-atom Hessian" not in rendered


def test_orca_methods_renderer_uses_declared_electronic_structure_and_convergence_settings():
    rendered = render_academic_methods({
        "engine_name": "orca",
        "software_version": "6.0.1",
        "functional": "PBE0",
        "basis_set": "def2-TZVP",
        "dispersion_correction": "D4",
        "solvation_model": "CPCM(water)",
        "task_type": "geometry optimization (OPT)",
        "convergence_criteria": {"SCF": "TightSCF", "geometry": "TightOpt"},
    })

    for token in ("ORCA 6.0.1", "PBE0", "def2-TZVP", "D4", "CPCM(water)",
                  "geometry optimization (OPT)", "TightSCF", "TightOpt"):
        assert token in rendered


def test_orca_methods_renderer_requires_explicit_convergence_criteria():
    with pytest.raises(MethodsValidationError, match="convergence_criteria"):
        render_academic_methods({
            "engine_name": "orca",
            "software_version": "6.0.1",
            "functional": "PBE0",
            "basis_set": "def2-TZVP",
            "task_type": "SP",
        })


def test_lammps_methods_renderer_includes_potential_hash_packages_and_controls():
    rendered = render_academic_methods({
        "engine_name": "lammps",
        "software_version": "7 Aug 2019",
        "force_field_family": "eam",
        "potential_files": [{"path": "Cu.eam.alloy", "sha256": "a" * 64}],
        "required_packages": ["MANYBODY", "MOLECULE", "KSPACE"],
        "ensemble": {"kind": "npt"},
        "thermostat": {"style": "Nose-Hoover", "temperature": 300, "damping": 100},
        "barostat": {"style": "Nose-Hoover", "pressure": 1, "damping": 1000},
        "timestep": {"value": 0.25, "unit": "fs"},
    })

    for token in ("LAMMPS 7 Aug 2019", "eam", "Cu.eam.alloy", "a" * 64,
                  "MANYBODY", "MOLECULE", "KSPACE", "NPT", "Nose-Hoover",
                  "temperature: 300", "pressure: 1", "0.25 fs"):
        assert token in rendered


def test_lammps_methods_renderer_rejects_unhashed_potential_files():
    with pytest.raises(MethodsValidationError, match="SHA-256"):
        render_academic_methods({
            "engine_name": "lammps",
            "software_version": "7 Aug 2019",
            "force_field_family": "eam",
            "potential_files": [{"path": "Cu.eam.alloy"}],
            "required_packages": ["MANYBODY"],
            "ensemble": {"kind": "minimize"},
        })


def test_orca_methods_renderer_requires_explicit_dispersion_and_solvation_fields():
    spec = {
        "engine_name": "orca", "software_version": "6.0.1",
        "functional": "PBE0", "basis_set": "def2-TZVP", "task_type": "SP",
        "convergence_criteria": {"SCF": "TightSCF"}, "solvation_model": "none",
    }
    with pytest.raises(MethodsValidationError, match="dispersion_correction"):
        render_academic_methods(spec)
    spec["dispersion_correction"] = "none"
    spec.pop("solvation_model")
    with pytest.raises(MethodsValidationError, match="solvation_model"):
        render_academic_methods(spec)


def test_lammps_methods_renderer_consumes_native_backend_ensemble_parameters():
    rendered = render_academic_methods({
        "engine_name": "lammps", "software_version": "7 Aug 2019", "units": "real",
        "force_field": {"family": "molecular", "required_packages": ["MOLECULE", "KSPACE"],
                        "files": [{"input_name": "pair.potential", "sha256": "b" * 64}]},
        "ensemble": {"kind": "npt", "parameters": {
            "temp_start": 300, "temp_stop": 300, "temp_damp": 100, "timestep": 0.5,
            "pressure_start": 1, "pressure_stop": 1, "pressure_damp": 1000, "pressure_mode": "iso",
        }},
    })
    for token in ("molecular force-field family", "MOLECULE", "KSPACE",
                  "temperature start: 300 K", "temperature damping: 100 fs",
                  "pressure mode: iso", "pressure start: 1 atm",
                  "pressure damping: 1000 fs", "0.5 fs"):
        assert token in rendered


def test_declared_empty_engine_name_does_not_fall_through_to_cp2k():
    with pytest.raises(MethodsValidationError, match="engine_name"):
        render_academic_methods({"engine_name": "", **_complete_spec()})
