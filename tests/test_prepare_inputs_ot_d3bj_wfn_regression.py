from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline_contracts.calculation_plan import CalculationPlan
from pipeline_contracts.project_pipeline import ProjectPipeline


_BUILDER_COMMIT = "2f5a65d62529ba1477a185dd6d13c9a233fbdf06"


class _Lifecycle:
    def __init__(self, plan_path: Path, plan: CalculationPlan, artifact_root: Path):
        self._stages = {
            "MODEL_APPROVAL": {
                "status": "COMPLETED",
                "outputs": {
                    "candidate_id": "candidate-h2",
                    "data_analysis_project_root": str(artifact_root),
                },
            },
            "MODEL_ARTIFACT_FREEZE": {"status": "COMPLETED", "outputs": {}},
            "CALCULATION_PLAN": {
                "status": "COMPLETED",
                "outputs": {
                    "plan_path": str(plan_path),
                    "plan_file_sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(),
                    "plan_id": plan.plan_id,
                    "plan_sha256": plan.sha256,
                },
            },
            "WORKFLOW_EXECUTION": {"status": "PENDING", "outputs": {}},
        }

    def stage(self, _run_id: str, stage_name: str):
        return self._stages[stage_name]


class _Store:
    def __init__(self):
        self.events = []

    def event(self, *args):
        self.events.append(args)


class _DataAnalysis:
    def __init__(self):
        self.registered = {}
        self.counter = 0

    def register_derived_artifact(
        self, project_root, file_path, *, source_artifact_ids, format_id,
        provenance, **_metadata,
    ):
        self.counter += 1
        artifact_id = f"prepared-input-{self.counter}"
        path = Path(file_path).resolve(strict=True)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        parent_ids = list(source_artifact_ids)
        artifact = {
            "artifact_id": artifact_id,
            "sha256": digest,
            "format_id": format_id,
            "size_bytes": path.stat().st_size,
            "parent_artifact_ids": parent_ids,
            "derived_from_artifact_ids": parent_ids,
            "provenance": dict(provenance),
        }
        self.registered[artifact_id] = path
        return {
            "artifact_id": artifact_id,
            "sha256": digest,
            "format_id": format_id,
            "artifact": artifact,
        }

    def resolve_artifact_path(self, _project_root, artifact_id):
        return str(self.registered[artifact_id])


class _FakeBuilder:
    def __init__(self, **_options):
        pass

    def build_finite_system(self, **kwargs):
        atoms = kwargs["atoms"]
        coordinates = "\n".join(
            f"      {kind} {x:.8f} {y:.8f} {z:.8f}"
            for kind, x, y, z in atoms
        )
        return f"""&GLOBAL
  PROJECT prepare_inputs_regression
  RUN_TYPE {kwargs["run_type"]}
&END GLOBAL
&FORCE_EVAL
  METHOD QS
  &DFT
    BASIS_SET_FILE_NAME {kwargs["basis_file_name"]}
    POTENTIAL_FILE_NAME {kwargs["potential_file_name"]}
    &MGRID
      CUTOFF {kwargs["cutoff_ry"]}
      REL_CUTOFF {kwargs["rel_cutoff_ry"]}
    &END MGRID
    &QS
      METHOD GPW
    &END QS
    &SCF
      EPS_SCF {kwargs["eps_scf"]}
      MAX_SCF {kwargs["max_scf"]}
      &OT
        MINIMIZER DIIS
        PRECONDITIONER FULL_ALL
      &END OT
    &END SCF
    &POISSON
      PERIODIC NONE
      PSOLVER MT
    &END POISSON
    &XC
      &XC_FUNCTIONAL {kwargs["xc_functional"]}
      &END XC_FUNCTIONAL
    &END XC
  &END DFT
  &SUBSYS
    &CELL
      ABC 18 18 18
      PERIODIC NONE
    &END CELL
    &COORD
{coordinates}
    &END COORD
    &KIND H
      BASIS_SET DZVP-MOLOPT-SR-GTH
      POTENTIAL GTH-PBE-q1
    &END KIND
  &END SUBSYS
&END FORCE_EVAL
"""


