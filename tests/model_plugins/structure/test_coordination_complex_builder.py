from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil

import pytest

try:
    import stk
    import ase
    from ase import Atoms
    from ase.data import chemical_symbols, atomic_numbers
    from ase.io import write
    import numpy as np
except ImportError:
    # The repository's unittest-discovery suite does not install optional STK.
    # The dedicated real-library workflow installs both STK and ASE and runs
    # these functions under pytest; unittest discovery must still import cleanly.
    stk = None
    ase = None
    Atoms = None
    chemical_symbols = {}
    atomic_numbers = {}
    write = None
    np = None

from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.scientific_planning.model_recipe_planner import (
    plan_model_recipe_from_context,
)
from pipeline_contracts.scientific_planning.plugin_registry import (
    MODEL_PLUGIN_REGISTRY,
)


pytestmark = pytest.mark.skipif(
    stk is None or ase is None,
    reason="optional real-STK acceptance dependencies are installed only in the dedicated Builder workflow",
)


MANIFEST_SHA = "1" * 64
FROZEN_DOCX_SHA = "2" * 64
SOURCE_SHA = "3" * 64
EVIDENCE_ID = "ev-coordination-synthetic"


def _evidence() -> dict:
    return {
        "evidence_id": EVIDENCE_ID,
        "source_type": "document",
        "source_uri": "synthetic://coordination-complex/explicit-input-fixture",
        "source_sha256": SOURCE_SHA,
        "locator": {"kind": "paragraph", "value": "synthetic-only#paragraph=1"},
        "scope": "SYNTHETIC TEST FIXTURE ONLY",
        "notes": "Synthetic API acceptance evidence; not a scientific source or CORR model.",
    }


def _binding() -> dict:
    return {"evidence_ref_ids": [EVIDENCE_ID], "decision_record_ids": []}


def _building_block(smiles: str, building_block_id: str, source_prefix: str) -> tuple[dict, list[int]]:
    block = stk.BuildingBlock(smiles=smiles)
    atoms = sorted(tuple(block.get_atoms()), key=lambda atom: int(atom.get_id()))
    atom_records = []
    donor_ids = []
    for atom in atoms:
        local_id = int(atom.get_id())
        element = chemical_symbols[int(atom.get_atomic_number())]
        formal_charge = int(atom.get_charge())
        atom_records.append({
            "local_atom_id": local_id,
            "source_atom_id": f"{source_prefix}:atom-{local_id:03d}",
            "element": element,
            "formal_charge": formal_charge,
        })
        if element == "N":
            donor_ids.append(local_id)
    return {
        "building_block_id": building_block_id,
        "smiles": smiles,
        "formal_charge": sum(item["formal_charge"] for item in atom_records),
        "atoms": atom_records,
    }, donor_ids


