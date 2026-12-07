"""Generic synthetic-fixture regressions for independent finite-cluster validation.

No real chemistry, Project Run, Artifact or conclusion is represented here. The
fixtures use neutral placeholder elements and IDs and exercise only the
fail-closed contract of ``validate_finite_cluster_candidate``.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms
from ase.io import write

from pipeline_contracts.scientific_planning.finite_cluster_candidate_validation import (
    validate_finite_cluster_candidate,
)
from pipeline_contracts.scientific_planning.structure_validators import canonical_sha256

SOURCE_ID = "SYNTHETIC_TEST_SOURCE_ARTIFACT"
SOURCE_SHA = "a" * 64
CANDIDATE_ID = "SYNTHETIC_TEST_CANDIDATE"
RECIPE_SHA = "b" * 64
ATOM_IDS = ["atom:000001", "atom:000002"]
ELEMENT = "Ar"


def _structure(tmp_path: Path, *, with_atom_ids: bool = True) -> Path:
    atoms = Atoms(
        f"{ELEMENT}2",
        positions=[[0.0, 0.0, 0.0], [3.0, 0.0, 0.0]],
        cell=[0.0, 0.0, 0.0],
        pbc=False,
    )
    if with_atom_ids:
        atoms.set_array("atom_id", np.asarray(ATOM_IDS, dtype=str))
    path = tmp_path / "SYNTHETIC_TEST_candidate.extxyz"
    write(path, atoms, format="extxyz")
    return path


def _recipe(*, bonds: list | None = None, steps: list | None = None) -> dict:
    return {
        "model_type": "FINITE_CLUSTER",
        "recipe_id": "SYNTHETIC_TEST_RECIPE",
        "target_id": "SYNTHETIC_TEST_TARGET",
        "construction_steps": steps if steps is not None else [{
            "step_id": "SYNTHETIC_TEST_STEP",
            "operation_id": "build_finite_metal_cluster",
            "parameters": {"cluster_size": 2},
            "parameter_sources": [{"source_artifact_ids": [SOURCE_ID]}],
        }],
        "topology": {"bonds": [] if bonds is None else bonds},
        "source_evidence_refs": [{"evidence_id": "SYNTHETIC_TEST_EVIDENCE"}],
    }


def _candidate(path: Path, **overrides) -> dict:
    result = {
        "structure_path": str(path),
        "structure_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "candidate_id": CANDIDATE_ID,
        "model_recipe_sha256": RECIPE_SHA,
        "composition": {ELEMENT: 2},
        "atom_count": 2,
        "source_artifact_refs": [{"artifact_id": SOURCE_ID, "sha256": SOURCE_SHA}],
        "source_artifact_ids": [SOURCE_ID],
        "builder_id": "SYNTHETIC_TEST_BUILDER",
        "builder_version": "SYNTHETIC_TEST_1.0",
    }
    result.update(overrides)
    return result


def _refs(**overrides) -> list[dict]:
    record = {"artifact_id": SOURCE_ID, "sha256": SOURCE_SHA}
    record.update(overrides)
    return [record]


def _validate(tmp_path, recipe=None, candidate=None, refs=None, out=None):
    path = _structure(tmp_path)
    return validate_finite_cluster_candidate(
        model_recipe=recipe if recipe is not None else _recipe(),
        candidate_result=candidate if candidate is not None else _candidate(path),
        source_artifact_refs=refs if refs is not None else _refs(),
        output_dir=out if out is not None else tmp_path / "validation",
    )


def test_valid_finite_cluster_produces_two_matching_independent_pass_receipts(tmp_path):
    bundle = _validate(tmp_path)
    assert len(bundle["candidate_sha256"]) == 64
    assert bundle["candidate_definition_sha256"] == bundle["candidate_sha256"]
    assert [row["validator_id"] for row in bundle["independent_validation_reports"]] == [
        "validate_candidate_geometry", "validate_candidate_topology",
    ]
    assert all(row["status"] == "PASS" for row in bundle["independent_validation_reports"])
    assert bundle["validation_provenance"]["source_artifact_ids"] == [SOURCE_ID]
    definition = json.loads(Path(bundle["candidate_definition_path"]).read_text(encoding="utf-8"))
    assert definition["candidate_sha256"] == bundle["candidate_sha256"]
    assert definition["source_evidence_refs"] == [{"evidence_id": "SYNTHETIC_TEST_EVIDENCE"}]
    assert [row["atom_id"] for row in definition["atoms"]] == ATOM_IDS
    assert bundle["builder_request_id"] == definition["builder_request"]["request_id"]


def test_persisted_definition_bytes_reproduce_the_declared_candidate_sha(tmp_path):
    bundle = _validate(tmp_path)
    definition = json.loads(Path(bundle["candidate_definition_path"]).read_text(encoding="utf-8"))
    projected = {
        key: value for key, value in definition.items()
        if key not in {"candidate_id", "candidate_sha256", "status", "approval", "builder_request"}
    }
    assert canonical_sha256(projected) == bundle["candidate_sha256"]


def test_repeated_validation_of_identical_inputs_is_immutable_and_idempotent(tmp_path):
    first = _validate(tmp_path, out=tmp_path / "same")
    second = _validate(tmp_path, out=tmp_path / "same")
    assert second["candidate_sha256"] == first["candidate_sha256"]
    assert second["builder_request_id"] == first["builder_request_id"]


def test_different_definition_cannot_overwrite_an_immutable_candidate_definition(tmp_path):
    _validate(tmp_path, out=tmp_path / "same")
    path = _structure(tmp_path)
    other = _candidate(path, candidate_id="SYNTHETIC_TEST_OTHER_CANDIDATE")
    with pytest.raises(FileExistsError, match="refusing to overwrite a different immutable candidate definition"):
        validate_finite_cluster_candidate(
            model_recipe=_recipe(),
            candidate_result=other,
            source_artifact_refs=_refs(),
            output_dir=tmp_path / "same",
        )


def test_tampered_structure_bytes_are_rejected_by_sha256(tmp_path):
    path = _structure(tmp_path)
    registered_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="structure SHA-256 differs"):
        validate_finite_cluster_candidate(
            model_recipe=_recipe(),
            candidate_result=_candidate(path, structure_sha256=registered_sha),
            source_artifact_refs=_refs(),
            output_dir=tmp_path / "validation",
        )


def test_missing_registered_source_artifact_parent_fails_closed(tmp_path):
    path = _structure(tmp_path)
    result = _candidate(path, source_artifact_refs=[], source_artifact_ids=[])
    with pytest.raises(ValueError, match="at least one registered source Artifact parent"):
        validate_finite_cluster_candidate(
            model_recipe=_recipe(),
            candidate_result=result,
            source_artifact_refs=[],
            output_dir=tmp_path / "validation",
        )


def test_conflicting_source_sha256_fails_closed(tmp_path):
    with pytest.raises(ValueError, match="conflicting SHA-256 values"):
        _validate(tmp_path, refs=[
            {"artifact_id": SOURCE_ID, "sha256": SOURCE_SHA},
            {"artifact_id": SOURCE_ID, "sha256": "c" * 64},
        ])


def test_malformed_source_artifact_reference_fails_closed(tmp_path):
    with pytest.raises(ValueError, match="non-empty ID and verified SHA-256"):
        _validate(tmp_path, refs=[{"artifact_id": SOURCE_ID, "sha256": "not-a-digest"}])


def test_source_artifact_id_list_must_match_sha_pinned_parents(tmp_path):
    path = _structure(tmp_path)
    result = _candidate(path, source_artifact_ids=["SYNTHETIC_TEST_OTHER_SOURCE"])
    with pytest.raises(ValueError, match="source Artifact IDs differ"):
        validate_finite_cluster_candidate(
            model_recipe=_recipe(),
            candidate_result=result,
            source_artifact_refs=_refs(),
            output_dir=tmp_path / "validation",
        )


def test_composition_mismatch_fails_closed(tmp_path):
    path = _structure(tmp_path)
    with pytest.raises(ValueError, match="stoichiometry differs"):
        _validate(tmp_path, candidate=_candidate(path, composition={ELEMENT: 3}))


def test_atom_count_mismatch_fails_closed(tmp_path):
    path = _structure(tmp_path)
    with pytest.raises(ValueError, match="atom count differs"):
        _validate(tmp_path, candidate=_candidate(path, atom_count=3))


def test_missing_stable_atom_id_array_fails_closed(tmp_path):
    path = _structure(tmp_path, with_atom_ids=False)
    with pytest.raises(ValueError, match="stable atom_id array"):
        validate_finite_cluster_candidate(
            model_recipe=_recipe(),
            candidate_result=_candidate(path),
            source_artifact_refs=_refs(),
            output_dir=tmp_path / "validation",
        )


def test_non_finite_cluster_family_is_rejected(tmp_path):
    recipe = _recipe()
    recipe["model_type"] = "SYNTHETIC_UNSUPPORTED_FAMILY"
    with pytest.raises(ValueError, match="registered finite-cluster family"):
        _validate(tmp_path, recipe=recipe)


def test_planning_only_steps_do_not_ambiguously_match_the_builder_step(tmp_path):
    recipe = _recipe(steps=[
        {"step_id": "SYNTHETIC_TEST_ENUM_STEP", "operation_id": "enumerate_ase_cluster_candidates",
         "parameters": {}, "parameter_sources": []},
        {"step_id": "SYNTHETIC_TEST_STEP", "operation_id": "build_finite_metal_cluster",
         "parameters": {"cluster_size": 2},
         "parameter_sources": [{"source_artifact_ids": [SOURCE_ID]}]},
    ])
    bundle = _validate(tmp_path, recipe=recipe)
    assert bundle["candidate_sha256"]
    definition = json.loads(Path(bundle["candidate_definition_path"]).read_text(encoding="utf-8"))
    assert definition["cluster_identity"]["step_id"] == "SYNTHETIC_TEST_STEP"


def test_exactly_one_registered_builder_step_is_required(tmp_path):
    recipe = _recipe(steps=[
        {"step_id": "SYNTHETIC_TEST_STEP_1", "operation_id": "build_finite_metal_cluster",
         "parameters": {"cluster_size": 2},
         "parameter_sources": [{"source_artifact_ids": [SOURCE_ID]}]},
        {"step_id": "SYNTHETIC_TEST_STEP_2", "operation_id": "build_finite_metal_cluster",
         "parameters": {"cluster_size": 2},
         "parameter_sources": [{"source_artifact_ids": [SOURCE_ID]}]},
    ])
    with pytest.raises(ValueError, match="exactly one registered finite-cluster Builder construction step"):
        _validate(tmp_path, recipe=recipe)


def test_bare_cluster_declares_no_bonds_and_none_are_inferred(tmp_path):
    bundle = _validate(tmp_path)
    definition = json.loads(Path(bundle["candidate_definition_path"]).read_text(encoding="utf-8"))
    assert definition["internal_bonds"] == []
    topology = next(
        row for row in bundle["independent_validation_reports"]
        if row["validator_id"] == "validate_candidate_topology"
    )
    declared = next(row for row in topology["checks"] if row["check_id"] == "declared_connectivity_integrity")
    assert declared["observed"]["bond_count"] == 0
    assert declared["status"] == "PASS"


def test_bond_referencing_unknown_atom_id_fails_closed(tmp_path):
    recipe = _recipe(bonds=[{
        "atom1": ATOM_IDS[0], "atom2": "SYNTHETIC_TEST_UNKNOWN_ATOM",
    }])
    with pytest.raises(ValueError, match="unknown atom_id"):
        _validate(tmp_path, recipe=recipe)


def test_duplicate_declared_bond_fails_closed(tmp_path):
    bond = {"atom1": ATOM_IDS[0], "atom2": ATOM_IDS[1]}
    recipe = _recipe(bonds=[dict(bond), dict(bond)])
    with pytest.raises(ValueError, match="matching independent PASS receipt"):
        _validate(tmp_path, recipe=recipe)


def test_missing_construction_parameter_provenance_fails_closed(tmp_path):
    recipe = _recipe()
    recipe["construction_steps"][0]["parameter_sources"] = []
    with pytest.raises(ValueError, match="source-backed construction-parameter provenance"):
        _validate(tmp_path, recipe=recipe)
