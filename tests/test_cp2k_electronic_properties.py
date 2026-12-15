from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

import pytest

from pipeline_contracts.cp2k_ast_builder import (
    parse_to_ast,
    upsert_section,
    upsert_keyword,
    upsert_kind_bs,
    remove_section,
    serialize_ast,
)
from pipeline_contracts.cp2k_input_policy import (
    CP2KInputPolicyError,
    apply_cp2k_electronic_properties_policy,
    apply_cp2k_input_policy,
)
from pipeline_contracts.cp2k_electronic_workflows import (
    CP2KElectronicWorkflowError,
    prepare_cdd_fragment_inputs,
    prepare_fukui_single_points,
    validate_electronic_properties_handoff_manifest,
)


SYNTHETIC_ENERGY_DECK = """&GLOBAL
  PROJECT synthetic
  RUN_TYPE ENERGY
&END GLOBAL
&FORCE_EVAL
  METHOD QS
  &DFT
    CHARGE 0
    MULTIPLICITY 1
    &MGRID
      CUTOFF 500
      REL_CUTOFF 60
    &END MGRID
    &QS
      METHOD GPW
    &END QS
    &SCF
      EPS_SCF 1.0E-6
      MAX_SCF 80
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
          R_CUTOFF 15
        &END PAIR_POTENTIAL
      &END VDW_POTENTIAL
    &END XC
    &PRINT
      &MULLIKEN
      &END MULLIKEN
      &HIRSHFELD
      &END HIRSHFELD
    &END PRINT
  &END DFT
  &SUBSYS
    &TOPOLOGY
      &CENTER_COORDINATES T
      &END CENTER_COORDINATES
    &END TOPOLOGY
    &CELL
      ABC 30 30 30
      PERIODIC NONE
    &END CELL
    &COORD
      H 0.000000 0.000000 0.000000
      H 0.740000 0.000000 0.000000
    &END COORD
    &KIND H
      BASIS_SET DZVP-MOLOPT-SR-GTH
      POTENTIAL GTH-PBE-q1
    &END KIND
  &END SUBSYS
&END FORCE_EVAL
"""


def _coordinate_rows(deck: str) -> list[str]:
    match = re.search(
        r"(?ims)^[ \t]*&COORD\b[^\r\n]*\r?\n(.*?)^[ \t]*&END\s+COORD\b",
        deck,
    )
    assert match is not None
    return [line.strip() for line in match.group(1).splitlines() if line.strip()]


def _section_count(deck: str, name: str) -> int:
    return len(re.findall(rf"(?im)^[ \t]*&{re.escape(name)}\b", deck))


def _cell_lengths(deck: str) -> tuple[float, float, float]:
    """Return physical cell-vector lengths from the CP2K 2025.2 AST."""
    tree = parse_to_ast(deck)
    cell = tree["force_eval"]["subsys"]["cell"]
    if "abc" in cell:
        return tuple(float(value) for value in cell["abc"])
    vectors = [cell[axis] for axis in ("a", "b", "c")]
    return tuple(
        sum(float(component) ** 2 for component in vector) ** 0.5
        for vector in vectors
    )


def _ldos_atom_lists(deck: str) -> list[list[int]]:
    blocks = re.findall(
        r"(?ims)^[ \t]*&LDOS\b[^\r\n]*\r?\n(.*?)^[ \t]*&END\s+LDOS\b",
        deck,
    )
    atom_lists = []
    for body in blocks:
        values = re.findall(r"(?im)^[ \t]*LIST\s+([^!\r\n]+)", body)
        assert len(values) == 1
        atom_lists.append([int(value) for value in values[0].split()])
    return atom_lists


