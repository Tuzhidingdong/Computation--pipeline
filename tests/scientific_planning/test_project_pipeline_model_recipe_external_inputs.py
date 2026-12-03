"""Synthetic contract tests for Project Run scoped ModelRecipe v1.1 inputs."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pipeline_contracts.project_pipeline import _build_model_recipe_external_inputs


RUN_ID = "SYNTHETIC_TEST_PROJECT_RUN"


class _DataAnalysisAPI:
    def __init__(self, records):
        self.records = records

    def resolve_artifact_path(self, project_root, artifact_id):
        return self.records[artifact_id]


def _document_run(tmp_path: Path):
    source = tmp_path / "SYNTHETIC_TEST_source.docx"
    source.write_bytes(b"SYNTHETIC_TEST frozen document bytes\n")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest = {
        "source_document": {
            "file_name": source.name,
            "sha256": digest,
            "size_bytes": source.stat().st_size,
        }
    }
    ingest = {"source_docx": str(source), "source_sha256": digest}
    review = {"evidence_review_source_type": "document", "evidence_review_source_sha256": digest}
    return source, digest, manifest, ingest, review


def test_owner_intake_manifest_evidence_is_resolved_with_exact_toml_field_locator(tmp_path):
    source = tmp_path / "SYNTHETIC_TEST_owner_intake.toml"
    source.write_text('cluster_formula = "Cu13"\n', encoding="utf-8")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest = {
        "source_document": {
            "file_name": source.name,
            "sha256": digest,
            "size_bytes": source.stat().st_size,
        },
        "intake_source": {
            "source_type": "owner_intake",
            "file_name": source.name,
            "sha256": digest,
            "size_bytes": source.stat().st_size,
        },
    }
    ingest = {"source_intake": str(source), "source_sha256": digest}
    review = {"evidence_review_source_type": "owner_intake", "evidence_review_source_sha256": digest}
    evidence = {
        "evidence_id": "SYNTHETIC_TEST_ev_cluster_formula",
        "source_type": "owner_intake",
        "source_uri": source.name,
        "source_sha256": digest,
        "locator": {"kind": "field", "value": "systems[0].cluster_formula@line=1"},
    }
    planning_input = {
        "project": {"project_run_id": RUN_ID},
        "evidence_refs": [evidence],
    }
    recipe = {
        "schema_version": "1.1.0",
        "project_run_id": RUN_ID,
        "source_evidence_refs": [evidence],
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "construction_steps": [{
            "step_id": "SYNTHETIC_TEST-enumerate",
            "input_bindings": [{
                "source_kind": "MANIFEST_EVIDENCE",
                "source_ref": evidence["evidence_id"],
                "data_type": "source_evidence_ref",
                "expected_format_id": "application/vnd.pipeline.evidence-ref+json",
            }],
        }],
    }

    external = _build_model_recipe_external_inputs(
        recipe,
        project_run_id=RUN_ID,
        manifest=manifest,
        ingest_outputs=ingest,
        evidence_review_outputs=review,
        planning_input=planning_input,
        data_analysis_api=None,
        data_analysis_project_root=None,
    )

    record = external[evidence["evidence_id"]]
    assert record["verified"] is True
    assert record["project_run_id"] == RUN_ID
    assert record["source_type"] == "owner_intake"
    assert record["sha256"] == digest
    assert Path(record["path"]).read_bytes() == source.read_bytes()
    assert record["locator"] == {"kind": "field", "value": "systems[0].cluster_formula@line=1"}
    assert record["format_id"] == "application/vnd.pipeline.evidence-ref+json"


def test_data_analysis_artifact_input_is_reopened_and_run_scoped(tmp_path):
    source, source_sha, manifest, ingest, review = _document_run(tmp_path)
    project_root = tmp_path / "data-analysis"
    project_root.mkdir()
    artifact = project_root / "SYNTHETIC_TEST_parent.extxyz"
    artifact.write_bytes(b"SYNTHETIC_TEST parent structure\n")
    artifact_sha = hashlib.sha256(artifact.read_bytes()).hexdigest()
    object_ref = {
        "object_type": "DataAnalysisArtifact",
        "object_id": "SYNTHETIC_TEST_parent_artifact",
        "schema_version": "1.0.0",
        "sha256": artifact_sha,
    }
    recipe = {
        "schema_version": "1.1.0",
        "project_run_id": RUN_ID,
        "source_evidence_refs": [],
        "input_artifact_refs": [object_ref],
        "source_artifact_refs": [],
        "construction_steps": [{
            "step_id": "SYNTHETIC_TEST-resolve",
            "input_bindings": [{
                "source_kind": "DATA_ANALYSIS_ARTIFACT",
                "source_ref": object_ref["object_id"],
                "data_type": "registered_artifact_reference",
                "expected_format_id": "application/vnd.pipeline.data-analysis-artifact-ref+json",
                "expected_sha256": artifact_sha,
            }],
        }],
    }
    planning_input = {"project": {"project_run_id": RUN_ID}, "evidence_refs": []}
    api = _DataAnalysisAPI({object_ref["object_id"]: artifact})

    external = _build_model_recipe_external_inputs(
        recipe,
        project_run_id=RUN_ID,
        manifest=manifest,
        ingest_outputs=ingest,
        evidence_review_outputs=review,
        planning_input=planning_input,
        data_analysis_api=api,
        data_analysis_project_root=project_root,
    )

    record = external[object_ref["object_id"]]
    assert record["verified"] is True
    assert record["project_run_id"] == RUN_ID
    assert record["artifact_id"] == object_ref["object_id"]
    assert record["sha256"] == artifact_sha
    assert Path(record["path"]).read_bytes() == artifact.read_bytes()


def test_cross_run_data_analysis_artifact_is_rejected(tmp_path):
    _, _, manifest, ingest, review = _document_run(tmp_path)
    project_root = tmp_path / "data-analysis"
    project_root.mkdir()
    artifact = project_root / "SYNTHETIC_TEST_parent.extxyz"
    artifact.write_bytes(b"SYNTHETIC_TEST parent structure\n")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    object_ref = {
        "object_type": "DataAnalysisArtifact",
        "object_id": "SYNTHETIC_TEST_foreign_artifact",
        "project_run_id": "SYNTHETIC_TEST_OTHER_RUN",
        "schema_version": "1.0.0",
        "sha256": digest,
    }
    recipe = {
        "schema_version": "1.1.0",
        "project_run_id": RUN_ID,
        "source_evidence_refs": [],
        "input_artifact_refs": [object_ref],
        "source_artifact_refs": [],
        "construction_steps": [{
            "step_id": "SYNTHETIC_TEST-resolve",
            "input_bindings": [{
                "source_kind": "DATA_ANALYSIS_ARTIFACT",
                "source_ref": object_ref["object_id"],
                "data_type": "registered_artifact_reference",
                "expected_format_id": "application/vnd.pipeline.data-analysis-artifact-ref+json",
                "expected_sha256": digest,
            }],
        }],
    }
    with pytest.raises(ValueError, match="another Project Run"):
        _build_model_recipe_external_inputs(
            recipe,
            project_run_id=RUN_ID,
            manifest=manifest,
            ingest_outputs=ingest,
            evidence_review_outputs=review,
            planning_input={"project": {"project_run_id": RUN_ID}, "evidence_refs": []},
            data_analysis_api=_DataAnalysisAPI({object_ref["object_id"]: artifact}),
            data_analysis_project_root=project_root,
        )


def test_evidence_ref_from_a_different_retained_source_is_rejected(tmp_path):
    source, digest, manifest, ingest, review = _document_run(tmp_path)
    evidence = {
        "evidence_id": "SYNTHETIC_TEST_foreign_evidence",
        "source_type": "owner_intake",
        "source_uri": source.name,
        "source_sha256": digest,
        "locator": {"kind": "field", "value": "SYNTHETIC_TEST.field@line=1"},
    }
    recipe = {
        "schema_version": "1.1.0",
        "project_run_id": RUN_ID,
        "source_evidence_refs": [evidence],
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "construction_steps": [{
            "step_id": "SYNTHETIC_TEST-enumerate",
            "input_bindings": [{
                "source_kind": "MANIFEST_EVIDENCE",
                "source_ref": evidence["evidence_id"],
                "data_type": "source_evidence_ref",
                "expected_format_id": "application/vnd.pipeline.evidence-ref+json",
            }],
        }],
    }
    with pytest.raises(ValueError, match="exact retained document source"):
        _build_model_recipe_external_inputs(
            recipe,
            project_run_id=RUN_ID,
            manifest=manifest,
            ingest_outputs=ingest,
            evidence_review_outputs=review,
            planning_input={"project": {"project_run_id": RUN_ID}, "evidence_refs": [evidence]},
            data_analysis_api=None,
            data_analysis_project_root=None,
        )
