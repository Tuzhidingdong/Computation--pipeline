from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
from pipeline_contracts.scientific_planning.structure_validators import (
    validate_valence_electron_spin_parity,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
RECIPE_ROOT = REPOSITORY_ROOT / "projects" / "corr_dft_v4_1" / "recipes"
VALENCE = {"Cu": 11, "Sn": 14, "C": 4, "O": 6, "H": 1}


def _read(name: str) -> dict:
    return json.loads((RECIPE_ROOT / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("system_id", "expected_count", "expected_composition", "multiplicity"),
    [
        ("cu20", 70, {"Cu": 2, "C": 28, "H": 20, "O": 20}, 1),
        ("sncu20", 71, {"Cu": 1, "Sn": 1, "C": 28, "H": 20, "O": 21}, 2),
    ],
)
def test_wp1_recipe_has_complete_atom_maps_and_real_stk_builds(
    tmp_path: Path,
    system_id: str,
    expected_count: int,
    expected_composition: dict[str, int],
    multiplicity: int,
):
    pytest.importorskip("stk")
    pytest.importorskip("ase")
    recipe_file = _read("wp1_coordination_and_docking.json")
    system = recipe_file["systems"][system_id]
    request = system["explicit_stk_build_request"]["arguments"]
    coordination = request["coordination_recipe"]

    atom_inventory = Counter()
    for placement in coordination["metals"] + coordination["ligands"]:
        atoms = placement["building_block"]["atoms"]
        assert [item["local_atom_id"] for item in atoms] == list(range(len(atoms)))
        assert len({item["source_atom_id"] for item in atoms}) == len(atoms)
        for item in atoms:
            atom_inventory[item["element"]] += 1
        assert sum(item["formal_charge"] for item in atoms) == placement["building_block"]["formal_charge"]
        if "donor_atom_local_ids" in placement:
            assert all(0 <= item < len(atoms) for item in placement["donor_atom_local_ids"])

    assert dict(sorted(atom_inventory.items())) == dict(sorted(expected_composition.items()))
    assert coordination["atom_inventory"]["atom_count"] == expected_count
    assert coordination["electronic_state"]["total_formal_charge"] == 0
    assert coordination["electronic_state"]["multiplicity"] == multiplicity

    evidence = request["source_evidence_refs"][0]
    evidence_path = RECIPE_ROOT / "owner_supplied_requirements.txt"
    assert hashlib.sha256(evidence_path.read_bytes()).hexdigest() == evidence["source_sha256"]
    assert evidence["evidence_id"] in coordination["evidence_binding"]["evidence_ref_ids"]

    result = STRUCTURE_PLUGIN_REGISTRY.invoke_operation(
        "build_explicit_coordination_complex",
        request,
        output_dir=tmp_path / system_id,
        platform="win32",
        capability_ref={
            "capability_id": "structure.coordination_complex.stk_explicit_build",
            "capability_version": "1.0.0",
        },
    )
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result.get("errors")
    assert result["validation"]["status"] == "PASS"
    assert result["validation"]["readback"] == "PASS"
    assert result["validation"]["scientific_approval"] is False
    assert result["provenance"]["atom_count"] == expected_count
    assert (tmp_path / system_id / "stk_coordination_complex.extxyz").is_file()
    assert (tmp_path / system_id / "stk_coordination_complex_topology.json").is_file()
    from ase.io import read
    built_atoms = read(str(tmp_path / system_id / "stk_coordination_complex.extxyz"), index=0)
    assert not built_atoms.pbc.any()
    assert float(built_atoms.positions.min()) > 0.0
    assert float(built_atoms.positions.max()) < 30.0


def test_wp2_wp3_wp4_recipes_preserve_requested_model_contracts():
    wp1 = _read("wp1_coordination_and_docking.json")
    wp2 = _read("wp2_fixed_grid_slicing.json")
    wp34 = _read("wp3_wp4_adsorption_and_electronics.json")

    assert wp1["supported_cluster_docking"]["cluster"]["atom_count"] == 13
    assert len(wp1["supported_cluster_docking"]["cluster"]["positions_angstrom"]) == 13
    assert len(wp1["supported_cluster_docking"]["cluster"]["bonds"]) == 30
    dock = wp1["supported_cluster_docking"]["operation_chain"][0]["parameters"]
    assert dock["n_candidates"] == 4
    assert dock["forbidden_pair_min_distance"][0]["group_a"] == "role:cluster"
    assert dock["forbidden_pair_min_distance"][0]["group_b"] == "element:Sn"
    assert dock["forbidden_pair_min_distance"][0]["min_angstrom"] >= 2.8
    relax = wp1["supported_cluster_docking"]["operation_chain"][1]["parameters"]
    assert relax["calculator_name"] == "mace_mp_0"
    assert relax["fmax"] == pytest.approx(0.05)
    assert 3 <= relax["n_keep"] <= 4
    assert relax["minimum_selected_candidates"] == 3

    slicing = wp2["slicing"]
    assert slicing["fragment_count"] == 3
    assert slicing["required_fragment_ids"] == ["support", "cu13_cluster", "adsorbate"]
    assert slicing["cell_choices_angstrom"] == [30.0, 34.0]
    assert slicing["center_coordinates"] is False
    assert slicing["pbc"] == [False, False, False]
    assert slicing["default_cell_angstrom"] == 30.0
    assert wp2["slicing"]["operations"][0]["parameters"]["cell_angstrom"] == [30.0, 30.0, 30.0]

    assert wp34["adsorbate_template"]["formula"] == "HCCO"
    assert wp34["adsorption"]["parameters"]["required_site_classes"] == ["top", "edge"]
    assert {item["variant_id"] for item in wp34["derivations"]} == {
        "H2CCO_C_terminal_hydrogenation",
        "HCCOH_O_terminal_hydrogenation",
    }
    assert {item["formula"] for item in wp34["gas_phase_systems"]} == {"H2", "H2CCO"}


def test_recipe_electron_accounting_uses_external_map_and_rejects_owner_inconsistency():
    wp1 = _read("wp1_coordination_and_docking.json")
    electron_data = wp1["electronic_accounting"]
    assert electron_data["valence_electron_map"] == VALENCE
    assert electron_data["required_pseudopotential_labels"] == {"Sn": "GTH-PBE-q14"}

    for system_id, expected_electrons, multiplicity in (
        ("cu20", 274, 1),
        ("sncu20", 283, 2),
    ):
        system = electron_data["systems"][system_id]
        composition_elements = set(system["composition"])
        pseudo_labels = {
            element: label
            for element, label in electron_data["pseudopotential_labels"].items()
            if element in composition_elements
        }
        required_labels = (
            dict(electron_data["required_pseudopotential_labels"])
            if "Sn" in composition_elements else {}
        )
        report = validate_valence_electron_spin_parity({
            "composition": system["composition"],
            "valence_electron_map": electron_data["valence_electron_map"],
            "charge": system["charge"],
            "multiplicity": multiplicity,
            "pseudopotential_labels": pseudo_labels,
            "required_pseudopotential_labels": required_labels,
        })
        assert report["status"] == "PASS"
        assert report["electronic_accounting"]["electrons_after_charge"] == expected_electrons

    assert electron_data["systems"]["cu20"]["owner_requested_electron_count"] == 417
    assert electron_data["systems"]["sncu20"]["owner_requested_electron_count"] == 426
    assert electron_data["reconciliation"]["status"] == "OWNER_VALUES_REJECTED_BY_FORMULA_AND_PARITY"
    assert electron_data["potential_asset"]["status"] == "REQUIRED_CUSTOM_ASSET_NOT_BUNDLED"
