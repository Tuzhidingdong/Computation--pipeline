"""Synthetic tests for the CP2K prepared-input Artifact custody contract."""

from __future__ import annotations

import copy
import hashlib

import pytest

from pipeline_contracts.project_pipeline import (
    _verify_cp2k_basis_potential_assets,
    _verify_cp2k_input_artifact_registration,
)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _asset_metadata(tmp_path):
    basis = tmp_path / "SYNTHETIC_TEST_BASIS"
    potential = tmp_path / "SYNTHETIC_TEST_POTENTIAL"
    basis.write_bytes(b"SYNTHETIC_TEST basis bytes\\n")
    potential.write_bytes(b"SYNTHETIC_TEST potential bytes\\n")
    return {
        "source_evidence_ids": ["SYNTHETIC_TEST-EV-BASIS", "SYNTHETIC_TEST-EV-POTENTIAL"],
        "basis_potential_file_paths": {
            "basis": str(basis),
            "potential": str(potential),
        },
        "basis_potential_file_sha256": {
            "basis": _sha(basis),
            "potential": _sha(potential),
        },
        "basis_potential_file_evidence_ids": {
            "basis": "SYNTHETIC_TEST-EV-BASIS",
            "potential": "SYNTHETIC_TEST-EV-POTENTIAL",
        },
    }


def _registration():
    input_bytes = b"SYNTHETIC_TEST generated CP2K input bytes\\n"
    input_sha = hashlib.sha256(input_bytes).hexdigest()
    provenance = {
        "project_run_id": "SYNTHETIC_TEST-RUN",
        "calculation_plan_id": "SYNTHETIC_TEST-PLAN",
        "calculation_plan_sha256": "a" * 64,
        "source_structure_artifact_id": "SYNTHETIC_TEST-STRUCTURE-ARTIFACT",
        "source_structure_sha256": "b" * 64,
        "input_sha256": input_sha,
    }
    artifact = {
        "artifact_id": "SYNTHETIC_TEST-CP2K-INPUT-ARTIFACT",
        "sha256": input_sha,
        "size_bytes": len(input_bytes),
        "format_id": "cp2k_input",
        "parent_artifact_ids": ["SYNTHETIC_TEST-STRUCTURE-ARTIFACT"],
        "derived_from_artifact_ids": ["SYNTHETIC_TEST-STRUCTURE-ARTIFACT"],
        "provenance": provenance,
    }
    return {
        "artifact_id": artifact["artifact_id"],
        "sha256": input_sha,
        "format_id": "cp2k_input",
        "artifact": artifact,
    }, input_sha, len(input_bytes)


def _verify(registration):
    _, input_sha, size = _registration()
    return _verify_cp2k_input_artifact_registration(
        registration,
        expected_sha256=input_sha,
        expected_size_bytes=size,
        project_run_id="SYNTHETIC_TEST-RUN",
        calculation_plan_id="SYNTHETIC_TEST-PLAN",
        calculation_plan_sha256="a" * 64,
        source_structure_artifact_id="SYNTHETIC_TEST-STRUCTURE-ARTIFACT",
        source_structure_sha256="b" * 64,
    )


def test_cp2k_asset_files_block_missing_source_profile_metadata():
    with pytest.raises(RuntimeError, match="source-backed DFT profile metadata is missing"):
        _verify_cp2k_basis_potential_assets(None)


def test_cp2k_asset_files_require_source_ids_and_exact_bytes(tmp_path):
    metadata = _asset_metadata(tmp_path)

    verified = _verify_cp2k_basis_potential_assets(metadata)

    assert set(verified) == {"basis", "potential"}
    assert verified["basis"]["sha256"] == metadata["basis_potential_file_sha256"]["basis"]
    assert verified["basis"]["evidence_id"] == "SYNTHETIC_TEST-EV-BASIS"
    assert verified["potential"]["evidence_id"] == "SYNTHETIC_TEST-EV-POTENTIAL"


def test_cp2k_asset_files_block_missing_paths_and_unbacked_hashes(tmp_path):
    metadata = _asset_metadata(tmp_path)
    metadata["basis_potential_file_paths"].pop("potential")

    with pytest.raises(RuntimeError, match="potential asset path is missing"):
        _verify_cp2k_basis_potential_assets(metadata)

    metadata = _asset_metadata(tmp_path)
    metadata["basis_potential_file_evidence_ids"]["basis"] = "SYNTHETIC_TEST-UNREFERENCED"

    with pytest.raises(RuntimeError, match="not in the frozen source evidence set"):
        _verify_cp2k_basis_potential_assets(metadata)


def test_cp2k_asset_files_block_changed_bytes(tmp_path):
    metadata = _asset_metadata(tmp_path)
    metadata_path = metadata["basis_potential_file_paths"]["basis"]
    with open(metadata_path, "ab") as stream:
        stream.write(b"SYNTHETIC_TEST mutation")

    with pytest.raises(RuntimeError, match="do not match the frozen SHA-256"):
        _verify_cp2k_basis_potential_assets(metadata)


def test_cp2k_registration_binds_format_size_parent_run_plan_and_source():
    registration, _, _ = _registration()

    artifact_id, artifact = _verify(registration)

    assert artifact_id == registration["artifact_id"]
    assert artifact["format_id"] == "cp2k_input"
    assert artifact["size_bytes"] == len(b"SYNTHETIC_TEST generated CP2K input bytes\\n")


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda item: item.update({"format_id": "extxyz"}), "response format_id"),
        (lambda item: item["artifact"].update({"size_bytes": 1}), "size_bytes"),
        (lambda item: item["artifact"].update({"parent_artifact_ids": []}), "sole parent"),
        (
            lambda item: item["artifact"]["provenance"].update({"project_run_id": "SYNTHETIC_TEST-OTHER-RUN"}),
            "same Run, Plan and source",
        ),
        (
            lambda item: item["artifact"]["provenance"].update({"calculation_plan_sha256": "c" * 64}),
            "same Run, Plan and source",
        ),
    ],
)
def test_cp2k_registration_blocks_identity_or_custody_mismatch(mutation, message):
    registration, _, _ = _registration()
    corrupted = copy.deepcopy(registration)
    mutation(corrupted)

    with pytest.raises(ValueError, match=message):
        _verify(corrupted)
