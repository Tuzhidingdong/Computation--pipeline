from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline_contracts.calculation_input import (
    CalculationInputError,
    prepare_calculation_input,
    write_prepared_calculation_input_handoff,
)
from pipeline_contracts.reporting import MetricState
from pipeline_contracts.reporting_registry import default_parser_registry
from pipeline_contracts.lammps_reporting import parse_lammps_report
from pipeline_contracts.input_backends.lammps import LAMMPSCalculationInputBackend


def _potential(tmp_path: Path, name: str, payload: str = "LAMMPS potential fixture\n") -> dict:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload, encoding="utf-8")
    return {
        "path": str(path),
        "input_name": name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def _minimize_parameters() -> dict:
    return {
        "etol": 1.0e-8,
        "ftol": 1.0e-8,
        "maxiter": 1000,
        "maxeval": 2000,
        "thermo_every": 10,
    }


def _nvt_parameters() -> dict:
    return {
        "temp_start": 300.0,
        "temp_stop": 300.0,
        "temp_damp": 100.0,
        "timestep": 0.25,
        "steps": 1000,
        "velocity_seed": 12345,
        "thermo_every": 10,
    }


def _npt_parameters() -> dict:
    return {
        **_nvt_parameters(),
        "pressure_start": 1.0,
        "pressure_stop": 1.0,
        "pressure_damp": 1000.0,
        "pressure_mode": "iso",
    }


def _plan(profile: dict, operation: str, structure: dict, *, model_family: str | None = None):
    method = {"md_profile": profile}
    if model_family:
        method["model_family"] = model_family

    class Plan:
        execution = {"input_backend_id": "lammps"}
        calculations = [{"id": "target-1", "operation": operation}]
        def require_valid(self, *, include_backend_plan=True):
            return []

    plan = Plan()
    plan.method = method
    plan.structure = structure
    return plan


def _prepare(tmp_path: Path, profile: dict, operation: str, structure: dict, packages: list[str], *, model_family: str | None = None, runtime_version: str | None = None):
    return prepare_calculation_input(
        _plan(profile, operation, structure, model_family=model_family),
        run_id="run-lammps-1",
        target_id="target-1",
        structure_ref={"artifact_id": "structure-1", "sha256": "a" * 64},
        output_path=tmp_path / "in.lammps",
        context={
            "runtime_packages": packages,
            "dry_run": True,
            "runtime_version": runtime_version or "22 Jul 2025",
            **({"model_family": model_family} if model_family else {}),
        },
    )


def test_eam_minimize_generates_data_deck_and_sha_bound_potential(tmp_path):
    potential = _potential(tmp_path, "Cu.eam.alloy")
    profile = {
        "units": "metal",
        "atom_style": "atomic",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Cu": 63.546},
        "force_field": {
            "family": "eam",
            "pair_style": "eam/alloy",
            "pair_coeff": ["* * Cu.eam.alloy Cu"],
            "required_packages": ["MANYBODY"],
            "files": [potential],
        },
        "ensemble": {"kind": "minimize", "parameters": _minimize_parameters()},
        "dry_run": True,
    }
    structure = {
        "elements": ["Cu", "Cu"],
        "positions": [[1.0, 1.0, 1.0], [2.0, 2.0, 2.0]],
        "cell": {"bounds": [[0, 10], [0, 10], [0, 10]]},
    }

    result = _prepare(tmp_path / "eam", profile, "lammps.minimize", structure, ["MANYBODY"])

    assert result["technical_validation_status"] == "PASS"
    script = Path(result["input_path"]).read_text(encoding="utf-8")
    assert "pair_style eam/alloy" in script
    assert "pair_coeff * * Cu.eam.alloy Cu" in script
    assert "run 0" in script
    assert (Path(result["input_path"]).parent / "structure.data").is_file()
    assert (Path(result["input_path"]).parent / "Cu.eam.alloy").is_file()
    assert {item["role"] for item in result["generated_artifacts"]} == {"structure_data", "potential"}

    handoff_dir = tmp_path / "eam-handoff"
    handoff = write_prepared_calculation_input_handoff(
        result,
        handoff_dir,
        project_id="project-lammps",
        plan_id="plan-lammps",
        plan_sha256="b" * 64,
    )
    assert handoff["status"] == "PREPARED_NOT_REGISTERED"
    assert (handoff_dir / "in.lammps").is_file()
    assert (handoff_dir / "structure.data").is_file()
    assert (handoff_dir / "Cu.eam.alloy").is_file()
    assert {item["path"] for item in handoff["manifest"]["generated_artifacts"]} == {
        "structure.data", "Cu.eam.alloy"
    }


def test_reaxff_nvt_requires_reaxff_package_and_explicit_charges(tmp_path):
    potential = _potential(tmp_path, "ffield.reax", "reactive force-field fixture\n")
    profile = {
        "units": "real",
        "atom_style": "charge",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"C": 12.011},
        "force_field": {
            "family": "reaxff",
            "pair_style": "reaxff NULL",
            "pair_coeff": ["* * ffield.reax C"],
            "required_packages": ["REAXFF"],
            "files": [potential],
        },
        "ensemble": {"kind": "nvt", "parameters": _nvt_parameters()},
        "dry_run": True,
    }
    structure = {
        "atoms": [
            {"element": "C", "position": [1, 1, 1], "charge": 0.0},
            {"element": "C", "position": [2, 2, 2], "charge": 0.0},
        ],
        "cell": {"bounds": [[0, 12], [0, 12], [0, 12]]},
    }

    result = _prepare(tmp_path / "reax", profile, "lammps.nvt", structure, ["REAXFF"])

    script = Path(result["input_path"]).read_text(encoding="utf-8")
    data = (Path(result["input_path"]).parent / "structure.data").read_text(encoding="utf-8")
    assert "fix __pipeline_integrator all nvt" in script
    assert "run 0" in script
    assert "Atoms # charge" in data
    assert (Path(result["input_path"]).parent / "ffield.reax").is_file()
    assert result["technical_validation_status"] == "PASS"


