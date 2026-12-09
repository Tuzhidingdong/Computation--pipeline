"""Generic synthetic coverage for pre-construction chemical commonsense.

Every fixture below is a minimal synthetic ligand/metal fixture. No
project-specific molecule, composition, system or job name appears here.
"""
from __future__ import annotations

import importlib.util
import json
import math

import pytest

from pipeline_contracts.coordination_motifs import (
    COORDINATION_GEOMETRIES,
    bond_angle_degrees,
    build_oxo_bridged,
    build_paddlewheel,
    coordination_sites,
    covalent_radius,
    embed_ligand_3d,
    pre_relax_structure,
    register_relax_backend,
    safe_dock_fragments,
)
from pipeline_contracts.cp2k_input_policy import (
    ensure_nonperiodic_box,
    harmonize_series_box,
    molecular_envelope,
    resolve_nonperiodic_box,
)
from pipeline_contracts.structure_advisory import (
    assess_structure,
)

_REQUIRES_RDKIT = pytest.mark.skipif(
    importlib.util.find_spec("rdkit") is None,
    reason="RDKit is required for ETKDGv3 3D ligand embedding",
)

# A generic minimal synthetic ligand with a hydroxyl arm and two donor sites.
GENERIC_BRIDGE_SMILES = "O=C([O-])CO"
GENERIC_TERMINAL_SMILES = "CO"
DUMMY_DECK = """&GLOBAL
  PROJECT synthetic-generic
  RUN_TYPE ENERGY
&END GLOBAL
&FORCE_EVAL
  METHOD Quickstep
  &DFT
    &QS
      METHOD GPW
    &END QS
    &POISSON
      POISSON_SOLVER MT
      PERIODIC XYZ
    &END POISSON
  &END DFT
  &SUBSYS
    &CELL
      ABC 4 4 4
      PERIODIC XYZ
    &END CELL
  &END SUBSYS
&END FORCE_EVAL
"""


@pytest.mark.parametrize("geometry,expected", sorted(COORDINATION_GEOMETRIES.items()))
def test_coordination_sites_are_generic_and_complete(geometry, expected):
    sites = coordination_sites(geometry, distance=2.0)
    assert len(sites) == expected
    assert all(len(site) == 3 for site in sites)
    assert all(abs(math.sqrt(sum(value * value for value in site)) - 2.0) < 1e-6 for site in sites)
    assert coordination_sites(geometry.upper().replace("_", "-"), distance=2.0) == sites


@_REQUIRES_RDKIT
def test_rdkit_embedding_gives_vsepr_hydroxyl_angle_not_linear():
    ligand = embed_ligand_3d(GENERIC_BRIDGE_SMILES, random_seed=7)
    assert ligand["embedding_method"].startswith("etkdgv3")
    assert ligand["hydroxyl_angles_deg"]
    for item in ligand["hydroxyl_angles_deg"]:
        angle = item["angle_deg"]
        assert 95.0 <= angle <= 120.0, angle
        assert angle < 150.0


def _assert_paddlewheel(assembly, *, expected_cn, expect_all_bridging):
    assert assembly["template"] == "paddlewheel"
    assert assembly["bridge_count"] == 4
    assert all(bridge["bridging"] is True for bridge in assembly["bridges"])
    assert all(bridge["mode"] == "mu2-eta1:eta1" for bridge in assembly["bridges"])
    for bridge in assembly["bridges"]:
        donors = bridge["donor_atom_indices"]
        metals = bridge["bound_metal_indices"]
        assert len(donors) == 2 and len(metals) == 2
        assert metals[0] != metals[1]
        assert donors[0] != donors[1]
    assert set(assembly["coordination_numbers"].values()) == {expected_cn}
    if expect_all_bridging:
        assert assembly["bridging_fraction"] == 1.0
        assert assembly["axial_ligands"] == []
    else:
        assert 0.0 < assembly["bridging_fraction"] < 1.0
        assert len(assembly["axial_ligands"]) == 2
    assert assembly["hydroxyl_angles_deg"]
    for item in assembly["hydroxyl_angles_deg"]:
        assert 95.0 <= item["angle_deg"] <= 120.0


