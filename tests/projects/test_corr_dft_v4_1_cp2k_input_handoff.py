from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms
from ase.io import write

from pipeline_contracts.calculation_input import (
    prepare_calculation_input,
    write_prepared_calculation_input_handoff,
)
from pipeline_contracts.calculation_plan import CalculationPlan


class _MockCP2KBuilder:
    """Test-only generator that exercises the real CP2K CalculationInput backend."""

    def __init__(self, cell_size: float, mgrid: dict):
        self.cell_size = float(cell_size)
        self.mgrid = dict(mgrid)
        self.last_arguments = None

    def build_finite_system(self, **kwargs):
        self.last_arguments = dict(kwargs)
        assert kwargs["run_type"] == "GEO_OPT"
        assert kwargs["cell_periodicity"] == "NONE"
        assert kwargs["center_coordinates"] is False
        atom_lines = "\n".join(
            f"      {kind} {x:.8f} {y:.8f} {z:.8f}"
            for kind, x, y, z in kwargs["atoms"]
        )
        return (
            "&GLOBAL\n"
            "  PROJECT v41_handoff_test\n"
            "  RUN_TYPE GEO_OPT\n"
            "&END GLOBAL\n"
            "&FORCE_EVAL\n"
            "  METHOD QS\n"
            "  &DFT\n"
            f"    BASIS_SET_FILE_NAME {kwargs['basis_file_name']}\n"
            f"    POTENTIAL_FILE_NAME {kwargs['potential_file_name']}\n"
            "    &MGRID\n"
            f"      CUTOFF {self.mgrid['cutoff_ry']:g}\n"
            f"      REL_CUTOFF {self.mgrid['relative_cutoff_ry']:g}\n"
            "    &END MGRID\n"
            "    &SCF\n"
            "      EPS_SCF 1.0E-6\n"
            "      MAX_SCF 100\n"
            "      &OT\n"
            "        MINIMIZER DIIS\n"
            "        PRECONDITIONER FULL_ALL\n"
            "      &END OT\n"
            "      &OUTER_SCF\n"
            "        EPS_SCF 1.0E-6\n"
            "        MAX_SCF 20\n"
            "      &END OUTER_SCF\n"
            "    &END SCF\n"
            "    &POISSON\n"
            "      PERIODIC NONE\n"
            "      PSOLVER MT\n"
            "    &END POISSON\n"
            "  &END DFT\n"
            "  &SUBSYS\n"
            "    &TOPOLOGY\n"
            "      &CENTER_COORDINATES\n"
            "      &END CENTER_COORDINATES\n"
            "    &END TOPOLOGY\n"
            "    &CELL\n"
            f"      ABC {self.cell_size:g} {self.cell_size:g} {self.cell_size:g}\n"
            "      PERIODIC NONE\n"
            "      CENTER_COORDINATES F\n"
            "    &END CELL\n"
            "    &COORD\n"
            f"{atom_lines}\n"
            "    &END COORD\n"
            "    &KIND C\n"
            "      ELEMENT C\n"
            "      BASIS_SET DZVP-MOLOPT-SR-GTH\n"
            "      POTENTIAL GTH-PBE-q4\n"
            "    &END KIND\n"
            "  &END SUBSYS\n"
            "&END FORCE_EVAL\n"
            "&MOTION\n"
            "  &GEO_OPT\n"
            "    MAX_ITER 20\n"
            "  &END GEO_OPT\n"
            "&END MOTION\n"
        )