def _plan_data(project_root: Path, structure_sha: str, profile: dict) -> dict:
    return {
        "schema_version": "1.0",
        "plan_id": "prepare-inputs-ot-d3bj-wfn-regression",
        "title": "prepare-inputs OT/D3(BJ)/WFN regression",
        "scientific_question": "Verify the final generated CP2K input preserves the frozen OT and D3(BJ) settings.",
        "project_root": str(project_root),
        "structure": {
            "artifact_id": "approved-h2-structure",
            "sha256": structure_sha,
            "cell": {
                "a": 18.0, "b": 18.0, "c": 18.0,
                "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
            },
            "system_type": "isolated_molecule_closed_shell",
        },
        "method": {
            "xc": "PBE",
            "basis_set": "DZVP-MOLOPT-SR-GTH",
            "pseudopotential": "GTH-PBE",
            "kind_definitions": {
                "H": {
                    "element": "H",
                    "basis_set": "DZVP-MOLOPT-SR-GTH",
                    "potential": "GTH-PBE-q1",
                    "valence_electrons": 1,
                },
            },
            "basis_file_name": "BASIS_MOLOPT",
            "potential_file_name": "GTH_POTENTIALS",
            "cell_periodicity": "NONE",
            "poisson_periodicity": "NONE",
            "poisson_solver": "MT",
            "cutoff_ry": 400,
            "rel_cutoff_ry": 50,
            "scf": {"method": "OT", "eps_scf": 1.0e-6, "max_scf": 80},
            "ot": {
                "minimizer": "CG",
                "preconditioner": "FULL_SINGLE_INVERSE",
                "energy_gap": 0.05,
                "linesearch": "2PNT",
                "outer_scf": {"max_scf": 50},
            },
            "dispersion": {"model": "D3(BJ)"},
            "charge": 0,
            "multiplicity": 1,
            "uks": False,
            "center_coordinates": True,
            "system_type": "isolated_molecule_closed_shell",
            "band_gap_ev": 2.0,
            "is_metal": False,
        },
        "calculations": [{
            "id": "single-point",
            "operation": "cp2k.energy",
            "tool_version": "2025.2",
            "depends_on": [],
            "outputs": ["cp2k_output"],
            "output_files": {"cp2k_output": "cp2k.out"},
        }],
        "execution": {
            "backend": "ucas",
            "input_backend_id": "cp2k",
            "resources": {"profile": "ucas-cpu", "mpi_ranks": 1, "total_mem_gb": 4},
        },
        "analysis": {"operation": "dft.artifact.read", "reader_id": "cp2k-output-tools"},
        "quality_gates": {},
        "retry_policy": {"infrastructure_retries": 0},
        "metadata": {"dft_configuration_profile": profile},
    }


