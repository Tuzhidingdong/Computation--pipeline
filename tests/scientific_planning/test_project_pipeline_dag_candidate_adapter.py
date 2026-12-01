"""Synthetic tests for the strict ModelRecipe DAG candidate handoff."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pipeline_contracts.project_pipeline import _adapt_model_recipe_dag_candidate_outputs
from pipeline_contracts.scientific_planning.bundle import canonical_sha256


RUN_ID = "SYNTHETIC_TEST_RUN"
CANDIDATE_ID = "SYNTHETIC_TEST_CANDIDATE"
ARTIFACT_ID = "SYNTHETIC_TEST_PARENT_ARTIFACT"


def _fixture(root: Path, *, data_type="structure_candidate", format_id="extxyz"):
    root.mkdir(parents=True, exist_ok=True)
    structure = root / "SYNTHETIC_TEST_candidate.extxyz"
    structure.write_bytes(b"SYNTHETIC_TEST atomic structure bytes\n")
    digest = hashlib.sha256(structure.read_bytes()).hexdigest()
    parameters = {"SYNTHETIC_TEST_parameter": 1}
    step = {
        "step_id": "SYNTHETIC_TEST-build",
        "operation_id": "SYNTHETIC_TEST_builder",
        "parameters": parameters,
    }
    provenance = {
        "step_id": step["step_id"],
        "operation_id": step["operation_id"],
        "provider_id": "SYNTHETIC_TEST_provider",
        "operation_version": "1.0.0",
        "parameters_sha256": canonical_sha256(parameters),
    }
    reports = []
    for validator_id in ("validate_candidate_geometry", "validate_candidate_topology"):
        reports.append({
            "validator_id": validator_id,
            "status": "PASS",
            "candidate_id": CANDIDATE_ID,
            "report_path": str(root / f"{validator_id}.json"),
            "report_file_sha256": "a" * 64,
            "report_id": f"SYNTHETIC_TEST-{validator_id}",
            "output_report_sha256": "b" * 64,
            "builder_request_id": "SYNTHETIC_TEST_BUILDER_REQUEST",
            "input_ids": {"source_artifact_ids": [ARTIFACT_ID]},
            "input_sha256s": {"candidate": "c" * 64},
            "output_sha256s": {"builder_structure": digest},
        })
    candidate = {
        "output_id": "SYNTHETIC_TEST_OUTPUT",
        "output_name": "candidate_structure",
        "candidate_id": CANDIDATE_ID,
        "candidate_state": "CANDIDATE",
        "data_type": data_type,
        "format_id": format_id,
        "path": str(structure),
        "sha256": digest,
        "provenance": provenance,
        "validation": {"status": "PASS", "validator_operation_id": "SYNTHETIC_TEST_readback"},
        "independent_validation_reports": reports,
    }
    recipe = {
        "schema_version": "1.1.0",
        "recipe_id": "SYNTHETIC_TEST_RECIPE",
        "model_type": "SYNTHETIC_TEST_MODEL",
        "project_run_id": RUN_ID,
        "composition": {"Cu": 2},
        "topology": {"bonds": []},
        "source_evidence_refs": [],
        "input_artifact_refs": [{
            "object_type": "DataAnalysisArtifact",
            "object_id": ARTIFACT_ID,
            "schema_version": "1.0.0",
            "sha256": "d" * 64,
        }],
        "source_artifact_refs": [],
        "construction_steps": [step],
    }
    result = {
        "status": "CANDIDATES_READY_FOR_REVIEW",
        "candidate_structures": [candidate],
        "step_receipts": [{"step_id": step["step_id"], "status": "SUCCEEDED"}],
        "step_states": {step["step_id"]: "SUCCEEDED"},
        "provenance": {"recipe_id": recipe["recipe_id"], "scientific_approval": False},
    }
    return result, recipe, digest


def test_exact_unapproved_structure_output_is_adapted_with_raw_dag_lineage(tmp_path):
    result, recipe, digest = _fixture(tmp_path / "builder-output")
    adapted = _adapt_model_recipe_dag_candidate_outputs(
        result, recipe=recipe, output_dir=tmp_path / "builder-output",
    )

    assert adapted["status"] == "STRUCTURES_BUILT"
    assert adapted["candidate_structures"][0]["structure_sha256"] == digest
    assert adapted["candidate_structures"][0]["builder_id"] == "SYNTHETIC_TEST_provider"
    assert adapted["candidate_structures"][0]["source_artifacts"] == [{
        "artifact_id": ARTIFACT_ID,
        "sha256": "d" * 64,
        "object_type": "DataAnalysisArtifact",
    }]
    assert {item["validator_id"] for item in adapted["candidate_structures"][0]["independent_validation_reports"]} == {
        "validate_candidate_geometry", "validate_candidate_topology",
    }
    assert adapted["provenance"]["dag_step_receipts"] == result["step_receipts"]
    assert adapted["provenance"]["scientific_approval"] is False


def test_review_package_json_is_never_relabelled_as_a_structure_artifact(tmp_path):
    result, recipe, _ = _fixture(
        tmp_path / "builder-output",
        data_type="review_candidate_package_collection",
        format_id="application/vnd.pipeline.review-candidate-package-collection+json",
    )
    with pytest.raises(ValueError, match="not an atomic structure_candidate"):
        _adapt_model_recipe_dag_candidate_outputs(
            result, recipe=recipe, output_dir=tmp_path / "builder-output",
        )


def test_structure_output_without_both_independent_reports_is_rejected(tmp_path):
    result, recipe, _ = _fixture(tmp_path / "builder-output")
    result["candidate_structures"][0]["independent_validation_reports"].pop()
    with pytest.raises(ValueError, match="both independent Geometry and Topology"):
        _adapt_model_recipe_dag_candidate_outputs(
            result, recipe=recipe, output_dir=tmp_path / "builder-output",
        )


def test_structure_output_with_validator_for_different_bytes_is_rejected(tmp_path):
    result, recipe, _ = _fixture(tmp_path / "builder-output")
    result["candidate_structures"][0]["independent_validation_reports"][0]["output_sha256s"]["builder_structure"] = "e" * 64
    with pytest.raises(ValueError, match="did not validate the exact structure output bytes"):
        _adapt_model_recipe_dag_candidate_outputs(
            result, recipe=recipe, output_dir=tmp_path / "builder-output",
        )


def test_structure_output_with_foreign_source_artifact_is_rejected(tmp_path):
    result, recipe, _ = _fixture(tmp_path / "builder-output")
    result["candidate_structures"][0]["independent_validation_reports"][1]["input_ids"]["source_artifact_ids"] = [
        "SYNTHETIC_TEST_FOREIGN_ARTIFACT",
    ]
    with pytest.raises(ValueError, match="different source Artifact lineage"):
        _adapt_model_recipe_dag_candidate_outputs(
            result, recipe=recipe, output_dir=tmp_path / "builder-output",
        )
