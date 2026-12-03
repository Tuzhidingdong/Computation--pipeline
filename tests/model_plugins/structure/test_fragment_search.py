from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
from pathlib import Path

import numpy as np
import pytest

from pipeline_contracts.model_plugins.structure.fragment_search import (
    assemble_source_backed_fragments,
    generate_rigid_body_placement_seeds,
    run_constrained_minima_hopping,
)
from pipeline_contracts.model_plugins.structure.core import sha256_file


def _artifact_test_root(tmp_path: Path, name: str) -> Path:
    configured = os.environ.get("FRAGMENT_SEARCH_ARTIFACT_DIR")
    root = (Path(configured) if configured else tmp_path) / name
    root.mkdir(parents=True, exist_ok=False)
    return root


def _canonical_sha(value):
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _write_stk_fragment_sources(root: Path):
    stk = pytest.importorskip("stk")
    root.mkdir(parents=True, exist_ok=True)

    def make_metal(element: str):
        atom_type = getattr(stk, element)
        atom = atom_type(0, charge=2)
        return stk.BuildingBlock(
            smiles=f"[{element}+2]",
            functional_groups=(stk.SingleAtom(atom),),
            position_matrix=[[0.0, 0.0, 0.0]],
        )

    writer = stk.MolWriter()
    sources = {}
    for fragment_id, block in (
        ("cu", make_metal("Cu")),
        ("sn", make_metal("Sn")),
        ("ligand-a", stk.BuildingBlock(smiles="NCCN")),
        ("ligand-b", stk.BuildingBlock(smiles="NCC(C)N")),
    ):
        path = root / f"{fragment_id}.mol"
        writer.write(block, str(path))
        base = stk.BuildingBlock.init_from_file(str(path))
        atom_ids = [f"{fragment_id}-atom-{atom.get_id():03d}" for atom in base.get_atoms()]
        donors = [
            atom_ids[int(atom.get_id())]
            for atom in base.get_atoms()
            if int(atom.get_atomic_number()) == 7
        ]
        sources[fragment_id] = {
            "path": str(path),
            "sha256": sha256_file(path),
            "atom_ids": atom_ids,
            "donor_atom_ids": donors,
        }
    return sources


def _assembly_recipe(sources):
    fragments = []
    site_positions = {
        "cu": [-1.05, 0.0, 0.0],
        "sn": [1.05, 0.0, 0.0],
        "ligand-a": [0.0, 2.1, 0.0],
        "ligand-b": [0.0, -2.1, 0.0],
    }
    for fragment_id in ("cu", "sn", "ligand-a", "ligand-b"):
        item = sources[fragment_id]
        role = "metal" if fragment_id in {"cu", "sn"} else "ligand"
        source = {"path": item["path"], "sha256": item["sha256"]}
        evidence_ref = {
            "evidence_id": f"synthetic-fixture:{fragment_id}",
            "uri": f"fixture://fragment-search/{fragment_id}",
            "sha256": item["sha256"],
            "locator": {"file": Path(item["path"]).name, "source_atom_order": "file"},
        }
        record = {
            "fragment_id": fragment_id,
            "role": role,
            "source": source,
            "evidence_ref": evidence_ref,
            "atom_ids": item["atom_ids"],
            "site_position_angstrom": site_positions[fragment_id],
        }
        if role == "metal":
            record["metal_anchor_atom_id"] = item["atom_ids"][0]
        else:
            record["donor_atom_ids"] = item["donor_atom_ids"]
        fragments.append(record)

    edges = []
    for ligand_id in ("ligand-a", "ligand-b"):
        donors = sources[ligand_id]["donor_atom_ids"]
        assert len(donors) == 2
        edges.extend([
            {
                "metal_fragment_id": "cu",
                "metal_atom_id": sources["cu"]["atom_ids"][0],
                "ligand_fragment_id": ligand_id,
                "ligand_atom_id": donors[0],
                "distance_range_angstrom": [0.01, 20.0],
            },
            {
                "metal_fragment_id": "sn",
                "metal_atom_id": sources["sn"]["atom_ids"][0],
                "ligand_fragment_id": ligand_id,
                "ligand_atom_id": donors[1],
                "distance_range_angstrom": [0.01, 20.0],
            },
        ])
    return {
        "schema_version": "1.0.0",
        "recipe_id": "synthetic-cu-sn-bridged-chelates",
        "random_seed": 20261130,
        "internal_bond_distance_tolerance_angstrom": 0.30,
        "fragments": fragments,
        "coordination_edges": edges,
    }