def test_energy_policy_preserves_absolute_geometry_and_never_centers():
    result = apply_cp2k_input_policy(
        SYNTHETIC_ENERGY_DECK,
        system={"atom_count": 2},
        task_type="ENERGY",
        coordinates=[(0.0, 0.0, 0.0), (0.74, 0.0, 0.0)],
        poisson_solver="WAVELET",
    )
    deck = result["deck"]

    assert not re.search(r"(?im)^[ \t]*&CENTER_COORDINATES\b", deck)
    assert _cell_lengths(deck) == pytest.approx((30.0, 30.0, 30.0))
    assert "CUTOFF 500" in deck
    assert "REL_CUTOFF 60" in deck
    assert _coordinate_rows(deck) == _coordinate_rows(SYNTHETIC_ENERGY_DECK)
    assert "TYPE DFTD3(BJ)" in deck
    assert result["energy_geometry_lock"]["center_coordinates"] is False
    assert result["energy_geometry_lock"]["cell_and_grid_recalculation"] == "SKIPPED"
    emitted_tree = parse_to_ast(deck)
    assert isinstance(emitted_tree["global"]["walltime"], str)
    assert int(emitted_tree["global"]["walltime"]) > 0


def test_electronic_property_print_sections_are_complete_and_idempotent():
    options = {
        "pdos": True,
        "pdos_nlumo": 4,
        "ldos_groups": [
            {"group_label": "first subset", "atom_indices_1based": [1]},
            {"group_label": "second subset", "atom_indices_1based": [2]},
        ],
        "e_density_cube": True,
        "e_density_spin": True,
        "v_hartree_cube": True,
        "cube_stride": [1, 1, 1],
        "molden": True,
        "mo_cubes": True,
        "mo_cubes_nhomo": 2,
        "mo_cubes_nlumo": 3,
    }
    first = apply_cp2k_electronic_properties_policy(SYNTHETIC_ENERGY_DECK, **options)
    second = apply_cp2k_electronic_properties_policy(first["deck"], **options)
    deck = first["deck"]

    for name in (
        "PDOS", "E_DENSITY_CUBE", "V_HARTREE_CUBE",
        "MO_MOLDEN", "MO_CUBES",
    ):
        assert _section_count(deck, name) == 1
    assert _section_count(deck, "LDOS") == 2
    pdos_ast = parse_to_ast(deck)["force_eval"]["dft"]["print"]["pdos"]
    ldos_keys = [
        key for key in pdos_ast
        if str(key).casefold().lstrip("+") == "ldos"
    ]
    assert len(ldos_keys) == 1
    assert len(pdos_ast[ldos_keys[0]]) == 2
    assert re.search(r"(?m)^\s*COMPONENTS\s+\.TRUE\.$", deck)
    assert "NLUMO 4" in deck
    pdos_match = re.search(
        r"(?ims)^[ \t]*&PDOS\b[^\r\n]*\r?\n(?P<body>.*?)^[ \t]*&END\s+PDOS\b",
        deck,
    )
    assert pdos_match is not None
    assert pdos_match.group("body").count("&LDOS") == 2
    assert "LIST 1" in pdos_match.group("body")
    assert "LIST 2" in pdos_match.group("body")
    assert not re.search(r"(?im)^[ \t]*&E_DENSITY_SPIN\b", deck)
    assert "E_DENSITY_SPIN" not in first["applied"]
    assert "NHOMO 2" in deck
    assert "NLUMO 3" in deck
    assert "STRIDE 1 1 1" in deck
    assert "NDIGITS 8" in deck
    assert "LIST 1" in deck and "LIST 2" in deck
    assert _section_count(deck, "MULLIKEN") == 1
    assert _section_count(deck, "HIRSHFELD") == 1
    assert "TYPE DFTD3(BJ)" in deck
    assert second["deck"] == deck
    assert first["bader_input_section"] == "E_DENSITY_CUBE"
    assert first["bader_eligible_sections"] == ["E_DENSITY_CUBE"]


def test_uks_spin_density_is_handed_off_from_e_density_cube_without_separate_section():
    uks_deck = SYNTHETIC_ENERGY_DECK.replace(
        "  &DFT\n", "  &DFT\n    UKS .TRUE.\n", 1
    )
    result = prepare_cdd_fragment_inputs(
        uks_deck,
        fragment_a_indices=[0],
        fragment_b_indices=[1],
        charge_a=0,
        mult_a=2,
        charge_b=0,
        mult_b=2,
        system_label="uks-system",
        electronic_properties={"e_density_cube": True},
    )
    manifest = result["handoff_manifest"]
    spin_density = manifest["artifacts"]["cubes"]["spin_density"]
    assert spin_density["path"] == "uks-system.complex-ab.spin-density.cube"
    assert all(
        "&E_DENSITY_CUBE" in deck and "&E_DENSITY_SPIN" not in deck
        for deck in result["inputs"].values()
    )


