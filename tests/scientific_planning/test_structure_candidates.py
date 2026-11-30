from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path

import jsonschema
import pytest

from pipeline_contracts.scientific_planning.structure_candidates import (
    CANDIDATE_SPACE_SCHEMA_BLOB_SHA,
    COMPONENT_PLAN_SCHEMA_BLOB_SHA,
    FRAGMENT_RECORD_SCHEMA_BLOB_SHA,
    CANDIDATE_SPACE_SCHEMA_VERSION,
    STRUCTURE_CANDIDATE_SET_SCHEMA_VERSION,
    StructureCandidateSetModel,
    generate_structure_candidates,
)


FIXTURES = Path(__file__).parents[1] / "fixtures" / "contracts"
SCHEMAS = Path(__file__).parents[2] / "docs" / "architecture" / "schemas"


def _sha(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()


def _git_blob_sha(path: Path):
    data = path.read_bytes()
    header = b"blob " + str(len(data)).encode("ascii") + bytes([0])
    return hashlib.sha1(header + data).hexdigest()


def _rehash_plan(plan):
    plan["plan_sha256"] = _sha({key: value for key, value in plan.items() if key != "plan_sha256"})
    return plan


def _rebind_space(plan, space):
    space["parent_component_plan_id"] = plan["plan_id"]
    space["parent_component_plan_sha256"] = plan["plan_sha256"]
    return space


def _source(root: Path, filename: str, payload: bytes, artifact_id: str, evidence_id: str):
    path = root / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    artifact_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    artifact = {
        "artifact_id": artifact_id,
        "path": str(path),
        "uri": f"fixture://{filename}",
        "sha256": artifact_sha,
    }
    # This is an upstream source-document EvidenceRef. Its source_sha256 is
    # intentionally different from the derived FragmentRecord Artifact SHA.
    evidence = {
        "evidence_id": evidence_id,
        "source_type": "document",
        "source_uri": "fixture://upstream-source-document",
        "source_sha256": "f" * 64,
        "locator": {"kind": "fixture", "value": filename},
    }
    return artifact, evidence


def _inputs(tmp_path: Path):
    cu_artifact, cu_evidence = _source(
        tmp_path, "sources/cu.json", b'{"fixture":"synthetic source fragment Cu"}',
        "artifact-cu", "ev-cu",
    )
    sn_artifact, sn_evidence = _source(
        tmp_path, "sources/sn.json", b'{"fixture":"synthetic source fragment Sn"}',
        "artifact-sn", "ev-sn",
    )
    ligand_artifact, ligand_evidence = _source(
        tmp_path, "sources/ligand.json", b'{"fixture":"synthetic source fragment O-C-O"}',
        "artifact-ligand", "ev-ligand",
    )
    topology_evidence = {
        "evidence_id": "ev-topology",
        "source_type": "document",
        "source_uri": "fixture://explicit-topology-constraint",
        "source_sha256": "a" * 64,
        "locator": {"kind": "fixture", "value": "topology option"},
    }
    plan = {
        "schema_version": "component_plan/1.0.0",
        "plan_id": "component-plan-" + "1" * 24,
        "plan_sha256": "",
        "status": "PLANNED_UNAPPROVED",
        "target": {
            "target_id": "target-fixture-01",
            "name": "Synthetic heterometal target",
            "role": "coordination-complex model",
        },
        "model_family": "COORDINATION_COMPLEX",
        "scientific_role": "SYNTHETIC_TEST heterometal topology fixture",
        "composition": {"C": 1, "Cu": 1, "O": 2, "Sn": 1},
        "component_roles": [{
            "role": "source fragments",
            "description": "Synthetic source-backed FragmentRecord test inputs",
            "evidence_ids": ["ev-cu", "ev-sn", "ev-ligand"],
        }],
        "topology_intent": "Preserve the explicit source-backed bridging topology fixture.",
        "allowed_operation_intents": [
            "extract_source_fragments",
            "assemble_fragment_topology",
            "validate_candidate_topology",
        ],
        "candidate_requests": [{
            "request_id": "candidate-request-001",
            "operation_id": "extract_source_fragments",
            "intent": "Extract exact source atom identities and internal connectivity.",
            "parameter_paths": ["source_artifact_refs"],
            "evidence_ids": ["ev-cu", "ev-sn", "ev-ligand"],
        }],
        "source_facts": [],
        "policy_choices": [],
        "constraints": [{
            "field_path": "topology",
            "description": "Only enumerate the explicitly evidenced bridging topology option in this synthetic fixture.",
            "source_kind": "EVIDENCE_REF",
            "source_ref": "ev-topology",
            "evidence_ids": ["ev-topology"],
        }],
        "parameter_sources": [],
        "uncertainty_slots": [{
            "field_path": "electronic_state.oxidation_states",
            "status": "AMBIGUOUS",
            "reason": "Synthetic fixture deliberately leaves oxidation states unresolved.",
            "evidence_ids": [],
            "required_to_proceed": False,
        }],
        "decision_record_refs": [],
        "source_evidence_refs": [cu_evidence, sn_evidence, ligand_evidence, topology_evidence],
        "source_artifact_refs": [
            {"artifact_id": cu_artifact["artifact_id"], "sha256": cu_artifact["sha256"]},
            {"artifact_id": sn_artifact["artifact_id"], "sha256": sn_artifact["sha256"]},
            {"artifact_id": ligand_artifact["artifact_id"], "sha256": ligand_artifact["sha256"]},
        ],
        "provenance": {
            "project_id": "SYNTHETIC_TEST-project",
            "project_run_id": "SYNTHETIC_TEST-run",
            "manifest_sha256": "1" * 64,
            "frozen_docx_sha256": "2" * 64,
            "profile_sha256": "3" * 64,
            "inventory_sha256": "4" * 64,
            "selection_sha256": "5" * 64,
            "input_context_sha256": "6" * 64,
            "compiler": "pipeline.semantic_component_plan/1.0.0",
        },
    }
    _rehash_plan(plan)

    fragments = [
        {
            "schema_version": "fragment_record/1.0.0",
            "fragment_id": "metal-cu",
            "role": "metal",
            "source": cu_artifact,
            "evidence_ref": deepcopy(cu_evidence),
            "parser": {"name": "synthetic-fixture-parser", "version": "1.0"},
            "extraction": {"method": "explicit-fixture-record", "version": "1.0"},
            "atom_ids": ["cu-0"],
            "atoms": [{
                "source_atom_id": "cu-0", "element": "Cu", "formal_charge": 2,
                "formal_charge_provenance": {"evidence_ref_ids": ["ev-cu"], "decision_record_ids": []},
            }],
            "connectivity_status": "EXPLICIT",
            "bonds": [],
            "donor_atom_ids": [],
            "metal_anchor_atom_id": "cu-0",
            "builder": {"smiles": "[Cu+2]"},
        },
        {
            "schema_version": "fragment_record/1.0.0",
            "fragment_id": "metal-sn",
            "role": "metal",
            "source": sn_artifact,
            "evidence_ref": deepcopy(sn_evidence),
            "parser": {"name": "synthetic-fixture-parser", "version": "1.0"},
            "extraction": {"method": "explicit-fixture-record", "version": "1.0"},
            "atom_ids": ["sn-0"],
            "atoms": [{
                "source_atom_id": "sn-0", "element": "Sn", "formal_charge": 2,
                "formal_charge_provenance": {"evidence_ref_ids": ["ev-sn"], "decision_record_ids": []},
            }],
            "connectivity_status": "EXPLICIT",
            "bonds": [],
            "donor_atom_ids": [],
            "metal_anchor_atom_id": "sn-0",
            "builder": {"smiles": "[Sn+2]"},
        },
        {
            "schema_version": "fragment_record/1.0.0",
            "fragment_id": "ligand-oxo",
            "role": "ligand",
            "source": ligand_artifact,
            "evidence_ref": deepcopy(ligand_evidence),
            "parser": {"name": "synthetic-fixture-parser", "version": "1.0"},
            "extraction": {"method": "explicit-fixture-record", "version": "1.0"},
            "atom_ids": ["o-0", "c-0", "o-1"],
            "atoms": [
                {"source_atom_id": "o-0", "element": "O", "formal_charge": 0,
                 "formal_charge_provenance": {"evidence_ref_ids": ["ev-ligand"], "decision_record_ids": []}},
                {"source_atom_id": "c-0", "element": "C", "formal_charge": 0,
                 "formal_charge_provenance": {"evidence_ref_ids": ["ev-ligand"], "decision_record_ids": []}},
                {"source_atom_id": "o-1", "element": "O", "formal_charge": 0,
                 "formal_charge_provenance": {"evidence_ref_ids": ["ev-ligand"], "decision_record_ids": []}},
            ],
            "connectivity_status": "EXPLICIT",
            "bonds": [
                {"atom1_source_atom_id": "o-0", "atom2_source_atom_id": "c-0", "bond_order": 1,
                 "provenance": {"evidence_ref_ids": ["ev-ligand"], "decision_record_ids": []}},
                {"atom1_source_atom_id": "c-0", "atom2_source_atom_id": "o-1", "bond_order": 1,
                 "provenance": {"evidence_ref_ids": ["ev-ligand"], "decision_record_ids": []}},
            ],
            "donor_atom_ids": ["o-0", "o-1"],
            "builder": {
                "smiles": "OCO",
                "role": "equatorial",
                "denticity": 2,
                "protonation_state": "neutral",
                "protonation_state_provenance": {
                    "evidence_ref_ids": ["ev-ligand"],
                    "decision_record_ids": [],
                },
            },
        },
    ]

    candidate_space = {
        "schema_version": CANDIDATE_SPACE_SCHEMA_VERSION,
        "parent_component_plan_id": plan["plan_id"],
        "parent_component_plan_sha256": plan["plan_sha256"],
        "topology_options": [{
            "option_id": "bridging-two-metal-explicit",
            "coordination_mode": "bridging",
            "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
            "edge_slots": [
                {
                    "slot_id": "cu-to-ligand-o0",
                    "metal_fragment_id": "metal-cu",
                    "metal_atom_id": "cu-0",
                    "ligand_fragment_id": "ligand-oxo",
                    "allowed_donor_atom_ids": ["o-0"],
                },
                {
                    "slot_id": "sn-to-ligand-o1",
                    "metal_fragment_id": "metal-sn",
                    "metal_atom_id": "sn-0",
                    "ligand_fragment_id": "ligand-oxo",
                    "allowed_donor_atom_ids": ["o-1"],
                },
            ],
        }],
    }
    return plan, fragments, candidate_space


def _run(plan, fragments, space, **kwargs):
    return generate_structure_candidates(plan, fragments, candidate_space=space, **kwargs)


def _approved_decision():
    return {
        "decision_id": "decision-spin",
        "subject": "target-fixture-01 multiplicity",
        "selection_mode": "A_EVIDENCE_OR_APPROVED_FACT",
        "status": "APPROVED_BY_USER",
        "selected_value": 1,
        "source_evidence_refs": [],
        "applicable_scope": "target-fixture-01",
        "candidates": [{"candidate_id": "singlet", "value": 1}],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": True,
        "approval_ref": {
            "object_type": "UserApproval",
            "object_id": "approval-fixture-spin",
            "schema_version": "1.0.0",
            "sha256": "7" * 64,
        },
    }


def test_component_plan_candidate_space_and_fragment_record_schema_pins(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    component_schema = json.loads((FIXTURES / "component_plan.schema.json").read_text(encoding="utf-8"))
    candidate_space_schema = json.loads((FIXTURES / "candidate-space.schema.json").read_text(encoding="utf-8"))
    fragment_schema = json.loads((FIXTURES / "fragment-record.schema.json").read_text(encoding="utf-8"))

    jsonschema.Draft202012Validator(component_schema).validate(plan)
    jsonschema.Draft202012Validator(candidate_space_schema).validate(space)
    for fragment in fragments:
        jsonschema.Draft202012Validator(fragment_schema).validate(fragment)
    assert candidate_space_schema == json.loads((SCHEMAS / "candidate-space.schema.json").read_text(encoding="utf-8"))
    assert fragment_schema == json.loads((SCHEMAS / "fragment-record.schema.json").read_text(encoding="utf-8"))

    assert COMPONENT_PLAN_SCHEMA_BLOB_SHA == _git_blob_sha(FIXTURES / "component_plan.schema.json")
    assert CANDIDATE_SPACE_SCHEMA_BLOB_SHA == _git_blob_sha(FIXTURES / "candidate-space.schema.json")
    assert FRAGMENT_RECORD_SCHEMA_BLOB_SHA == _git_blob_sha(FIXTURES / "fragment-record.schema.json")


def test_real_component_plan_shape_provenance_and_deterministic_candidate_output(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    first = _run(plan, fragments, space)
    second = _run(plan, fragments, space)

    assert first["schema_version"] == STRUCTURE_CANDIDATE_SET_SCHEMA_VERSION
    assert first["status"] == "CANDIDATES_READY"
    assert first["parent_component_plan_id"] == plan["plan_id"]
    assert first["parent_component_plan_sha256"] == plan["plan_sha256"]
    assert first["candidate_space_sha256"] == _sha(space)
    assert first["component_plan_schema_blob_sha"] == COMPONENT_PLAN_SCHEMA_BLOB_SHA
    assert first["candidate_space_schema_blob_sha"] == CANDIDATE_SPACE_SCHEMA_BLOB_SHA
    assert first["fragment_record_schema_blob_sha"] == FRAGMENT_RECORD_SCHEMA_BLOB_SHA
    assert first["candidate_set_id"] == second["candidate_set_id"]
    assert first["candidate_set_sha256"] == second["candidate_set_sha256"]

    candidate = first["candidates"][0]
    assert candidate["status"] == "UNAPPROVED_TOPOLOGY_ONLY"
    assert candidate["component_plan_context"]["constraints"] == plan["constraints"]
    assert {row["fragment_id"] for row in candidate["fragments"]} == {"metal-cu", "metal-sn", "ligand-oxo"}
    assert candidate["geometry"]["status"] == "NOT_GENERATED"
    assert candidate["electronic_state"]["oxidation_states"]["metal-cu"]["status"] == "UNKNOWN"
    assert candidate["electronic_state"]["protonation_states"]["ligand-oxo"]["value"] == "neutral"
    assert len(candidate["atoms"]) == 5
    assert len({atom["atom_id"] for atom in candidate["atoms"]}) == 5
    assert len(candidate["internal_bonds"]) == 2
    assert len(candidate["coordination_edges"]) == 2
    assert candidate["electronic_state"]["formal_charge"] == {"value": None, "status": "UNKNOWN"}
    assert candidate["electronic_state"]["multiplicity"] == {"value": None, "status": "UNKNOWN"}
    assert candidate["approval"]["scientific_approval"] is False
    assert candidate["builder_request"]["status"] == "BLOCKED"
    assert StructureCandidateSetModel.from_mapping(first).to_dict() == first

    output_schema = json.loads((SCHEMAS / "structure-candidate-set.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(output_schema).validate(first)

    artifact_dir = os.environ.get("STRUCTURE_CANDIDATE_ARTIFACT_DIR")
    if artifact_dir:
        out = Path(artifact_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "structure_candidate_set.json").write_text(
            json.dumps(first, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        sidecar = {
            "candidate_set_id": first["candidate_set_id"],
            "candidate_set_sha256": first["candidate_set_sha256"],
            "parent_component_plan_id": first["parent_component_plan_id"],
            "parent_component_plan_sha256": first["parent_component_plan_sha256"],
            "candidate_space_sha256": first["candidate_space_sha256"],
            "source_evidence_refs": first["source_evidence_refs"],
            "source_artifact_refs": first["source_artifact_refs"],
            "candidates": [{
                "candidate_id": row["candidate_id"],
                "candidate_sha256": row["candidate_sha256"],
                "component_plan_context": row["component_plan_context"],
                "fragments": row["fragments"],
                "atoms": row["atoms"],
                "internal_bonds": row["internal_bonds"],
                "coordination_edges": row["coordination_edges"],
                "electronic_state": row["electronic_state"],
                "provenance": row["provenance"],
                "builder_request": row["builder_request"],
            } for row in first["candidates"]],
            "generation": first["generation"],
            "rejected_candidates": first["rejected_candidates"],
            "unresolved_slots": first["unresolved_slots"],
            "fixture_classification": "SYNTHETIC_TEST_FIXTURE_NOT_EXPERIMENTAL_EVIDENCE",
        }
        (out / "structure_candidate_provenance_sidecar.json").write_text(
            json.dumps(sidecar, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


def test_plan_and_candidate_space_must_be_hash_bound_and_untampered(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    bad_space = json.loads(json.dumps(space))
    bad_space["parent_component_plan_sha256"] = "9" * 64
    assert _run(plan, fragments, bad_space)["status"] == "CANDIDATE_SPACE_PLAN_MISMATCH"

    bad_plan = json.loads(json.dumps(plan))
    bad_plan["topology_intent"] = "tampered after plan hash"
    assert _run(bad_plan, fragments, space)["status"] == "COMPONENT_PLAN_HASH_MISMATCH"


def test_blocked_plan_and_unbound_topology_provenance_are_rejected(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    plan["status"] = "BLOCKED"
    _rehash_plan(plan)
    _rebind_space(plan, space)
    assert _run(plan, fragments, space)["status"] == "COMPONENT_PLAN_BLOCKED"

    plan, fragments, space = _inputs(tmp_path)
    plan["constraints"] = []
    _rehash_plan(plan)
    _rebind_space(plan, space)
    assert _run(plan, fragments, space)["status"] == "TOPOLOGY_PROVENANCE_UNAVAILABLE"


def test_topology_option_cannot_borrow_unrelated_evidence(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    space["topology_options"][0]["provenance"]["evidence_ref_ids"] = ["ev-cu"]
    assert _run(plan, fragments, space)["status"] == "TOPOLOGY_PROVENANCE_NOT_AUTHORIZED"



def test_real_pdb_derived_sdf_fixture_preserves_34_atoms_37_bonds_and_source_lineage(tmp_path):
    fixture = Path(__file__).parents[1] / "fixtures" / "source-backed" / "1XP0_ligand.sdf"
    raw = fixture.read_bytes()
    raw_text = raw.decode("utf-8")
    ligand_sha = hashlib.sha256(raw).hexdigest()
    assert raw_text.startswith("1XP0_VDN_A_201\n")
    assert "Coordinates from PDB:1XP0:A:201 Model:1" in raw_text

    lines = raw_text.splitlines()
    atom_count, bond_count = int(lines[3][0:3]), int(lines[3][3:6])
    assert (atom_count, bond_count) == (34, 37)
    ligand_id = "pdb-1xp0-A-201"
    atom_ids = [f"{ligand_id}-atom-{i:03d}" for i in range(1, atom_count + 1)]
    atoms = [
        {"source_atom_id": atom_id, "element": line[31:34].strip(), "formal_charge": None}
        for atom_id, line in zip(atom_ids, lines[4:4 + atom_count])
    ]
    donor_id = atom_ids[13]
    assert atoms[13]["element"] == "N"

    bonds = []
    for line in lines[4 + atom_count:4 + atom_count + bond_count]:
        atom1, atom2, order = int(line[0:3]), int(line[3:6]), int(line[6:9])
        assert 1 <= atom1 <= atom_count and 1 <= atom2 <= atom_count and atom1 != atom2
        bonds.append({
            "atom1_source_atom_id": atom_ids[atom1 - 1],
            "atom2_source_atom_id": atom_ids[atom2 - 1],
            "bond_order": order,
            "provenance": {"evidence_ref_ids": ["ev-1xp0-ligand"], "decision_record_ids": []},
        })

    metal_path = tmp_path / "synthetic-cu.json"
    metal_bytes = b'{"fixture":"synthetic Cu test partner only"}'
    metal_path.write_bytes(metal_bytes)
    metal_sha = hashlib.sha256(metal_bytes).hexdigest()
    metal_evidence = {
        "evidence_id": "ev-synthetic-cu",
        "source_type": "other",
        "source_uri": "fixture://synthetic-cu",
        "source_sha256": "1" * 64,
        "locator": {"kind": "fixture", "value": "synthetic single-Cu test partner"},
    }
    ligand_evidence = {
        "evidence_id": "ev-1xp0-ligand",
        "source_type": "document",
        "source_uri": "https://github.com/rdkit/rdkit/blob/b7bd112ceaa1c6b3dcbf001f42751dca7c47f5e9/Code/GraphMol/Depictor/test_data/1XP0_ligand.sdf",
        "source_sha256": ligand_sha,
        "locator": {"kind": "record", "value": "PDB 1XP0 chain A residue 201 model 1"},
    }
    donor_mapping_evidence = {
        "evidence_id": "ev-test-only-donor-map",
        "source_type": "user_statement",
        "source_uri": "fixture://test-only-donor-map",
        "source_sha256": "2" * 64,
        "locator": {"kind": "fixture", "value": "test-only selection of SDF source atom 14 (N14); not a scientific coordination assignment"},
    }
    metal_artifact = {
        "artifact_id": "artifact-synthetic-cu",
        "path": str(metal_path),
        "sha256": metal_sha,
        "uri": "fixture://synthetic-cu",
    }
    ligand_artifact = {
        "artifact_id": "artifact-1xp0-sdf",
        "path": str(fixture),
        "sha256": ligand_sha,
        "uri": ligand_evidence["source_uri"],
    }
    plan = {
        "schema_version": "component_plan/1.0.0",
        "plan_id": "component-plan-" + "b" * 24,
        "plan_sha256": "",
        "status": "PLANNED_UNAPPROVED",
        "target": {"target_id": "source-fixture-1xp0", "name": "PDB-derived SDF parser fixture", "role": "test only"},
        "model_family": "COORDINATION_COMPLEX",
        "scientific_role": "SYNTHETIC_TEST source-backed ligand graph parsing",
        "composition": None,
        "component_roles": [
            {"role": "ligand", "description": "PDB 1XP0 A:201 ligand SDF", "evidence_ids": ["ev-1xp0-ligand"]},
            {"role": "synthetic test metal", "description": "One-atom synthetic Cu harness component", "evidence_ids": ["ev-synthetic-cu"]},
        ],
        "topology_intent": "Test-only explicit mapping from synthetic Cu to one named source atom.",
        "allowed_operation_intents": ["extract_source_fragments", "assemble_fragment_topology"],
        "candidate_requests": [{
            "request_id": "candidate-request-001",
            "operation_id": "extract_source_fragments",
            "intent": "Preserve source SDF atom order and explicit internal bond table.",
            "parameter_paths": ["source_artifact_refs"],
            "evidence_ids": ["ev-1xp0-ligand"],
        }],
        "source_facts": [],
        "policy_choices": [],
        "constraints": [{
            "field_path": "topology.donor_mapping",
            "description": "Test-only donor map to source atom 14 (N14), not a scientific donor conclusion.",
            "source_kind": "EVIDENCE_REF",
            "source_ref": "ev-test-only-donor-map",
            "evidence_ids": ["ev-test-only-donor-map"],
        }],
        "parameter_sources": [],
        "uncertainty_slots": [
            {"field_path": "electronic_state.formal_charge", "status": "MISSING", "reason": "Not assigned by this source-graph fixture.", "evidence_ids": [], "required_to_proceed": False},
            {"field_path": "electronic_state.multiplicity", "status": "MISSING", "reason": "Not assigned by this source-graph fixture.", "evidence_ids": [], "required_to_proceed": False},
        ],
        "decision_record_refs": [],
        "source_evidence_refs": [metal_evidence, ligand_evidence, donor_mapping_evidence],
        "source_artifact_refs": [
            {"artifact_id": metal_artifact["artifact_id"], "sha256": metal_sha},
            {"artifact_id": ligand_artifact["artifact_id"], "sha256": ligand_sha},
        ],
        "provenance": {
            "project_id": "SYNTHETIC_TEST-real-source-fixture",
            "project_run_id": "SYNTHETIC_TEST-real-source-fixture-run",
            "manifest_sha256": "3" * 64,
            "frozen_docx_sha256": "4" * 64,
            "profile_sha256": "5" * 64,
            "inventory_sha256": "6" * 64,
            "selection_sha256": "7" * 64,
            "input_context_sha256": "8" * 64,
            "compiler": "pipeline.semantic_component_plan/1.0.0",
        },
    }
    _rehash_plan(plan)

    fragments = [
        {
            "schema_version": "fragment_record/1.0.0",
            "fragment_id": "synthetic-cu",
            "role": "metal",
            "source": metal_artifact,
            "evidence_ref": metal_evidence,
            "parser": {"name": "synthetic-one-atom-fixture", "version": "1.0"},
            "extraction": {"method": "synthetic-harness", "version": "1.0"},
            "atoms": [{"source_atom_id": "cu-0", "element": "Cu", "formal_charge": None}],
            "atom_ids": ["cu-0"],
            "connectivity_status": "EXPLICIT",
            "bonds": [],
            "donor_atom_ids": [],
            "metal_anchor_atom_id": "cu-0",
            "builder": {},
        },
        {
            "schema_version": "fragment_record/1.0.0",
            "fragment_id": ligand_id,
            "role": "ligand",
            "source": ligand_artifact,
            "evidence_ref": ligand_evidence,
            "parser": {"name": "MDL-V2000", "version": "1.0"},
            "extraction": {"method": "explicit-atom-and-bond-table", "version": "1.0"},
            "atoms": atoms,
            "atom_ids": atom_ids,
            "connectivity_status": "EXPLICIT",
            "bonds": bonds,
            "donor_atom_ids": [donor_id],
            "builder": {},
        },
    ]
    space = {
        "schema_version": CANDIDATE_SPACE_SCHEMA_VERSION,
        "parent_component_plan_id": plan["plan_id"],
        "parent_component_plan_sha256": plan["plan_sha256"],
        "topology_options": [{
            "option_id": "test-only-cu-to-source-atom-14",
            "coordination_mode": "test_fixture_only",
            "provenance": {"evidence_ref_ids": ["ev-test-only-donor-map"], "decision_record_ids": []},
            "edge_slots": [{
                "slot_id": "test-only-cu-to-source-atom-14",
                "metal_fragment_id": "synthetic-cu",
                "metal_atom_id": "cu-0",
                "ligand_fragment_id": ligand_id,
                "allowed_donor_atom_ids": [donor_id],
            }],
        }],
    }

    fragment_schema = json.loads((FIXTURES / "fragment-record.schema.json").read_text(encoding="utf-8"))
    for fragment in fragments:
        jsonschema.Draft202012Validator(fragment_schema).validate(fragment)

    result = _run(plan, fragments, space)
    assert result["status"] == "CANDIDATES_READY"
    candidate = result["candidates"][0]
    assert len(candidate["atoms"]) == 35
    assert len(candidate["internal_bonds"]) == 37
    assert len(candidate["coordination_edges"]) == 1
    assert candidate["coordination_edges"][0]["source_donor_atom_id"] == donor_id
    assert candidate["electronic_state"]["formal_charge"]["status"] == "UNKNOWN"
    assert candidate["electronic_state"]["multiplicity"]["status"] == "UNKNOWN"
    assert candidate["builder_request"]["status"] == "BLOCKED"
    assert candidate["approval"]["scientific_approval"] is False
    real_fragment = next(row for row in candidate["fragments"] if row["fragment_id"] == ligand_id)
    assert real_fragment["source"]["sha256"] == ligand_sha
    assert real_fragment["source_atom_ids"] == atom_ids
    assert real_fragment["internal_bond_count"] == 37

    artifact_dir = os.environ.get("STRUCTURE_CANDIDATE_ARTIFACT_DIR")
    if artifact_dir:
        output = Path(artifact_dir)
        output.mkdir(parents=True, exist_ok=True)
        (output / "source_backed_structure_candidate_set.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

def test_unknown_bond_order_and_missing_chemistry_remain_unknown(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    fragments[2]["bonds"][0].pop("bond_order")
    seed_path = tmp_path / "synthetic-geometry-seed.extxyz"
    seed_path.write_bytes(b"SYNTHETIC_TEST geometry seed; not a real metal complex.")
    space["electronic_state_options"] = [{
        "option_id": "synthetic-test-only-electronic-state",
        "formal_charge": 0,
        "multiplicity": 1,
        "provenance": {
            "evidence_ref_ids": ["ev-topology"],
            "decision_record_ids": [],
        },
    }]
    builder_context = {"geometry_seed": {
        "path": str(seed_path),
        "sha256": hashlib.sha256(seed_path.read_bytes()).hexdigest(),
        "provenance": {
            "evidence_ref_ids": ["ev-topology"],
            "decision_record_ids": [],
        },
        "seed_atom_ids_by_fragment": {
            "synthetic-cu-anchor": {"cu-0": "seed-cu"},
            "pdb-2hb1-ligand-512": {
                f"atom-{index}": f"seed-ligand-{index}" for index in range(1, 15)
            },
        },
    }}
    result = _run(plan, fragments, space, builder_context=builder_context)
    assert result["status"] == "CANDIDATES_READY"
    bond = result["candidates"][0]["internal_bonds"][0]
    assert bond["bond_order"] is None
    assert bond["bond_order_status"] == "UNKNOWN"


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda p, f, s: f[0]["source"].pop("sha256"), "SOURCE_SHA_MISSING"),
        (lambda p, f, s: f[0]["source"].__setitem__("sha256", "0" * 64), "SOURCE_SHA_MISMATCH"),
        (lambda p, f, s: f[2]["evidence_ref"].__setitem__("evidence_id", "not-in-plan"), "UNKNOWN_EVIDENCE_REF"),
        (lambda p, f, s: f[2].__setitem__("connectivity_status", "UNRESOLVED"), "FRAGMENT_GRAPH_UNRESOLVED"),
        (lambda p, f, s: f[2].__setitem__("donor_atom_ids", []), "DONOR_MAPPING_UNRESOLVED"),
        (lambda p, f, s: f[2]["atoms"][0].__setitem__("source_atom_id", "c-0"), "ATOM_LINEAGE_INVALID"),
        (lambda p, f, s: f[2]["bonds"][0].pop("provenance"), "UNSUPPORTED_INPUT_PROVENANCE"),
        (lambda p, f, s: f[2]["atoms"][0].pop("formal_charge_provenance"), "UNSUPPORTED_INPUT_PROVENANCE"),
    ],
)
def test_source_graph_and_provenance_failures_are_precise(tmp_path, mutate, expected):
    plan, fragments, space = _inputs(tmp_path)
    mutate(plan, fragments, space)
    result = _run(plan, fragments, space)
    assert result["status"] == expected
    assert result["candidates"] == []


def test_only_explicit_donor_alternatives_are_enumerated_and_duplicates_removed(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    option = space["topology_options"][0]
    option["edge_slots"][0]["allowed_donor_atom_ids"] = ["o-0", "o-1"]
    duplicate = json.loads(json.dumps(option))
    duplicate["option_id"] = "same-graph-different-label"
    space["topology_options"].append(duplicate)
    result = _run(plan, fragments, space)
    assert result["status"] == "CANDIDATES_READY"
    assert len(result["candidates"]) == 1
    assert result["rejected_candidates"][0]["reason_code"] == "DUPLICATE_GRAPH_ATOM_MAP_AND_ELECTRONIC_STATE"


def test_candidate_space_limit_is_partial_and_never_claimed_exhaustive(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    alternate = json.loads(json.dumps(space["topology_options"][0]))
    alternate["option_id"] = "alternate-explicit-bridge-donor-map"
    alternate["edge_slots"][0]["allowed_donor_atom_ids"] = ["o-1"]
    alternate["edge_slots"][1]["allowed_donor_atom_ids"] = ["o-0"]
    space["topology_options"].append(alternate)
    result = _run(plan, fragments, space, limits={"max_candidates": 1})
    assert result["status"] == "PARTIAL_CANDIDATES_READY"
    assert result["generation"]["truncated"] is True
    assert any(
        isinstance(item, dict) and item.get("code") == "CANDIDATE_SPACE_TRUNCATED"
        for item in result["unresolved_slots"]
    )


def test_explicit_electronic_hypotheses_are_preserved_without_parity_selection(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    space["electronic_state_options"] = [{
        "option_id": "explicit-even-charge-doublet",
        "formal_charge": 4,
        "multiplicity": 2,
        "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
    }]
    result = _run(plan, fragments, space)
    state = result["candidates"][0]["electronic_state"]
    assert state["formal_charge"] == {"value": 4, "status": "SOURCE_OR_APPROVED_INPUT"}
    assert state["multiplicity"] == {"value": 2, "status": "SOURCE_OR_APPROVED_INPUT"}


def test_only_component_plan_referenced_approved_decision_record_can_support_state(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    plan["decision_record_refs"] = ["decision-spin"]
    _rehash_plan(plan)
    _rebind_space(plan, space)
    space["electronic_state_options"] = [{
        "option_id": "approved-charge-spin",
        "formal_charge": 4,
        "multiplicity": 1,
        "provenance": {"evidence_ref_ids": [], "decision_record_ids": ["decision-spin"]},
    }]
    result = _run(
        plan, fragments, space,
        approved_decision_records=[_approved_decision()],
    )
    assert result["status"] == "CANDIDATES_READY"
    assert result["candidates"][0]["electronic_state"]["multiplicity"]["value"] == 1

    plan, fragments, space = _inputs(tmp_path)
    space["electronic_state_options"] = [{
        "option_id": "unreferenced-decision",
        "formal_charge": 4,
        "multiplicity": 1,
        "provenance": {"evidence_ref_ids": [], "decision_record_ids": ["decision-spin"]},
    }]
    blocked = _run(plan, fragments, space, approved_decision_records=[_approved_decision()])
    assert blocked["status"] == "DECISION_NOT_IN_COMPONENT_PLAN"


def test_builder_handoff_matches_pr84_schema_when_all_required_inputs_are_supported(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    space["electronic_state_options"] = [{
        "option_id": "source-backed-charge-spin",
        "formal_charge": 4,
        "multiplicity": 1,
        "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
    }]
    seed = tmp_path / "assembled-seed.extxyz"
    seed.write_bytes(b"synthetic geometry seed bytes; Builder performs ASE read-back")
    seed_sha = hashlib.sha256(seed.read_bytes()).hexdigest()
    result = _run(
        plan, fragments, space,
        builder_context={"geometry_seed": {
            "path": str(seed),
            "sha256": seed_sha,
            "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
            "seed_atom_ids_by_fragment": {
                "metal-cu": {"cu-0": "seed-cu-0"},
                "metal-sn": {"sn-0": "seed-sn-0"},
                "ligand-oxo": {"o-0": "seed-o-0", "c-0": "seed-c-0", "o-1": "seed-o-1"},
            },
        }},
    )
    request = result["candidates"][0]["builder_request"]
    assert request["status"] == "READY_FOR_EXISTING_BUILDER"
    args = request["arguments"]
    assert args["model_electronic_state"] == {"charge": 4, "multiplicity": 1}
    assert args["model_composition"] == {"C": 1, "Cu": 1, "O": 2, "Sn": 1}
    builder_schema = json.loads(
        (FIXTURES / "pr84_coordination_complex_recipe.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.Draft202012Validator(builder_schema).validate(args["coordination_recipe"])


def test_builder_stays_blocked_when_required_state_or_geometry_is_unknown(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    seed = tmp_path / "seed.extxyz"
    seed.write_bytes(b"synthetic")
    result = _run(
        plan, fragments, space,
        builder_context={"geometry_seed": {
            "path": str(seed),
            "sha256": hashlib.sha256(seed.read_bytes()).hexdigest(),
            "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
            "seed_atom_ids_by_fragment": {
                "metal-cu": ["a"], "metal-sn": ["b"], "ligand-oxo": ["c", "d", "e"],
            },
        }},
    )
    request = result["candidates"][0]["builder_request"]
    assert request["status"] == "BLOCKED"
    codes = {item["code"] for item in request["unresolved_inputs"]}
    assert "FORMAL_CHARGE_UNKNOWN" in codes
    assert "MULTIPLICITY_UNKNOWN" in codes


def test_builder_cannot_use_unproven_protonation_even_if_a_value_is_present(tmp_path):
    plan, fragments, space = _inputs(tmp_path)
    fragments[2]["builder"].pop("protonation_state_provenance")
    space["electronic_state_options"] = [{
        "option_id": "supported-charge-spin",
        "formal_charge": 4,
        "multiplicity": 1,
        "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
    }]
    seed = tmp_path / "seed.extxyz"
    seed.write_bytes(b"synthetic seed")
    result = _run(
        plan, fragments, space,
        builder_context={"geometry_seed": {
            "path": str(seed),
            "sha256": hashlib.sha256(seed.read_bytes()).hexdigest(),
            "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
            "seed_atom_ids_by_fragment": {
                "metal-cu": ["a"], "metal-sn": ["b"], "ligand-oxo": ["c", "d", "e"],
            },
        }},
    )
    candidate = result["candidates"][0]
    assert candidate["electronic_state"]["protonation_states"]["ligand-oxo"]["status"] == "UNKNOWN"
    request = candidate["builder_request"]
    assert request["status"] == "BLOCKED"
    assert "PROTONATION_STATE_UNRESOLVED" in {item["code"] for item in request["unresolved_inputs"]}


def _parse_v2000_test_fixture(path: Path, *, evidence_id: str):
    """Parse only the V2000 atom/bond tables used by the pinned real-source fixture."""
    lines = path.read_text(encoding="utf-8").splitlines()
    counts_line = next((line for line in lines if "V2000" in line), None)
    if counts_line is None:
        raise ValueError("fixture is not a V2000 molfile")
    counts_index = lines.index(counts_line)
    atom_count = int(counts_line[0:3])
    bond_count = int(counts_line[3:6])
    if atom_count < 1 or bond_count < 0:
        raise ValueError("invalid V2000 atom/bond counts")
    atom_lines = lines[counts_index + 1:counts_index + 1 + atom_count]
    bond_lines = lines[counts_index + 1 + atom_count:counts_index + 1 + atom_count + bond_count]
    if len(atom_lines) != atom_count or len(bond_lines) != bond_count:
        raise ValueError("truncated V2000 atom/bond table")

    atoms = []
    atom_ids = []
    for index, line in enumerate(atom_lines, start=1):
        fields = line.split()
        if len(fields) < 4:
            raise ValueError(f"invalid V2000 atom row {index}")
        atom_id = f"atom-{index}"
        element = fields[3]
        atom_ids.append(atom_id)
        atoms.append({
            "source_atom_id": atom_id,
            "element": element,
            "formal_charge": None,
        })

    bonds = []
    for index, line in enumerate(bond_lines, start=1):
        fields = line.split()
        if len(fields) < 3:
            raise ValueError(f"invalid V2000 bond row {index}")
        left, right, order = (int(fields[0]), int(fields[1]), int(fields[2]))
        if not (1 <= left <= atom_count and 1 <= right <= atom_count and left != right):
            raise ValueError(f"V2000 bond row {index} has invalid atom references")
        bonds.append({
            "atom1_source_atom_id": f"atom-{left}",
            "atom2_source_atom_id": f"atom-{right}",
            "bond_order": order,
            "provenance": {"evidence_ref_ids": [evidence_id], "decision_record_ids": []},
        })

    # Oxygen rows are explicitly retained as *possible donor-site inputs* for
    # this fixture only. The synthetic topology option below selects one; this
    # is not an experimental coordination assignment.
    possible_oxygen_sites = [
        atom["source_atom_id"] for atom in atoms if atom["element"] == "O"
    ]
    return {
        "schema_version": "fragment_record/1.0.0",
        "fragment_id": "pdb-2hb1-ligand-512",
        "role": "ligand",
        "source": {
            "artifact_id": "artifact-pdb-2hb1-ligand-512",
            "path": str(path),
            "uri": "https://raw.githubusercontent.com/carbonsilicon-ai/CarsiDock/502cb8f4b769402be628ad001f727a8b21a56cf9/data/casf2016/2hb1_ligand.sdf",
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        },
        "evidence_ref": {
            "evidence_id": evidence_id,
            "source_type": "document",
            "source_uri": "https://raw.githubusercontent.com/carbonsilicon-ai/CarsiDock/502cb8f4b769402be628ad001f727a8b21a56cf9/data/casf2016/2hb1_ligand.sdf",
            "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "locator": {"kind": "PDB_ENTRY", "value": "2HB1 ligand model 512, chain B, auth residue 800"},
        },
        "parser": {"name": "issue97-v2000-fixture-parser", "version": "1.0.0"},
        "extraction": {
            "method": "V2000_ATOM_AND_BOND_TABLE_PRESERVATION_ONLY",
            "version": "1.0.0",
        },
        "atoms": atoms,
        "atom_ids": atom_ids,
        "connectivity_status": "EXPLICIT",
        "bonds": bonds,
        "donor_atom_ids": possible_oxygen_sites,
    }