def test_molecule_kspace_npt_generates_full_atom_style_data(tmp_path):
    profile = {
        "units": "real",
        "atom_style": "full",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Ar": 39.948},
        "force_field": {
            "family": "molecular",
            "pair_style": "lj/cut/coul/long",
            "pair_style_arguments": ["10.0", "10.0"],
            "pair_coeff": ["1 1 0.0103 3.4"],
            "required_packages": ["MOLECULE", "KSPACE"],
            "files": [],
            "kspace_style": "pppm 1.0e-4",
        },
        "ensemble": {"kind": "npt", "parameters": _npt_parameters()},
        "dry_run": True,
    }
    structure = {
        "atoms": [
            {"element": "Ar", "position": [1, 1, 1], "charge": 0.5, "molecule_id": 1},
            {"element": "Ar", "position": [2, 2, 2], "charge": -0.5, "molecule_id": 1},
        ],
        "cell": {"bounds": [[0, 15], [0, 15], [0, 15]]},
    }

    result = _prepare(tmp_path / "molecule", profile, "lammps.npt", structure, ["MOLECULE", "KSPACE"])

    script = Path(result["input_path"]).read_text(encoding="utf-8")
    data = (Path(result["input_path"]).parent / "structure.data").read_text(encoding="utf-8")
    assert "kspace_style pppm 1.0e-4" in script
    assert "fix __pipeline_integrator all npt" in script
    assert "run 0" in script
    assert "Atoms # full" in data
    assert "1 1 1 0" in data


def test_force_field_absence_fails_closed(tmp_path):
    profile = {
        "units": "metal",
        "atom_style": "atomic",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Cu": 63.546},
        "ensemble": {"kind": "minimize", "parameters": _minimize_parameters()},
    }
    structure = {
        "elements": ["Cu"], "positions": [[1, 1, 1]],
        "cell": {"bounds": [[0, 10], [0, 10], [0, 10]]},
    }

    with pytest.raises(CalculationInputError) as error:
        _prepare(tmp_path / "missing-ff", profile, "lammps.minimize", structure, ["MANYBODY"])

    assert error.value.code == "MISSING_FORCE_FIELD"


