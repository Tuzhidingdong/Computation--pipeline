from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from pipeline_contracts.integrations.chem_scitoolkit import build_chem_scitoolkit_integration


_DECK = """&GLOBAL
  PROJECT d3bj_runtime_regression
  RUN_TYPE ENERGY
&END GLOBAL
&FORCE_EVAL
  METHOD QS
  &DFT
    BASIS_SET_FILE_NAME BASIS_MOLOPT
    POTENTIAL_FILE_NAME GTH_POTENTIALS
    &MGRID
      CUTOFF 400
      REL_CUTOFF 50
    &END MGRID
    &QS
      METHOD GPW
    &END QS
    &SCF
      EPS_SCF 1.0E-7
      MAX_SCF 80
      &OT
        MINIMIZER DIIS
      &END OT
    &END SCF
    &POISSON
      PERIODIC NONE
      PSOLVER WAVELET
    &END POISSON
    &XC
      &XC_FUNCTIONAL PBE
      &END XC_FUNCTIONAL
      &VDW_POTENTIAL
        POTENTIAL_TYPE PAIR_POTENTIAL
        &PAIR_POTENTIAL
          TYPE DFTD3(BJ)
          REFERENCE_FUNCTIONAL PBE
          PARAMETER_FILE_NAME dftd3.dat
          R_CUTOFF 15.0
        &END PAIR_POTENTIAL
      &END VDW_POTENTIAL
    &END XC
  &END DFT
  &SUBSYS
    &CELL
      ABC 20 20 20
      PERIODIC NONE
    &END CELL
    &COORD
      H 9.630000 10.000000 10.000000
      H 10.370000 10.000000 10.000000
    &END COORD
    &KIND H
      BASIS_SET DZVP-MOLOPT-SR-GTH
      POTENTIAL GTH-PBE-q1
    &END KIND
  &END SUBSYS
&END FORCE_EVAL
"""


def test_cp2klint_cp2k_check_and_real_d3bj_energy(tmp_path: Path):
    executable = os.environ.get("CP2K_EXECUTABLE") or shutil.which("cp2k")
    toolkit_root = os.environ.get("CHEM_SCI_TOOLKIT_SOURCE_ROOT")
    if not executable or not toolkit_root:
        pytest.skip("CP2K_EXECUTABLE and pinned CHEM_SCI_TOOLKIT_SOURCE_ROOT are required")

    input_path = tmp_path / "d3bj.inp"
    input_path.write_text(_DECK, encoding="utf-8")

    integration = build_chem_scitoolkit_integration(toolkit_root)
    lint_result = integration["validator"](input_path=input_path)
    assert isinstance(lint_result, dict), lint_result
    assert lint_result.get("passed") is True or str(lint_result.get("status", "")).lower() in {
        "pass", "passed", "valid", "validated", "success", "ok",
    }, lint_result

    checked = subprocess.run(
        [executable, "--check", "-i", str(input_path)],
        check=False, capture_output=True, text=True, timeout=180,
    )
    assert checked.returncode == 0, checked.stdout + "\n" + checked.stderr

    completed = subprocess.run(
        [executable, "-i", str(input_path), "-o", str(tmp_path / "d3bj.out")],
        check=False, capture_output=True, text=True, timeout=300,
        env={**os.environ, "OMP_NUM_THREADS": "1"},
    )
    output_path = tmp_path / "d3bj.out"
    output = output_path.read_text(encoding="utf-8", errors="replace") if output_path.exists() else (
        completed.stdout + "\n" + completed.stderr
    )
    assert completed.returncode == 0, output[-6000:]
    assert "PROGRAM ENDED AT" in output, output[-6000:]
    assert "Dispersion energy" in output, output[-6000:]