@_REQUIRES_RDKIT
def test_homonuclear_paddlewheel_is_four_coordinate_and_fully_bridging():
    ligand = embed_ligand_3d(GENERIC_BRIDGE_SMILES, random_seed=11)
    assembly = build_paddlewheel("Ni", "Ni", ligand, random_seed=11)
    _assert_paddlewheel(assembly, expected_cn=4, expect_all_bridging=True)


@_REQUIRES_RDKIT
def test_heteronuclear_paddlewheel_with_axial_ligands_is_five_coordinate():
    ligand = embed_ligand_3d(GENERIC_BRIDGE_SMILES, random_seed=13)
    assembly = build_paddlewheel(
        "Fe", "Zn", ligand, axial_ligand_1="Cl", axial_ligand_2="Cl",
        random_seed=13,
    )
    _assert_paddlewheel(assembly, expected_cn=5, expect_all_bridging=False)
    assert assembly["symbols"][0] == "Fe" and assembly["symbols"][1] == "Zn"


@_REQUIRES_RDKIT
def test_paddlewheel_symmetry_breaking_is_deterministic_and_small():
    ligand = embed_ligand_3d(GENERIC_BRIDGE_SMILES, random_seed=17)
    symmetric = build_paddlewheel("Co", "Co", ligand, symmetry_breaking=0.0, random_seed=17)
    broken = build_paddlewheel("Co", "Co", ligand, symmetry_breaking=0.04, random_seed=17)
    assert symmetric["coords"] != broken["coords"]
    shifts = [
        math.dist(first, second)
        for first, second in zip(symmetric["coords"][2:], broken["coords"][2:])
    ]
    assert any(shift > 1e-9 for shift in shifts)
    assert max(shifts) < 0.12


def test_oxo_bridged_template_keeps_generic_m_o_m_angle():
    assembly = build_oxo_bridged("Fe", "Fe", m_o_m_angle_degrees=115.0)
    assert assembly["template"] == "oxo_bridged"
    assert assembly["bridging_fraction"] == 1.0
    assert abs(assembly["m_o_m_angle_deg"] - 115.0) < 1e-6
    assert set(assembly["coordination_numbers"].values()) == {1}


def _generic_fragment(fragment_id, element, normal):
    return {
        "fragment_id": fragment_id,
        "symbols": [element, "O"],
        "coords": [(0.0, 0.0, 0.0), (0.0, 0.0, 1.0)],
        "bonds": [(0, 1)],
        "donor_indices": [0],
        "attachment_point": (0.0, 0.0, 0.0),
        "outward_normal": normal,
        "contact_element": element,
    }


def test_multi_fragment_docking_uses_covalent_contact_and_symmetry_breaking():
    fragments = [
        _generic_fragment("first", "Cu", (1.0, 0.0, 0.0)),
        _generic_fragment("second", "Cu", (0.0, 1.0, 0.0)),
    ]
    docked = safe_dock_fragments(fragments, safety_factor=1.25, random_seed=23)
    expected = 0.90 * (covalent_radius("Cu") + covalent_radius("Cu"))
    assert docked["min_interfragment_distance"] > expected
    assert all(item["distance"] > 0 for item in docked["placements"])
    symmetric = safe_dock_fragments(fragments, safety_factor=1.25,
                                    symmetry_breaking=0.0, random_seed=23)
    perturbed = safe_dock_fragments(fragments, safety_factor=1.25,
                                    symmetry_breaking=0.04, random_seed=23)
    assert symmetric["coords"] != perturbed["coords"]