def test_potential_file_without_sha256_fails_closed(tmp_path):
    potential = _potential(tmp_path, "Cu.eam.alloy")
    del potential["sha256"]
    profile = {
        "units": "metal",
        "atom_style": "atomic",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Cu": 63.546},
        "force_field": {
            "family": "eam",
            "pair_style": "eam/alloy",
            "pair_coeff": ["* * Cu.eam.alloy Cu"],
            "required_packages": ["MANYBODY"],
            "files": [potential],
        },
        "ensemble": {"kind": "minimize", "parameters": _minimize_parameters()},
    }
    structure = {
        "elements": ["Cu"], "positions": [[1, 1, 1]],
        "cell": {"bounds": [[0, 10], [0, 10], [0, 10]]},
    }

    with pytest.raises(CalculationInputError) as error:
        _prepare(tmp_path / "missing-sha", profile, "lammps.minimize", structure, ["MANYBODY"])

    assert error.value.code == "MISSING_FORCE_FIELD_SHA256"


def test_ml_mace_without_declared_runtime_package_fails_closed(tmp_path):
    profile = {
        "units": "metal",
        "atom_style": "atomic",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Si": 28.085},
        "force_field": {
            "family": "mace",
            "pair_style": "mace",
            "pair_coeff": ["1 1"],
            "required_packages": ["ML-MACE"],
            "files": [],
        },
        "ensemble": {"kind": "nvt", "parameters": _nvt_parameters()},
    }
    structure = {
        "elements": ["Si"], "positions": [[1, 1, 1]],
        "cell": {"bounds": [[0, 10], [0, 10], [0, 10]]},
    }

    with pytest.raises(CalculationInputError) as error:
        _prepare(
            tmp_path / "missing-mace",
            profile,
            "lammps.nvt",
            structure,
            ["MANYBODY"],
            model_family="ML-MACE",
        )

    assert error.value.code == "MISSING_LAMMPS_PACKAGE"


def test_lammps_reporting_parses_version_thermo_and_normal_end():
    log = """LAMMPS (4 Jul 2026)
Step Temp PotEng TotEng Press Volume
0 300.0 -1.000 -0.500 1.20 100.0
100 305.0 -1.100 -0.600 1.50 100.5
Loop time of 0.01 on 1 procs for 100 steps with 2 atoms
Total wall time: 0:00:01
"""
    deck = "# pipeline operation: lammps.nvt\nunits metal\n"

    report = parse_lammps_report(log, deck)

    assert report.engine_version == "4 Jul 2026"
    assert report.source_engine == "LAMMPS"
    assert report.completion_marker_seen is True
    assert report.status == "COMPLETED"
    assert report.physics_core.total_energy.state is MetricState.MEASURED
    assert report.physics_core.total_energy.value == -0.6
    section = report.sections[0]
    assert section.ensemble.value == "NVT"
    assert len(section.thermo_series) == 2
    assert section.thermo_series[-1]["step"] == 100
    assert section.thermo_series[-1]["vol"] == 100.5
    assert section.mean_temperature.value == pytest.approx(302.5)
    assert section.mean_pressure.value == pytest.approx(1.35)


def test_lammps_reporting_diagnoses_lost_atoms_and_error_lines():
    log = """LAMMPS (22 Jul 2025)
Step Temp PotEng TotEng Press Vol
0 300 -1 -0.5 1.2 100
Lost atoms: original 2 current 1
ERROR: Lost atoms: original 2 current 1
"""
    report = parse_lammps_report(log, "units metal\n")

    assert report.status == "FAILED"
    assert report.envelope.gating_status == "BLOCKED"
    codes = {alert.code for alert in report.alerts}
    assert "LAMMPS_LOST_ATOMS" in codes
    assert "LAMMPS_ERROR" in codes


def test_default_parser_registry_registers_lammps():
    registry = default_parser_registry()
    assert registry.get("LAMMPS").engine_id == "LAMMPS"
    report = registry.parse(
        "LAMMPS", "LAMMPS (22 Jul 2025)\nTotal wall time: 0:00:01\n"
    )
    assert report.source_engine == "LAMMPS"


def test_runtime_probe_accepts_ucas_lammps_help_banner(monkeypatch):
    monkeypatch.setattr(
        "pipeline_contracts.input_backends.lammps.shutil.which",
        lambda name: "lmp" if name == "lmp" else None,
    )
    monkeypatch.setattr(
        "pipeline_contracts.input_backends.lammps.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(
            stdout="Large-scale Atomic/Molecular Massively Parallel Simulator - 22 Jul 2025\\n",
            stderr="",
            returncode=0,
        ),
    )

    result = LAMMPSCalculationInputBackend().probe_version({})

    assert result["status"] == "PASS"
    assert result["version"] == "22 Jul 2025"


