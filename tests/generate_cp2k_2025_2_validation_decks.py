from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline_contracts.cp2k_electronic_workflows import prepare_cdd_fragment_inputs
from pipeline_contracts.cp2k_input_policy import apply_cp2k_electronic_properties_policy
from pipeline_contracts.cp2k_vibrational_workflows import build_cp2k_vibrational_input


ENERGY_DECK = """&GLOBAL
  PROJECT cp2k_2025_2_syntax
  RUN_TYPE ENERGY
&END GLOBAL
&FORCE_EVAL
  METHOD QS
  &DFT
    BASIS_SET_FILE_NAME BASIS_MOLOPT
    POTENTIAL_FILE_NAME GTH_POTENTIALS
    CHARGE 0
    MULTIPLICITY 1
    UKS .TRUE.
    &MGRID
      CUTOFF 400
      REL_CUTOFF 60
    &END MGRID
    &QS
      METHOD GPW
    &END QS
    &SCF
      SCF_GUESS ATOMIC
      EPS_SCF 1.0E-6
      MAX_SCF 80
      &OT
        MINIMIZER DIIS
        PRECONDITIONER FULL_ALL
      &END OT
    &END SCF
    &POISSON
      POISSON_SOLVER WAVELET
      PERIODIC NONE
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
          R_CUTOFF 15
        &END PAIR_POTENTIAL
      &END PAIR_POTENTIAL
    &END VDW_POTENTIAL
    &END XC
  &END DFT
  &SUBSYS
    &CELL
      ABC 14.0 14.0 14.0
      PERIODIC NONE
    &END CELL
    &COORD
      UNIT ANGSTROM
      H 6.000000 6.000000 6.000000
      H 6.740000 6.000000 6.000000
    &END COORD
    &KIND H
      ELEMENT H
      BASIS_SET DZVP-MOLOPT-SR-GTH
      POTENTIAL GTH-PBE-q1
    &END KIND
  &END SUBSYS
&END FORCE_EVAL
"""

GEO_OPT_DECK = ENERGY_DECK.replace(
    "RUN_TYPE ENERGY", "RUN_TYPE GEO_OPT", 1
) + """&MOTION
  &GEO_OPT
    TYPE MINIMIZATION
  &END GEO_OPT
&END MOTION
"""

FINAL_FRAME_XYZ = """2
H2 final geometry
H 6.000000 6.000000 6.000000
H 6.740000 6.000000 6.000000
"""


def generate(output_dir: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    generated: dict[str, str] = {}

    electronic = apply_cp2k_electronic_properties_policy(
        ENERGY_DECK,
        pdos=True,
        pdos_nlumo=4,
        ldos_groups=[
            {"group_label": "all-hydrogen", "atom_indices_1based": [1, 2]},
        ],
        e_density_cube=True,
        v_hartree_cube=True,
        molden=True,
    )
    generated["full-electronic.inp"] = electronic["deck"]

    fragments = prepare_cdd_fragment_inputs(
        ENERGY_DECK,
        fragment_a_indices=[0],
        fragment_b_indices=[1],
        charge_a=0,
        mult_a=2,
        charge_b=0,
        mult_b=2,
        system_label="cp2k_2025_2_cdd",
        electronic_properties={
            "e_density_cube": True,
            "v_hartree_cube": True,
            "molden": True,
        },
    )
    generated["cdd-complex-ab.inp"] = fragments["inputs"]["complex_ab"]
    generated["cdd-fragment-a.inp"] = fragments["inputs"]["fragment_a"]
    generated["cdd-fragment-b.inp"] = fragments["inputs"]["fragment_b"]

    full_vibration, _ = build_cp2k_vibrational_input(
        GEO_OPT_DECK, FINAL_FRAME_XYZ
    )
    partial_vibration, _ = build_cp2k_vibrational_input(
        GEO_OPT_DECK,
        FINAL_FRAME_XYZ,
        active_atom_indices_0based=[0],
    )
    generated["vibrational-full-hessian.inp"] = full_vibration
    generated["vibrational-partial-hessian.inp"] = partial_vibration

    paths: list[Path] = []
    for filename, deck in generated.items():
        path = output_dir / filename
        path.write_text(deck, encoding="utf-8", newline="\n")
        paths.append(path)
    if len(paths) != 6:
        raise RuntimeError(f"expected six CP2K syntax decks, generated {len(paths)}")
    return paths


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    paths = generate(args.output_dir)
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
