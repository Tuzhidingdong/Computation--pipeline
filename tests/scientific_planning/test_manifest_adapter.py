"""Synthetic-only tests for the Frozen Manifest planning adapter."""
from __future__ import annotations

import copy

import pytest

from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.scientific_planning.manifest_adapter import (
    SCHEMA_VERSION,
    adapt_manifest_for_scientific_planning,
)

SYNTHETIC_TEST = "SYNTHETIC_TEST"
MANIFEST_SHA = "a" * 64
DOCX_SHA = "b" * 64


def _synthetic_manifest() -> dict:
    """Return a generic synthetic DOCX Manifest; no real chemistry is represented."""
    return {
        "schema_version": "1.0.0",
        "project": {"project_id": "synthetic-project", "source_format": "docx"},
        "source_document": {
            "file_name": "SYNTHETIC_TEST.docx",
            "sha256": DOCX_SHA,
            "parser": "SYNTHETIC_TEST",
        },
        "evidence": [
            {
                "evidence_id": "ev-p1",
                "source": {"part": "word/document.xml", "paragraph": 2},
                "block_kind": "paragraph",
                "text": "SYNTHETIC_TEST goal",
            },
            {
                "evidence_id": "ev-t1",
                "source": {"part": "word/document.xml", "table": 1, "row": 2, "column": 3},
                "block_kind": "table_cell",
                "text": "SYNTHETIC_TEST method",
            },
            {
                "evidence_id": "ev-p2",
                "source": {"part": "word/document.xml", "paragraph": 7},
                "block_kind": "paragraph",
                "text": "SYNTHETIC_TEST constraint",
            },
        ],
        "systems": [
            {"system_id": "SYS-A", "evidence_ids": ["ev-p1"]},
            {"system_id": "SYS-B", "evidence_ids": ["ev-p2"]},
        ],
        "models": [
            {"model_id": "MODEL-A", "properties": {"composition": [{"value": "SYNTHETIC_TEST"}]},
             "evidence_ids": ["ev-p1"]},
        ],
        "method": {
            "engine": {
                "values": ["SYNTHETIC_TEST engine"],
                "evidence_ids": ["ev-t1"],
                "claims": [{
                    "field": "engine", "label": "engine", "value": "SYNTHETIC_TEST engine",
                    "status": "requires_confirmation", "claim_id": "claim-method-1",
                    "evidence_ids": ["ev-t1"], "source": {"part": "word/document.xml", "table": 1, "row": 2, "column": 3},
                }],
            }
        },
        "tasks": [
            {"work_package": "WP1", "title": "SYNTHETIC_TEST task one",
             "content_blocks": [{"text": "SYNTHETIC_TEST task", "evidence_id": "ev-p1"}],
             "evidence_ids": ["ev-p1"]},
            {"work_package": "WP2", "title": "SYNTHETIC_TEST task two",
             "content_blocks": [{"text": "SYNTHETIC_TEST task", "evidence_id": "ev-p2"}],
             "evidence_ids": ["ev-p2"]},
        ],
        "task_count_claims": [],
        "scientific_constraints": [
            {"field": "scientific_constraints", "value": "SYNTHETIC_TEST constraint",
             "status": "requires_confirmation", "evidence_ids": ["ev-p2"],
             "source": {"part": "word/document.xml", "paragraph": 7}},
        ],
        "claims": [
            {"claim_id": "claim-goal-1", "field": "research_question",
             "label": "Research question", "value": "SYNTHETIC_TEST question",
             "status": "requires_confirmation", "evidence_ids": ["ev-p1"],
             "source": {"part": "word/document.xml", "paragraph": 2}},
            {"claim_id": "claim-model-1", "field": "composition",
             "label": "Composition", "value": "SYNTHETIC_TEST composition",
             "status": "user_confirmed", "evidence_ids": ["ev-p1"],
             "context": {"system_id": "SYS-A"},
             "source": {"part": "word/document.xml", "paragraph": 2}},
            {"claim_id": "claim-unknown-1", "field": "unrecognised_custom_label",
             "label": "Custom", "value": "SYNTHETIC_TEST opaque data",
             "status": "mention_only", "evidence_ids": ["ev-p2"],
             "source": {"part": "word/document.xml", "paragraph": 7}},
        ],
        "unresolved_definitions": [
            {"field": "synthetic.pending", "value": "SYNTHETIC_TEST",
             "status": "requires_confirmation", "evidence_ids": ["ev-p2"]},
        ],
        "unresolved_structured_fields": [
            {"field": "custom", "reason": "SYNTHETIC_TEST unresolved", "evidence_ids": ["ev-p2"]},
        ],
        "diagnostics": [
            {"code": "SYNTHETIC_TEST_DIAGNOSTIC", "blocks_execution": False,
             "evidence_ids": ["ev-p2"]},
        ],
        "field_provenance": {},
        "profile_overlay": {},
        "profile_field_provenance": {},
        "profile_reconciliation": [],
        "compilation_status": "NEEDS_REVIEW",
        "synthetic_extension": {"marker": SYNTHETIC_TEST},
    }


def _adapt(manifest: dict | None = None) -> dict:
    return adapt_manifest_for_scientific_planning(
        manifest if manifest is not None else _synthetic_manifest(),
        project_id="synthetic-project",
        project_run_id="synthetic-run-001",
        manifest_sha256=MANIFEST_SHA,
    )