def test_bscc_a_2019_runtime_supports_eam_and_molecular_but_fails_closed_for_missing_packages(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "pipeline_contracts.input_backends.lammps.shutil.which",
        lambda name: "lmp" if name == "lmp" else None,
    )
    monkeypatch.setattr(
        "pipeline_contracts.input_backends.lammps.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(
            stdout="Large-scale Atomic/Molecular Massively Parallel Simulator - 7 Aug 2019\n",
            stderr="",
            returncode=0,
        ),
    )
    runtime = LAMMPSCalculationInputBackend().probe_version({})
    assert runtime["status"] == "PASS"
    assert runtime["version"] == "7 Aug 2019"
    runtime_version = runtime["version"]

    packages = ["MANYBODY", "MOLECULE", "KSPACE"]
    atomic_structure = {
        "elements": ["Cu", "Cu"],
        "positions": [[1.0, 1.0, 1.0], [2.0, 2.0, 2.0]],
        "cell": {"bounds": [[0, 10], [0, 10], [0, 10]]},
    }
    eam_potential = _potential(tmp_path, "Cu-2019.eam.alloy")
    eam_profile = {
        "units": "metal",
        "atom_style": "atomic",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Cu": 63.546},
        "force_field": {
            "family": "eam",
            "pair_style": "eam/alloy",
            "pair_coeff": ["* * Cu-2019.eam.alloy Cu"],
            "required_packages": ["MANYBODY"],
            "files": [eam_potential],
        },
        "ensemble": {"kind": "minimize", "parameters": _minimize_parameters()},
        "dry_run": True,
    }
    eam_result = _prepare(
        tmp_path / "eam-2019", eam_profile, "lammps.minimize",
        atomic_structure, packages, runtime_version=runtime_version,
    )
    assert eam_result["technical_validation_status"] == "PASS"

    molecular_profile = {
        "units": "real",
        "atom_style": "full",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Ar": 39.948},
        "force_field": {
            "family": "molecular",
            "pair_style": "lj/cut/coul/long",
            "pair_style_arguments": ["10.0", "10.0"],
            "pair_coeff": ["1 1 0.0103 3.4"],
            "required_packages": ["MOLECULE", "KSPACE"],
            "files": [],
            "kspace_style": "pppm 1.0e-4",
        },
        "ensemble": {"kind": "npt", "parameters": _npt_parameters()},
        "dry_run": True,
    }
    molecular_structure = {
        "atoms": [
            {"element": "Ar", "position": [1, 1, 1], "charge": 0.0, "molecule_id": 1},
            {"element": "Ar", "position": [2, 2, 2], "charge": 0.0, "molecule_id": 1},
        ],
        "cell": {"bounds": [[0, 15], [0, 15], [0, 15]]},
    }
    molecular_result = _prepare(
        tmp_path / "molecular-2019", molecular_profile, "lammps.npt",
        molecular_structure, packages, runtime_version=runtime_version,
    )
    assert molecular_result["technical_validation_status"] == "PASS"

    reaxff_potential = _potential(tmp_path, "ffield-2019.reax")
    reaxff_profile = {
        "units": "real",
        "atom_style": "charge",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"C": 12.011},
        "force_field": {
            "family": "reaxff",
            "pair_style": "reaxff NULL",
            "pair_coeff": ["* * ffield-2019.reax C"],
            "required_packages": ["REAXFF"],
            "files": [reaxff_potential],
        },
        "ensemble": {"kind": "nvt", "parameters": _nvt_parameters()},
        "dry_run": True,
    }
    carbon_structure = {
        "atoms": [{"element": "C", "position": [1, 1, 1], "charge": 0.0}],
        "cell": {"bounds": [[0, 12], [0, 12], [0, 12]]},
    }
    with pytest.raises(CalculationInputError) as reaxff_error:
        _prepare(
            tmp_path / "reaxff-2019", reaxff_profile, "lammps.nvt",
            carbon_structure, packages, runtime_version=runtime_version,
        )
    assert reaxff_error.value.code == "MISSING_LAMMPS_PACKAGE"

    mace_profile = {
        "units": "metal",
        "atom_style": "atomic",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Si": 28.085},
        "force_field": {
            "family": "mace",
            "pair_style": "mace",
            "pair_coeff": ["1 1"],
            "required_packages": ["ML-MACE"],
            "files": [],
        },
        "ensemble": {"kind": "nvt", "parameters": _nvt_parameters()},
    }
    silicon_structure = {
        "elements": ["Si"], "positions": [[1, 1, 1]],
        "cell": {"bounds": [[0, 10], [0, 10], [0, 10]]},
    }
    with pytest.raises(CalculationInputError) as mace_error:
        _prepare(
            tmp_path / "mace-2019", mace_profile, "lammps.nvt",
            silicon_structure, packages, model_family="ML-MACE", runtime_version=runtime_version,
        )
    assert mace_error.value.code == "MISSING_LAMMPS_PACKAGE"