def _plan(structure_path: Path, cell_size: float, mgrid: dict) -> CalculationPlan:
    return CalculationPlan.from_mapping({
        "schema_version": "1.0",
        "plan_id": "corr-dft-v4-1-cp2k-handoff-test",
        "title": "v4.1 CP2K handoff integration test",
        "scientific_question": "Verify generated finite-system CP2K input custody and handoff",
        "project_root": str(structure_path.parent),
        "structure": {
            "path": str(structure_path),
            "cell": {"a": cell_size, "b": cell_size, "c": cell_size,
                     "alpha": 90.0, "beta": 90.0, "gamma": 90.0},
            "system_type": "finite_cluster",
        },
        "method": {
            "xc": "PBE",
            "basis_set": "DZVP-MOLOPT-SR-GTH",
            "pseudopotential": "GTH-PBE-q4",
            "cutoff_ry": int(mgrid["cutoff_ry"]),
            "rel_cutoff_ry": int(mgrid["relative_cutoff_ry"]),
            "scf": {"method": "OT", "eps_scf": 1.0e-6, "max_scf": 100},
            "charge": 0,
            "multiplicity": 1,
            "kind_definitions": {
                "C": {
                    "element": "C",
                    "basis_set": "DZVP-MOLOPT-SR-GTH",
                    "potential": "GTH-PBE-q4",
                }
            },
            "basis_set_file_name": ["BASIS_MOLOPT", "BASIS_MOLOPT_UCL"],
            "potential_file_name": "GTH_POTENTIALS",
            "poisson_solver": "MT",
            "cell_periodicity": "NONE",
            "poisson_periodicity": "NONE",
            "uks": False,
            "center_coordinates": False,
            "system_type": "finite_cluster",
            "is_metal": False,
        },
        "calculations": [{
            "id": "geo-opt",
            "operation": "cp2k.geo_opt",
            "tool_version": "2026.1",
            "output_files": {
                "cp2k_output": "cp2k.out",
                "optimized_structure": "optimized_structure.xyz",
            },
        }],
        "execution": {
            "backend": "ucas",
            "input_backend_id": "cp2k",
            "resources": {"profile": "test-cpu"},
        },
        "analysis": {"operation": "geometry_optimization"},
        "quality_gates": {"geo_opt_converged": {"required": True}},
        "retry_policy": {"infrastructure_retries": 0},
        "metadata": {"data_classification": "SYNTHETIC_TEST_ONLY"},
    })


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_v41_cp2k_input_generation_and_immutable_handoff_package(tmp_path: Path):
    pytest.importorskip("ase")
    recipe_root = Path(__file__).resolve().parents[2] / "projects" / "corr_dft_v4_1" / "recipes"
    wp2 = json.loads((recipe_root / "wp2_fixed_grid_slicing.json").read_text(encoding="utf-8"))
    cell_size = float(wp2["slicing"]["default_cell_angstrom"])
    mgrid = dict(wp2["slicing"]["mgrid_parameters"])
    positions = [
        [
            cell_size * (0.25 + 0.10 * ix),
            cell_size * (0.30 + 0.10 * iy),
            cell_size * (0.30 + 0.10 * iz),
        ]
        for ix in range(5) for iy in range(5) for iz in range(3)
    ][:70]
    atoms = Atoms("C70", positions=positions, cell=[cell_size] * 3, pbc=False)
    structure_path = tmp_path / "v41-cp2k-mapped-structure.extxyz"
    atoms.new_array(
        "atom_id",
        np.asarray(
            [f"synthetic-test-carbon-{index:03d}" for index in range(len(atoms))],
            dtype="U32",
        ),
    )
    write(structure_path, atoms, format="extxyz")

    structure_sha = _sha(structure_path)
    plan = _plan(structure_path, cell_size, mgrid)
    builder = _MockCP2KBuilder(cell_size, mgrid)

    def fake_linter(input_path):
        deck = Path(input_path).read_text(encoding="utf-8")
        assert "RUN_TYPE GEO_OPT" in deck
        assert "PERIODIC NONE" in deck
        assert f"CUTOFF {mgrid['cutoff_ry']:g}" in deck
        assert f"REL_CUTOFF {mgrid['relative_cutoff_ry']:g}" in deck
        assert f"ABC {cell_size:g} {cell_size:g} {cell_size:g}" in deck
        assert "BASIS_SET_FILE_NAME BASIS_MOLOPT BASIS_MOLOPT_UCL" in deck
        assert "POTENTIAL_FILE_NAME GTH_POTENTIALS" in deck
        return {"status": "PASS", "passed": True, "diagnostics": []}

    prepared = prepare_calculation_input(
        plan,
        run_id="corr-dft-v4-1-test-run",
        target_id="cu20",
        structure_ref={
            "artifact_id": "SYNTHETIC-STRUCTURE-ARTIFACT",
            "sha256": structure_sha,
            "format_id": "extxyz",
        },
        output_path=tmp_path / "generated" / "cu20_geo_opt.inp",
        context={
            "atoms": atoms,
            "cp2k_builder": builder,
            "cp2k_validator": fake_linter,
            "resources": {"total_mem_gb": 16.0, "mpi_ranks": 4},
            "project_name": "v41_cu20",
        },
    )

    assert prepared["technical_validation_status"] == "PASS"
    assert prepared["generator_called"] is True
    assert prepared["execution_authorized"] is False
    assert prepared["scientifically_approved"] is False
    assert prepared["calculation_input"]["validation_status"] == "PASS"
    assert prepared["input_sha256"] == _sha(Path(prepared["input_path"]))
    assert builder.last_arguments["basis_file_name"] == "BASIS_MOLOPT BASIS_MOLOPT_UCL"
    assert builder.last_arguments["potential_file_name"] == "GTH_POTENTIALS"

    basis = tmp_path / "BASIS_MOLOPT.synthetic-test"
    basis_ucl = tmp_path / "BASIS_MOLOPT_UCL.synthetic-test"
    potential = tmp_path / "GTH_POTENTIALS.synthetic-test"
    basis.write_bytes(b"SYNTHETIC TEST BASIS BYTES - NOT FOR CP2K EXECUTION\n")
    basis_ucl.write_bytes(b"SYNTHETIC TEST AUXILIARY BASIS BYTES - NOT FOR CP2K EXECUTION\n")
    potential.write_bytes(b"SYNTHETIC TEST POTENTIAL BYTES - NOT FOR CP2K EXECUTION\n")

    handoff = write_prepared_calculation_input_handoff(
        prepared,
        tmp_path / "prepared-cp2k-handoff",
        project_id="corr-dft-v4-1",
        plan_id=plan.plan_id,
        plan_sha256=plan.sha256,
        data_classification="SYNTHETIC_TEST_ONLY",
        dependencies={
            "basis": [
                {
                    "path": str(basis),
                    "sha256": _sha(basis),
                    "evidence_id": "SYNTHETIC-TEST-BASIS-SOURCE",
                },
                {
                    "path": str(basis_ucl),
                    "sha256": _sha(basis_ucl),
                    "evidence_id": "SYNTHETIC-TEST-BASIS-UCL-SOURCE",
                },
            ],
            "potential": {
                "path": str(potential),
                "sha256": _sha(potential),
                "evidence_id": "SYNTHETIC-TEST-POTENTIAL-SOURCE",
            },
        },
    )
    manifest = handoff["manifest"]
    package_root = Path(handoff["handoff_dir"])

    assert handoff["status"] == "PREPARED_NOT_REGISTERED"
    assert manifest["handoff_status"] == "PREPARED_NOT_REGISTERED"
    assert manifest["project_id"] == "corr-dft-v4-1"
    assert manifest["plan_sha256"] == plan.sha256
    assert manifest["input"]["sha256"] == prepared["input_sha256"]
    assert _sha(package_root / manifest["input"]["path"]) == prepared["input_sha256"]
    assert _sha(package_root / "calculation_input.json") == manifest["input"]["calculation_input_sha256"]
    assert [item["role"] for item in manifest["dependencies"]].count("basis") == 2
    assert [item["role"] for item in manifest["dependencies"]].count("potential") == 1
    for item in manifest["dependencies"]:
        assert _sha(package_root / item["path"]) == item["sha256"]
        assert item["source_evidence_id"].startswith("SYNTHETIC-TEST-")
    assert manifest["artifact_registration_status"] == "NOT_PERFORMED"
    assert manifest["execution_authorized"] is False
    assert manifest["scientifically_approved"] is False
    assert handoff["artifact_registered"] is False

    # Handoff bytes are immutable and tampering is detectable by the recorded digest.
    input_path = package_root / manifest["input"]["path"]
    input_path.write_bytes(input_path.read_bytes() + b"!tamper")
    assert _sha(input_path) != manifest["input"]["sha256"]
    stored_manifest = json.loads((package_root / "handoff_manifest.json").read_text(encoding="utf-8"))
    assert stored_manifest["input"]["sha256"] == manifest["input"]["sha256"]


