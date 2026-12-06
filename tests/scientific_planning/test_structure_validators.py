from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline_contracts.scientific_planning import structure_validators as validators


ROOT = Path(__file__).parents[1]
SOURCE_FIXTURE = ROOT / "fixtures" / "source-backed" / "1XP0_ligand.sdf"


def _reader(records: dict[str, bytes]):
    def read_artifact(project_root, artifact_id, expected_sha256=None):
        payload = records[artifact_id]
        digest = hashlib.sha256(payload).hexdigest()
        return SimpleNamespace(
            artifact_id=artifact_id,
            content_bytes=payload,
            sha256=digest,
            byte_size=len(payload),
            format_id="sdf",
            format_metadata={"extension": "sdf", "classification": "SYNTHETIC_TEST_API_SEAM"},
            read_back_verification={
                "verified": True,
                "artifact_id_resolved": True,
                "opened_through": "SYNTHETIC_TEST_API_SEAM",
                "sha256_verified": True,
                "size_verified": True,
                "sha256": digest,
                "byte_size": len(payload),
            },
        )
    return read_artifact


def _source_fragment(payload: bytes, artifact_id: str, fragment_id: str, *,
                     role: str = "ligand", donor_ids: list[str] | None = None):
    from rdkit import Chem
    molecule = Chem.MolFromMolBlock(
        payload.decode("utf-8"), sanitize=False, removeHs=False, strictParsing=True
    )
    assert molecule is not None
    evidence_id = f"SYNTHETIC_TEST-{fragment_id}-source"
    provenance = {"evidence_ref_ids": [evidence_id], "decision_record_ids": []}
    atoms = []
    for index, atom in enumerate(molecule.GetAtoms()):
        atoms.append({
            "source_atom_id": f"{fragment_id}:atom:{index:03d}",
            "element": atom.GetSymbol(),
            "formal_charge": atom.GetFormalCharge(),
            "formal_charge_provenance": deepcopy(provenance),
        })
    bonds = []
    for bond in molecule.GetBonds():
        left, right = int(bond.GetBeginAtomIdx()), int(bond.GetEndAtomIdx())
        bonds.append({
            "atom1_source_atom_id": atoms[left]["source_atom_id"],
            "atom2_source_atom_id": atoms[right]["source_atom_id"],
            "bond_order": float(bond.GetBondTypeAsDouble()),
            "provenance": deepcopy(provenance),
        })
    return {
        "schema_version": "fragment_record/1.0.0",
        "fragment_id": fragment_id,
        "role": role,
        "source": {
            "artifact_id": artifact_id,
            "path": f"/synthetic-test-artifacts/{fragment_id}.sdf",
            "format_id": "sdf",
            "format": {"extension": "sdf", "mime_type": "chemical/x-mdl-sdfile"},
            "byte_size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        },
        "evidence_ref": {
            "evidence_id": evidence_id,
            "source_type": "SYNTHETIC_TEST_ONLY",
            "source_uri": f"synthetic://{fragment_id}",
        },
        "parser": {"name": "RDKit", "version": "runtime-resolved"},
        "extraction": {
            "method": "explicit-SDF-atom-order",
            "version": "1.0.0",
            "source_atom_indices": list(range(len(atoms))),
        },
        "atom_ids": [item["source_atom_id"] for item in atoms],
        "atoms": atoms,
        "connectivity_status": "EXPLICIT",
        "bonds": bonds,
        "donor_atom_ids": list(donor_ids or []),
    }


def _candidate_from_fragments(fragments: list[dict], *,
                              coordination_edges: list[dict] | None = None,
                              request_id: str = "SYNTHETIC_TEST-builder-request"):
    atoms = []
    atom_id_by_source = {}
    fragment_index = {item["fragment_id"]: item for item in fragments}
    for fragment in sorted(fragments, key=lambda item: item["fragment_id"]):
        for atom in fragment["atoms"]:
            atom_id = f"candidate:{fragment['fragment_id']}:{atom['source_atom_id']}"
            atom_id_by_source[(fragment["fragment_id"], atom["source_atom_id"])] = atom_id
            atoms.append({
                "atom_id": atom_id,
                "element": atom["element"],
                "fragment_id": fragment["fragment_id"],
                "source_artifact_id": fragment["source"]["artifact_id"],
                "source_atom_id": atom["source_atom_id"],
                "formal_charge": atom.get("formal_charge"),
                "formal_charge_provenance": deepcopy(
                    atom.get("formal_charge_provenance") or
                    {"evidence_ref_ids": [], "decision_record_ids": []}
                ),
            })
    internal_bonds = []
    for fragment in sorted(fragments, key=lambda item: item["fragment_id"]):
        for bond in fragment["bonds"]:
            internal_bonds.append({
                "atom1_id": atom_id_by_source[(fragment["fragment_id"], bond["atom1_source_atom_id"])],
                "atom2_id": atom_id_by_source[(fragment["fragment_id"], bond["atom2_source_atom_id"])],
                "fragment_id": fragment["fragment_id"],
                "kind": "COVALENT",
                "bond_order": bond["bond_order"],
                "bond_order_status": "SOURCE_EXPLICIT",
                "provenance": deepcopy(bond["provenance"]),
            })
    content = {
        "parent_component_plan_id": "SYNTHETIC_TEST-component-plan",
        "parent_component_plan_sha256": "a" * 64,
        "target_id": "SYNTHETIC_TEST-target",
        "fragments": [
            {
                "fragment_id": fragment["fragment_id"],
                "source_artifact_id": fragment["source"]["artifact_id"],
                "source_atom_ids": list(fragment["atom_ids"]),
            }
            for fragment in sorted(fragments, key=lambda item: item["fragment_id"])
        ],
        "source_artifact_refs": [
            {"artifact_id": fragment["source"]["artifact_id"], "sha256": fragment["source"]["sha256"]}
            for fragment in sorted(fragments, key=lambda item: item["fragment_id"])
        ],
        "source_evidence_refs": [
            {"evidence_id": fragment["evidence_ref"]["evidence_id"]}
            for fragment in sorted(fragments, key=lambda item: item["fragment_id"])
        ],
        "atoms": atoms,
        "internal_bonds": internal_bonds,
        "coordination_edges": list(coordination_edges or []),
        "composition": dict(sorted(Counter(item["element"] for item in atoms).items())),
        "electronic_state": {"formal_charge": {"value": None, "status": "UNKNOWN"}},
        "geometry": {"status": "NOT_GENERATED"},
        "provenance": {
            "evidence_ref_ids": [
                fragment["evidence_ref"]["evidence_id"] for fragment in fragments
            ],
            "decision_record_ids": [],
        },
    }
    digest = validators.canonical_sha256(content)
    candidate = {
        "candidate_id": f"candidate-{digest[:20]}",
        "candidate_sha256": digest,
        "status": "UNAPPROVED_TOPOLOGY_ONLY",
        **content,
        "approval": {"scientific_approval": False, "approval_status": "NOT_APPROVED"},
        "builder_request": {"request_id": request_id},
    }
    return candidate, atom_id_by_source


def _rehash_candidate(candidate: dict):
    excluded = {"candidate_id", "candidate_sha256", "status", "approval", "builder_request"}
    content = {key: value for key, value in candidate.items() if key not in excluded}
    digest = validators.canonical_sha256(content)
    candidate["candidate_sha256"] = digest
    candidate["candidate_id"] = f"candidate-{digest[:20]}"
    return candidate


def test_real_1xp0_sdf_raw_bytes_and_source_atom_graph_are_independently_reopened(tmp_path):
    pytest.importorskip("rdkit")
    payload = SOURCE_FIXTURE.read_bytes()
    assert len(payload) == 4703
    blob_sha1 = hashlib.sha1(b"blob " + str(len(payload)).encode("ascii") + b"\0" + payload).hexdigest()
    assert blob_sha1 == "0673de52d93f4a5bd5d4df9132d9c78fcf8ae29a"
    artifact_id = "SYNTHETIC_TEST-ArtifactRef-1XP0"
    fragment = _source_fragment(payload, artifact_id, "1XP0-ligand")
    candidate, _ = _candidate_from_fragments([fragment])
    reader = _reader({artifact_id: payload})
    request = {
        "project_root": str(tmp_path),
        "artifact_reader": reader,
        "source_artifact_refs": [{
            "artifact_id": artifact_id,
            "sha256": hashlib.sha256(payload).hexdigest(),
        }],
    }
    source_report = validators.validate_source_structure_provenance(request)
    assert source_report["status"] == "PASS"
    assert source_report["input_sha256s"][f"source:{artifact_id}"] == hashlib.sha256(payload).hexdigest()

    fragment_report = validators.validate_fragment_atom_provenance({
        "project_root": str(tmp_path),
        "artifact_reader": reader,
        "fragment_records": [fragment],
        "candidate": candidate,
    })
    assert fragment_report["status"] == "PASS"
    assert len(candidate["atoms"]) == 34
    assert len(fragment["bonds"]) == 37
    assert fragment_report["checks"]


def test_raw_source_tampering_wrong_sha_atom_loss_and_source_bond_mismatch_fail(tmp_path):
    pytest.importorskip("rdkit")
    payload = SOURCE_FIXTURE.read_bytes()
    artifact_id = "SYNTHETIC_TEST-ArtifactRef-tamper"
    fragment = _source_fragment(payload, artifact_id, "1XP0-ligand")
    candidate, _ = _candidate_from_fragments([fragment])

    tampered = payload.replace(b"1XP0", b"9XP0", 1)
    report = validators.validate_source_structure_provenance({
        "project_root": str(tmp_path),
        "artifact_reader": _reader({artifact_id: tampered}),
        "source_artifact_refs": [{"artifact_id": artifact_id, "sha256": hashlib.sha256(payload).hexdigest()}],
    })
    assert report["status"] == "FAIL"

    wrong_sha = validators.validate_source_structure_provenance({
        "project_root": str(tmp_path),
        "artifact_reader": _reader({artifact_id: payload}),
        "source_artifact_refs": [{"artifact_id": artifact_id, "sha256": "0" * 64}],
    })
    assert wrong_sha["status"] == "FAIL"

    lost = deepcopy(candidate)
    lost["atoms"].pop()
    lost["candidate_sha256"] = validators.canonical_sha256({
        key: value for key, value in lost.items()
        if key not in {"candidate_id", "candidate_sha256", "status", "approval", "builder_request"}
    })
    lost_report = validators.validate_fragment_atom_provenance({
        "project_root": str(tmp_path), "artifact_reader": _reader({artifact_id: payload}),
        "fragment_records": [fragment], "candidate": lost,
    })
    assert lost_report["status"] == "FAIL"

    wrong_graph = deepcopy(fragment)
    wrong_graph["bonds"][0]["bond_order"] = 3.0
    graph_report = validators.validate_fragment_atom_provenance({
        "project_root": str(tmp_path), "artifact_reader": _reader({artifact_id: payload}),
        "fragment_records": [wrong_graph], "candidate": candidate,
    })
    assert graph_report["status"] == "FAIL"

    wrong_element = deepcopy(fragment)
    wrong_element["atoms"][0]["element"] = "Zn"
    element_report = validators.validate_fragment_atom_provenance({
        "project_root": str(tmp_path), "artifact_reader": _reader({artifact_id: payload}),
        "fragment_records": [wrong_element], "candidate": candidate,
    })
    assert element_report["status"] == "FAIL"

    duplicate = deepcopy(candidate)
    duplicate["atoms"].append(deepcopy(duplicate["atoms"][0]))
    _rehash_candidate(duplicate)
    duplicate_report = validators.validate_fragment_atom_provenance({
        "project_root": str(tmp_path), "artifact_reader": _reader({artifact_id: payload}),
        "fragment_records": [fragment], "candidate": duplicate,
    })
    assert duplicate_report["status"] == "FAIL"


def _actual_builder_result(tmp_path: Path):
    pytest.importorskip("stk")
    pytest.importorskip("ase")
    helper_path = Path(__file__).parents[1] / "model_plugins" / "structure" / "test_coordination_complex_builder.py"
    helper = runpy.run_path(str(helper_path))
    recipe = helper["_coordination_recipe"]()
    output_dir = tmp_path / "actual-stk-builder"
    result = helper["_registry_build"](recipe, output_dir)
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result.get("errors")
    return recipe, result, output_dir


def _builder_source_inputs(recipe: dict):
    pytest.importorskip("rdkit")
    from rdkit import Chem
    fragments = []
    payloads = {}
    placement_by_vertex = {
        placement["vertex_id"]: placement
        for placement in recipe["metals"] + recipe["ligands"]
    }
    metal_placement_ids = {item["placement_id"] for item in recipe["metals"]}
    for placement in recipe["metals"] + recipe["ligands"]:
        is_metal = placement["placement_id"] in metal_placement_ids
        block = placement["building_block"]
        molecule = Chem.MolFromSmiles(block["smiles"])
        assert molecule is not None
        if molecule.GetNumAtoms() < len(block["atoms"]):
            molecule = Chem.AddHs(molecule)
        assert molecule.GetNumAtoms() == len(block["atoms"])
        source_symbols = [atom.GetSymbol() for atom in molecule.GetAtoms()]
        declared_symbols = [item["element"] for item in sorted(block["atoms"], key=lambda x: x["local_atom_id"])]
        assert source_symbols == declared_symbols
        payload = (Chem.MolToMolBlock(molecule) + "\n").encode("utf-8")
        artifact_id = f"SYNTHETIC_TEST-Artifact-{placement['placement_id']}"
        payloads[artifact_id] = payload
        donor_ids = []
        if not is_metal:
            donor_ids = [
                item["source_atom_id"] for item in block["atoms"]
                if item["local_atom_id"] in placement["donor_atom_local_ids"]
            ]
        fragment = _source_fragment(
            payload, artifact_id, placement["placement_id"],
            role="metal" if is_metal else "ligand",
            donor_ids=donor_ids,
        )
        # Preserve the actual STK BuildingBlock local atom IDs as the source
        # atom identities while keeping the verified SDF file-order index.
        generated_ids = list(fragment["atom_ids"])
        building_block_source_ids = [
            item["source_atom_id"]
            for item in sorted(block["atoms"], key=lambda item: item["local_atom_id"])
        ]
        assert len(generated_ids) == len(building_block_source_ids)
        source_id_map = dict(zip(generated_ids, building_block_source_ids))
        for atom in fragment["atoms"]:
            atom["source_atom_id"] = source_id_map[atom["source_atom_id"]]
        fragment["atom_ids"] = building_block_source_ids
        for bond in fragment["bonds"]:
            bond["atom1_source_atom_id"] = source_id_map[bond["atom1_source_atom_id"]]
            bond["atom2_source_atom_id"] = source_id_map[bond["atom2_source_atom_id"]]
        fragments.append(fragment)
    artifact_by_fragment = {
        fragment["fragment_id"]: fragment["source"]["artifact_id"] for fragment in fragments
    }
    source_atom_by_local = {
        placement["placement_id"]: {
            item["local_atom_id"]: item["source_atom_id"]
            for item in placement["building_block"]["atoms"]
        }
        for placement in recipe["metals"] + recipe["ligands"]
    }
    coordination = []
    for edge in recipe["topology"]["edges"]:
        metal = placement_by_vertex[edge["metal_vertex_id"]]
        ligand = placement_by_vertex[edge["ligand_vertex_id"]]
        metal_fragment = metal["placement_id"]
        ligand_fragment = ligand["placement_id"]
        source_metal = source_atom_by_local[metal_fragment][metal["metal_atom_local_id"]]
        source_donor = source_atom_by_local[ligand_fragment][edge["donor_atom_local_id"]]
        coordination.append({
            "edge_id": edge["edge_id"],
            "metal_fragment_id": metal_fragment,
            "metal_atom_id": None,
            "source_metal_atom_id": source_metal,
            "ligand_fragment_id": ligand_fragment,
            "donor_atom_id": None,
            "source_donor_atom_id": source_donor,
            "coordination_mode": "EXPLICIT_SYNTHETIC_TEST",
            "provenance": {
                "evidence_ref_ids": ["SYNTHETIC_TEST-explicit-coordination-recipe"],
                "decision_record_ids": [],
            },
        })
    candidate, atom_id_by_source = _candidate_from_fragments(
        fragments, coordination_edges=coordination,
    )
    for edge in candidate["coordination_edges"]:
        edge["metal_atom_id"] = atom_id_by_source[(edge["metal_fragment_id"], edge["source_metal_atom_id"])]
        edge["donor_atom_id"] = atom_id_by_source[(edge["ligand_fragment_id"], edge["source_donor_atom_id"])]
    candidate_content = {
        key: value for key, value in candidate.items()
        if key not in {"candidate_id", "candidate_sha256", "status", "approval", "builder_request"}
    }
    digest = validators.canonical_sha256(candidate_content)
    candidate["candidate_sha256"] = digest
    candidate["candidate_id"] = f"candidate-{digest[:20]}"
    return fragments, payloads, candidate


def test_actual_stk_builder_output_is_independently_checked_against_source_candidate_and_sidecar(tmp_path):
    recipe, builder, output_dir = _actual_builder_result(tmp_path)
    fragments, payloads, candidate = _builder_source_inputs(recipe)
    structure_path = output_dir / "stk_coordination_complex.extxyz"
    sidecar_path = output_dir / "stk_coordination_complex_topology.json"
    assert structure_path.is_file() and sidecar_path.is_file()
    builder_claim = deepcopy(builder)
    builder_claim["validation"]["status"] = "FAIL"  # Self-report is not the independent result.
    report = validators.validate_coordination_topology({
        "project_root": str(tmp_path),
        "artifact_reader": _reader(payloads),
        "fragment_records": fragments,
        "candidate": candidate,
        "builder_output": builder_claim,
        "structure_path": str(structure_path),
        "sidecar_path": str(sidecar_path),
        "expected_structure_sha256": hashlib.sha256(structure_path.read_bytes()).hexdigest(),
        "expected_sidecar_sha256": hashlib.sha256(sidecar_path.read_bytes()).hexdigest(),
        "topology_policy": {"policy_id": "SYNTHETIC_TEST-explicit-graph", "version": "1.0.0"},
    })
    assert report["status"] == "PASS", report["violations"]
    assert report["input_ids"]["source_artifact_ids"]
    assert report["output_sha256s"]["builder_structure"]

    geometry_report = validators.validate_candidate_geometry({
        "candidate": candidate,
        "builder_output": builder,
        "structure_path": str(structure_path),
        "sidecar_path": str(sidecar_path),
        "expected_structure_sha256": hashlib.sha256(structure_path.read_bytes()).hexdigest(),
        "expected_geometry": {
            "cell_angstrom": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
            "pbc": [False, False, False],
        },
        "geometry_policy": {
            "policy_id": "SYNTHETIC_TEST-builder-geometry",
            "version": "1.0.0",
            "coordinate_unit": "angstrom",
            "cell_angstrom": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
            "pbc": [False, False, False],
            "minimum_separations": [],
        },
    })
    assert geometry_report["status"] == "PASS", geometry_report["violations"]

    wrong_donor = deepcopy(candidate)
    edge = wrong_donor["coordination_edges"][0]
    source_fragment = next(item for item in fragments if item["fragment_id"] == edge["ligand_fragment_id"])
    non_donor = next(
        item["source_atom_id"] for item in source_fragment["atoms"]
        if item["source_atom_id"] not in source_fragment["donor_atom_ids"]
    )
    edge["source_donor_atom_id"] = non_donor
    edge["donor_atom_id"] = next(
        item["atom_id"] for item in wrong_donor["atoms"]
        if item["fragment_id"] == edge["ligand_fragment_id"] and item["source_atom_id"] == non_donor
    )
    _rehash_candidate(wrong_donor)
    wrong_donor_report = validators.validate_coordination_topology({
        "project_root": str(tmp_path),
        "artifact_reader": _reader(payloads),
        "fragment_records": fragments,
        "candidate": wrong_donor,
        "structure_path": str(structure_path),
        "sidecar_path": str(sidecar_path),
    })
    assert wrong_donor_report["status"] == "FAIL"

    # A false Builder PASS cannot override the changed sidecar graph bytes.
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    sidecar["coordination_graph"]["edges"][0]["ligand_atom_id"] = "forged-donor-id"
    sidecar_path.write_text(json.dumps(sidecar, sort_keys=True), encoding="utf-8")
    forged = validators.validate_coordination_topology({
        "project_root": str(tmp_path),
        "artifact_reader": _reader(payloads),
        "fragment_records": fragments,
        "candidate": candidate,
        "builder_output": builder,
        "structure_path": str(structure_path),
        "sidecar_path": str(sidecar_path),
        "topology_policy": {"policy_id": "SYNTHETIC_TEST-explicit-graph", "version": "1.0.0"},
    })
    assert forged["status"] == "FAIL"


def _simple_candidate(atom_ids: list[str], elements: list[str], *,
                      internal_bonds: list[dict] | None = None):
    content = {
        "atoms": [
            {
                "atom_id": atom_id, "element": element,
                "fragment_id": "SYNTHETIC_TEST-geometry-fragment",
                "source_artifact_id": "SYNTHETIC_TEST-geometry-artifact",
                "source_atom_id": f"SYNTHETIC_TEST:{atom_id}",
            }
            for atom_id, element in zip(atom_ids, elements)
        ],
        "internal_bonds": list(internal_bonds or []),
        "coordination_edges": [],
        "geometry": {"coordinate_source": "SYNTHETIC_TEST_ONLY"},
        "provenance": {"evidence_ref_ids": [], "decision_record_ids": []},
    }
    digest = validators.canonical_sha256(content)
    return {
        "candidate_id": f"candidate-{digest[:20]}",
        "candidate_sha256": digest,
        "status": "UNAPPROVED_TOPOLOGY_ONLY",
        **content,
        "approval": {"scientific_approval": False},
        "builder_request": {"request_id": "SYNTHETIC_TEST-geometry-builder"},
    }


def _write_extxyz(path: Path, positions, *, cell, pbc, atom_ids, symbols):
    np = pytest.importorskip("numpy")
    ase = pytest.importorskip("ase")
    from ase import Atoms
    from ase.io import write
    atoms = Atoms(symbols=symbols, positions=np.asarray(positions, dtype=float), cell=cell, pbc=pbc)
    atoms.set_array("atom_id", np.asarray(atom_ids, dtype=str))
    write(str(path), atoms, format="extxyz")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_geometry_policy_uses_periodic_minimum_image_and_blocks_missing_policy(tmp_path):
    cell = [[10.0, 0.0, 0.0], [0.0, 10.0, 0.0], [0.0, 0.0, 10.0]]
    path = tmp_path / "periodic.extxyz"
    digest = _write_extxyz(
        path, [[0.2, 0.0, 0.0], [9.8, 0.0, 0.0]],
        cell=cell, pbc=[True, True, True], atom_ids=["a", "b"], symbols=["H", "H"],
    )
    candidate = _simple_candidate(["a", "b"], ["H", "H"])
    common = {
        "candidate": candidate,
        "structure_path": str(path),
        "expected_structure_sha256": digest,
        "expected_output_atom_ids": ["a", "b"],
        "expected_output_elements": ["H", "H"],
        "expected_geometry": {"cell_angstrom": cell, "pbc": [True, True, True]},
    }
    blocked = validators.validate_candidate_geometry(common)
    assert blocked["status"] == "BLOCKED"

    policy = {
        "policy_id": "SYNTHETIC_TEST-periodic-clash",
        "version": "1.0.0",
        "coordinate_unit": "angstrom",
        "cell_angstrom": cell,
        "pbc": [True, True, True],
        "minimum_separations": [{
            "elements": ["H", "H"], "minimum_distance_angstrom": 0.5,
        }],
    }
    failed = validators.validate_candidate_geometry({**common, "geometry_policy": policy})
    assert failed["status"] == "FAIL"
    clash = next(item for item in failed["violations"] if item["code"] == "GEOMETRY_CLASH_POLICY_VIOLATION")
    assert clash["observed"] == pytest.approx(0.4, abs=1e-6)


def test_geometry_rejects_non_finite_coordinates(tmp_path):
    pytest.importorskip("numpy")
    cell = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    path = tmp_path / "non-finite.extxyz"
    digest = _write_extxyz(
        path, [[float("nan"), 0.0, 0.0]], cell=cell, pbc=[False, False, False],
        atom_ids=["a"], symbols=["H"],
    )
    candidate = _simple_candidate(["a"], ["H"])
    policy = {
        "policy_id": "SYNTHETIC_TEST-finite-coordinate-check",
        "version": "1.0.0",
        "coordinate_unit": "angstrom",
        "cell_angstrom": cell,
        "pbc": [False, False, False],
        "minimum_separations": [],
    }
    report = validators.validate_candidate_geometry({
        "candidate": candidate,
        "structure_path": str(path),
        "expected_structure_sha256": digest,
        "expected_output_atom_ids": ["a"],
        "expected_output_elements": ["H"],
        "expected_geometry": {"cell_angstrom": cell, "pbc": [False, False, False]},
        "geometry_policy": policy,
    })
    assert report["status"] == "FAIL"
    assert any("non-finite" in item["message"] for item in report["violations"])


def test_declared_bonded_pair_is_exempt_from_explicit_geometry_clash_policy(tmp_path):
    cell = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    path = tmp_path / "bonded.extxyz"
    digest = _write_extxyz(
        path, [[0.0, 0.0, 0.0], [0.3, 0.0, 0.0]],
        cell=cell, pbc=[False, False, False], atom_ids=["a", "b"], symbols=["H", "H"],
    )
    bond = {"atom1_id": "a", "atom2_id": "b", "bond_order": 1, "bond_order_status": "SOURCE_EXPLICIT"}
    candidate = _simple_candidate(["a", "b"], ["H", "H"], internal_bonds=[bond])
    policy = {
        "policy_id": "SYNTHETIC_TEST-bonded-pair-exemption",
        "version": "1.0.0",
        "coordinate_unit": "angstrom",
        "cell_angstrom": cell,
        "pbc": [False, False, False],
        "minimum_separations": [{"elements": ["H", "H"], "minimum_distance_angstrom": 1.0}],
        "exempt_declared_bonded_pairs": True,
        "min_interatomic_distance_angstrom": 0.2,
    }
    report = validators.validate_candidate_geometry({
        "candidate": candidate,
        "structure_path": str(path),
        "expected_structure_sha256": digest,
        "expected_output_atom_ids": ["a", "b"],
        "expected_output_elements": ["H", "H"],
        "expected_geometry": {"cell_angstrom": cell, "pbc": [False, False, False]},
        "geometry_policy": policy,
    })
    assert report["status"] == "PASS"


def test_validation_report_lineage_reopens_report_and_detects_tampering(tmp_path):
    cell = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    path = tmp_path / "geometry.extxyz"
    digest = _write_extxyz(
        path, [[0.0, 0.0, 0.0]], cell=cell, pbc=[False, False, False],
        atom_ids=["atom-1"], symbols=["C"],
    )
    candidate = _simple_candidate(["atom-1"], ["C"])
    policy = {
        "policy_id": "SYNTHETIC_TEST-no-distance-rules",
        "version": "1.0.0",
        "coordinate_unit": "angstrom",
        "cell_angstrom": cell,
        "pbc": [False, False, False],
        "minimum_separations": [],
    }
    report = validators.validate_candidate_geometry({
        "candidate": candidate,
        "structure_path": str(path),
        "expected_structure_sha256": digest,
        "expected_output_atom_ids": ["atom-1"],
        "expected_output_elements": ["C"],
        "expected_geometry": {"cell_angstrom": cell, "pbc": [False, False, False]},
        "geometry_policy": policy,
    }, output_dir=tmp_path / "reports")
    assert report["status"] == "PASS"
    receipt = {
        "path": report["report_path"],
        "sha256": report["report_file_sha256"],
        "provenance": {
            "candidate_id": candidate["candidate_id"],
            "builder_request_id": candidate["builder_request"]["request_id"],
            "source_artifact_ids": [],
            "input_sha256s": report["input_sha256s"],
            "output_sha256s": report["output_sha256s"],
            "policy_sha256": report["policy_sha256"],
        },
    }
    lineage = validators.validate_geometry_report_lineage({
        "output_record": receipt,
        "policy": policy,
    })
    assert lineage["status"] == "PASS"

    Path(report["report_path"]).write_text('{"status":"PASS","validator_id":"validate_candidate_geometry"}', encoding="utf-8")
    tampered = validators.validate_geometry_report_lineage({
        "output_record": receipt,
        "policy": policy,
    })
    assert tampered["status"] == "FAIL"


def test_existing_registry_dispatches_all_independent_validator_operations():
    from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
    names = (
        "validate_source_structure_provenance",
        "validate_fragment_atom_provenance",
        "validate_coordination_topology",
        "validate_candidate_geometry",
        "validate_candidate_topology",
        "validate_geometry_report_lineage",
        "validate_topology_report_lineage",
    )
    for name in names:
        report = MODEL_PLUGIN_REGISTRY.invoke(name, {})
        assert report["operation_id"] == name
        assert report["status"] == "BLOCKED"
        assert report["schema_version"] == validators.VALIDATION_SCHEMA_VERSION


def test_registered_validator_contracts_are_verified_without_promoting_providers():
    from pipeline_contracts.model_plugins.structure import structure_operation_descriptors
    registered = {
        "validate_source_structure_provenance",
        "validate_fragment_atom_provenance",
        "validate_coordination_topology",
        "validate_geometry_report_lineage",
        "validate_topology_report_lineage",
    }
    descriptors = structure_operation_descriptors("COORDINATION_COMPLEX")
    assert descriptors
    for descriptor in descriptors:
        if descriptor["operation_id"] == "build_explicit_coordination_complex":
            # This new operation is independently registered as a generic STK
            # Structure capability; it does not promote the legacy route providers.
            assert descriptor["execution_status"] == "VERIFIED"
            assert descriptor["integration_status"] == "VERIFIED"
            continue
        if descriptor["operation_id"] == "evaluate_physical_energy":
            assert descriptor["execution_status"] == "UNAVAILABLE"
            assert descriptor["integration_status"] == "NOT_REGISTERED"
        else:
            assert descriptor["execution_status"] == "PLANNABLE_ONLY"
            assert descriptor["integration_status"] == "PLANNABLE_ONLY"
        for output in descriptor.get("output_contract") or []:
            if output["validator_operation_id"] in registered:
                assert output["validator_status"] == "VERIFIED"
            elif output["validator_operation_id"] == "validate_energy_evaluation_receipt":
                assert output["validator_status"] == "NOT_REGISTERED"
    assert any(
        output["validator_operation_id"] == "validate_energy_evaluation_receipt"
        and output["validator_status"] == "NOT_REGISTERED"
        for descriptor in descriptors
        for output in descriptor.get("output_contract") or []
    )


def test_validation_report_schema_is_a_machine_readable_contract():
    jsonschema = pytest.importorskip("jsonschema")
    schema_path = Path(__file__).parents[2] / "docs" / "architecture" / "schemas" / "structure-validation-report.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    report = validators.validate_source_structure_provenance({})
    jsonschema.validate(report, schema)


def test_declared_disconnected_source_components_remain_valid_without_invented_edges(tmp_path):
    pytest.importorskip("rdkit")
    np = pytest.importorskip("numpy")
    from rdkit import Chem
    from ase import Atoms
    from ase.io import write

    molecule = Chem.MolFromSmiles("C.O")
    assert molecule is not None
    molecule = Chem.AddHs(molecule)
    payload = (Chem.MolToMolBlock(molecule) + "\n").encode("utf-8")
    artifact_id = "SYNTHETIC_TEST-disconnected-source-artifact"
    fragment = _source_fragment(payload, artifact_id, "disconnected-source-fragment")
    candidate, _ = _candidate_from_fragments([fragment])
    symbols = [item["element"] for item in candidate["atoms"]]
    positions = np.asarray([[float(i) * 3.0, 0.0, 0.0] for i in range(len(symbols))])
    output_ids = [item["atom_id"] for item in candidate["atoms"]]
    structure_path = tmp_path / "disconnected.extxyz"
    structure = Atoms(symbols=symbols, positions=positions, pbc=False)
    structure.set_array("atom_id", np.asarray(output_ids, dtype=str))
    write(str(structure_path), structure, format="extxyz")
    structure_sha = hashlib.sha256(structure_path.read_bytes()).hexdigest()
    sidecar_path = tmp_path / "disconnected_topology.json"
    sidecar = {
        "coordination_graph": {"edges": []},
        "source_atom_mapping": [
            {
                "output_atom_index": index,
                "output_atom_id": atom["atom_id"],
                "source_artifact_id": atom["source_artifact_id"],
                "source_atom_id": atom["source_atom_id"],
                "element": atom["element"],
            }
            for index, atom in enumerate(candidate["atoms"])
        ],
        "derived_structure": {"sha256": structure_sha, "atom_count": len(structure)},
    }
    sidecar_path.write_text(json.dumps(sidecar, sort_keys=True), encoding="utf-8")
    report = validators.validate_coordination_topology({
        "project_root": str(tmp_path),
        "artifact_reader": _reader({artifact_id: payload}),
        "fragment_records": [fragment],
        "candidate": candidate,
        "structure_path": str(structure_path),
        "sidecar_path": str(sidecar_path),
        "topology_policy": {"policy_id": "SYNTHETIC_TEST-disconnected-fragments", "version": "1.0.0"},
    })
    assert report["status"] == "PASS", report["violations"]
    assert candidate["coordination_edges"] == []
    assert "disconnected" not in " ".join(item["message"].lower() for item in report["violations"])


def test_cif_fragment_identity_uses_original_atom_site_labels_not_ase_geometry_order(tmp_path):
    pytest.importorskip("ase")
    cif = b"""data_validator_identity
_cell_length_a 10.0
_cell_length_b 10.0
_cell_length_c 10.0
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_name_H-M_alt 'P 1'
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
C1 C 0.0 0.0 0.0 1.0
O1 O 0.5 0.5 0.5 1.0
"""
    artifact_id = "SYNTHETIC_TEST-cif-atom-sites"
    evidence_id = "SYNTHETIC_TEST-cif-source-evidence"
    atoms = [
        {"source_atom_id": "C1", "source_atom_index": 0, "element": "C", "formal_charge": None},
        {"source_atom_id": "O1", "source_atom_index": 1, "element": "O", "formal_charge": None},
    ]
    fragment = {
        "schema_version": "fragment_record/1.0.0",
        "fragment_id": "cif-sites",
        "role": "ligand",
        "source": {
            "artifact_id": artifact_id,
            "path": "/synthetic-test-artifacts/cif-sites.cif",
            "format_id": "cif",
            "format": {"extension": "cif", "mime_type": "chemical/x-cif"},
            "byte_size": len(cif),
            "sha256": hashlib.sha256(cif).hexdigest(),
        },
        "evidence_ref": {
            "evidence_id": evidence_id,
            "source_type": "SYNTHETIC_TEST_ONLY",
            "source_uri": "synthetic://cif-source",
        },
        "parser": {"name": "ASE/COD source atom-site parser", "version": "runtime"},
        "extraction": {
            "method": "explicit-source-atom-site-row-selection",
            "version": "1.0.0",
            "source_atom_indices": [0, 1],
        },
        "atom_ids": ["C1", "O1"],
        "atoms": atoms,
        "connectivity_status": "UNRESOLVED",
        "bonds": [],
        "donor_atom_ids": [],
    }
    candidate, _ = _candidate_from_fragments([fragment])
    reader = _reader({artifact_id: cif})
    report = validators.validate_fragment_atom_provenance({
        "project_root": str(tmp_path),
        "artifact_reader": reader,
        "fragment_records": [fragment],
        "candidate": candidate,
    })
    assert report["status"] == "PASS", report["violations"]

    reordered = deepcopy(fragment)
    reordered["atoms"][0]["source_atom_id"] = "O1"
    reordered["atoms"][1]["source_atom_id"] = "C1"
    reordered["atom_ids"] = ["O1", "C1"]
    wrong_candidate, _ = _candidate_from_fragments([reordered])
    wrong = validators.validate_fragment_atom_provenance({
        "project_root": str(tmp_path),
        "artifact_reader": reader,
        "fragment_records": [reordered],
        "candidate": wrong_candidate,
    })
    assert wrong["status"] == "FAIL"


@pytest.mark.parametrize(
    ("threshold", "expected_status"),
    [(None, "FAIL"), (0.4, "PASS"), (0.6, "FAIL")],
)
def test_validate_candidate_geometry_has_universal_all_pair_steric_hard_gate(
    tmp_path, threshold, expected_status
):
    pytest.importorskip("ase")
    import numpy as np
    from ase import Atoms
    from ase.io import write

    atoms = Atoms(
        symbols=["Cu", "O"],
        positions=[[0.0, 0.0, 0.0], [0.0, 0.0, 0.4828]],
        cell=np.zeros((3, 3)),
        pbc=False,
    )
    atoms.set_array("atom_id", np.asarray(["cu-0", "o-36"], dtype=str))
    structure_path = tmp_path / "overlap.extxyz"
    write(structure_path, atoms, format="extxyz")

    candidate = {
        "candidate_id": "SYNTHETIC_TEST-sterc-clash",
        "status": "UNAPPROVED_TOPOLOGY_ONLY",
        "parent_component_plan_id": "SYNTHETIC_TEST-plan",
        "parent_component_plan_sha256": "a" * 64,
        "target_id": "SYNTHETIC_TEST-target",
        "source_artifact_refs": [],
        "atoms": [
            {"atom_id": "cu-0", "element": "Cu", "fragment_id": "metal"},
            {"atom_id": "o-36", "element": "O", "fragment_id": "ligand"},
        ],
        "internal_bonds": [],
        "coordination_edges": [],
    }
    candidate["candidate_sha256"] = validators._candidate_sha(candidate)
    zero_cell = [[0.0, 0.0, 0.0] for _ in range(3)]
    request = {
        "candidate": candidate,
        "structure_path": str(structure_path),
        "expected_structure_sha256": hashlib.sha256(structure_path.read_bytes()).hexdigest(),
        "expected_output_atom_ids": ["cu-0", "o-36"],
        "expected_output_elements": ["Cu", "O"],
        "expected_geometry": {"pbc": [False, False, False], "cell_angstrom": zero_cell},
        "geometry_policy": {
            "policy_id": "SYNTHETIC_TEST-universal-steric-gate",
            "version": "1.0.0",
            "coordinate_unit": "angstrom",
            "pbc": [False, False, False],
            "cell_angstrom": zero_cell,
            "minimum_separations": [],
            **(
                {"min_interatomic_distance_angstrom": threshold}
                if threshold is not None else {}
            ),
        },
    }

    report = validators.validate_candidate_geometry(request, output_dir=tmp_path / f"receipt-{threshold}")
    assert report["status"] == expected_status, report
    check = next(row for row in report["checks"] if row["check_id"] == "minimum_interatomic_distance")
    assert check["status"] == expected_status
    assert check["observed"]["min_interatomic_distance_angstrom"] == pytest.approx(
        0.75 if threshold is None else threshold
    )
    if expected_status == "FAIL":
        assert check["observed"]["overlapping_pairs"][0]["atom_ids"] == ["cu-0", "o-36"]
        assert check["observed"]["overlapping_pairs"][0]["distance_angstrom"] == pytest.approx(0.4828)