def _coordination_recipe() -> dict:
    evidence_binding = _binding()
    metals = [
        {
            "placement_id": "metal-fe-placement",
            "vertex_id": 10,
            "element": "Fe",
            "metal_atom_local_id": 0,
            "building_block": {
                "building_block_id": "metal-fe",
                "smiles": "[Fe+2]",
                "formal_charge": 2,
                "atoms": [{
                    "local_atom_id": 0,
                    "source_atom_id": "metal-fe:source-atom-000",
                    "element": "Fe",
                    "formal_charge": 2,
                }],
            },
            "position_angstrom": [-1.05, 0.0, 0.0],
            "evidence_binding": deepcopy(evidence_binding),
        },
        {
            "placement_id": "metal-co-placement",
            "vertex_id": 11,
            "element": "Co",
            "metal_atom_local_id": 0,
            "building_block": {
                "building_block_id": "metal-co",
                "smiles": "[Co+2]",
                "formal_charge": 2,
                "atoms": [{
                    "local_atom_id": 0,
                    "source_atom_id": "metal-co:source-atom-000",
                    "element": "Co",
                    "formal_charge": 2,
                }],
            },
            "position_angstrom": [1.05, 0.0, 0.0],
            "evidence_binding": deepcopy(evidence_binding),
        },
    ]

    ligand_positions = (
        [0.0, 2.10, 0.0],
        [0.0, 0.0, 2.10],
        [0.0, -2.10, 0.0],
        [0.0, 0.0, -2.10],
    )
    ligands = []
    edges = []
    for index, position in enumerate(ligand_positions):
        block, donors = _building_block(
            "NCCN", f"equatorial-block-{index + 1}", f"equatorial-{index + 1}"
        )
        assert len(donors) == 2
        vertex_id = 20 + index
        ligands.append({
            "placement_id": f"equatorial-placement-{index + 1}",
            "vertex_id": vertex_id,
            "role": "equatorial",
            "denticity": 2,
            "building_block": block,
            "donor_atom_local_ids": donors,
            "protonation_state": "neutral; explicitly declared synthetic fixture state",
            "position_angstrom": position,
            "evidence_binding": deepcopy(evidence_binding),
        })
        edges.extend([
            {
                "edge_id": f"equatorial-{index + 1}-fe",
                "metal_vertex_id": 10,
                "ligand_vertex_id": vertex_id,
                "donor_atom_local_id": donors[0],
            },
            {
                "edge_id": f"equatorial-{index + 1}-co",
                "metal_vertex_id": 11,
                "ligand_vertex_id": vertex_id,
                "donor_atom_local_id": donors[1],
            },
        ])

    water_block, oxygen_donors = _building_block("O", "axial-water-block", "axial-water")
    assert len(oxygen_donors) == 0  # Oxygen is explicitly selected below as the one donor.
    water_atoms = water_block["atoms"]
    oxygen_local_ids = [
        item["local_atom_id"] for item in water_atoms if item["element"] == "O"
    ]
    assert len(oxygen_local_ids) == 1
    axial_vertex_id = 30
    ligands.append({
        "placement_id": "axial-water-placement",
        "vertex_id": axial_vertex_id,
        "role": "axial",
        "denticity": 1,
        "building_block": water_block,
        "donor_atom_local_ids": oxygen_local_ids,
        "protonation_state": "neutral H2O; explicitly declared synthetic fixture state",
        "position_angstrom": [3.15, 0.0, 0.0],
        "target_metal_vertex_id": 11,
        "evidence_binding": deepcopy(evidence_binding),
    })
    edges.append({
        "edge_id": "axial-water-to-co",
        "metal_vertex_id": 11,
        "ligand_vertex_id": axial_vertex_id,
        "donor_atom_local_id": oxygen_local_ids[0],
    })

    counts: Counter[str] = Counter()
    total_charge = 0
    for placement in metals + ligands:
        block = placement["building_block"]
        total_charge += block["formal_charge"]
        counts.update(item["element"] for item in block["atoms"])

    return {
        "schema_version": "1.0.0",
        "recipe_id": "synthetic-two-metal-explicit-coordination-recipe",
        "metals": metals,
        "ligands": ligands,
        "topology": {
            "edges": edges,
            "evidence_binding": deepcopy(evidence_binding),
        },
        "geometry": {
            "coordinate_unit": "angstrom",
            "geometry_source": "EXPLICIT_COORDINATES",
            "evidence_binding": deepcopy(evidence_binding),
        },
        "atom_inventory": {
            "atom_count": sum(counts.values()),
            "element_counts": dict(sorted(counts.items())),
            "evidence_binding": deepcopy(evidence_binding),
        },
        "electronic_state": {
            "total_formal_charge": total_charge,
            "multiplicity": 1,
            "evidence_binding": deepcopy(evidence_binding),
        },
        "evidence_binding": deepcopy(evidence_binding),
    }


def _claim(field_path: str, value) -> dict:
    return {
        "field_path": field_path,
        "value": deepcopy(value),
        "claim_id": "claim-" + field_path.replace(".", "-"),
        "claim_status": "CONFIRMED",
        "evidence_ids": [EVIDENCE_ID],
    }


