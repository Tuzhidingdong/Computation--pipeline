from __future__ import annotations

from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

import pytest

from projects.corr_dft_v4_1.model_plugin.stk_builder import (
    STK_VERSION,
    STK_GIT_COMMIT,
    STK_WHEEL_SHA256,
    STKAssemblySpec,
    STKBuilderError,
    build_stk_candidates,
)
from projects.corr_dft_v4_1.model_plugin.pipeline import generate_validate_review


def _evidence(label: str) -> dict:
    digest = hashlib.sha256(label.encode("utf-8")).hexdigest()
    return {
        "evidence_id": f"SYNTHETIC-{label}",
        "source_type": "synthetic_test",
        "source_uri": f"synthetic://issue-69/{label}",
        "source_sha256": digest,
        "locator": {"kind": "test_fixture", "value": label},
        "scope": "synthetic STK API acceptance only; not scientific evidence",
    }


def _ligand_definition(stk, block_id: str, smiles: str) -> dict:
    """Create an explicit synthetic atom/bond identity map from real STK parsing."""
    block = stk.BuildingBlock(smiles=smiles)
    atoms = tuple(block.get_atoms())
    atom_ids = [f"{block_id}:atom-{index:02d}" for index in range(len(atoms))]
    donors = [
        atom_ids[atom.get_id()]
        for atom in atoms
        if atom.get_atomic_number() == 7
    ]
    assert len(donors) == 2, f"fixture {block_id} must have exactly two N donors"
    ranges = []
    for bond in block.get_bonds():
        ranges.append({
            "atom1_id": atom_ids[bond.get_atom1().get_id()],
            "atom2_id": atom_ids[bond.get_atom2().get_id()],
            # Broad synthetic-only bounds; never reuse as scientific CORR constraints.
            "distance_range_angstrom": [0.25, 4.0],
        })
    return {
        "smiles": smiles,
        # STK BuildingBlock adds explicit H atoms; every resulting atom is mapped.
        "atom_ids": atom_ids,
        "donor_atom_ids": donors,
        "formal_charge": sum(atom.get_charge() for atom in atoms),
        "protonation_state": "neutral free-base diamine synthetic fixture",
        "bond_distance_ranges": ranges,
        "coordination_distance_range_angstrom": [0.25, 20.0],
        "evidence_refs": [_evidence(f"{block_id}-graph")],
    }