def test_electronic_property_policy_rejects_invalid_stride_and_atom_indices():
    with pytest.raises(CP2KInputPolicyError):
        apply_cp2k_electronic_properties_policy(
            SYNTHETIC_ENERGY_DECK, e_density_cube=True, cube_stride=[1, 0, 1]
        )
    with pytest.raises(CP2KInputPolicyError):
        apply_cp2k_electronic_properties_policy(
            SYNTHETIC_ENERGY_DECK,
            ldos_groups=[{"group_label": "bad", "atom_indices_1based": [0]}],
        )


def test_cdd_fragment_workflow_builds_three_frozen_energy_decks_and_manifest():
    result = prepare_cdd_fragment_inputs(
        SYNTHETIC_ENERGY_DECK,
        fragment_a_indices=[0],
        fragment_b_indices=[1],
        charge_a=0,
        mult_a=2,
        charge_b=0,
        mult_b=2,
        system_label="synthetic-system",
        ab_structure=[
            ("H", (0.0, 0.0, 0.0)),
            ("H", (0.74, 0.0, 0.0)),
        ],
        electronic_properties={"pdos": True, "e_density_cube": True},
    )

    decks = result["inputs"]
    assert set(decks) == {"complex_ab", "fragment_a", "fragment_b"}
    assert len(_coordinate_rows(decks["complex_ab"])) == 2
    assert len(_coordinate_rows(decks["fragment_a"])) == 1
    assert len(_coordinate_rows(decks["fragment_b"])) == 1
    for role in ("fragment_a", "fragment_b"):
        fragment_deck = decks[role]
        assert _section_count(fragment_deck, "E_DENSITY_CUBE") == 1
        for name in ("PDOS", "LDOS", "MO_MOLDEN", "V_HARTREE_CUBE", "MO_CUBES"):
            assert _section_count(fragment_deck, name) == 0
        assert _section_count(fragment_deck, "MULLIKEN") == 1
        assert _section_count(fragment_deck, "HIRSHFELD") == 1
    for deck in decks.values():
        assert "RUN_TYPE ENERGY" in deck
        assert not re.search(r"(?im)^[ \t]*&CENTER_COORDINATES\b", deck)
        assert _cell_lengths(deck) == pytest.approx((30.0, 30.0, 30.0))
        assert "CUTOFF 500" in deck
        assert "REL_CUTOFF 60" in deck
        assert "POISSON_SOLVER WAVELET" in deck
        assert "TYPE DFTD3(BJ)" in deck

    assert result["valence_electrons"] == {
        "complex_ab": 2,
        "fragment_a": 1,
        "fragment_b": 1,
    }
    manifest = result["handoff_manifest"]
    validate_electronic_properties_handoff_manifest(manifest)
    assert manifest["schema_version"] == "electronic_properties_handoff.v1.0.0"
    assert manifest["center_coordinates"] is False
    assert manifest["artifacts"]["cubes"]["e_density"]["bader_eligible"] is True
    assert manifest["artifacts"]["molden"]["effective_core_charges"] == {"H": 1}
    assert "tot_density" not in manifest["artifacts"]["cubes"]