def test_project_profile_asset_verifier_accepts_multiple_basis_files_with_individual_sha_and_evidence(tmp_path: Path):
    from pipeline_contracts.project_pipeline import _verify_cp2k_basis_potential_assets

    basis_a = tmp_path / "BASIS_MOLOPT"
    basis_b = tmp_path / "BASIS_MOLOPT_UCL"
    potential = tmp_path / "GTH_POTENTIALS"
    basis_a.write_bytes(b"synthetic basis one")
    basis_b.write_bytes(b"synthetic basis two")
    potential.write_bytes(b"synthetic potential")

    verified = _verify_cp2k_basis_potential_assets({
        "source_evidence_ids": ["BASIS-EVIDENCE-A", "BASIS-EVIDENCE-B", "POTENTIAL-EVIDENCE"],
        "basis_potential_file_paths": {
            "basis": [str(basis_a), str(basis_b)],
            "potential": str(potential),
        },
        "basis_potential_file_sha256": {
            "basis": [_sha(basis_a), _sha(basis_b)],
            "potential": _sha(potential),
        },
        "basis_potential_file_evidence_ids": {
            "basis": ["BASIS-EVIDENCE-A", "BASIS-EVIDENCE-B"],
            "potential": "POTENTIAL-EVIDENCE",
        },
    })
    assert [item["sha256"] for item in verified["basis"]] == [_sha(basis_a), _sha(basis_b)]
    assert [item["evidence_id"] for item in verified["basis"]] == [
        "BASIS-EVIDENCE-A", "BASIS-EVIDENCE-B",
    ]
    assert verified["potential"]["sha256"] == _sha(potential)