def test_pre_relax_locked_metal_and_geometric_fallback():
    symbols = ["Cu", "O", "H"]
    coords = [(0.0, 0.0, 0.0), (0.05, 0.0, 0.0), (1.0, 0.0, 0.0)]
    result = pre_relax_structure(
        symbols, coords, frozen_indices=[0], backend="geometric", steps=25,
    )
    assert result["backend_used"] == "geometric"
    assert result["coords"][0] == coords[0]
    assert math.dist(result["coords"][1], coords[1]) > 1e-6
    auto = pre_relax_structure(symbols, coords, backend="auto", steps=5,
                               frozen_indices=[0])
    assert auto["backend_used"].startswith("rdkit") or auto["backend_used"] == "geometric"
    assert auto["frozen_indices"] == [0]
    assert auto["coords"][0] == coords[0]


def test_pre_relax_optional_external_backend_hook(monkeypatch):
    calls = []

    def synthetic_backend(**kwargs):
        calls.append(kwargs)
        return {"coords": kwargs["coords"]}

    monkeypatch.setitem(__import__(
        "pipeline_contracts.coordination_motifs", fromlist=["_RELAX_BACKENDS"]
    )._RELAX_BACKENDS, "synthetic-relax", synthetic_backend)
    result = pre_relax_structure(["O", "H"], [(0.0, 0.0, 0.0), (0.96, 0.0, 0.0)],
                                 backend="synthetic-relax")
    assert result["backend_used"] == "synthetic-relax"
    assert len(calls) == 1
    register_relax_backend("synthetic-relax-frozen", synthetic_backend)


def test_wavelet_adaptive_cube_and_centered_coordinates_are_idempotent():
    coords = [(-3.0, 0.0, 0.0), (3.0, 0.0, 0.0), (0.0, 4.0, 0.0)]
    resolved = resolve_nonperiodic_box(coords)
    assert resolved["poisson_solver"] == "WAVELET"
    assert resolved["periodic"] == "NONE"
    assert resolved["center_coordinates"] is True
    assert resolved["cell_length_angstrom"] == math.ceil(6.0 + 16.0)
    revised, receipt = ensure_nonperiodic_box(DUMMY_DECK, coords)
    assert receipt["changed"] is True
    assert f"ABC {22} {22} {22}" in revised
    assert "&CENTER_COORDINATES" in revised
    assert "POISSON_SOLVER WAVELET" in revised
    assert revised.count("PERIODIC NONE") >= 2
    second, second_receipt = ensure_nonperiodic_box(revised, coords)
    assert second == revised
    assert second_receipt["changed"] is False


def test_psolver_alias_is_normalized_with_the_adaptive_solver():
    coords = [(0.0, 0.0, 0.0), (4.0, 0.0, 0.0)]
    alias_deck = DUMMY_DECK.replace("POISSON_SOLVER MT", "PSOLVER MT")
    revised, receipt = ensure_nonperiodic_box(alias_deck, coords)
    assert "POISSON_SOLVER WAVELET" in revised
    assert "PSOLVER WAVELET" in revised
    assert "PSOLVER MT" not in revised
    assert receipt["poisson_solver"] == "WAVELET"


def test_mt_solver_expands_box_and_never_shrinks_an_existing_box():
    coords = [(0.0, 0.0, 0.0), (6.0, 2.0, 0.0)]
    resolved = resolve_nonperiodic_box(coords, poisson_solver="MT")
    assert resolved["cell_length_angstrom"] >= math.ceil(2.0 * (6.0 + 4.0))
    revised, receipt = ensure_nonperiodic_box(DUMMY_DECK, coords, poisson_solver="MT")
    assert "POISSON_SOLVER MT" in revised
    parsed = molecular_envelope(coords)
    assert receipt["cell_length_angstrom"] >= 2.0 * (parsed["d_max"] + 4.0)
    second, second_receipt = ensure_nonperiodic_box(revised, coords, poisson_solver="MT")
    assert second == revised and second_receipt["changed"] is False
    larger = resolve_nonperiodic_box(
        coords, poisson_solver="MT", current_length=100
    )
    assert larger["cell_length_angstrom"] == 100
    assert larger["preserved_larger_caller_box"] is True


