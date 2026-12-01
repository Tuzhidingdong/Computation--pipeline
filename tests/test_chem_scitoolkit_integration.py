from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType

import pytest

from pipeline_contracts.integrations import chem_scitoolkit


PIN = "2f5a65d62529ba1477a185dd6d13c9a233fbdf06"


def _valid_public_api():
    class CP2KInputBuilder:
        def __init__(
            self, project_name="project", run_type="GEO_OPT", functional="PBE",
            cutoff_ry=400, rel_cutoff_ry=50, ot_method=True, periodic="XYZ",
        ):
            pass

        def build_finite_system(
            self, atoms, cell, *, kind_definitions, total_charge, multiplicity, uks,
            cell_periodicity, poisson_periodicity, poisson_solver, center_coordinates,
            basis_file_name, potential_file_name, xc_functional, cutoff_ry,
            rel_cutoff_ry, run_type, scf_method, eps_scf, max_scf,
            smearing=None, added_mos=None, mixing=None, dispersion_model=None,
            dispersion_reference_functional=None, dispersion_parameter_file=None,
            print_sections=None,
        ):
            return "&GLOBAL\n&END GLOBAL\n"

    def validate_cp2k_input(input_path, *, base_dir=None):
        return {"status": "passed", "input_path": str(input_path), "base_dir": str(base_dir)}

    return CP2KInputBuilder, validate_cp2k_input


def _configure_loader(monkeypatch, tmp_path: Path, *, validator=None, commit=PIN):
    # The production loader prepends its checkout to sys.path; isolate that mutation per test.
    monkeypatch.setattr(chem_scitoolkit.sys, "path", list(sys.path))
    checkout = tmp_path / "chem-scitoolkit"
    package_root = checkout / "my_sci_toolkit"
    cp2k_root = package_root / "simulation" / "cp2k"
    cp2k_root.mkdir(parents=True)
    (package_root / "__init__.py").write_text("", encoding="utf-8")
    (cp2k_root / "builder.py").write_text("# pinned Builder source\n", encoding="utf-8")
    (cp2k_root / "dft_workflows.py").write_text("# pinned linter source\n", encoding="utf-8")
    (cp2k_root / "__init__.py").write_text("# public CP2K API\n", encoding="utf-8")

    builder_class, valid_validator = _valid_public_api()
    validator = validator or valid_validator
    root_module = ModuleType("my_sci_toolkit")
    root_module.__file__ = str(package_root / "__init__.py")
    public_module = ModuleType("my_sci_toolkit.simulation.cp2k")
    public_module.__file__ = str(cp2k_root / "__init__.py")
    public_module.CP2KInputBuilder = builder_class
    public_module.validate_cp2k_input = validator

    def fake_git(_checkout, *args):
        if args == ("rev-parse", "HEAD"):
            return commit
        if args == ("status", "--porcelain"):
            return ""
        raise AssertionError(f"unexpected git command: {args!r}")

    imported = []

    def fake_import_module(name):
        imported.append(name)
        if name != chem_scitoolkit.CP2K_PUBLIC_API_MODULE:
            raise AssertionError(f"adapter attempted non-public API import: {name}")
        return public_module

    def fake_source_file(value):
        if value is builder_class:
            return str(cp2k_root / "builder.py")
        if value is validator:
            return str(cp2k_root / "dft_workflows.py")
        raise AssertionError(f"unexpected source lookup: {value!r}")

    monkeypatch.setattr(chem_scitoolkit, "_git", fake_git)
    monkeypatch.setattr(chem_scitoolkit.importlib, "import_module", fake_import_module)
    monkeypatch.setattr(chem_scitoolkit.inspect, "getsourcefile", fake_source_file)
    monkeypatch.setattr(chem_scitoolkit.importlib.metadata, "version", lambda _name: "test-version")
    monkeypatch.setitem(sys.modules, "my_sci_toolkit", root_module)
    return checkout, imported


def test_loader_uses_exact_reviewed_public_cp2k_api_and_checks_signatures(tmp_path, monkeypatch):
    checkout, imported = _configure_loader(monkeypatch, tmp_path)

    result = chem_scitoolkit.build_chem_scitoolkit_integration(checkout)

    assert result["status"] == "AVAILABLE"
    assert result["api_repository"] == "Tuzhidingdong/chem-scitoolkit"
    assert result["api_commit"] == PIN
    assert result["api_module"] == "my_sci_toolkit.simulation.cp2k"
    assert imported == ["my_sci_toolkit.simulation.cp2k"]
    assert Path(result["api_module_origin"]).is_relative_to(checkout.resolve())
    assert Path(result["builder_origin"]).is_relative_to(checkout.resolve())
    assert Path(result["validator_origin"]).is_relative_to(checkout.resolve())


def test_loader_fails_closed_when_public_linter_does_not_accept_base_dir(tmp_path, monkeypatch):
    def incompatible_validator(input_path):
        return {"status": "passed"}

    checkout, _ = _configure_loader(
        monkeypatch, tmp_path, validator=incompatible_validator,
    )

    with pytest.raises(
        chem_scitoolkit.ChemSciToolkitIntegrationUnavailable,
        match="input_path, base_dir",
    ):
        chem_scitoolkit.build_chem_scitoolkit_integration(checkout)


def test_loader_rejects_any_runtime_revision_other_than_the_reviewed_pin(tmp_path, monkeypatch):
    checkout, _ = _configure_loader(
        monkeypatch, tmp_path, commit="fcdb0405b0336a50bab46947039a700505a2a00a",
    )

    with pytest.raises(
        chem_scitoolkit.ChemSciToolkitIntegrationUnavailable,
        match="revision mismatch",
    ):
        chem_scitoolkit.build_chem_scitoolkit_integration(checkout)