def _planning_input(coordination_recipe: dict | None = None) -> dict:
    coordination_recipe = coordination_recipe or _coordination_recipe()
    composition = coordination_recipe["atom_inventory"]["element_counts"]
    charge = coordination_recipe["electronic_state"]["total_formal_charge"]
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "synthetic-coordination-project",
            "project_run_id": "synthetic-coordination-run-001",
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": FROZEN_DOCX_SHA,
        },
        "scientific_goals": [
            _claim(
                "scientific_goals.scientific_role",
                "Synthetic acceptance of explicit coordination-complex topology construction.",
            ),
        ],
        "systems": [
            _claim("systems.model_type", "COORDINATION_COMPLEX"),
        ],
        "task_intents": [
            _claim("task_intents.task_family", "STRUCTURE"),
        ],
        "model_requirements": [
            _claim("model_requirements.coordination_complex_recipe", coordination_recipe),
            _claim("model_requirements.composition", composition),
            _claim("model_requirements.charge", charge),
            _claim("model_requirements.multiplicity", 1),
        ],
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": [_evidence()],
        "unresolved_or_unmapped": [],
        "data_classification": "SYNTHETIC",
    }


def _registry_build(
    coordination_recipe: dict,
    output_dir: Path,
    *,
    min_interatomic_distance_angstrom: float | None = None,
) -> dict:
    planning_input = _planning_input(coordination_recipe)
    model_electronic_state = {
        "charge": coordination_recipe["electronic_state"]["total_formal_charge"],
        "multiplicity": coordination_recipe["electronic_state"]["multiplicity"],
    }
    return MODEL_PLUGIN_REGISTRY.invoke(
        "build_explicit_coordination_complex",
        {
            "coordination_recipe": coordination_recipe,
            "source_evidence_refs": planning_input["evidence_refs"],
            "decision_records": [],
            "model_electronic_state": model_electronic_state,
            "model_composition": coordination_recipe["atom_inventory"]["element_counts"],
            "model_recipe_context": {"data_classification": "SYNTHETIC"},
            **(
                {"min_interatomic_distance_angstrom": min_interatomic_distance_angstrom}
                if min_interatomic_distance_angstrom is not None else {}
            ),
        },
        output_dir=output_dir,
    )


def _assert_planner_is_plan_only(coordination_recipe: dict | None = None) -> dict:
    result = plan_model_recipe_from_context(_planning_input(coordination_recipe))
    assert result["status"] == "IMPLEMENTATION_GAP", result
    recipe = result["model_recipe"]
    assert recipe is not None
    validate_object(recipe, "ModelRecipe")
    assert recipe["schema_version"] == "1.1.0"
    assert recipe["model_type"] == "COORDINATION_COMPLEX"
    assert recipe["validation_contract"]["dag_execution_adapter_status"] == "INTEGRATED_PLAN_ONLY"
    assert all(step["execution_status"] != "EXECUTABLE" for step in recipe["construction_steps"])
    assert not any(
        gap.get("code") == "MODEL_RECIPE_DAG_EXECUTOR_NOT_INTEGRATED"
        for gap in result["implementation_gaps"]
    )
    return result