def _synthetic_recipe(stk) -> dict:
    # Two different metals and two different bidentate ligand graphs are deliberately
    # assigned across four Paddlewheel ligand vertices. No real CORR structure is implied.
    ligand_a = _ligand_definition(stk, "L2", "NCCN")
    ligand_b = _ligand_definition(stk, "L3", "NCCCN")
    composition = Counter({"Cu": 1, "Sn": 1})
    for definition in (ligand_a, ligand_b):
        block = stk.BuildingBlock(smiles=definition["smiles"])
        block_composition = Counter(atom.__class__.__name__ for atom in block.get_atoms())
        # STK element subclasses expose their chemical symbol as the class name.
        composition.update({element: count * 2 for element, count in block_composition.items()})
    # Hill order for this fixture: C, H, then remaining elements alphabetically.
    expected_composition = dict(composition)
    assert expected_composition == {"Cu": 1, "Sn": 1, "C": 10, "H": 36, "N": 8}

    return {
        "schema_version": "1.0.0",
        "project_id": "corr-stk-synthetic-acceptance",
        "model_id": "synthetic-cu-sn-paddlewheel",
        "builder_backend": "stk",
        "synthetic_test_only": True,
        "expected": {
            "atom_count": 56,
            "formula": "C10H36CuN8Sn",
            "composition": expected_composition,
            "charge": 4,
            "multiplicity": 1,
            "candidate_count": 1,
        },
        "build_constraints": {
            "candidate_variants": [
                {"candidate_id": "synthetic-mixed-paddlewheel", "scale_multiplier": 1.0}
            ]
        },
        "evidence": [_evidence("synthetic-input-dossier")],
        "assembly_recipe": {
            "topology": "Paddlewheel",
            "topology_evidence_refs": [_evidence("synthetic-topology-fixture")],
            "evidence_refs": [_evidence("synthetic-assembly-recipe")],
            "metal_building_blocks": {
                "Cu": {
                    "element": "Cu", "atom_id": "Cu:atom-0",
                    "formal_charge": 2, "oxidation_state": 2,
                    "evidence_refs": [_evidence("synthetic-cu-source")],
                },
                "Sn": {
                    "element": "Sn", "atom_id": "Sn:atom-0",
                    "formal_charge": 2, "oxidation_state": 2,
                    "evidence_refs": [_evidence("synthetic-sn-source")],
                },
            },
            "metals": [
                {"vertex_id": 0, "placement_id": "Cu-site-0", "building_block_id": "Cu"},
                {"vertex_id": 1, "placement_id": "Sn-site-1", "building_block_id": "Sn"},
            ],
            "ligand_building_blocks": {"L2": ligand_a, "L3": ligand_b},
            "ligands": [
                {"vertex_id": 0, "placement_id": "L2-site-0", "building_block_id": "L2"},
                {"vertex_id": 1, "placement_id": "L3-site-1", "building_block_id": "L3"},
                {"vertex_id": 2, "placement_id": "L2-site-2", "building_block_id": "L2"},
                {"vertex_id": 3, "placement_id": "L3-site-3", "building_block_id": "L3"},
            ],
            "axial_ligands": [],
            "required_axial_ligands": [],
        },
    }


def test_formula_only_input_is_not_a_coordination_recipe():
    with pytest.raises(STKBuilderError, match="formula-only input cannot build"):
        STKAssemblySpec.from_mapping({
            "schema_version": "1.0.0",
            "project_id": "corr_dft_v4_1",
            "model_id": "Cu-20",
            "builder_backend": "stk",
            "expected": {"formula": "Cu15C28H20O20"},
        })


def test_paddlewheel_topology_requires_source_or_approved_decision_record():
    with pytest.raises(STKBuilderError, match="source EvidenceRefs or an approved DecisionRecord"):
        STKAssemblySpec.from_mapping({
            "schema_version": "1.0.0",
            "project_id": "corr_dft_v4_1",
            "model_id": "Cu-20",
            "builder_backend": "stk",
            "assembly_recipe": {"topology": "Paddlewheel"},
        })


def test_axial_water_is_not_silently_dropped():
    stk = pytest.importorskip("stk")
    raw = _synthetic_recipe(stk)
    raw["assembly_recipe"]["axial_ligands"] = [{"component": "H2O"}]
    with pytest.raises(STKBuilderError, match="STK_UNSUPPORTED_AXIAL_LIGAND"):
        STKAssemblySpec.from_mapping(raw)


def test_required_axial_water_blocks_even_when_axial_ligand_list_is_empty():
    stk = pytest.importorskip("stk")
    raw = _synthetic_recipe(stk)
    raw["assembly_recipe"]["required_axial_ligands"] = [
        {"component": "H2O", "role": "axial", "evidence_refs": [_evidence("water-site")]}
    ]
    with pytest.raises(STKBuilderError, match="STK_UNSUPPORTED_REQUIRED_AXIAL_LIGAND"):
        STKAssemblySpec.from_mapping(raw)


def test_ambiguous_donor_mapping_is_rejected_before_stk_construction():
    stk = pytest.importorskip("stk")
    raw = _synthetic_recipe(stk)
    raw["assembly_recipe"]["ligand_building_blocks"]["L2"]["donor_atom_ids"] = [
        raw["assembly_recipe"]["ligand_building_blocks"]["L2"]["donor_atom_ids"][0],
        raw["assembly_recipe"]["ligand_building_blocks"]["L2"]["donor_atom_ids"][0],
    ]
    with pytest.raises(STKBuilderError, match="exactly two unambiguous donor_atom_ids"):
        STKAssemblySpec.from_mapping(raw)