def test_cdd_fragments_remap_explicit_ldos_and_strip_other_parent_print_sections():
    four_atom_deck = SYNTHETIC_ENERGY_DECK.replace(
        "      H 0.740000 0.000000 0.000000\n",
        "      H 0.740000 0.000000 0.000000\n"
        "      H 1.480000 0.000000 0.000000\n"
        "      H 2.220000 0.000000 0.000000\n",
        1,
    )
    properties = {
        "pdos": True,
        "ldos_groups": [
            {"group_label": "odd-parent-atoms", "atom_indices_1based": [1, 3]},
            {"group_label": "even-parent-atoms", "atom_indices_1based": [2, 4]},
        ],
        "e_density_cube": True,
        "v_hartree_cube": True,
        "molden": True,
        "mo_cubes": True,
    }
    decorated_parent = apply_cp2k_electronic_properties_policy(
        four_atom_deck, **properties
    )["deck"]
    result = prepare_cdd_fragment_inputs(
        decorated_parent,
        fragment_a_indices=[0, 2],
        fragment_b_indices=[1, 3],
        charge_a=0,
        mult_a=1,
        charge_b=0,
        mult_b=1,
        electronic_properties=properties,
    )

    assert _section_count(result["inputs"]["complex_ab"], "PDOS") == 1
    assert _section_count(result["inputs"]["complex_ab"], "LDOS") == 2
    for role in ("fragment_a", "fragment_b"):
        deck = result["inputs"][role]
        atom_count = len(_coordinate_rows(deck))
        assert atom_count == 2
        assert _section_count(deck, "E_DENSITY_CUBE") == 1
        assert _section_count(deck, "PDOS") == 1
        assert _section_count(deck, "LDOS") == 1
        for name in ("MO_MOLDEN", "V_HARTREE_CUBE", "MO_CUBES"):
            assert _section_count(deck, name) == 0
        assert _section_count(deck, "MULLIKEN") == 1
        assert _section_count(deck, "HIRSHFELD") == 1
        atom_lists = _ldos_atom_lists(deck)
        assert atom_lists == [[1, 2]]
        assert all(1 <= index <= atom_count for values in atom_lists for index in values)

    assert _ldos_atom_lists(result["inputs"]["fragment_a"]) == [[1, 2]]
    assert _ldos_atom_lists(result["inputs"]["fragment_b"]) == [[1, 2]]


def test_cdd_fragments_fail_closed_on_out_of_range_parent_ldos_indices():
    with pytest.raises(CP2KElectronicWorkflowError, match="outside AB atom range"):
        prepare_cdd_fragment_inputs(
            SYNTHETIC_ENERGY_DECK,
            fragment_a_indices=[0],
            fragment_b_indices=[1],
            charge_a=0,
            mult_a=2,
            charge_b=0,
            mult_b=2,
            electronic_properties={
                "ldos_groups": [
                    {"group_label": "invalid-parent-index", "atom_indices_1based": [1, 3]}
                ]
            },
        )


@pytest.mark.parametrize(
    ("a_indices", "b_indices", "charge_a", "mult_a", "charge_b", "mult_b"),
    [
        ([0], [0, 1], 0, 2, 0, 2),
        ([0], [1], 0, 1, 0, 2),
        ([0], [1], 1, 2, 0, 2),
        ([0], [], 0, 2, 0, 2),
    ],
)
def test_cdd_fragment_workflow_fails_closed_on_bad_partition_or_electron_parity(
    a_indices, b_indices, charge_a, mult_a, charge_b, mult_b
):
    with pytest.raises(CP2KElectronicWorkflowError):
        prepare_cdd_fragment_inputs(
            SYNTHETIC_ENERGY_DECK,
            fragment_a_indices=a_indices,
            fragment_b_indices=b_indices,
            charge_a=charge_a,
            mult_a=mult_a,
            charge_b=charge_b,
            mult_b=mult_b,
        )


