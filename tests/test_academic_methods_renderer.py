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


def test_orca_optional_fields_and_reference_bundle_are_rendered_only_when_declared():
    from pipeline_contracts.academic_methods_renderer import render_academic_methods_bundle

    spec = {
        "engine_name": "orca",
        "software_version": "6.0.1",
        "functional": "PBE0",
        "basis_set": "def2-TZVP",
        "dispersion_correction": "D4",
        "solvation_model": "CPCM(water)",
        "task_type": "Opt Freq thermochemistry",
        "convergence_criteria": {"SCF": "TightSCF"},
        "charge": 0,
        "multiplicity": 2,
        "grid": "Grid6",
        "defgrid": 3,
        "ri_approximation": "RIJCOSX",
        "aux_basis": "def2/J",
        "temperature": {"value": 298.15, "unit": "K"},
        "pressure": {"value": 1.0, "unit": "atm"},
        "low_frequency_cutoff": {"value": 50, "unit": "cm^-1"},
        "orca_2mkl": "Molden export",
        "population_analysis": "Hirshfeld",
        "bond_order_analysis": "Mayer",
    }
    bundle = render_academic_methods_bundle(spec, audience="manuscript")
    markdown = bundle["markdown"]
    for token in (
        "charge", "0", "multiplicity", "2", "Grid6", "DEFGRID", "RIJCOSX",
        "def2/J", "298.15", "1.0", "50", "Molden export", "Hirshfeld", "Mayer",
        "References", "[1]",
    ):
        assert token.casefold() in markdown.casefold()
    assert bundle["citations"]
    assert "@article{neese2022orca" in bundle["bibtex"]
    assert "10.1002/wcms.1606" in bundle["bibtex"]
    assert bundle["unresolved_citations"] == []


def test_lammps_optional_controls_and_audience_specific_potential_provenance():
    from pipeline_contracts.academic_methods_renderer import render_academic_methods_bundle

    spec = {
        "engine_name": "lammps",
        "software_version": "2022",
        "force_field_family": "EAM/alloy",
        "potential_files": [{"path": "Cu.eam.alloy", "sha256": "c" * 64}],
        "required_packages": ["MANYBODY", "KSPACE"],
        "ensemble": {"kind": "minimize"},
        "boundary": "p p p",
        "box_dimensions": [20, 20, 20],
        "pair_cutoff": 6.5,
        "kspace_style": "pppm",
        "kspace_accuracy": 1.0e-5,
        "etol": 1.0e-8,
        "ftol": 1.0e-6,
        "maxiter": 500,
        "maxeval": 1000,
        "run_steps": 3000,
        "equilibration_steps": 500,
        "production_steps": 2500,
    }
    internal = render_academic_methods_bundle(spec, audience="internal")
    manuscript = render_academic_methods_bundle(spec, audience="manuscript")
    for token in ("p p p", "20, 20, 20", "6.5", "pppm", "1e-05", "1e-08",
                  "1e-06", "500", "1000", "3000", "500 steps", "2500 steps"):
        assert token in manuscript["markdown"]
    assert "Cu.eam.alloy" in manuscript["markdown"]
    assert "SHA-256" not in manuscript["markdown"]
    assert "c" * 64 not in manuscript["markdown"]
    assert "SHA-256" in internal["markdown"]
    assert "c" * 64 in internal["markdown"]
    assert "10.1103/PhysRevB.29.6443" in manuscript["bibtex"]
    assert "CUTOFF" not in manuscript["markdown"]
    assert "Poisson solver" not in manuscript["markdown"]


def test_cp2k_mapping_preserves_user_custom_citations_through_strict_spec_conversion():
    from pipeline_contracts.academic_methods_renderer import render_academic_methods_bundle

    spec = _complete_spec()
    spec["custom_citations"] = [{
        "key": "myCP2KMethod2024",
        "authors": "Author, A.",
        "title": "A user-supplied CP2K method reference",
        "journal": "Example Journal",
        "year": 2024,
    }]
    bundle = render_academic_methods_bundle(spec)
    assert "myCP2KMethod2024" in bundle["bibtex"]
    assert "A user-supplied CP2K method reference" in bundle["markdown"]
    assert bundle["citations"]