def test_prepare_inputs_writes_final_ot_d3bj_wfn_deck_and_checks_it(tmp_path: Path):
    project_root = tmp_path / "data-analysis-project"
    project_root.mkdir()
    run_root = tmp_path / "runs" / "prepare-inputs-regression"
    run_root.mkdir(parents=True)

    structure_path = tmp_path / "approved-h2.extxyz"
    structure_path.write_text(
        '2\n'
        'Lattice="18 0 0 0 18 0 0 0 18" '
        'Properties=species:S:1:pos:R:3:atom_id:S:1 pbc="F F F"\n'
        'H 8.630000 9.000000 9.000000 H1\n'
        'H 9.370000 9.000000 9.000000 H2\n',
        encoding="utf-8",
    )
    pytest.importorskip("ase")

    toolkit_root = os.environ.get("CHEM_SCI_TOOLKIT_SOURCE_ROOT")
    require_runtime = os.environ.get("REQUIRE_CP2K_PREPARE_E2E") == "1"
    cp2k_executable = os.environ.get("CP2K_EXECUTABLE") or shutil.which("cp2k")

    if require_runtime:
        assert toolkit_root, "CI must provide CHEM_SCI_TOOLKIT_SOURCE_ROOT"
        assert cp2k_executable, "CI must provide CP2K_EXECUTABLE or cp2k on PATH"
        from pipeline_contracts.integrations.chem_scitoolkit import build_chem_scitoolkit_integration
        integration = build_chem_scitoolkit_integration(toolkit_root)
        builder_class = integration["builder_class"]
        validator = integration["validator"]
        data_root = Path(os.environ["CP2K_DATA_DIR"]).resolve(strict=True)
        assert (data_root / "BASIS_MOLOPT").is_file()
        assert (data_root / "GTH_POTENTIALS").is_file()
        assert (data_root / "dftd3.dat").is_file()
    else:
        asset_root = tmp_path / "cp2k-data"
        asset_root.mkdir()
        (asset_root / "BASIS_MOLOPT").write_text("basis fixture\n", encoding="utf-8")
        (asset_root / "GTH_POTENTIALS").write_text("potential fixture\n", encoding="utf-8")
        (asset_root / "dftd3.dat").write_text("D3 fixture\n", encoding="utf-8")
        data_root = asset_root
        builder_class = _FakeBuilder
        validator = lambda **_kwargs: {"status": "passed", "errors": 0, "warnings": 0}

    basis_path = data_root / "BASIS_MOLOPT"
    potential_path = data_root / "GTH_POTENTIALS"
    basis_sha = hashlib.sha256(basis_path.read_bytes()).hexdigest()
    potential_sha = hashlib.sha256(potential_path.read_bytes()).hexdigest()
    profile = {
        "status": "VALIDATED_FOR_SCOPE",
        "basis_potential_compatibility": "VERIFIED",
        "basis_potential_compatibility_evidence_id": "compatibility-evidence",
        "basis_potential_compatibility_evidence_sha256": "a" * 64,
        "runtime_validation_status": "PASS",
        "runtime_evidence_id": "runtime-evidence",
        "runtime_evidence_sha256": "b" * 64,
        "runtime_cp2k_version": "2025.2",
        "supported_cp2k_versions": ["2025.2"],
        "basis_potential_file_paths": {
            "basis": [str(basis_path)],
            "potential": [str(potential_path)],
        },
        "basis_potential_file_sha256": {
            "basis": [basis_sha],
            "potential": [potential_sha],
        },
        "basis_potential_file_evidence_ids": {
            "basis": ["basis-evidence"],
            "potential": ["potential-evidence"],
        },
        "source_evidence_ids": [
            "compatibility-evidence", "runtime-evidence", "basis-evidence",
            "potential-evidence", "convergence-evidence",
        ],
        "convergence_status": {
            "evidence_id": "convergence-evidence",
            "report_sha256": "c" * 64,
        },
    }

    structure_sha = hashlib.sha256(structure_path.read_bytes()).hexdigest()
    plan_raw = _plan_data(project_root, structure_sha, profile)
    plan = CalculationPlan.from_mapping(plan_raw)
    plan.require_valid()
    plan_path = run_root / "calculation_plan.json"
    plan_path.write_text(json.dumps(plan_raw, sort_keys=True), encoding="utf-8")

    parent_wfn = tmp_path / "parent-RESTART.wfn"
    parent_wfn.write_bytes(b"verified parent WFN fixture")
    parent_sha = hashlib.sha256(parent_wfn.read_bytes()).hexdigest()
    restart_bindings = {
        "wfn_artifact": {
            "role": "wfn",
            "artifact_id": "parent-wfn-artifact",
            "sha256": parent_sha,
            "parent_run_id": "parent-run-001",
            "file_name": parent_wfn.name,
            "shared_filesystem_path": "/shared/parent-RESTART.wfn",
        },
    }

    pipeline = object.__new__(ProjectPipeline)
    pipeline.lifecycle = _Lifecycle(plan_path, plan, project_root)
    pipeline.store = _Store()
    pipeline._run_root = lambda _run_id: run_root
    approval = {
        "candidate_id": "candidate-h2",
        "artifact_id": "approved-h2-structure",
        "structure_sha256": structure_sha,
    }
    candidate = {"candidate_id": "candidate-h2", "target_id": "H2"}
    pipeline._approved_model_inputs = lambda *_args, **_kwargs: (
        approval, candidate, structure_path, project_root,
    )

    toolkit = {
        "status": "AVAILABLE",
        "api_commit": _BUILDER_COMMIT,
        "api_repository": "Tuzhidingdong/chem-scitoolkit",
        "library_version": "pinned-test",
        "builder_class": builder_class,
        "validator": validator,
    }
    data_analysis = _DataAnalysis()
    result = pipeline.prepare_cp2k_inputs(
        "prepare-inputs-regression",
        data_analysis_api=data_analysis,
        chem_scitoolkit=toolkit,
        data_analysis_project_root=project_root,
        input_generation_tier="Balanced",
        restart_bindings=restart_bindings,
        restart_local_paths={"wfn": parent_wfn},
        expected_parent_run_id="parent-run-001",
    )

    assert result["status"] == "PREPARED_AND_REGISTERED", result
    input_path = Path(result["input_path"])
    assert input_path.is_file()
    deck = input_path.read_text(encoding="utf-8")
    dft_match = re.search(r"(?ims)^\s*&DFT\b.*?^\s*&END DFT\b", deck)
    assert dft_match, "generated input is missing a complete &DFT section"
    print("PREPARE_INPUTS_FINAL_DFT_SECTION_BEGIN")
    print(dft_match.group(0))
    print("PREPARE_INPUTS_FINAL_DFT_SECTION_END")

    assert re.search(r"(?m)^\s*MINIMIZER CG$", deck)
    assert re.search(r"(?m)^\s*PRECONDITIONER FULL_SINGLE_INVERSE$", deck)
    assert re.search(r"(?m)^\s*ENERGY_GAP 0\.05$", deck)
    assert re.search(r"(?m)^\s*LINESEARCH 2PNT$", deck)
    assert re.search(r"(?m)^\s*&OUTER_SCF\s*$", deck)
    assert re.search(r"(?m)^\s*MAX_SCF 50$", deck)
    assert len(re.findall(r"(?m)^\s*&OUTER_SCF\b", deck)) == 1
    assert len(re.findall(r"(?m)^\s*&END OUTER_SCF\b", deck)) == 1
    assert "PRECO\n" not in deck
    assert "NDITIONER FULL_ALL" not in deck

    assert "TYPE DFTD3(BJ)" in deck
    assert "REFERENCE_FUNCTIONAL PBE" in deck
    assert "PARAMETER_FILE_NAME dftd3.dat" in deck
    assert re.search(r"(?m)^\s*R_CUTOFF\s+15(?:\.0+)?$", deck)

    wfn_reference = re.search(r"(?m)^\s*WFN_RESTART_FILE_NAME\s+(\S+)$", deck)
    assert wfn_reference and wfn_reference.group(1) == "/shared/parent-RESTART.wfn"
    assert "WFN_RESTART_FILE_NAME" not in re.search(
        r"(?ims)^\s*&SCF\b.*?^\s*&END SCF\b", deck
    ).group(0)

    linter = result["parser_linter_result"]
    assert linter.get("status") == "passed", linter
    errors = linter.get("errors", 0)
    assert errors == 0 or errors == [] or errors is None, linter
    assert result["execution_status"] == "NOT_STARTED"
    assert result["scheduler_submission"] == "NOT_REQUESTED"

    # The pinned CI lane executes the actual cp2klint validator and CP2K parser
    # against these final bytes. Local unit runs retain the same final-deck checks.
    if require_runtime:
        checked = subprocess.run(
            [cp2k_executable, "--check", "-i", str(input_path)],
            check=False, capture_output=True, text=True, timeout=180,
        )
        assert checked.returncode == 0, checked.stdout + "\n" + checked.stderr
