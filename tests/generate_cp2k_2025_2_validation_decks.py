from __future__ import annotations

import argparse
import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline_contracts.cp2k_electronic_workflows import prepare_cdd_fragment_inputs, prepare_fukui_single_points
from pipeline_contracts.cp2k_input_policy import apply_cp2k_electronic_properties_policy
from pipeline_contracts.cp2k_ast_guard import validate_cp2k_deck_syntax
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


def _broken_symmetry_deck() -> str:
    """Build a two-site UKS/BS syntax case entirely on a parsed CP2K AST."""
    from pipeline_contracts.cp2k_ast_builder import parse_to_ast, upsert_kind_bs, serialize_ast

    deck = ENERGY_DECK.replace(
        "      H 6.000000 6.000000 6.000000",
        "      H_A 6.000000 6.000000 6.000000",
    ).replace(
        "      H 6.740000 6.000000 6.000000",
        "      H_B 6.740000 6.000000 6.000000",
    )
    tree = parse_to_ast(deck)
    subsys = tree["force_eval"]["subsys"]
    kind = subsys["kind"]
    if not isinstance(kind, dict):
        raise RuntimeError("expected one simplified KIND section in CP2K syntax fixture")
    if "H" in kind and isinstance(kind["H"], dict):
        kind_values = copy.deepcopy(kind["H"])
    else:
        kind_values = {key: copy.deepcopy(value) for key, value in kind.items() if key != "_"}
    # Repeated KIND sections are represented by the simplified parser as
    # a section-parameter mapping; keep that shape rather than nesting H
    # as a keyword inside each KIND record.
    subsys["kind"] = {
        "H_A": copy.deepcopy(kind_values),
        "H_B": copy.deepcopy(kind_values),
    }
    upsert_kind_bs(tree, "H_A", {
        "alpha": {"nel": 1, "l": 0, "n": 1},
        "beta": {"nel": 0, "l": 0, "n": 1},
    })
    upsert_kind_bs(tree, "H_B", {
        "alpha": {"nel": 0, "l": 0, "n": 1},
        "beta": {"nel": 1, "l": 0, "n": 1},
    })
    return serialize_ast(tree)


def _interface_sccs_fixed_restart_deck() -> str:
    """Representative periodic interface AST fixture for CP2K 2025.2 --check."""
    from pipeline_contracts.cp2k_ast_builder import (
        parse_to_ast,
        upsert_interface_sections,
        upsert_keyword,
        upsert_section,
        serialize_ast,
    )

    tree = parse_to_ast(ENERGY_DECK)
    tree["global"]["run_type"] = "GEO_OPT"
    upsert_keyword(tree, "force_eval.subsys.cell", "abc", [12.0, 12.0, 24.0])
    upsert_keyword(tree, "force_eval.subsys.cell", "periodic", "XY")
    upsert_keyword(tree, "force_eval.dft.poisson", "poisson_solver", "MT")
    upsert_keyword(tree, "force_eval.dft.poisson", "periodic", "XY")
    upsert_section(tree, "motion.geo_opt", {"type": "MINIMIZATION"}, replace=True)
    upsert_interface_sections(
        tree,
        sccs={
            "method": "ANDREUSSI",
            "relative_permittivity": 78.36,
            "alpha": 0.0,
            "beta": 0.0,
            "gamma": 0.0,
            "eps_sccs": 1.0e-6,
            "max_iter": 100,
        },
        fixed_atom_indices=[0],
        atom_count=2,
        components_to_fix="XYZ",
        restart_history={"each_geo_opt": 5},
    )
    return serialize_ast(tree)



def generate(output_dir: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    generated: dict[str, str] = {
        "energy.inp": ENERGY_DECK,
        "interface-sccs-fixed-restart.inp": _interface_sccs_fixed_restart_deck(),
    }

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

    # Independent broken-symmetry KIND/BS parsing case.
    generated["broken-symmetry-energy.inp"] = _broken_symmetry_deck()

    # Fukui N/N-1/N+1 frozen-coordinate set; H2 has electron counts 2/1/3.
    fukui = prepare_fukui_single_points(
        {"elements": ["H", "H"], "positions": [[6.0, 6.0, 6.0], [6.74, 6.0, 6.0]]},
        ENERGY_DECK,
        system_label="cp2k_2025_2_fukui",
        electronic_properties={"e_density_cube": True, "v_hartree_cube": True, "molden": True},
    )
    for role, deck in fukui["inputs"].items():
        generated[f"fukui-{role}.inp"] = deck

    paths: list[Path] = []
    for filename, deck in generated.items():
        syntax = validate_cp2k_deck_syntax(deck, cp2k_version="2025.2", strict=True)
        if syntax.get("status") != "PASS":
            detail = "; ".join(syntax.get("errors") or [str(syntax.get("status"))])
            raise RuntimeError(f"{filename} failed CP2K 2025.2 AST/cp2klint gate: {detail}")
        path = output_dir / filename
        path.write_text(deck, encoding="utf-8", newline="\n")
        paths.append(path)
    if len(paths) != 12:
        raise RuntimeError(f"expected twelve CP2K syntax decks, generated {len(paths)}")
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
