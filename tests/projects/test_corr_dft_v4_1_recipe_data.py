from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY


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
    all_distances = built_atoms.get_all_distances()
    for atom_index in range(len(built_atoms)):
        all_distances[atom_index, atom_index] = float("inf")
    minimum_distance = float(all_distances.min())
    assert minimum_distance > 0.9, (system_id, minimum_distance)
    assert request["min_interatomic_distance_angstrom"] == pytest.approx(0.9)

    provenance = result["validation"]["atom_provenance"]
    output_index = {
        (item["placement_id"], item["source_atom_id"]): item["output_atom_index"]
        for item in provenance
    }
    element_by_key = {
        (item["placement_id"], item["source_atom_id"]): item["element"]
        for item in provenance
    }
    cu_o_distances = []
    for edge in result["validation"]["coordination_graph"]["edges"]:
        metal_key = (edge["metal_placement_id"], edge["metal_atom_id"])
        donor_key = (edge["ligand_placement_id"], edge["ligand_atom_id"])
        if element_by_key[metal_key] == "Cu" and element_by_key[donor_key] == "O":
            cu_o_distances.append(float(built_atoms.get_distance(output_index[metal_key], output_index[donor_key])))
    assert cu_o_distances, system_id
    assert all(1.92 <= distance <= 2.10 for distance in cu_o_distances), (system_id, cu_o_distances)


def test_wp1_sncu20_dianion_ligands_use_carboxylate_bridging_donors():
    """The dianionic gallates bridge Cu(v10)/Sn(v11) through carboxylate O 0/2.

    The cross-ring phenoxide donor pair (2, 6) is 6.09 A apart and cannot form
    an isomorphic bridge with the Cu-20/monoanion gallate geometry.
    """
    recipe = _read("wp1_coordination_and_docking.json")
    coordination = recipe["systems"]["sncu20"]["explicit_stk_build_request"]["arguments"]["coordination_recipe"]

    placements = {
        item["placement_id"]: item
        for item in coordination["metals"] + coordination["ligands"]
    }
    for ligand_id in ("sncu20-gallate-di-1-placement", "sncu20-gallate-di-2-placement"):
        placement = placements[ligand_id]
        block = placement["building_block"]
        assert block["smiles"] == "O=C([O-])c1cc([O-])c(O)c(O)c1"
        assert block["formal_charge"] == -2
        assert len(block["atoms"]) == 16
        assert placement["donor_atom_local_ids"] == [0, 2]
        assert [item["element"] for item in block["atoms"][:3]] == ["O", "C", "O"]

    edges = [
        (item["metal_vertex_id"], item["ligand_vertex_id"], item["donor_atom_local_id"])
        for item in coordination["topology"]["edges"]
    ]
    for ligand_vertex_id in (22, 23):
        assert (10, ligand_vertex_id, 0) in edges  # Cu(v10) <- carboxylate O atom 0
        assert (11, ligand_vertex_id, 2) in edges  # Sn(v11) <- carboxylate O atom 2

    assert coordination["atom_inventory"]["atom_count"] == 71
    assert coordination["electronic_state"]["total_formal_charge"] == 0
    assert recipe["electronic_accounting"]["layers"]["support"]["systems"]["sncu20"]["electron_count_by_map"] == 283
    assert recipe["electronic_accounting"]["layers"]["cluster"]["systems"]["cu13"]["electron_count_by_map"] == 143
    assert recipe["electronic_accounting"]["layers"]["complete_model"]["systems"]["sncu20"]["electron_count_by_map"] == 426


