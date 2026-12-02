from __future__ import annotations

import hashlib

import pytest

from pipeline_contracts.text_intake import (
    attach_semantic_intent_to_planning_input,
    build_user_request_manifest,
    validate_user_request_provenance,
)


def test_user_text_manifest_binds_exact_utf8_bytes_and_project_scope():
    prompt = "Please plan from the supplied context.\nKeep unspecified values unresolved.\n"
    manifest, raw = build_user_request_manifest(
        prompt, project_id="sample-project", submitted_by="synthetic-owner",
        submitted_at="2026-12-02T12:00:00Z",
    )
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    assert raw == prompt.encode("utf-8")
    assert manifest["source_document"]["source_type"] == "user_statement"
    assert manifest["source_document"]["sha256"] == digest
    assert manifest["user_request_provenance"]["content_sha256"] == digest
    assert manifest["user_request_provenance"]["scope"] == {
        "kind": "PROJECT", "project_id": "sample-project",
    }
    manifest["user_request_provenance"]["project_run_id"] = "project-synthetic"
    validate_user_request_provenance(
        manifest, project_id="sample-project", project_run_id="project-synthetic", raw_text=raw,
    )


def test_changed_text_or_cross_run_provenance_is_rejected():
    manifest, raw = build_user_request_manifest(
        "Keep the original statement exact.", project_id="sample-project",
    )
    manifest["user_request_provenance"]["project_run_id"] = "run-one"
    with pytest.raises(ValueError, match="different Project Run"):
        validate_user_request_provenance(
            manifest, project_id="sample-project", project_run_id="run-two", raw_text=raw,
        )
    with pytest.raises(ValueError, match="digest"):
        validate_user_request_provenance(
            manifest, project_id="sample-project", project_run_id="run-one",
            raw_text=raw + b"tampered",
        )


def test_semantic_intent_projection_maps_only_quote_backed_facts():
    refs = [{
        "evidence_id": "user-statement-synthetic",
        "source_type": "user_statement",
        "source_sha256": "a" * 64,
        "source_uri": "user-input://sha256/" + "a" * 64,
        "locator": {"kind": "record", "value": "user-request-text"},
    }]
    intent = {
        "intent_id": "semantic-intent-synthetic",
        "intent_sha256": "b" * 64,
        "source_evidence_refs": refs,
        "parameter_projection": {
            "source_facts": [{
                "field_path": "target.purpose",
                "value": "a general planning objective",
                "evidence_ids": ["user-statement-synthetic"],
            }],
        },
        "interpretations": [{
            "field_path": "target.model_family",
            "candidate_value": "CANDIDATE_FAMILY",
            "status": "CANDIDATE",
            "evidence_ids": ["user-statement-synthetic"],
        }],
        "declared_unknowns": [{
            "field_path": "model.parameters",
            "reason": "The source does not state this value.",
            "evidence_ids": ["user-statement-synthetic"],
        }],
        "unresolved_slots": [{
            "field_path": "model.required_input",
            "status": "MISSING",
            "reason": "No source value is available.",
            "evidence_ids": [],
        }],
    }
    # The helper validates the real SemanticIntent contract; patch only that validator
    # to isolate the lossless mapping boundary from unrelated schema construction.
    planning_input = {
        "schema_version": "manifest-planning-input/v1",
        "project": {"project_id": "sample-project", "project_run_id": "run-one"},
        "provenance": {"source_type": "user_statement"},
        "evidence_refs": refs,
        "model_requirements": [],
        "unresolved_or_unmapped": [],
    }
    import pipeline_contracts.scientific_planning.semantic_intent_frontend as frontend
    original = frontend.validate_semantic_intent
    frontend.validate_semantic_intent = lambda value: None
    try:
        mapped = attach_semantic_intent_to_planning_input(planning_input, intent)
    finally:
        frontend.validate_semantic_intent = original

    assert mapped["semantic_intent"] == intent
    assert mapped["model_requirements"] == [{
        "record_kind": "semantic_intent_source_fact",
        "field_path": "target.purpose",
        "value": "a general planning objective",
        "claim_status": "SOURCE_CONFIRMED",
        "evidence_ids": ["user-statement-synthetic"],
        "semantic_intent_provenance": {
            "semantic_intent_id": "semantic-intent-synthetic",
            "semantic_intent_sha256": "b" * 64,
        },
    }]
    interpretation = mapped["unresolved_or_unmapped"][0]["raw_value"]
    assert interpretation["status"] == "CANDIDATE"
    assert interpretation["value"] == "CANDIDATE_FAMILY"
    assert mapped["unresolved_or_unmapped"][1]["raw_value"]["field_path"] == "model.parameters"
    assert mapped["unresolved_or_unmapped"][2]["raw_value"]["field_path"] == "model.required_input"


def test_semantic_intent_evidence_ref_must_match_run_input():
    planning_input = {
        "evidence_refs": [{
            "evidence_id": "different-source",
            "source_type": "user_statement",
            "source_sha256": "c" * 64,
            "source_uri": "user-input://sha256/" + "c" * 64,
            "locator": {"kind": "record", "value": "user-request-text"},
        }],
        "model_requirements": [],
        "unresolved_or_unmapped": [],
    }
    intent = {
        "intent_id": "semantic-intent-synthetic",
        "intent_sha256": "b" * 64,
        "source_evidence_refs": [{
            "evidence_id": "another-source",
            "source_type": "user_statement",
            "source_sha256": "d" * 64,
            "source_uri": "user-input://sha256/" + "d" * 64,
            "locator": {"kind": "record", "value": "user-request-text"},
        }],
        "parameter_projection": {"source_facts": []},
        "interpretations": [],
        "declared_unknowns": [],
        "unresolved_slots": [],
    }
    import pipeline_contracts.scientific_planning.semantic_intent_frontend as frontend
    original = frontend.validate_semantic_intent
    frontend.validate_semantic_intent = lambda value: None
    try:
        with pytest.raises(ValueError, match="EvidenceRef"):
            attach_semantic_intent_to_planning_input(planning_input, intent)
    finally:
        frontend.validate_semantic_intent = original