def test_lammps_builder_rejects_time_and_pressure_unit_mismatch(tmp_path):
    potential = _potential(tmp_path, "Cu.eam.alloy")
    profile = {
        "units": "metal",
        "atom_style": "atomic",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Cu": 63.546},
        "time_unit": "fs",
        "pressure_unit": "atm",
        "force_field": {
            "family": "eam",
            "pair_style": "eam/alloy",
            "pair_coeff": ["* * Cu.eam.alloy Cu"],
            "required_packages": ["MANYBODY"],
            "files": [potential],
        },
        "ensemble": {"kind": "minimize", "parameters": _minimize_parameters()},
        "dry_run": True,
    }
    structure = {
        "elements": ["Cu"],
        "positions": [[1.0, 1.0, 1.0]],
        "cell": {"bounds": [[0, 10], [0, 10], [0, 10]]},
    }
    with pytest.raises(CalculationInputError) as error:
        _prepare(tmp_path / "mismatch", profile, "lammps.minimize", structure, ["MANYBODY"])
    assert error.value.code == "LAMMPS_UNIT_MISMATCH"
    assert not (tmp_path / "mismatch" / "structure.data").exists()


def test_lammps_builder_fails_closed_on_eam_element_mapping_order(tmp_path):
    potential = _potential(tmp_path, "CuNi.eam.alloy")
    profile = {
        "units": "metal",
        "atom_style": "atomic",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Cu": 63.546, "Ni": 58.6934},
        "force_field": {
            "family": "eam",
            "pair_style": "eam/alloy",
            # Data-file ordering is alphabetical Cu,Ni; this deliberately reverses it.
            "pair_coeff": ["* * CuNi.eam.alloy Ni Cu"],
            "required_packages": ["MANYBODY"],
            "files": [potential],
        },
        "ensemble": {"kind": "minimize", "parameters": _minimize_parameters()},
        "dry_run": True,
    }
    structure = {
        "elements": ["Ni", "Cu"],
        "positions": [[1.0, 1.0, 1.0], [2.0, 2.0, 2.0]],
        "cell": {"bounds": [[0, 10], [0, 10], [0, 10]]},
    }
    with pytest.raises(CalculationInputError) as error:
        _prepare(tmp_path / "bad-mapping", profile, "lammps.minimize", structure, ["MANYBODY"])
    assert error.value.code == "LAMMPS_PAIR_COEFF_MAPPING_MISMATCH"
    assert not (tmp_path / "bad-mapping" / "structure.data").exists()


def test_lammps_unit_comments_match_native_time_and_pressure_bases(tmp_path):
    potential = _potential(tmp_path, "Cu.eam.alloy")
    profile = {
        "units": "metal",
        "atom_style": "atomic",
        "boundary": ["p", "p", "p"],
        "atom_masses": {"Cu": 63.546},
        "force_field": {
            "family": "eam",
            "pair_style": "eam/alloy",
            "pair_coeff": ["* * Cu.eam.alloy Cu"],
            "required_packages": ["MANYBODY"],
            "files": [potential],
        },
        "ensemble": {"kind": "nvt", "parameters": _nvt_parameters()},
        "dry_run": True,
    }
    structure = {
        "elements": ["Cu", "Cu"],
        "positions": [[1.0, 1.0, 1.0], [2.0, 2.0, 2.0]],
        "cell": {"bounds": [[0, 10], [0, 10], [0, 10]]},
    }
    result = _prepare(tmp_path / "units", profile, "lammps.nvt", structure, ["MANYBODY"])
    script = Path(result["input_path"]).read_text(encoding="utf-8")
    assert "# units=metal time=ps pressure=bar" in script
    assert "timestep 0.25" in script
    assert "fix __pipeline_integrator all nvt temp" in script