def test_wp2_wp3_wp4_recipes_preserve_requested_model_contracts():
    wp1 = _read("wp1_coordination_and_docking.json")
    wp2 = _read("wp2_fixed_grid_slicing.json")
    wp34 = _read("wp3_wp4_adsorption_and_electronics.json")

    assert wp1["supported_cluster_docking"]["cluster"]["atom_count"] == 13
    assert len(wp1["supported_cluster_docking"]["cluster"]["positions_angstrom"]) == 13
    assert len(wp1["supported_cluster_docking"]["cluster"]["bonds"]) == 30
    construction = wp1["supported_cluster_docking"]["cluster_construction"]
    assert construction["operation_id"] == "build_finite_metal_cluster"
    assert construction["provider_id"] == "ase_finite_metal_cluster"
    assert construction["parameters"]["shape"] == "icosahedron"
    assert construction["parameters"]["number_of_shells"] == 2
    assert construction["parameters"]["expected_composition"] == {"Cu": 13}
    assert construction["parameters"]["lattice_constant_angstrom"] == pytest.approx(3.615)
    assert construction["parameters"]["scale_meaning"] == "FCC_LATTICE_CONSTANT"
    assert construction["parameters"]["lattice_structure"] == "fcc"
    assert "build_source_backed_cu13_icosahedron" not in json.dumps(construction)
    assert not ({"geometry_candidate_set", "construction_parameters"} & set(construction["parameters"]))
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
    cp2k_common = wp34["cp2k_handoff_templates"]["common"]
    assert cp2k_common["basis_set_file_name"] == ["BASIS_MOLOPT", "BASIS_MOLOPT_UCL"]
    assert cp2k_common["potential_file_name"] == "GTH_POTENTIALS"
    assert "BASIS_SET_FILE_NAME BASIS_MOLOPT BASIS_MOLOPT_UCL" in wp34["cp2k_handoff_templates"]["template_text"]
    assert wp34["cp2k_handoff_templates"]["kind_potentials"][1]["potential"] == "GTH-PBE-q14"
    assert wp34["cp2k_handoff_templates"]["kind_potentials"][1]["potential_file_required"] == "../potentials/GTH_PBE_Sn_q14"


def test_recipe_electron_accounting_checks_all_three_declared_layers():
    wp1 = _read("wp1_coordination_and_docking.json")
    electron_data = wp1["electronic_accounting"]
    assert electron_data["valence_electron_map"] == VALENCE
    assert electron_data["required_pseudopotential_labels"] == {"Sn": "GTH-PBE-q14"}

    expected = {
        "support": {
            "cu20": ({"Cu": 2, "C": 28, "H": 20, "O": 20}, 274, [1, 3]),
            "sncu20": ({"Cu": 1, "Sn": 1, "C": 28, "H": 20, "O": 21}, 283, [2]),
        },
        "cluster": {"cu13": ({"Cu": 13}, 143, [2, 4, 6])},
        "complete_model": {
            "cu20": ({"Cu": 15, "C": 28, "H": 20, "O": 20}, 417, [2, 4]),
            "sncu20": ({"Cu": 14, "Sn": 1, "C": 28, "H": 20, "O": 21}, 426, [1, 3]),
        },
    }
    assert set(electron_data["layers"]) == set(expected)
    assert MODEL_PLUGIN_REGISTRY.invoke(
        "validate_valence_electron_spin_parity",
        {
            "composition": {"Cu": 13},
            "valence_electron_map": electron_data["valence_electron_map"],
            "charge": 0,
            "multiplicity": 2,
            "pseudopotential_labels": {"Cu": "GTH-PBE-q11"},
            "required_pseudopotential_labels": {},
        },
    )["status"] == "PASS"
    for layer_name, systems in expected.items():
        declared = electron_data["layers"][layer_name]["systems"]
        assert set(declared) == set(systems)
        for system_id, (composition, electron_count, multiplicities) in systems.items():
            state = declared[system_id]
            assert state["composition"] == composition
            assert state["charge"] == 0
            assert state["electron_count_by_map"] == electron_count
            assert state["allowed_multiplicities"] == multiplicities
            for multiplicity in multiplicities:
                elements = set(composition)
                pseudo_labels = {
                    element: label
                    for element, label in electron_data["pseudopotential_labels"].items()
                    if element in elements
                }
                required_labels = (
                    dict(electron_data["required_pseudopotential_labels"])
                    if "Sn" in elements else {}
                )
                report = MODEL_PLUGIN_REGISTRY.invoke("validate_valence_electron_spin_parity", {
                    "composition": composition,
                    "valence_electron_map": electron_data["valence_electron_map"],
                    "charge": state["charge"],
                    "multiplicity": multiplicity,
                    "pseudopotential_labels": pseudo_labels,
                    "required_pseudopotential_labels": required_labels,
                })
                assert report["status"] == "PASS", report["violations"]
                assert report["electronic_accounting"]["electrons_after_charge"] == electron_count

    assert "systems" not in electron_data
    support_systems = electron_data["layers"]["support"]["systems"]
    assert support_systems["cu20"]["electron_count_by_map"] == 274
    assert support_systems["sncu20"]["electron_count_by_map"] == 283
    assert support_systems["cu20"]["allowed_multiplicities"] == [1, 3]
    assert support_systems["sncu20"]["allowed_multiplicities"] == [2]
    assert electron_data["potential_asset"]["status"] == "REQUIRED_CUSTOM_ASSET_NOT_BUNDLED"