def test_real_stk_source_fragments_assemble_with_complete_atom_lineage_and_seeds(tmp_path):
    tmp_path = _artifact_test_root(tmp_path, "source-assembly-and-seeds")
    sources = _write_stk_fragment_sources(tmp_path / "sources")
    recipe = _assembly_recipe(sources)
    assembly_dir = tmp_path / "assembly"
    result = assemble_source_backed_fragments(recipe, assembly_dir)
    assert result["status"] == "ASSEMBLED_REVIEW_ONLY", result
    assert result["approval"]["scientific_approval"] is False
    assert result["approval"]["artifact_registered"] is False
    assert result["geometry_check"]["coordination_edge_count"] == 4

    topology = json.loads(Path(result["topology_path"]).read_text(encoding="utf-8"))
    assert topology["assembly_provenance"]["provider"] == "stk"
    assert topology["assembly_provenance"]["version"] == "2026.10.25.0"
    assert len(topology["atoms"]) == sum(len(item["atom_ids"]) for item in recipe["fragments"])
    assert len(topology["coordination_edges"]) == 4
    assert len({item["atom_id"] for item in topology["atoms"]}) == len(topology["atoms"])
    assert {item["fragment_id"] for item in topology["atoms"]} == {
        "cu", "sn", "ligand-a", "ligand-b"
    }
    assert all(item["source"]["evidence_ref"]["sha256"] == item["source"]["sha256"]
               for item in topology["fragments"])
    assert all(item["distance_range_angstrom"] is not None for item in topology["bonds"])

    structure_source = {
        "path": result["structure"]["path"],
        "sha256": result["structure"]["sha256"],
    }
    seed_dir = tmp_path / "placement-seeds"
    seed_result = generate_rigid_body_placement_seeds(
        structure_source,
        topology,
        seed_dir,
        placement_count=3,
        random_seed=20261130,
        minimum_nonbonded_distance_angstrom=0.30,
    )
    assert seed_result["status"] == "PLACEMENT_SEEDS_READY_FOR_REVIEW", seed_result
    assert seed_result["accepted_placement_count"] >= 2
    assert seed_result["approval"]["scientific_approval"] is False

    from ase.io import read
    base = read(result["structure"]["path"])
    base_distances = {}
    id_to_index = {
        str(atom_id): index
        for index, atom_id in enumerate(base.arrays["atom_id"])
    }
    for bond in topology["bonds"]:
        i = id_to_index[bond["atom1_id"]]
        j = id_to_index[bond["atom2_id"]]
        base_distances[(bond["atom1_id"], bond["atom2_id"])] = np.linalg.norm(
            base.positions[i] - base.positions[j]
        )
    for seed in seed_result["seed_records"]:
        candidate = read(str(seed_dir / seed["path"]))
        assert np.array_equal(candidate.arrays["atom_id"], base.arrays["atom_id"])
        for bond in topology["bonds"]:
            i = id_to_index[bond["atom1_id"]]
            j = id_to_index[bond["atom2_id"]]
            distance = np.linalg.norm(candidate.positions[i] - candidate.positions[j])
            assert distance == pytest.approx(
                base_distances[(bond["atom1_id"], bond["atom2_id"])],
                abs=1e-7,
            )


def test_fragment_assembly_rejects_missing_evidence_and_wrong_source_hash_before_output(tmp_path):
    sources = _write_stk_fragment_sources(tmp_path / "sources")
    recipe = _assembly_recipe(sources)
    recipe["fragments"][0].pop("evidence_ref")
    output = tmp_path / "must-not-exist"
    result = assemble_source_backed_fragments(recipe, output)
    assert result["status"] == "NEEDS_DECISION"
    assert not output.exists()

    recipe = _assembly_recipe(sources)
    recipe["fragments"][0]["source"]["sha256"] = "0" * 64
    result = assemble_source_backed_fragments(recipe, output)
    assert result["status"] == "NEEDS_DECISION"
    assert not output.exists()