def test_soft_advisories_never_hard_block_unusual_but_valid_geometries():
    linear_hydroxyl = assess_structure(
        ["C", "O", "H"], [(0.0, 0.0, -1.0), (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)],
    )
    assert linear_hydroxyl.hard_block is False
    assert any(item["code"] == "LINEAR_HYDROXYL_ADVISORY"
               for item in linear_hydroxyl.advisories)
    assert abs(bond_angle_degrees(
        (0.0, 0.0, -1.0), (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)
    ) - 180.0) < 1e-9

    short_transition_bond = assess_structure(
        ["C", "C"], [(0.0, 0.0, 0.0), (1.30, 0.0, 0.0)],
    )
    assert short_transition_bond.hard_block is False

    bare_metal = assess_structure(
        ["Ni", "O"], [(0.0, 0.0, 0.0), (9.0, 0.0, 0.0)],
    )
    assert bare_metal.hard_block is False
    assert bare_metal.coordination_numbers == {"0": 0}
    assert any(item["code"] == "UNCOORDINATED_METAL_ADVISORY"
               for item in bare_metal.advisories)

    json.loads(linear_hydroxyl.to_json())
    json.loads(bare_metal.to_json())


def test_only_two_fundamental_hard_blocks_are_enforced():
    overlap = assess_structure(
        ["O", "H"], [(0.0, 0.0, 0.0), (0.0, 0.0, 0.2)],
    )
    assert overlap.hard_block is True
    assert any(item["code"] == "SEVERE_ATOMIC_COINCIDENCE"
               for item in overlap.hard_blocks)

    small_box = assess_structure(
        ["O", "O"], [(0.0, 0.0, 0.0), (6.0, 0.0, 0.0)],
        box={"periodic": "NONE", "cell_lengths": [5.0, 5.0, 5.0]},
    )
    assert small_box.hard_block is True
    assert any(item["code"] == "NONPERIODIC_BOX_SMALLER_THAN_MOLECULE"
               for item in small_box.hard_blocks)

    sufficient_box = assess_structure(
        ["O", "O"], [(0.0, 0.0, 0.0), (6.0, 0.0, 0.0)],
        box={"periodic": "NONE", "cell_lengths": [22.0, 22.0, 22.0],
             "poisson_solver": "WAVELET"},
    )
    assert sufficient_box.hard_block is False
    assert sufficient_box.box_status["status"] == "MATCHED"


def test_advisory_preview_export_is_optional(tmp_path):
    card = assess_structure(
        ["O", "H"], [(0.0, 0.0, 0.0), (0.0, 0.0, 0.96)],
    )
    target = tmp_path / "preview.png"
    exported = card.export_preview(target)
    if exported:
        assert target.is_file()



def test_harmonize_series_box_uses_the_largest_span_and_an_even_cube():
    structures = [
        {"coords": [(-2.0, 0.0, 0.0), (2.0, 0.0, 0.0)]},
        {"coordinates": [(0.0, 0.0, 0.0), (8.1, 1.0, 0.0)]},
        {"coords": [(0.0, 0.0, 0.0), (3.0, 4.0, 0.0)]},
    ]
    length = harmonize_series_box(structures)
    assert length == 26
    assert isinstance(length, int) and length % 2 == 0
    assert harmonize_series_box(structures, poisson_solver="MT", padding_angstrom=4.0) == 26
    assert harmonize_series_box(
        [[(0.0, 0.0, 0.0), (4.0, 0.0, 0.0)],
         [(0.0, 0.0, 0.0), (6.0, 0.0, 0.0)]],
        padding_angstrom=16.0,
    ) == 22


def test_harmonize_series_box_rejects_missing_or_invalid_structures():
    with pytest.raises(ValueError):
        harmonize_series_box([])
    with pytest.raises(ValueError):
        harmonize_series_box([{"symbols": ["O", "O"]}])
    with pytest.raises(ValueError):
        harmonize_series_box(
            [{"coords": [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0)]}],
            poisson_solver="unsupported",
        )