def test_synthetic_recipe_cannot_enter_project_artifact_and_review_pipeline(tmp_path):
    stk = pytest.importorskip("stk")
    raw = _synthetic_recipe(stk)

    class Lifecycle:
        def __init__(self):
            self.transitions = []

        def transition(self, *args, **kwargs):
            self.transitions.append((args, kwargs))

    lifecycle = Lifecycle()
    with pytest.raises(ValueError, match="SYNTHETIC_TEST_ONLY"):
        generate_validate_review(
            [raw], tmp_path / "models", lifecycle=lifecycle, project_run_id="synthetic-run",
            data_analysis_api=object(), format_ids={}, parent_artifact_ids=[],
            pseudopotential_valence_by_model={},
        )
    assert lifecycle.transitions[-1][0][1:] == ("MODEL_GENERATE", "FAILED")


def test_real_stk_paddlewheel_mixed_metal_ligand_build_and_extxyz_readback(tmp_path):
    stk = pytest.importorskip("stk")
    ase = pytest.importorskip("ase")
    from ase.io import read

    raw = _synthetic_recipe(stk)
    spec = STKAssemblySpec.from_mapping(raw)
    configured_artifact_dir = os.environ.get("CORR_STK_ACCEPTANCE_ARTIFACT_DIR")
    if configured_artifact_dir:
        output_dir = Path(configured_artifact_dir)
        if output_dir.exists():
            shutil.rmtree(output_dir)
        output_dir.mkdir(parents=True)
    else:
        output_dir = tmp_path / "stk-candidates"

    candidates = build_stk_candidates(spec, output_dir)
    assert len(candidates) == 1
    candidate = candidates[0]
    atoms = read(candidate.structure_path, index=0, format="extxyz")
    topology = json.loads(candidate.topology_path.read_text(encoding="utf-8"))
    metadata = json.loads(candidate.metadata_path.read_text(encoding="utf-8"))

    assert len(atoms) == 56
    assert Counter(atoms.get_chemical_symbols()) == Counter(raw["expected"]["composition"])
    assert atoms.pbc.tolist() == [False, False, False]
    assert len(set(str(value) for value in atoms.arrays["atom_id"])) == 56
    assert len(topology["source_atom_mapping"]) == 56
    assert len(topology["coordination_edges"]) == 8
    assert topology["coordination_graph"]["topology"] == "Paddlewheel"
    assert {
        entry["element"] for entry in topology["atoms"]
        if entry["building_block_id"] in {"Cu", "Sn"}
    } == {"Cu", "Sn"}
    assert len({entry["placement_id"] for entry in topology["atoms"] if entry["vertex_id"] >= 0}) == 6
    assert metadata["provider"]["version"] == STK_VERSION
    assert metadata["provider"]["git_tag_commit"] == STK_GIT_COMMIT
    assert metadata["provider"]["wheel_sha256"] == STK_WHEEL_SHA256
    assert metadata["provider"]["license"] == "MIT"
    assert metadata["synthetic_test_only"] is True
    assert metadata["production_ready"] is False
    assert metadata["atom_mapping_complete"] is True
    assert metadata["extxyz_readback_verified"] is True

    if configured_artifact_dir:
        acceptance = {
            "status": "PASS",
            "test_scope": "synthetic real-STK API acceptance only",
            "candidate_id": candidate.candidate_id,
            "atom_count": len(atoms),
            "formula": atoms.get_chemical_formula(mode="hill"),
            "coordination_edge_count": len(topology["coordination_edges"]),
            "source_mapping_count": len(topology["source_atom_mapping"]),
            "metadata": metadata,
        }
        (output_dir / "acceptance.json").write_text(
            json.dumps(acceptance, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