def test_high_level_manifest_produces_complete_input_without_model_geometry():
    result = _adapt()
    assert result["schema_version"] == SCHEMA_VERSION
    assert result["project"] == {
        "project_id": "synthetic-project",
        "project_run_id": "synthetic-run-001",
        "manifest_project_id": "synthetic-project",
    }
    assert result["provenance"]["manifest_sha256"] == MANIFEST_SHA
    assert result["provenance"]["frozen_docx_sha256"] == DOCX_SHA
    assert len(result["scientific_goals"]) == 1
    assert len(result["systems"]) == 2
    assert len(result["task_intents"]) == 2
    assert len(result["model_requirements"]) == 2  # model summary + explicit field Claim
    assert len(result["scientific_constraints"]) == 1
    assert len(result["method_requirements"]) == 1
    assert result["evidence_refs"]
    for forbidden in ("coordinates", "atom_graph", "ModelSpec", "bonds"):
        assert forbidden not in repr(result)


def test_multiple_systems_tasks_and_claim_associations_are_preserved():
    result = _adapt()
    summaries = [item for item in result["systems"] if item["record_kind"] == "system_summary"]
    assert [item["raw_value"]["system_id"] for item in summaries] == ["SYS-A", "SYS-B"]
    tasks = [item["raw_value"]["work_package"] for item in result["task_intents"]]
    assert tasks == ["WP1", "WP2"]
    model_claim = next(item for item in result["model_requirements"] if item["record_kind"] == "field_claim")
    assert model_claim["claim_id"] == "claim-model-1"
    assert model_claim["claim_status"] == "user_confirmed"
    assert model_claim["source_context"] == {"system_id": "SYS-A"}


def test_claim_status_and_evidence_lineage_are_not_promoted_or_rewritten():
    result = _adapt()
    goal = result["scientific_goals"][0]
    assert goal["claim_id"] == "claim-goal-1"
    assert goal["claim_status"] == "requires_confirmation"
    assert goal["raw_value"] == "SYNTHETIC_TEST question"
    assert goal["raw_claim"]["label"] == "Research question"
    assert goal["raw_claim"]["source"] == {"part": "word/document.xml", "paragraph": 2}
    assert goal["evidence_ids"] == ["ev-p1"]
    assert goal["docx_locators"] == [{
        "evidence_id": "ev-p1",
        "locator": {"kind": "paragraph", "value": "word/document.xml#paragraph=2"},
    }]
    table_ref = next(ref for ref in result["evidence_refs"] if ref["evidence_id"] == "ev-t1")
    assert table_ref["locator"] == {
        "kind": "table",
        "value": "word/document.xml#table=1;row=2;column=3",
    }
    for ref in result["evidence_refs"]:
        validate_object(ref, "EvidenceRef")


def test_unknown_fields_and_unresolved_claims_are_retained_with_reasons():
    result = _adapt()
    unknown = next(item for item in result["unresolved_or_unmapped"]
                   if item["source_manifest_path"] == "claims[2]")
    assert unknown["raw_value"]["value"] == "SYNTHETIC_TEST opaque data"
    assert "no explicit" in unknown["reason"]
    extension = next(item for item in result["unresolved_or_unmapped"]
                     if item["source_manifest_path"] == "synthetic_extension")
    assert extension["raw_value"] == {"marker": SYNTHETIC_TEST}
    assert any(item["source_manifest_path"] == "unresolved_definitions[0]"
               for item in result["unresolved_or_unmapped"])


def test_missing_sha_or_locator_never_creates_a_fabricated_evidence_ref():
    manifest = copy.deepcopy(_synthetic_manifest())
    manifest["source_document"].pop("sha256")
    result = _adapt(manifest)
    assert result["provenance"]["frozen_docx_sha256"] is None
    assert result["evidence_refs"] == []
    assert any("Frozen DOCX SHA-256" in item["reason"]
               for item in result["unresolved_or_unmapped"])

    manifest = copy.deepcopy(_synthetic_manifest())
    manifest["evidence"][0]["source"] = {"part": "word/document.xml"}
    result = _adapt(manifest)
    assert all(ref["evidence_id"] != "ev-p1" for ref in result["evidence_refs"])
    assert any("No verifiable DOCX" in item["reason"]
               for item in result["unresolved_or_unmapped"])


def test_invalid_identity_and_digest_fail_closed():
    manifest = _synthetic_manifest()
    with pytest.raises(ValueError, match="does not match"):
        adapt_manifest_for_scientific_planning(
            manifest, project_id="other-project", project_run_id="run",
            manifest_sha256=MANIFEST_SHA,
        )
    with pytest.raises(ValueError, match="SHA-256"):
        adapt_manifest_for_scientific_planning(
            manifest, project_id="synthetic-project", project_run_id="run",
            manifest_sha256="not-a-digest",
        )

def test_official_run_identity_metadata_is_not_treated_as_scientific_intent(tmp_path):
    manifest = _compile_synthetic_owner_intake(tmp_path)
    manifest["manifest_id"] = "MAN-0123456789ABCDEF"
    manifest["project_run_id"] = "project-0123456789abcdef"

    result = adapt_manifest_for_scientific_planning(
        manifest, project_id="corr_dft_v4_1",
        project_run_id="project-0123456789abcdef",
        manifest_sha256=MANIFEST_SHA,
    )
    assert not any(
        item.get("source_manifest_path") in {"manifest_id", "project_run_id"}
        for item in result["unresolved_or_unmapped"]
    )

    with pytest.raises(ValueError, match="project_run_id does not match"):
        adapt_manifest_for_scientific_planning(
            manifest, project_id="corr_dft_v4_1",
            project_run_id="project-fedcba9876543210",
            manifest_sha256=MANIFEST_SHA,
        )
