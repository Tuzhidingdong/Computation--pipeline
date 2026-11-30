from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
import jsonschema

from pipeline_contracts.scientific_planning.structure_candidates import (
    CANDIDATE_SPACE_SCHEMA_VERSION,
    STRUCTURE_CANDIDATE_SET_SCHEMA_VERSION,
    StructureCandidateSetModel,
    generate_structure_candidates,
)


def _canonical_sha(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _rehash_plan(plan):
    body = {key: value for key, value in plan.items() if key != "plan_sha256"}
    plan["plan_sha256"] = _canonical_sha(body)
    return plan


def _rebind_space(plan, space):
    space["parent_component_plan_id"] = plan["plan_id"]
    space["parent_component_plan_sha256"] = plan["plan_sha256"]
    return space


def _source(root: Path, name: str, body: bytes, artifact_id: str, evidence_id: str):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    digest = hashlib.sha256(body).hexdigest()
    artifact = {"artifact_id": artifact_id, "path": str(path), "sha256": digest, "uri": f"fixture://{name}"}
    # EvidenceRef source_sha256 belongs to its upstream document. The derived
    # FragmentRecord Artifact has a different SHA-256 and is checked separately.
    evidence = {
        "evidence_id": evidence_id,
        "source_type": "document",
        "source_uri": "fixture://upstream-document",
        "source_sha256": "f" * 64,
        "locator": {"kind": "fixture", "value": name},
    }
    return artifact, evidence


def _inputs(tmp_path: Path):
    cu_artifact, cu_evidence = _source(tmp_path, "source/cu.json", b'{"fixture":"synthetic Cu atom"}', "artifact-cu", "ev-cu")
    sn_artifact, sn_evidence = _source(tmp_path, "source/sn.json", b'{"fixture":"synthetic Sn atom"}', "artifact-sn", "ev-sn")
    ligand_artifact, ligand_evidence = _source(tmp_path, "source/ligand.json", b'{"fixture":"synthetic O-C-O graph"}', "artifact-ligand", "ev-ligand")
    topology_evidence = {
        "evidence_id": "ev-topology",
        "source_type": "document",
        "source_uri": "fixture://explicit-topology-policy",
        "source_sha256": "a" * 64,
        "locator": {"kind": "fixture", "value": "topology constraint"},
    }

    plan = {
        "schema_version": "component_plan/1.0.0",
        "plan_id": "component-plan-" + "1" * 24,
        "plan_sha256": "",
        "status": "PLANNED_UNAPPROVED",
        "target": {"target_id": "target-fixture-01", "name": "Synthetic heterometal target", "role": "coordination-complex model"},
        "model_family": "COORDINATION_COMPLEX",
        "scientific_role": "SYNTHETIC_TEST topology fixture",
        "composition": {"C": 1, "Cu": 1, "O": 2, "Sn": 1},
        "component_roles": [{
            "role": "source fragments",
            "description": "Synthetic source-backed FragmentRecord fixture inputs",
            "evidence_ids": ["ev-cu", "ev-sn", "ev-ligand"],
        }],
        "topology_intent": "Test an explicit bridging coordination topology.",
        "allowed_operation_intents": ["extract_source_fragments", "assemble_fragment_topology", "validate_candidate_topology"],
        "candidate_requests": [{
            "request_id": "candidate-request-001",
            "operation_id": "extract_source_fragments",
            "intent": "Extract source atom IDs and internal connectivity.",
            "parameter_paths": ["source_artifact_refs"],
            "evidence_ids": ["ev-cu", "ev-sn", "ev-ligand"],
        }],
        "source_facts": [],
        "policy_choices": [],
        "constraints": [{
            "field_path": "topology",
            "description": "Only enumerate the explicitly sourced bridging topology.",
            "source_kind": "EVIDENCE_REF",
            "source_ref": "ev-topology",
            "evidence_ids": ["ev-topology"],
        }],
        "parameter_sources": [],
        "uncertainty_slots": [{
            "field_path": "electronic_state.oxidation_states",
            "status": "AMBIGUOUS",
            "reason": "Deliberately unresolved in synthetic fixture.",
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
            "evidence_ref": cu_evidence,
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
            "evidence_ref": sn_evidence,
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
            "evidence_ref": ligand_evidence,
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
                "protonation_state_provenance": {"evidence_ref_ids": ["ev-ligand"], "decision_record_ids": []},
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


def _decision_record():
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


def _run(plan, fragments, candidate_space, **kwargs):
    return generate_structure_candidates(plan, fragments, candidate_space=candidate_space, **kwargs)


def test_component_plan_and_candidate_space_match_the_published_schemas(tmp_path):
    plan, fragments, candidate_space = _inputs(tmp_path)
    fixture_root = Path(__file__).parents[1] / "fixtures" / "contracts"
    component_schema = json.loads((fixture_root / "component_plan.schema.json").read_text(encoding="utf-8"))
    space_schema = json.loads((fixture_root / "candidate-space.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(component_schema).validate(plan)
    jsonschema.Draft202012Validator(space_schema).validate(candidate_space)

    result = _run(plan, fragments, candidate_space)
    assert result["status"] == "CANDIDATES_READY"
    assert result["parent_component_plan_id"] == plan["plan_id"]
    assert result["parent_component_plan_sha256"] == plan["plan_sha256"]
    assert result["candidate_space_sha256"] == _canonical_sha(candidate_space)

    mismatched = json.loads(json.dumps(candidate_space))
    mismatched["parent_component_plan_id"] = "component-plan-" + "9" * 24
    assert _run(plan, fragments, mismatched)["status"] == "CANDIDATE_SPACE_PLAN_MISMATCH"

    modified = json.loads(json.dumps(plan))
    modified["topology_intent"] = "tampered after hash"
    assert _run(modified, fragments, candidate_space)["status"] == "COMPONENT_PLAN_HASH_MISMATCH"


def test_candidate_lineage_unknown_state_and_repeatability(tmp_path):
    plan, fragments, candidate_space = _inputs(tmp_path)
    first = _run(plan, fragments, candidate_space)
    second = _run(plan, fragments, candidate_space)

    assert first["schema_version"] == STRUCTURE_CANDIDATE_SET_SCHEMA_VERSION
    assert first["status"] == "CANDIDATES_READY"
    assert first["candidate_set_id"] == second["candidate_set_id"]
    assert first["candidate_set_sha256"] == second["candidate_set_sha256"]
    candidate = first["candidates"][0]
    assert candidate["status"] == "UNAPPROVED_TOPOLOGY_ONLY"
    assert candidate["component_plan_context"]["constraints"] == plan["constraints"]
    assert candidate["geometry"]["status"] == "NOT_GENERATED"
    assert candidate["electronic_state"]["oxidation_states"]["metal-cu"]["status"] == "UNKNOWN"
    assert candidate["electronic_state"]["protonation_states"]["ligand-oxo"]["value"] == "neutral"
    assert len(candidate["atoms"]) == 5
    assert len({row["atom_id"] for row in candidate["atoms"]}) == 5
    assert {row["source_artifact_id"] for row in candidate["atoms"]} == {"artifact-cu", "artifact-sn", "artifact-ligand"}
    assert {row["source_atom_id"] for row in candidate["atoms"]} == {"cu-0", "sn-0", "o-0", "c-0", "o-1"}
    assert len(candidate["internal_bonds"]) == 2
    assert len(candidate["coordination_edges"]) == 2
    assert candidate["electronic_state"]["formal_charge"] == {"value": None, "status": "UNKNOWN"}
    assert candidate["electronic_state"]["multiplicity"] == {"value": None, "status": "UNKNOWN"}
    assert candidate["approval"]["scientific_approval"] is False
    assert candidate["builder_request"]["status"] == "BLOCKED"
    assert StructureCandidateSetModel.from_mapping(first).to_dict() == first

    artifact_dir = os.environ.get("STRUCTURE_CANDIDATE_ARTIFACT_DIR")
    if artifact_dir:
        out = Path(artifact_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "structure_candidate_set.json").write_text(
            json.dumps(first, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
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
                "candidate_id": item["candidate_id"],
                "candidate_sha256": item["candidate_sha256"],
                "component_plan_context": item["component_plan_context"],
                "fragments": item["fragments"],
                "atoms": item["atoms"],
                "internal_bonds": item["internal_bonds"],
                "coordination_edges": item["coordination_edges"],
                "electronic_state": item["electronic_state"],
                "provenance": item["provenance"],
                "builder_request": item["builder_request"],
            } for item in first["candidates"]],
            "generation": first["generation"],
            "rejected_candidates": first["rejected_candidates"],
            "unresolved_slots": first["unresolved_slots"],
            "fixture_classification": "SYNTHETIC_TEST_FIXTURE_NOT_EXPERIMENTAL_EVIDENCE",
        }
        (out / "structure_candidate_provenance_sidecar.json").write_text(
            json.dumps(sidecar, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    schema = json.loads(
        (Path(__file__).parents[2] / "docs" / "architecture" / "schemas" / "structure-candidate-set.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.Draft202012Validator(schema).validate(first)


def test_unknown_bond_order_stays_unknown(tmp_path):
    plan, fragments, candidate_space = _inputs(tmp_path)
    fragments[2]["bonds"][0].pop("bond_order")
    bond = _run(plan, fragments, candidate_space)["candidates"][0]["internal_bonds"][0]
    assert bond["bond_order"] is None
    assert bond["bond_order_status"] == "UNKNOWN"


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda p, f, s: f[0]["source"].pop("sha256"), "SOURCE_SHA_MISSING"),
        (lambda p, f, s: f[0]["source"].__setitem__("sha256", "0" * 64), "SOURCE_SHA_MISMATCH"),
        (lambda p, f, s: f[2]["evidence_ref"].__setitem__("evidence_id", "not-in-plan"), "UNKNOWN_EVIDENCE_REF"),
        (lambda p, f, s: f[2].__setitem__("connectivity_status", "UNCERTAIN"), "FRAGMENT_GRAPH_UNRESOLVED"),
        (lambda p, f, s: f[2].__setitem__("donor_atom_ids", []), "DONOR_MAPPING_UNRESOLVED"),
        (lambda p, f, s: f[2]["atoms"][0].__setitem__("source_atom_id", "c-0"), "ATOM_LINEAGE_INVALID"),
    ],
)
def test_provenance_graph_and_donor_failures_are_precise(tmp_path, mutate, expected):
    plan, fragments, candidate_space = _inputs(tmp_path)
    mutate(plan, fragments, candidate_space)
    result = _run(plan, fragments, candidate_space)
    assert result["status"] == expected
    assert result["candidates"] == []


def test_blocked_plan_and_unmatched_candidate_space_do_not_start_generation(tmp_path):
    plan, fragments, candidate_space = _inputs(tmp_path)
    blocked_plan = json.loads(json.dumps(plan))
    blocked_plan["status"] = "BLOCKED"
    _rehash_plan(blocked_plan)
    _rebind_space(blocked_plan, candidate_space)
    assert _run(blocked_plan, fragments, candidate_space)["status"] == "COMPONENT_PLAN_BLOCKED"

    wrong_space = json.loads(json.dumps(candidate_space))
    wrong_space["parent_component_plan_sha256"] = "0" * 64
    assert _run(plan, fragments, wrong_space)["status"] == "CANDIDATE_SPACE_PLAN_MISMATCH"


def test_unknown_topology_evidence_is_rejected(tmp_path):
    plan, fragments, candidate_space = _inputs(tmp_path)
    candidate_space["topology_options"][0]["provenance"]["evidence_ref_ids"] = ["not-in-plan"]
    assert _run(plan, fragments, candidate_space)["status"] == "UNKNOWN_EVIDENCE_REF"


def test_explicit_donor_alternatives_deduplicate_and_limits_report_partial(tmp_path):
    plan, fragments, candidate_space = _inputs(tmp_path)
    option = candidate_space["topology_options"][0]
    option["edge_slots"][0]["allowed_donor_atom_ids"] = ["o-0", "o-1"]
    option["edge_slots"][1]["allowed_donor_atom_ids"] = ["o-1"]
    duplicate = json.loads(json.dumps(option))
    duplicate["option_id"] = "same-graph-different-label"
    candidate_space["topology_options"].append(duplicate)
    result = _run(plan, fragments, candidate_space)
    assert result["status"] == "CANDIDATES_READY"
    assert len(result["candidates"]) == 1
    assert result["rejected_candidates"][0]["reason_code"] == "DUPLICATE_GRAPH_ATOM_MAP_AND_ELECTRONIC_STATE"

    plan, fragments, candidate_space = _inputs(tmp_path / "limits")
    option = candidate_space["topology_options"][0]
    alternative = json.loads(json.dumps(option))
    alternative["option_id"] = "alternate-bridge-donor-map"
    alternative["edge_slots"][0]["allowed_donor_atom_ids"] = ["o-1"]
    alternative["edge_slots"][1]["allowed_donor_atom_ids"] = ["o-0"]
    candidate_space["topology_options"].append(alternative)
    result = _run(plan, fragments, candidate_space, limits={"max_candidates": 1})
    assert result["status"] == "PARTIAL_CANDIDATES_READY"
    assert result["generation"]["truncated"] is True
    assert any(isinstance(slot, dict) and slot.get("code") == "CANDIDATE_SPACE_TRUNCATED" for slot in result["unresolved_slots"])


def test_charge_spin_decision_provenance_and_no_parity_filter(tmp_path):
    plan, fragments, candidate_space = _inputs(tmp_path)
    candidate_space["electronic_state_options"] = [{
        "option_id": "even-charge-doublet",
        "formal_charge": 4,
        "multiplicity": 2,
        "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
    }]
    result = _run(plan, fragments, candidate_space)
    state = result["candidates"][0]["electronic_state"]
    assert state["formal_charge"] == {"value": 4, "status": "SOURCE_OR_APPROVED_INPUT"}
    assert state["multiplicity"] == {"value": 2, "status": "SOURCE_OR_APPROVED_INPUT"}

    plan, fragments, candidate_space = _inputs(tmp_path / "decision")
    plan["decision_record_refs"] = ["decision-spin"]
    _rehash_plan(plan)
    _rebind_space(plan, candidate_space)
    candidate_space["electronic_state_options"] = [{
        "option_id": "approved-charge-spin",
        "formal_charge": 4,
        "multiplicity": 1,
        "provenance": {"evidence_ref_ids": [], "decision_record_ids": ["decision-spin"]},
    }]
    result = _run(plan, fragments, candidate_space, approved_decision_records=[_decision_record()])
    assert result["status"] == "CANDIDATES_READY"
    assert result["candidates"][0]["electronic_state"]["multiplicity"]["value"] == 1


def _decision_record():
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


def test_builder_handoff_matches_pr84_schema_and_is_path_portable(tmp_path):
    plan, fragments, candidate_space = _inputs(tmp_path)
    candidate_space["electronic_state_options"] = [{
        "option_id": "source-backed-charge-spin",
        "formal_charge": 4,
        "multiplicity": 1,
        "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
    }]

    def context(seed_path):
        seed_path.write_bytes(b"synthetic geometry seed bytes")
        return {"geometry_seed": {
            "path": str(seed_path),
            "sha256": hashlib.sha256(seed_path.read_bytes()).hexdigest(),
            "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
            "seed_atom_ids_by_fragment": {
                "metal-cu": {"cu-0": "seed-cu-0"},
                "metal-sn": {"sn-0": "seed-sn-0"},
                "ligand-oxo": {"o-0": "seed-o-0", "c-0": "seed-c-0", "o-1": "seed-o-1"},
            },
        }}

    first = _run(plan, fragments, candidate_space, builder_context=context(tmp_path / "seed-a.extxyz"))
    second = _run(plan, fragments, candidate_space, builder_context=context(tmp_path / "elsewhere" / "seed-b.extxyz"))
    request = first["candidates"][0]["builder_request"]
    assert request["status"] == "READY_FOR_EXISTING_BUILDER"
    assert first["candidate_set_sha256"] == second["candidate_set_sha256"]
    args = request["arguments"]
    assert args["model_electronic_state"] == {"charge": 4, "multiplicity": 1}
    assert args["model_composition"] == {"C": 1, "Cu": 1, "O": 2, "Sn": 1}

    fixture = Path(__file__).parents[1] / "fixtures" / "contracts" / "pr84_coordination_complex_recipe.schema.json"
    builder_schema = json.loads(fixture.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(builder_schema).validate(args["coordination_recipe"])


def test_builder_remains_blocked_for_unknown_charge_spin_or_protonation(tmp_path):
    plan, fragments, candidate_space = _inputs(tmp_path)
    seed = tmp_path / "seed.extxyz"
    seed.write_bytes(b"synthetic")
    seed_context = {"geometry_seed": {
        "path": str(seed),
        "sha256": hashlib.sha256(seed.read_bytes()).hexdigest(),
        "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
        "seed_atom_ids_by_fragment": {
            "metal-cu": ["a"], "metal-sn": ["b"], "ligand-oxo": ["c", "d", "e"],
        },
    }}
    blocked = _run(plan, fragments, candidate_space, builder_context=seed_context)
    codes = {item["code"] for item in blocked["candidates"][0]["builder_request"]["unresolved_inputs"]}
    assert "FORMAL_CHARGE_UNKNOWN" in codes
    assert "MULTIPLICITY_UNKNOWN" in codes

    candidate_space["electronic_state_options"] = [{
        "option_id": "known-total-state",
        "formal_charge": 4,
        "multiplicity": 1,
        "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
    }]
    fragments[2]["builder"].pop("protonation_state_provenance")
    blocked = _run(plan, fragments, candidate_space, builder_context=seed_context)
    assert "PROTONATION_STATE_UNRESOLVED" in {
        item["code"] for item in blocked["candidates"][0]["builder_request"]["unresolved_inputs"]
    }