def test_wp1_cu13_recipe_builds_fcc_icosahedron_with_physical_first_shell(tmp_path: Path):
    pytest.importorskip("ase")
    from ase.io import read
    from pipeline_contracts.model_plugins.structure.adapters import build_finite_metal_cluster

    recipe = _read("wp1_coordination_and_docking.json")
    parameters = recipe["supported_cluster_docking"]["cluster_construction"]["parameters"]
    output = tmp_path / "cu13.extxyz"

    # The generic Builder requires the exact Owner receipt and frozen recipe
    # provenance; the recipe data supplies the scientific parameters only.
    from pipeline_contracts.scientific_planning.bundle import canonical_sha256

    decision = {
        "decision_id": "v41-wp1-owner-mode", "subject": "model_recipe.construction_mode",
        "selected_value": "OWNER_APPROVED_BUILDER_GENERATION", "project_id": "v41",
        "project_run_id": "v41-run", "target_id": "v41-cluster", "owner_identity": "owner",
        "owner_authority": "PROJECT_OWNER", "requires_user_approval": False,
        "applicable_scope": "v41-cluster", "decision_sha256": "a" * 64,
        "approval_ref": {"object_type": "LifecycleOwnerDecisionRecord",
                         "object_id": "v41-wp1-owner-mode", "schema_version": "1.0.0",
                         "sha256": "a" * 64},
    }
    ref = {"evidence_id": "v41-wp1-scale", "source_type": "owner_intake",
           "source_uri": "synthetic://v41/wp1", "source_sha256": "b" * 64,
           "locator": {"kind": "record", "value": "wp1.cluster"}}
    recipe_envelope = {
        "model_type": "FINITE_CLUSTER", "project_id": "v41", "project_run_id": "v41-run",
        "target_id": "v41-cluster", "composition": parameters.get("expected_composition"),
        "construction_parameters": parameters, "decision_records": [decision],
        "source_evidence_refs": [ref],
    }
    sources = [{
        "parameter_path": name, "source_kind": "MANIFEST_EVIDENCE",
        "evidence_ids": [ref["evidence_id"]], "value_sha256": canonical_sha256(value),
    } for name, value in parameters.items()]
    request = {
        **parameters,
        "project_id": "v41", "project_run_id": "v41-run", "target_id": "v41-cluster",
        "owner_construction_decision": decision,
        "model_recipe": recipe_envelope, "model_recipe_sha256": canonical_sha256(recipe_envelope),
        "construction_parameters": parameters,
        "construction_parameters_sha256": canonical_sha256(parameters),
        "construction_parameter_sources": sources,
        "construction_parameter_sources_sha256": canonical_sha256(sources),
    }
    result = build_finite_metal_cluster(request, output_path=output)
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result.get("errors")
    atoms = read(str(output), format="extxyz")
    assert len(atoms) == 13
    assert atoms.get_chemical_symbols() == ["Cu"] * 13

    distances = atoms.get_all_distances()
    for atom_index in range(len(atoms)):
        distances[atom_index, atom_index] = float("inf")
    nearest_neighbor = float(distances.min())
    assert 2.43 <= nearest_neighbor <= 2.56, nearest_neighbor
    assert result["validation"]["minimum_interatomic_distance"]["status"] == "PASS"
    assert result["validation"]["minimum_interatomic_distance"]["observed_minimum_distance_angstrom"] == pytest.approx(
        nearest_neighbor
    )