def _fragment_seed_recipe(directory: Path) -> dict:
    recipe = _coordination_recipe()
    numbers: list[int] = []
    positions: list[list[float]] = []
    seed_ids: list[str] = []
    for placement in recipe["metals"] + recipe["ligands"]:
        center = np.asarray(placement["position_angstrom"], dtype=float)
        atoms = sorted(
            placement["building_block"]["atoms"],
            key=lambda atom: atom["local_atom_id"],
        )
        placement_seed_ids = []
        midpoint = (len(atoms) - 1) / 2.0
        for atom in atoms:
            seed_id = f"seed:{placement['placement_id']}:{atom['source_atom_id']}"
            placement_seed_ids.append(seed_id)
            seed_ids.append(seed_id)
            numbers.append(atomic_numbers[atom["element"]])
            offset = np.asarray([(atom["local_atom_id"] - midpoint) * 0.04, 0.0, 0.0])
            positions.append((center + offset).tolist())
        placement["seed_atom_ids"] = placement_seed_ids
        placement.pop("position_angstrom")
    seed_path = directory / "synthetic-fragment-assembly-seed.extxyz"
    seed_path.parent.mkdir(parents=True, exist_ok=True)
    seed = Atoms(numbers=numbers, positions=positions, pbc=False)
    seed.set_array("atom_id", np.asarray(seed_ids, dtype=str))
    write(str(seed_path), seed, format="extxyz")
    recipe["geometry"]["geometry_source"] = "FRAGMENT_ASSEMBLY_SEED"
    recipe["geometry"]["seed_structure"] = {
        "path": str(seed_path),
        "sha256": _sha(seed_path),
    }
    return recipe


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_registry_dispatch_to_real_stk_builder_preserves_complete_provenance(tmp_path: Path):
    recipe = _coordination_recipe()
    first_dir = tmp_path / "first"
    first = _registry_build(recipe, first_dir)
    assert first["status"] == "STRUCTURE_BUILT_FOR_REVIEW", first.get("errors")
    assert first["validation"]["status"] == "PASS"
    assert first["validation"]["readback"] == "PASS"
    assert first["validation"]["scientific_approval"] is False
    assert first["validation"]["artifact_registration"] == "NOT_PERFORMED"

    structure_path = first_dir / "stk_coordination_complex.extxyz"
    sidecar_path = first_dir / "stk_coordination_complex_topology.json"
    assert structure_path.is_file()
    assert sidecar_path.is_file()
    structure_sha = _sha(structure_path)
    sidecar_sha = _sha(sidecar_path)
    assert structure_sha == first["provenance"]["derived_structure_sha256"]
    assert sidecar_sha == first["provenance"]["topology_sidecar_sha256"]
    assert structure_sha == first["validation"]["provider_structure_sha256"]

    atom_provenance = first["validation"]["atom_provenance"]
    atom_count = first["provenance"]["atom_count"]
    assert len(atom_provenance) == atom_count
    atom_ids = [item["output_atom_id"] for item in atom_provenance]
    assert len(atom_ids) == len(set(atom_ids)) == atom_count
    assert all(item["source_atom_id"] and item["placement_id"] for item in atom_provenance)
    assert {item["role"] for item in atom_provenance} == {"metal", "equatorial", "axial"}

    graph = first["validation"]["coordination_graph"]
    assert len(graph["metal_vertices"]) == 2
    assert len(graph["ligand_vertices"]) == 5
    assert len(graph["edges"]) == 9
    axial = [item for item in graph["ligand_vertices"] if item["role"] == "axial"]
    assert len(axial) == 1
    assert axial[0]["target_metal_vertex_id"] == 11

    evidence = first["validation"]["source_evidence_bindings"]
    assert evidence["recipe"]["evidence_refs"][0]["evidence_id"] == EVIDENCE_ID
    assert evidence["topology"]["evidence_refs"][0]["source_sha256"] == SOURCE_SHA
    assert first["provenance"]["stk_version"] == "2026.10.25.0"
    assert first["provenance"]["input_recipe_sha256"] == first["validation"]["input_recipe_sha256"]

    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    assert sidecar["source_atom_mapping"] == atom_provenance
    assert sidecar["coordination_graph"] == graph
    assert sidecar["scientific_approval"] is False
    assert sidecar["artifact_registration"] == "NOT_PERFORMED"
    assert sidecar["classification"] == "SYNTHETIC"

    second = _registry_build(recipe, tmp_path / "second")
    assert second["status"] == "STRUCTURE_BUILT_FOR_REVIEW", second.get("errors")
    assert second["provenance"]["derived_structure_sha256"] == structure_sha
    assert second["validation"]["atom_provenance"] == atom_provenance
    assert second["validation"]["coordination_graph"] == graph

    # The integrated Planner still emits the v1.1 DAG but does not claim that
    # a PLANNABLE_ONLY provider/validator chain is production executable.
    _assert_planner_is_plan_only(recipe)

    artifact_dir = os.environ.get("COORDINATION_COMPLEX_ACCEPTANCE_ARTIFACT_DIR")
    if artifact_dir:
        destination = Path(artifact_dir)
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copy2(structure_path, destination / "synthetic_coordination_complex.extxyz")
        shutil.copy2(sidecar_path, destination / "synthetic_coordination_complex_topology.json")
        (destination / "acceptance.json").write_text(
            json.dumps({
                "classification": "SYNTHETIC_TEST_ONLY",
                "status": first["status"],
                "recipe_sha256": first["provenance"]["input_recipe_sha256"],
                "structure_sha256": structure_sha,
                "topology_sidecar_sha256": sidecar_sha,
                "atom_count": atom_count,
                "composition": first["provenance"]["element_counts"],
                "coordination_edge_count": len(graph["edges"]),
                "source_atom_mapping_count": len(atom_provenance),
                "scientific_approval": False,
                "artifact_registration": "NOT_PERFORMED",
                "planner_status": "IMPLEMENTATION_GAP; v1.1 plan-only",
            }, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

def test_registry_dispatch_to_stk_builder_accepts_sha_pinned_fragment_seed(tmp_path: Path):
    coordination_recipe = _fragment_seed_recipe(tmp_path / "seed-source")
    result = _registry_build(coordination_recipe, tmp_path / "seed-run")
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result.get("errors")
    assert result["validation"]["status"] == "PASS"
    seed_record = result["validation"]["geometry_seed"]
    assert seed_record["sha256"] == coordination_recipe["geometry"]["seed_structure"]["sha256"]
    assert seed_record["path"] == str(Path(coordination_recipe["geometry"]["seed_structure"]["path"]).resolve())
    sidecar_path = tmp_path / "seed-run" / "stk_coordination_complex_topology.json"
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    assert sidecar["geometry"]["geometry_source"] == "FRAGMENT_ASSEMBLY_SEED"
    assert sidecar["geometry"]["seed_source"]["sha256"] == seed_record["sha256"]
    assert len(sidecar["geometry"]["placement_positions_angstrom"]) == 7
    assert all(
        "seed_atom_ids" in item
        for item in sidecar["coordination_graph"]["metal_vertices"]
        + sidecar["coordination_graph"]["ligand_vertices"]
    )

@pytest.mark.parametrize(
    "mutation",
    ["unknown_donor", "unknown_vertex", "missing_evidence", "wrong_inventory",
     "wrong_total_charge", "geometry_mismatch"],
)
def test_invalid_explicit_inputs_fail_before_candidate_directory_creation(tmp_path: Path, mutation: str):
    contract = _coordination_recipe()
    if mutation == "unknown_donor":
        contract["topology"]["edges"][0]["donor_atom_local_id"] = 999
    elif mutation == "unknown_vertex":
        contract["topology"]["edges"][0]["metal_vertex_id"] = 999
    elif mutation == "missing_evidence":
        contract["ligands"][0]["evidence_binding"] = {
            "evidence_ref_ids": [],
            "decision_record_ids": [],
        }
    elif mutation == "wrong_inventory":
        contract["atom_inventory"]["atom_count"] += 1
    elif mutation == "wrong_total_charge":
        contract["electronic_state"]["total_formal_charge"] += 1
    elif mutation == "geometry_mismatch":
        axial = next(item for item in contract["ligands"] if item["role"] == "axial")
        target = next(item for item in contract["metals"] if item["vertex_id"] == axial["target_metal_vertex_id"])
        axial["position_angstrom"] = list(target["position_angstrom"])

    output = tmp_path / f"rejected-{mutation}"
    result = _registry_build(contract, output)
    assert result["status"] == "FAILED", result
    assert result["errors"]
    assert not output.exists()

def test_fragment_seed_must_map_all_atoms_before_any_candidate_output(tmp_path: Path):
    coordination_recipe = _fragment_seed_recipe(tmp_path / "seed-source")
    coordination_recipe["ligands"][0]["seed_atom_ids"].pop()
    output = tmp_path / "rejected-incomplete-seed-map"
    result = _registry_build(coordination_recipe, output)
    assert result["status"] == "FAILED", result
    assert result["errors"]
    assert not output.exists()


def test_explicit_recipe_accepts_auxiliary_monodentate_role_for_mixed_ligand_set(tmp_path: Path):
    recipe = _coordination_recipe()
    recipe["ligands"][-1]["role"] = "auxiliary"
    output = _registry_build(recipe, tmp_path / "auxiliary-monodentate")
    assert output["status"] == "STRUCTURE_BUILT_FOR_REVIEW", output
    assert output["validation"]["coordination_graph_match"] is True


def test_explicit_coordination_complex_readback_enforces_configurable_global_steric_cutoff(tmp_path: Path):
    result = _registry_build(
        _coordination_recipe(),
        tmp_path / "strict-steric-cutoff",
        min_interatomic_distance_angstrom=3.0,
    )
    assert result["status"] == "FAILED", result
    errors = " ".join(result.get("errors", []))
    assert "minimum interatomic distance gate" in errors
    assert "Å < 3.000000 Å" in errors
    assert not list((tmp_path / "strict-steric-cutoff").glob("*.extxyz"))