def test_ase_minima_hopping_preserves_fixed_surface_and_declared_dimer_bond(tmp_path):
    tmp_path = _artifact_test_root(tmp_path, "ase-minima-hopping")
    ase = pytest.importorskip("ase")
    from ase import Atoms
    from ase.build import fcc110
    from ase.calculators.emt import EMT
    from ase.io import read, write

    slab = fcc110("Pt", size=(3, 2, 3), vacuum=12.0)
    surface_count = len(slab)
    top_z = float(slab.positions[:, 2].max())
    cu2 = Atoms(
        "Cu2",
        positions=[
            [0.0, 0.0, top_z + 3.0],
            [2.3, 0.0, top_z + 3.0],
        ],
    )
    cell = slab.get_cell()
    xy_center = 0.5 * (cell[0] + cell[1])
    cu2.translate([xy_center[0], xy_center[1], 0.0])
    atoms = slab + cu2

    atom_ids = [f"pt-{index:03d}" for index in range(surface_count)] + ["cu-0", "cu-1"]
    fragment_ids = ["pt-surface"] * surface_count + ["cu2-adsorbate"] * 2
    atoms.new_array("atom_id", np.asarray(atom_ids, dtype=str))
    atoms.new_array("fragment_id", np.asarray(fragment_ids, dtype=str))
    structure_path = tmp_path / "cu2-pt.extxyz"
    write(str(structure_path), atoms, format="extxyz")

    topology_atoms = [
        {
            "atom_id": atom_ids[index],
            "fragment_id": fragment_ids[index],
            "element": atoms[index].symbol,
            "fragment_role": "surface" if index < surface_count else "adsorbate",
        }
        for index in range(len(atoms))
    ]
    topology = {
        "recipe_sha256": "a" * 64,
        "atoms": topology_atoms,
        "bonds": [{
            "atom1_id": "cu-0",
            "atom2_id": "cu-1",
            "kind": "fragment_internal",
            "bond_order": 1.0,
            "distance_range_angstrom": [1.8, 2.6],
        }],
        "fragments": [
            {"fragment_id": "pt-surface", "role": "support"},
            {"fragment_id": "cu2-adsorbate", "role": "ligand"},
        ],
        "source_evidence_refs": [{
            "evidence_id": "synthetic-fixture:cu2-pt",
            "uri": "fixture://fragment-search/cu2-pt",
            "sha256": sha256_file(structure_path),
        }],
    }
    parameters = {"calculator": "EMT", "elements": ["Cu", "Pt"]}
    provenance = {
        "name": "ASE EMT",
        "version": importlib.metadata.version("ase"),
        "parameters": parameters,
        "parameters_sha256": _canonical_sha(parameters),
    }
    config = {
        "total_steps": 10,
        "T0_kelvin": 1500.0,
        "Ediff0_ev": 1.0,
        "mdmin": 2,
        "fmax_ev_per_angstrom": 0.05,
        "minima_threshold_angstrom": 0.5,
        "hookean_force_constant_ev_per_angstrom2": 5.0,
        "minimum_nonbonded_distance_angstrom": 0.35,
        "cluster_rmsd_threshold_angstrom": 0.08,
        "random_seed": 42,
        "fixed_atom_ids": atom_ids[:surface_count],
        "plane_upper_bounds": [{
            "atom_id": "cu-0",
            "plane": [0.0, 0.0, 1.0, -(top_z + 8.0)],
            "force_constant_ev_per_angstrom2": 2.0,
        }],
    }
    output = tmp_path / "minima-hopping"
    result = run_constrained_minima_hopping(
        {"path": str(structure_path), "sha256": sha256_file(structure_path)},
        topology,
        config,
        output,
        calculator=EMT(),
        calculator_provenance=provenance,
    )
    assert result["status"] == "SEARCH_COMPLETED_REVIEW_ONLY", result
    assert result["minima_count"] >= 1
    assert result["distinct_topology_rmsd_clusters"] >= 2
    assert result["approval"]["scientific_approval"] is False
    assert (output / "hop.log").is_file()
    assert (output / "minima.traj").is_file()
    reviewable_minima = [
        minimum for minimum in result["minima"]
        if minimum["status"] == "UNAPPROVED_REVIEW_ONLY"
    ]
    rejected_minima = [
        minimum for minimum in result["minima"]
        if minimum["status"] == "RETAINED_REJECTED_DIAGNOSTIC"
    ]
    assert len(reviewable_minima) >= 2, "the search must retain multiple topology-valid minima"
    assert len({minimum["cluster_id"] for minimum in reviewable_minima}) >= 2
    assert all(minimum["fixed_atoms_preserved"] for minimum in result["minima"])
    assert all(
        minimum["topology_preserved"]
        and minimum["converged"]
        and not minimum["nonbonded_overlaps"]
        for minimum in reviewable_minima
    )
    assert all(
        minimum["rejection_reasons"]
        and (
            not minimum["topology_preserved"]
            or not minimum["converged"]
            or minimum["nonbonded_overlaps"]
        )
        for minimum in rejected_minima
    )
    assert any(
        not bond["within_range"]
        for minimum in rejected_minima
        for bond in minimum["bond_checks"]
    ), "at least one out-of-range minimum must remain a rejected diagnostic"

    for minimum in result["minima"]:
        assert minimum["atom_identity_mapping"] in {
            "verified_in_trajectory",
            "rebound_from_verified_input_atom_index_order",
        }
        saved_minimum = read(str(output / minimum["path"]))
        assert np.array_equal(
            saved_minimum.arrays["atom_id"],
            np.asarray(atom_ids, dtype=str),
        )