def test_fukui_workflow_freezes_coordinates_and_marks_boundary_charge_monitor():
    structure = [
        ("H", (0.0, 0.0, 0.0)),
        ("H", (0.74, 0.0, 0.0)),
    ]
    result = prepare_fukui_single_points(
        structure,
        SYNTHETIC_ENERGY_DECK,
        system_label="synthetic-system",
        electronic_properties={"e_density_cube": True},
    )
    decks = result["inputs"]

    assert set(decks) == {"neutral_n", "cation_n_minus_1", "anion_n_plus_1"}
    assert _coordinate_rows(decks["neutral_n"]) == _coordinate_rows(SYNTHETIC_ENERGY_DECK)
    for deck in decks.values():
        assert _cell_lengths(deck) == pytest.approx((30.0, 30.0, 30.0))
        assert "CUTOFF 500" in deck
        assert "REL_CUTOFF 60" in deck
        assert "POISSON_SOLVER WAVELET" in deck
        assert not re.search(r"(?im)^[ \t]*&CENTER_COORDINATES\b", deck)
        assert "TYPE DFTD3(BJ)" in deck

    states = result["handoff_manifest"]["artifacts"]["fukui_states"]
    assert states["neutral_n"]["charge"] == 0
    assert states["cation_n_minus_1"]["charge"] == 1
    assert states["cation_n_minus_1"]["multiplicity"] == 2
    assert states["anion_n_plus_1"]["charge"] == -1
    assert states["anion_n_plus_1"]["multiplicity"] == 2
    assert result["boundary_charge_monitoring"]["required"] is True
    assert result["boundary_charge_monitoring"]["observable"] == "|r-space total charge|"


def test_fukui_workflow_rejects_structure_mismatch_and_invalid_explicit_spin():
    with pytest.raises(CP2KElectronicWorkflowError):
        prepare_fukui_single_points(
            [("H", (0.0, 0.0, 0.0)), ("H", (1.0, 0.0, 0.0))],
            SYNTHETIC_ENERGY_DECK,
        )
    with pytest.raises(CP2KElectronicWorkflowError):
        prepare_fukui_single_points(
            [("H", (0.0, 0.0, 0.0)), ("H", (0.74, 0.0, 0.0))],
            SYNTHETIC_ENERGY_DECK,
            multiplicity_n_minus_1=1,
        )



def test_fukui_workflow_converts_bohr_coordinates_for_comparison_and_preserves_units():
    second_atom_bohr = 0.74 / 0.529177210903
    bohr_deck = SYNTHETIC_ENERGY_DECK.replace(
        "    &COORD\n",
        "    &COORD\n      UNIT BOHR\n",
        1,
    ).replace(
        "H 0.740000 0.000000 0.000000",
        f"H {second_atom_bohr:.12f} 0.000000 0.000000",
        1,
    )
    structure = [
        ("H", (0.0, 0.0, 0.0)),
        ("H", (0.74, 0.0, 0.0)),
    ]
    result = prepare_fukui_single_points(structure, bohr_deck)
    assert "UNIT BOHR" in result["inputs"]["neutral_n"]

    fragments = prepare_cdd_fragment_inputs(
        bohr_deck,
        fragment_a_indices=[0],
        fragment_b_indices=[1],
        charge_a=0,
        mult_a=2,
        charge_b=0,
        mult_b=2,
    )
    assert "UNIT BOHR" in fragments["inputs"]["fragment_a"]
    assert "UNIT BOHR" in fragments["inputs"]["fragment_b"]


def test_fukui_workflow_reuses_verified_wfn_binding(tmp_path: Path):
    wfn_path = tmp_path / "parent.wfn"
    wfn_path.write_bytes(b"verified synthetic WFN bytes")
    digest = hashlib.sha256(wfn_path.read_bytes()).hexdigest()
    binding = {
        "role": "wfn",
        "artifact_id": "synthetic-wfn-artifact",
        "sha256": digest,
        "parent_run_id": "synthetic-parent-run",
        "file_name": wfn_path.name,
    }
    result = prepare_fukui_single_points(
        [("H", (0.0, 0.0, 0.0)), ("H", (0.74, 0.0, 0.0))],
        SYNTHETIC_ENERGY_DECK,
        wfn_bindings={"neutral_n": binding},
        local_wfn_paths={"neutral_n": wfn_path},
        expected_parent_run_id="synthetic-parent-run",
    )
    neutral = result["inputs"]["neutral_n"]
    assert f"WFN_RESTART_FILE_NAME {wfn_path.name}" in neutral
    assert "SCF_GUESS RESTART" in neutral
    scf = re.search(r"(?ims)^    &SCF\b(.*?)^    &END SCF\b", neutral)
    assert scf is not None
    assert "WFN_RESTART_FILE_NAME" not in scf.group(1)
    assert "neutral_n" in result["restart_bindings"]


