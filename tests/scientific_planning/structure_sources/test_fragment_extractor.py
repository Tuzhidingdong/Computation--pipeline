from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from pipeline_contracts.scientific_planning.structure_sources.artifact_custody import VerifiedSourceArtifact
from pipeline_contracts.scientific_planning.structure_sources.fragment_extractor import (
    FRAGMENT_RECORD_SCHEMA_BLOB_SHA,
    extract_fragment_records,
)


ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "fixtures" / "source-backed" / "1XP0_ligand.sdf"
SCHEMA = ROOT / "docs" / "architecture" / "schemas" / "fragment-record.schema.json"


def _canonical_sha(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(payload).hexdigest()


def _verified(tmp_path: Path, payload: bytes, artifact_id: str, format_id: str):
    source_path = tmp_path / f"{artifact_id}.{format_id}"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    record = {
        "artifact_id": artifact_id,
        "sha256": digest,
        "size_bytes": len(payload),
        "format_id": format_id,
    }
    # Synthetic custody wrapper only: parser tests use the actual fixture bytes;
    # the production Data_analysis API is verified separately by Issue #104.
    source = VerifiedSourceArtifact(
        artifact_id=artifact_id,
        data=payload,
        sha256=digest,
        byte_size=len(payload),
        format_id=format_id,
        format_metadata={"format_id": format_id},
        source_class="published_dataset",
        source_record_id="SYNTHETIC_TEST-source-record",
        source_uri=f"fixture://{artifact_id}",
        artifact_record_schema_version="1.0.0",
        artifact_record=record,
        resolved_artifact_path=str(source_path),
        artifact_ref={
            "object_type": "DataAnalysisArtifact",
            "object_id": artifact_id,
            "schema_version": "1.0.0",
            "sha256": digest,
        },
        source_evidence_ref=None,
        source_descriptor=None,
        project_run_id=None,
        source_descriptor_sha256=None,
        project_run_sidecar_sha256=None,
        data_analysis_api={"verification": "SYNTHETIC_TEST"},
        read_back_verification={
            "verification": "SYNTHETIC_TEST",
            "verified": True,
            "artifact_id_resolved": True,
            "opened_through": "data_analysis.artifact_store.open_artifact",
            "record_identity_verified": True,
            "sha256_verified": True,
            "size_verified": True,
            "sha256": digest,
            "byte_size": len(payload),
        },
    )
    return source


def _plan(sources, *, topology=False):
    evidence = []
    for source in sources:
        evidence.append({
            "evidence_id": f"ev-{source.artifact_id}",
            "source_type": "document",
            "source_locator": f"fixture://{source.artifact_id}",
            "source_artifact_ids": [source.artifact_id],
            "source_hashes": {source.artifact_id: source.sha256},
        })
    plan = {
        "schema_version": "component_plan/1.0.0",
        "plan_id": "SYNTHETIC_TEST-component-plan",
        "plan_sha256": "",
        "status": "PLANNED_UNAPPROVED",
        "target": {"target_id": "SYNTHETIC_TEST-target"},
        "source_evidence_refs": evidence,
        "source_artifact_refs": [
            {"artifact_id": source.artifact_id, "sha256": source.sha256}
            for source in sources
        ],
        "decision_record_refs": [],
        "source_facts": (
            [{"field_path": "topology.connectivity", "evidence_ids": ["ev-topology"]}]
            if topology else []
        ),
    }
    if topology:
        plan["source_evidence_refs"].append({
            "evidence_id": "ev-topology",
            "source_type": "document",
            "source_locator": "fixture://SYNTHETIC_TEST-explicit-topology",
            "source_sha256": "a" * 64,
        })
    plan["plan_sha256"] = _canonical_sha({key: value for key, value in plan.items() if key != "plan_sha256"})
    return plan


def _req(source, *, fragment_id="ligand-sdf", atom_ids=None, rule=None, donors=()):
    evidence_id = f"ev-{source.artifact_id}"
    return {
        "artifact_id": source.artifact_id,
        "fragment_id": fragment_id,
        "role": "ligand",
        "evidence_ref_id": evidence_id,
        "source_atom_ids": atom_ids,
        "selection_rule": rule or ({"kind": "all_atoms"} if atom_ids is None else None),
        "donor_atom_ids": list(donors),
        "donor_provenance": (
            {"evidence_ref_ids": [evidence_id], "decision_record_ids": []}
            if donors else None
        ),
    }


def _cif(*, include_bonds=True, duplicate_label=False, disorder=False):
    rows = [
        ("Cu1", "Cu", "0.000", "0.000", "0.000", "1.0", "."),
        ("O1", "O", "0.100", "0.000", "0.000", "1.0", "."),
        ("C1", "C", "0.200", "0.000", "0.000", "1.0", "."),
    ]
    if disorder:
        rows.extend([
            ("O2A", "O", "0.300", "0.000", "0.000", "0.5", "2"),
            ("O2B", "O", "0.300", "0.000", "0.000", "0.5", "2"),
        ])
    if duplicate_label:
        rows.append(("O1", "O", "0.400", "0.000", "0.000", "1.0", "."))
    lines = [
        "data_source_fixture",
        "_cell_length_a 10.0",
        "_cell_length_b 11.0",
        "_cell_length_c 12.0",
        "_cell_angle_alpha 90",
        "_cell_angle_beta 90",
        "_cell_angle_gamma 90",
        "_space_group_name_H-M_alt 'P 1'",
        "_space_group_IT_number 1",
        "loop_",
        "_space_group_symop_operation_xyz",
        "'x,y,z'",
        "loop_",
        "_atom_site_label",
        "_atom_site_type_symbol",
        "_atom_site_fract_x",
        "_atom_site_fract_y",
        "_atom_site_fract_z",
        "_atom_site_occupancy",
        "_atom_site_disorder_group",
    ]
    lines.extend(" ".join(row) for row in rows)
    if include_bonds:
        lines.extend([
            "loop_",
            "_geom_bond_atom_site_label_1",
            "_geom_bond_atom_site_label_2",
            "_geom_bond_type",
            "Cu1 O1 S",
            "O1 C1 S",
        ])
    return ("\n".join(lines) + "\n").encode()


def test_real_rdkit_sdf_fixture_preserves_source_order_graph_and_deterministic_hash(tmp_path):
    pytest.importorskip("rdkit")
    payload = FIXTURE.read_bytes()
    assert len(payload) == 4703
    source = _verified(tmp_path, payload, "artifact-1xp0", "sdf")
    plan = _plan([source])
    request = _req(source)
    first = extract_fragment_records([source], [request], component_plan=plan)
    second = extract_fragment_records([source], [request], component_plan=plan)
    assert first.status == "EXTRACTED"
    record = first.fragment_records[0]
    assert len(record["atoms"]) == 34
    assert len(record["bonds"]) == 37
    assert record["atom_ids"] == [f"sdf_atom_{index:04d}" for index in range(1, 35)]
    assert record["parser"]["name"] == "RDKit Chem.MolFromMolBlock"
    assert record["source"]["sha256"] == hashlib.sha256(payload).hexdigest()
    assert first.records_sha256 == second.records_sha256
    assert record["extraction"]["fragment_graph_sha256"] == second.fragment_records[0]["extraction"]["fragment_graph_sha256"]
    assert record["builder"]["source_atom_id_to_fragment_atom_id"] == second.fragment_records[0]["builder"]["source_atom_id_to_fragment_atom_id"]
    import jsonschema
    jsonschema.validate(dict(record), json.loads(SCHEMA.read_text(encoding="utf-8")))
    assert FRAGMENT_RECORD_SCHEMA_BLOB_SHA == "cd60ea6808ea6d671a947076f885cd338ea7bde6"


def test_cif_explicit_bond_loop_preserves_labels_coordinates_cell_and_occupancy(tmp_path):
    pytest.importorskip("ase")
    source = _verified(tmp_path, _cif(), "artifact-cif", "cif")
    plan = _plan([source])
    request = {
        "artifact_id": source.artifact_id,
        "fragment_id": "ligand-cif",
        "role": "ligand",
        "evidence_ref_id": "ev-artifact-cif",
        "source_atom_ids": ["O1", "C1"],
    }
    result = extract_fragment_records([source], [request], component_plan=plan)
    assert result.status == "EXTRACTED", result.issues
    record = result.fragment_records[0]
    assert record["atom_ids"] == ["O1", "C1"]
    assert record["connectivity_status"] == "EXPLICIT"
    assert record["bonds"] == [{
        "atom1_source_atom_id": "O1",
        "atom2_source_atom_id": "C1",
        "bond_order": 1,
        "provenance": {"evidence_ref_ids": ["ev-artifact-cif"], "decision_record_ids": []},
    }]
    geometry = record["builder"]["source_geometry"]
    assert geometry["cell_matrix_angstrom"] is not None
    assert geometry["pbc"] == [True, True, True]
    assert geometry["atoms"][0]["coordinate_kind"] == "fractional"
    assert geometry["atoms"][0]["occupancy"] == 1.0


def test_cif_without_explicit_bond_graph_is_retained_but_marked_unresolved(tmp_path):
    pytest.importorskip("ase")
    source = _verified(tmp_path, _cif(include_bonds=False), "artifact-cif-no-graph", "cif")
    result = extract_fragment_records(
        [source],
        [{
            "artifact_id": source.artifact_id,
            "fragment_id": "fragment-unresolved",
            "role": "ligand",
            "evidence_ref_id": "ev-artifact-cif-no-graph",
            "source_atom_ids": ["O1", "C1"],
        }],
        component_plan=_plan([source]),
    )
    assert result.status == "PARTIAL", result.issues
    assert result.fragment_records[0]["connectivity_status"] == "UNRESOLVED"
    assert result.fragment_records[0]["bonds"] == []
    assert result.issues[0].code == "FRAGMENT_GRAPH_UNRESOLVED"


def test_cif_duplicate_atom_labels_block_extraction(tmp_path):
    pytest.importorskip("ase")
    source = _verified(tmp_path, _cif(duplicate_label=True), "artifact-cif-duplicate", "cif")
    result = extract_fragment_records(
        [source],
        [{
            "artifact_id": source.artifact_id,
            "fragment_id": "fragment-duplicate",
            "role": "ligand",
            "evidence_ref_id": "ev-artifact-cif-duplicate",
            "selection_rule": {"kind": "all_atoms"},
        }],
        component_plan=_plan([source]),
    )
    assert result.status == "BLOCKED"
    assert result.issues[0].code == "CIF_ATOM_LABEL_DUPLICATE"


def test_cif_disorder_alternatives_must_not_be_selected_together(tmp_path):
    pytest.importorskip("ase")
    source = _verified(tmp_path, _cif(disorder=True), "artifact-cif-disorder", "cif")
    result = extract_fragment_records(
        [source],
        [{
            "artifact_id": source.artifact_id,
            "fragment_id": "fragment-disorder",
            "role": "ligand",
            "evidence_ref_id": "ev-artifact-cif-disorder",
            "source_atom_ids": ["O2A", "O2B"],
        }],
        component_plan=_plan([source]),
    )
    assert result.status == "BLOCKED"
    assert result.issues[0].code == "AMBIGUOUS_ALTERNATE_SITE"


def test_unknown_evidence_ref_and_invalid_selection_scope_are_blocked(tmp_path):
    source = _verified(tmp_path, FIXTURE.read_bytes(), "artifact-evidence", "sdf")
    plan = _plan([source])
    bad_evidence = extract_fragment_records(
        [source],
        [{
            "artifact_id": source.artifact_id,
            "fragment_id": "bad-evidence",
            "role": "ligand",
            "evidence_ref_id": "not-in-plan",
            "selection_rule": {"kind": "all_atoms"},
        }],
        component_plan=plan,
    )
    assert bad_evidence.status == "BLOCKED"
    assert bad_evidence.issues[0].code == "UNKNOWN_EVIDENCE_REF"

    cif_source = _verified(tmp_path, _cif(), "artifact-bad-scope-cif", "cif")
    bad_scope = extract_fragment_records(
        [cif_source],
        [{
            "artifact_id": cif_source.artifact_id,
            "fragment_id": "invalid-cif-selection",
            "role": "ligand",
            "evidence_ref_id": "ev-artifact-bad-scope-cif",
            "source_atom_ids": ["NO_SUCH_ATOM_LABEL"],
        }],
        component_plan=_plan([cif_source]),
    )
    assert bad_scope.status == "BLOCKED"
    assert bad_scope.issues[0].code == "INVALID_SELECTION_SCOPE"


def test_wrong_sha_corrupt_bytes_and_unsupported_format_fail_closed(tmp_path):
    payload = FIXTURE.read_bytes()
    wrong = _verified(tmp_path, payload, "artifact-wrong-sha", "sdf")
    object.__setattr__(wrong, "sha256", "0" * 64)
    result = extract_fragment_records(
        [wrong], [_req(wrong)], component_plan=_plan([wrong])
    )
    assert result.status == "BLOCKED"
    assert result.issues[0].code == "SOURCE_SHA_MISMATCH"

    unverified = _verified(tmp_path, payload, "artifact-unverified-custody", "sdf")
    object.__setattr__(unverified, "read_back_verification", {"verification": "SYNTHETIC_TEST"})
    unverified_result = extract_fragment_records(
        [unverified], [_req(unverified)], component_plan=_plan([unverified])
    )
    assert unverified_result.status == "BLOCKED"
    assert unverified_result.issues[0].code == "UNVERIFIED_SOURCE_ARTIFACT"

    corrupt = _verified(tmp_path, b"truncated SDF", "artifact-corrupt", "sdf")
    corrupt_result = extract_fragment_records(
        [corrupt], [_req(corrupt)], component_plan=_plan([corrupt])
    )
    assert corrupt_result.status == "BLOCKED"
    assert corrupt_result.issues[0].code in {"SOURCE_PARSE_FAILED", "DEPENDENCY_UNAVAILABLE"}

    unknown = _verified(tmp_path, b"some bytes", "artifact-unsupported", "xyz")
    unsupported = extract_fragment_records(
        [unknown],
        [{
            "artifact_id": unknown.artifact_id,
            "fragment_id": "fragment-unsupported",
            "role": "ligand",
            "evidence_ref_id": "ev-artifact-unsupported",
            "selection_rule": {"kind": "all_atoms"},
        }],
        component_plan=_plan([unknown]),
    )
    assert unsupported.status == "BLOCKED"
    assert unsupported.issues[0].code == "UNSUPPORTED_FORMAT"


def test_artifact_path_tampering_and_missing_atom_labels_block(tmp_path):
    pytest.importorskip("ase")
    source = _verified(tmp_path, _cif(), "artifact-path-tamper", "cif")
    Path(source.resolved_artifact_path).write_bytes(b"tampered")
    tamper = extract_fragment_records(
        [source],
        [{
            "artifact_id": source.artifact_id,
            "fragment_id": "fragment-path-tamper",
            "role": "ligand",
            "evidence_ref_id": "ev-artifact-path-tamper",
            "selection_rule": {"kind": "all_atoms"},
        }],
        component_plan=_plan([source]),
    )
    assert tamper.status == "BLOCKED"
    assert tamper.issues[0].code == "SOURCE_PATH_BYTES_MISMATCH"

    missing_label_payload = _cif().replace(b"O1 O", b". O")
    missing = _verified(tmp_path, missing_label_payload, "artifact-label-missing", "cif")
    missing_result = extract_fragment_records(
        [missing],
        [{
            "artifact_id": missing.artifact_id,
            "fragment_id": "fragment-label-missing",
            "role": "ligand",
            "evidence_ref_id": "ev-artifact-label-missing",
            "selection_rule": {"kind": "all_atoms"},
        }],
        component_plan=_plan([missing]),
    )
    assert missing_result.status == "BLOCKED"
    assert missing_result.issues[0].code in {"CIF_ATOM_LABEL_MISSING", "SOURCE_PARSE_FAILED"}


def test_candidate_engine_consumes_extracted_fragment_lineage(tmp_path):
    pytest.importorskip("rdkit")
    from pipeline_contracts.scientific_planning.structure_candidates import generate_structure_candidates

    payload = FIXTURE.read_bytes()
    ligand = _verified(tmp_path, payload, "artifact-real-1xp0", "sdf")
    metal = _verified(tmp_path, b"SYNTHETIC_TEST metal source\n", "artifact-synthetic-metal", "xyz")
    plan = _plan([ligand, metal], topology=True)
    record_result = extract_fragment_records(
        [ligand],
        [{
            "artifact_id": ligand.artifact_id,
            "fragment_id": "ligand-1xp0",
            "role": "ligand",
            "evidence_ref_id": "ev-artifact-real-1xp0",
            "selection_rule": {"kind": "all_atoms"},
            "donor_atom_ids": ["sdf_atom_0014"],
            "donor_provenance": {"evidence_ref_ids": ["ev-artifact-real-1xp0"], "decision_record_ids": []},
        }],
        component_plan=plan,
    )
    assert record_result.status == "EXTRACTED"
    ligand_record = dict(record_result.fragment_records[0])
    metal_evidence = next(row for row in plan["source_evidence_refs"] if row["evidence_id"] == "ev-artifact-synthetic-metal")
    metal_record = {
        "schema_version": "fragment_record/1.0.0",
        "fragment_id": "metal-synthetic",
        "role": "metal",
        "source": {
            "artifact_id": metal.artifact_id,
            "path": metal.path,
            "sha256": metal.sha256,
            "uri": metal.source_uri,
        },
        "evidence_ref": deepcopy(metal_evidence),
        "parser": {"name": "SYNTHETIC_TEST", "version": "1.0"},
        "extraction": {"method": "SYNTHETIC_TEST", "version": "1.0"},
        "atoms": [{"source_atom_id": "cu-source-1", "element": "Cu"}],
        "atom_ids": ["cu-source-1"],
        "connectivity_status": "EXPLICIT",
        "bonds": [],
        "donor_atom_ids": [],
        "metal_anchor_atom_id": "cu-source-1",
    }
    space = {
        "schema_version": "candidate_space/1.0.0",
        "parent_component_plan_id": plan["plan_id"],
        "parent_component_plan_sha256": plan["plan_sha256"],
        "topology_options": [{
            "option_id": "SYNTHETIC_TEST-explicit-edge",
            "coordination_mode": "monodentate",
            "provenance": {"evidence_ref_ids": ["ev-topology"], "decision_record_ids": []},
            "edge_slots": [{
                "slot_id": "SYNTHETIC_TEST-slot",
                "metal_fragment_id": "metal-synthetic",
                "metal_atom_id": "cu-source-1",
                "ligand_fragment_id": "ligand-1xp0",
                "allowed_donor_atom_ids": ["sdf_atom_0014"],
            }],
        }],
    }
    candidates = generate_structure_candidates(plan, [metal_record, ligand_record], candidate_space=space)
    assert candidates["status"] in {"CANDIDATES_READY", "PARTIAL_CANDIDATES_READY"}
    atoms = candidates["candidates"][0]["atoms"]
    extracted_source_ids = {
        atom["source_atom_id"]
        for atom in atoms
        if atom["source_artifact_id"] == ligand.artifact_id
    }
    assert extracted_source_ids == set(ligand_record["atom_ids"])
    assert candidates["candidates"][0]["internal_bonds"]


def test_explicitly_missing_optional_dependency_returns_dependency_unavailable(tmp_path, monkeypatch):
    pytest.importorskip("ase")
    payload = _cif()
    source = _verified(tmp_path, payload, "artifact-cif-dependency", "cif")
    plan = _plan([source])
    import builtins
    real_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name.startswith("ase"):
            raise ImportError("SYNTHETIC_TEST dependency absent")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    result = extract_fragment_records(
        [source],
        [{
            "artifact_id": source.artifact_id,
            "fragment_id": "fragment-no-ase",
            "role": "ligand",
            "evidence_ref_id": "ev-artifact-cif-dependency",
            "selection_rule": {"kind": "all_atoms"},
        }],
        component_plan=plan,
    )
    assert result.status == "BLOCKED"
    assert result.issues[0].code == "DEPENDENCY_UNAVAILABLE"


def test_missing_optional_rdkit_returns_dependency_unavailable(tmp_path, monkeypatch):
    payload = FIXTURE.read_bytes()
    source = _verified(tmp_path, payload, "artifact-sdf-no-rdkit", "sdf")
    plan = _plan([source])
    import builtins
    real_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "rdkit" or name.startswith("rdkit."):
            raise ImportError("SYNTHETIC_TEST RDKit dependency absent")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    result = extract_fragment_records(
        [source],
        [_req(source)],
        component_plan=plan,
    )
    assert result.status == "BLOCKED"
    assert result.issues[0].code == "DEPENDENCY_UNAVAILABLE"


def test_candidate_engine_consumes_cif_extracted_fragment_lineage_without_rdkit(tmp_path):
    pytest.importorskip("ase")
    from pipeline_contracts.scientific_planning.structure_candidates import generate_structure_candidates

    source = _verified(tmp_path, _cif(), "artifact-cif-candidate", "cif")
    evidence_id = f"ev-{source.artifact_id}"
    plan = _plan([source], topology=True)
    result = extract_fragment_records(
        [source],
        [
            {
                "artifact_id": source.artifact_id,
                "fragment_id": "metal-cu-cif",
                "role": "metal",
                "evidence_ref_id": evidence_id,
                "source_atom_ids": ["Cu1"],
                "metal_anchor_atom_id": "Cu1",
                "metal_anchor_provenance": {
                    "evidence_ref_ids": [evidence_id],
                    "decision_record_ids": [],
                },
            },
            {
                "artifact_id": source.artifact_id,
                "fragment_id": "ligand-oc-cif",
                "role": "ligand",
                "evidence_ref_id": evidence_id,
                "source_atom_ids": ["O1", "C1"],
                "donor_atom_ids": ["O1"],
                "donor_provenance": {
                    "evidence_ref_ids": [evidence_id],
                    "decision_record_ids": [],
                },
            },
        ],
        component_plan=plan,
    )
    assert result.status == "EXTRACTED", result.issues
    records = [dict(row) for row in result.fragment_records]
    space = {
        "schema_version": "candidate_space/1.0.0",
        "parent_component_plan_id": plan["plan_id"],
        "parent_component_plan_sha256": plan["plan_sha256"],
        "topology_options": [{
            "option_id": "synthetic-cif-cu-o-edge",
            "coordination_mode": "monodentate",
            "provenance": {
                "evidence_ref_ids": ["ev-topology"],
                "decision_record_ids": [],
            },
            "edge_slots": [{
                "slot_id": "synthetic-cif-cu-o-slot",
                "metal_fragment_id": "metal-cu-cif",
                "metal_atom_id": "Cu1",
                "ligand_fragment_id": "ligand-oc-cif",
                "allowed_donor_atom_ids": ["O1"],
            }],
        }],
    }
    candidates = generate_structure_candidates(plan, records, candidate_space=space)
    assert candidates["status"] == "CANDIDATES_READY"
    candidate = candidates["candidates"][0]
    lineage = {
        (atom["source_artifact_id"], atom["source_atom_id"])
        for atom in candidate["atoms"]
    }
    assert lineage == {
        (source.artifact_id, "Cu1"),
        (source.artifact_id, "O1"),
        (source.artifact_id, "C1"),
    }
    assert len(candidate["internal_bonds"]) == 1
    assert len(candidate["coordination_edges"]) == 1
    assert candidate["coordination_edges"][0]["source_donor_atom_id"] == "O1"
    assert candidate["geometry"]["status"] == "NOT_GENERATED"
    assert candidate["builder_request"]["status"] == "BLOCKED"
    assert candidate["approval"]["scientific_approval"] is False