def test_handoff_manifest_validator_fails_closed_on_bader_and_extra_fields():
    result = prepare_fukui_single_points(
        [("H", (0.0, 0.0, 0.0)), ("H", (0.74, 0.0, 0.0))],
        SYNTHETIC_ENERGY_DECK,
    )
    invalid = copy.deepcopy(result["handoff_manifest"])
    invalid["artifacts"]["cubes"]["e_density"]["bader_eligible"] = False
    with pytest.raises(CP2KElectronicWorkflowError):
        validate_electronic_properties_handoff_manifest(invalid)

    invalid = copy.deepcopy(result["handoff_manifest"])
    invalid["unexpected"] = True
    with pytest.raises(CP2KElectronicWorkflowError):
        validate_electronic_properties_handoff_manifest(invalid)


def test_handoff_json_schema_is_parseable_and_freezes_bader_input():
    schema_path = (
        Path(__file__).resolve().parents[1]
        / "pipeline_contracts"
        / "schemas"
        / "electronic_properties_handoff.v1.0.0.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    e_density = schema["properties"]["artifacts"]["properties"]["cubes"]["properties"]["e_density"]
    assert e_density["properties"]["bader_eligible"]["const"] is True
    assert "tot_density" not in schema["properties"]["artifacts"]["properties"]["cubes"]["properties"]



def test_cp2k_ast_builder_is_idempotent_and_serializes_valid_tree_once():
    tree = parse_to_ast(SYNTHETIC_ENERGY_DECK)
    upsert_keyword(tree, "global", "project_name", "ast-roundtrip")
    upsert_keyword(tree, "force_eval.dft", "charge", 0)
    upsert_section(tree, "force_eval.dft.print.pdos", {"components": True, "nlumo": 4})
    upsert_section(tree, "force_eval.dft.print.mo_molden", {"ndigits": 8})
    upsert_kind_bs(tree, "H", {
        "alpha": {"nel": 1, "l": 0, "n": 1},
        "beta": {"nel": 0, "l": 0, "n": 1},
    })
    assert remove_section(tree, "center_coordinates") == 1

    rendered = serialize_ast(tree)
    reparsed = parse_to_ast(rendered)
    assert "ast-roundtrip" in rendered
    assert re.search(r"(?im)^\s*COMPONENTS\s+\.TRUE\.\s*$", rendered)
    assert "NLUMO 4" in rendered
    assert "NDIGITS 8" in rendered
    assert "NEL 1" in rendered and "NEL 0" in rendered
    assert not re.search(r"(?im)^\s*&CENTER_COORDINATES\b", rendered)
    assert reparsed
    # Idempotent upserts replace rather than duplicate existing sections.
    upsert_section(reparsed, "force_eval.dft.print.pdos", {"components": True, "nlumo": 4})
    second = serialize_ast(reparsed)
    assert _section_count(second, "PDOS") == 1



def test_cp2k_ast_roundtrip_is_byte_stable_after_canonical_section_order():
    tree = parse_to_ast(SYNTHETIC_ENERGY_DECK)
    rendered = serialize_ast(tree)
    reparsed = parse_to_ast(rendered)
    assert serialize_ast(reparsed) == rendered


def test_cp2k_ast_builder_normalizes_legacy_cell_units_and_d3bj_enum():
    legacy = SYNTHETIC_ENERGY_DECK.replace(
        "      ABC 30 30 30\n",
        "      UNIT BOHR\n"
        "      A 18.897261246 0 0\n"
        "      B 0 18.897261246 0\n"
        "      C 0 0 18.897261246\n",
    ).replace("TYPE DFTD3(BJ)", "TYPE D3(BJ)")
    tree = parse_to_ast(legacy)
    rendered = serialize_ast(tree)
    assert "UNIT BOHR" not in rendered
    assert "TYPE DFTD3(BJ)" in rendered
    assert "TYPE D3(BJ)" not in rendered
    assert _cell_lengths(rendered) == pytest.approx((10.0, 10.0, 10.0))
