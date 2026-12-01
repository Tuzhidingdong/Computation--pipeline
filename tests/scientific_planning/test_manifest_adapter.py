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


def _compile_synthetic_owner_intake(tmp_path):
    """Compile one synthetic field so the adapter sees the real compiler contract."""
    from projects.corr_dft_v4_1.intake_compiler import compile_v41_intake

    intake_path = tmp_path / "owner_intake.toml"
    intake_path.write_text(
        'project_id = "corr_dft_v4_1"\n'
        'intake_schema_version = "1.0.0"\n'
        '\n'
        '[systems."Cu-20".cluster]\n'
        'formula = "Cu13"\n',
        encoding="utf-8",
    )
    return compile_v41_intake(intake_path).manifest


def _synthetic_data_analysis_artifact(artifact_id: str, file_name: str, sha256: str) -> dict:
    """Minimal synthetic Artifact record following Data_analysis artifact custody fields."""
    relative_path = f"data/original_received/SYNTHETIC_BATCH/{file_name}"
    return {
        "schema_version": "1.0.0",
        "artifact_id": artifact_id,
        "custody_class": "original_as_received",
        "source_class": "literature_document",
        "original_name": file_name,
        "relative_path": relative_path,
        "stored_relative_path": relative_path,
        "received_relative_path": file_name,
        "size_bytes": 4096,
        "sha256": sha256,
        "parse_status": "parsed",
        "quality_status": "not_assessed",
        "analysis_eligibility": "not_assessed",
        "use_status": "undecided",
    }


def test_compiler_owner_intake_field_locator_preserves_exact_path_line_and_sha(tmp_path):
    manifest = _compile_synthetic_owner_intake(tmp_path)
    result = adapt_manifest_for_scientific_planning(
        manifest,
        project_id="corr_dft_v4_1",
        project_run_id="synthetic-owner-intake-run",
        manifest_sha256=MANIFEST_SHA,
    )
    source_sha = manifest["intake_source"]["sha256"]
    formula_evidence = next(
        item for item in manifest["evidence"]
        if item.get("field_path") == "systems.Cu-20.cluster.formula"
    )
    owner_ref = next(
        ref for ref in result["evidence_refs"]
        if ref["evidence_id"] == formula_evidence["evidence_id"]
    )
    assert owner_ref["locator"] == {
        "kind": "field",
        "value": "systems.Cu-20.cluster.formula@line=5",
    }
    assert owner_ref["source_sha256"] == source_sha
    assert owner_ref["source_type"] == "owner_intake"
    assert owner_ref["source_uri"] == "owner_intake.toml"
    assert result["provenance"]["source_type"] == "owner_intake"
    assert result["provenance"]["source_document_sha256"] == source_sha
    assert result["provenance"]["frozen_docx_sha256"] is None
    validate_object(owner_ref, "EvidenceRef")


def test_mixed_owner_intake_and_frozen_docx_sources_keep_separate_identities(tmp_path):
    manifest = _compile_synthetic_owner_intake(tmp_path)
    docx_sha = "d" * 64
    artifact_id = "ART-SYNTHETIC-FROZEN-PLAN"
    artifact_uri = f"data-analysis://artifact/{artifact_id}"
    manifest["evidence_sources"] = [{
        "source_id": "frozen-plan-docx",
        "source_type": "document",
        "sha256": docx_sha,
        "source_uri": artifact_uri,
        "artifact": _synthetic_data_analysis_artifact(
            artifact_id, "SYNTHETIC_FROZEN_PLAN.docx", docx_sha
        ),
    }]
    manifest["evidence"].append({
        "evidence_id": "ev-frozen-plan-1",
        "source_id": "frozen-plan-docx",
        "source_type": "document",
        "source_sha256": docx_sha,
        "source_uri": artifact_uri,
        "source": {"part": "word/document.xml", "paragraph": 9},
        "block_kind": "paragraph",
    })

    result = adapt_manifest_for_scientific_planning(
        manifest,
        project_id="corr_dft_v4_1",
        project_run_id="synthetic-mixed-source-run",
        manifest_sha256=MANIFEST_SHA,
    )
    intake_sha = manifest["intake_source"]["sha256"]
    owner_ref = next(ref for ref in result["evidence_refs"] if ref["source_type"] == "owner_intake")
    docx_ref = next(ref for ref in result["evidence_refs"] if ref["evidence_id"] == "ev-frozen-plan-1")

    assert owner_ref["source_sha256"] == intake_sha
    assert owner_ref["locator"]["kind"] == "field"
    assert docx_ref["source_type"] == "document"
    assert docx_ref["source_sha256"] == docx_sha
    assert docx_ref["source_uri"] == "data-analysis://artifact/ART-SYNTHETIC-FROZEN-PLAN"
    assert docx_ref["locator"] == {
        "kind": "paragraph",
        "value": "word/document.xml#paragraph=9",
    }
    assert result["provenance"]["source_type"] == "owner_intake"
    assert result["provenance"]["source_document_sha256"] == intake_sha
    assert result["provenance"]["intake_source"]["sha256"] == intake_sha
    assert result["provenance"]["frozen_docx_sha256"] is None
    assert next(item for item in result["provenance"]["evidence_sources"] if item["source_id"] == "frozen-plan-docx")["artifact_id"] == "ART-SYNTHETIC-FROZEN-PLAN"
    frozen_source = next(
        item for item in result["provenance"]["evidence_sources"]
        if item["source_id"] == "frozen-plan-docx"
    )
    assert frozen_source["artifact_schema_version"] == "1.0.0"
    assert frozen_source["artifact_parse_status"] == "parsed"
    assert frozen_source["artifact_quality_status"] == "not_assessed"
    assert frozen_source["artifact_analysis_eligibility"] == "not_assessed"
    assert frozen_source["artifact_use_status"] == "undecided"
    assert frozen_source["custody_class"] == "original_as_received"
    assert {item["source_id"] for item in result["provenance"]["evidence_sources"]} == {
        "manifest-primary", "frozen-plan-docx",
    }
    validate_object(owner_ref, "EvidenceRef")
    validate_object(docx_ref, "EvidenceRef")


def test_invalid_owner_line_and_invalid_or_mismatched_source_sha_fail_closed(tmp_path):
    manifest = _compile_synthetic_owner_intake(tmp_path)
    formula_evidence = next(
        item for item in manifest["evidence"]
        if item.get("field_path") == "systems.Cu-20.cluster.formula"
    )
    evidence_id = formula_evidence["evidence_id"]
    formula_evidence["source"]["line"] = 0
    result = adapt_manifest_for_scientific_planning(
        manifest, project_id="corr_dft_v4_1", project_run_id="bad-line",
        manifest_sha256=MANIFEST_SHA,
    )
    assert all(ref["evidence_id"] != evidence_id for ref in result["evidence_refs"])
    assert any(
        evidence_id in item.get("evidence_ids", []) and "positive source line" in item["reason"]
        for item in result["unresolved_or_unmapped"]
    )

    manifest = _compile_synthetic_owner_intake(tmp_path)
    formula_evidence = next(
        item for item in manifest["evidence"]
        if item.get("field_path") == "systems.Cu-20.cluster.formula"
    )
    evidence_id = formula_evidence["evidence_id"]
    formula_evidence["source"].pop("line")
    result = adapt_manifest_for_scientific_planning(
        manifest, project_id="corr_dft_v4_1", project_run_id="missing-line",
        manifest_sha256=MANIFEST_SHA,
    )
    assert all(ref["evidence_id"] != evidence_id for ref in result["evidence_refs"])
    assert any(
        evidence_id in item.get("evidence_ids", []) and "positive source line" in item["reason"]
        for item in result["unresolved_or_unmapped"]
    )

    manifest = _compile_synthetic_owner_intake(tmp_path)
    formula_evidence = next(
        item for item in manifest["evidence"]
        if item.get("field_path") == "systems.Cu-20.cluster.formula"
    )
    evidence_id = formula_evidence["evidence_id"]
    formula_evidence["source_sha256"] = "not-a-sha256"
    result = adapt_manifest_for_scientific_planning(
        manifest, project_id="corr_dft_v4_1", project_run_id="bad-sha",
        manifest_sha256=MANIFEST_SHA,
    )
    assert all(ref["evidence_id"] != evidence_id for ref in result["evidence_refs"])
    assert any(
        evidence_id in item.get("evidence_ids", []) and "64-character SHA-256" in item["reason"]
        for item in result["unresolved_or_unmapped"]
    )

    manifest = _compile_synthetic_owner_intake(tmp_path)
    formula_evidence = next(
        item for item in manifest["evidence"]
        if item.get("field_path") == "systems.Cu-20.cluster.formula"
    )
    evidence_id = formula_evidence["evidence_id"]
    formula_evidence["source_sha256"] = "c" * 64
    result = adapt_manifest_for_scientific_planning(
        manifest, project_id="corr_dft_v4_1", project_run_id="mismatched-sha",
        manifest_sha256=MANIFEST_SHA,
    )
    assert all(ref["evidence_id"] != evidence_id for ref in result["evidence_refs"])
    assert any(
        evidence_id in item.get("evidence_ids", [])
        and "source_type/SHA does not match any declared, custody-verified source" in item["reason"]
        for item in result["unresolved_or_unmapped"]
    )


def test_duplicate_evidence_ids_with_conflicting_source_identity_are_unresolved(tmp_path):
    manifest = _compile_synthetic_owner_intake(tmp_path)
    docx_sha = "e" * 64
    artifact_id = "ART-SYNTHETIC-OTHER-DOCX"
    manifest["evidence_sources"] = [{
        "source_id": "other-docx",
        "source_type": "document",
        "sha256": docx_sha,
        "source_uri": f"data-analysis://artifact/{artifact_id}",
        "artifact": _synthetic_data_analysis_artifact(
            artifact_id, "SYNTHETIC_OTHER.docx", docx_sha
        ),
    }]
    original = manifest["evidence"][0]
    manifest["evidence"].append({
        "evidence_id": original["evidence_id"],
        "source_id": "other-docx",
        "source_type": "document",
        "source_sha256": docx_sha,
        "source": {"paragraph": 3},
    })
    result = adapt_manifest_for_scientific_planning(
        manifest, project_id="corr_dft_v4_1", project_run_id="duplicate-source",
        manifest_sha256=MANIFEST_SHA,
    )
    assert all(ref["evidence_id"] != original["evidence_id"] for ref in result["evidence_refs"])
    assert any("Duplicate evidence_id has conflicting source identities" in item["reason"]
               for item in result["unresolved_or_unmapped"])


def test_secondary_source_without_data_analysis_artifact_custody_record_is_unresolved(tmp_path):
    manifest = _compile_synthetic_owner_intake(tmp_path)
    docx_sha = "f" * 64
    manifest["evidence_sources"] = [{
        "source_id": "unverified-docx",
        "source_type": "document",
        "file_name": "SYNTHETIC_UNVERIFIED.docx",
        "sha256": docx_sha,
    }]
    manifest["evidence"].append({
        "evidence_id": "ev-unverified-docx",
        "source_id": "unverified-docx",
        "source_type": "document",
        "source_sha256": docx_sha,
        "source": {"paragraph": 4},
    })
    result = adapt_manifest_for_scientific_planning(
        manifest, project_id="corr_dft_v4_1", project_run_id="unverified-source",
        manifest_sha256=MANIFEST_SHA,
    )
    assert all(ref["evidence_id"] != "ev-unverified-docx" for ref in result["evidence_refs"])
    assert any("Data_analysis Artifact custody record is missing" in item["reason"]
               for item in result["unresolved_or_unmapped"])


def test_secondary_evidence_hash_and_uri_must_match_registered_artifact(tmp_path):
    manifest = _compile_synthetic_owner_intake(tmp_path)
    docx_sha = "d" * 64
    artifact_id = "ART-SYNTHETIC-FROZEN-PLAN-MISMATCH"
    artifact_uri = f"data-analysis://artifact/{artifact_id}"
    manifest["evidence_sources"] = [{
        "source_id": "frozen-plan-docx",
        "source_type": "document",
        "sha256": docx_sha,
        "source_uri": artifact_uri,
        "artifact": _synthetic_data_analysis_artifact(
            artifact_id, "SYNTHETIC_FROZEN_PLAN.docx", docx_sha
        ),
    }]
    manifest["evidence"].append({
        "evidence_id": "ev-frozen-plan-bad-sha",
        "source_id": "frozen-plan-docx",
        "source_type": "document",
        "source_sha256": "e" * 64,
        "source_uri": artifact_uri,
        "source": {"part": "word/document.xml", "paragraph": 9},
        "block_kind": "paragraph",
    })
    result = adapt_manifest_for_scientific_planning(
        manifest, project_id="corr_dft_v4_1",
        project_run_id="secondary-evidence-bad-sha",
        manifest_sha256=MANIFEST_SHA,
    )
    assert all(
        ref["evidence_id"] != "ev-frozen-plan-bad-sha"
        for ref in result["evidence_refs"]
    )
    assert any(
        "Evidence source SHA-256 does not match the custody-verified source bytes"
        in item["reason"]
        for item in result["unresolved_or_unmapped"]
    )

    manifest = _compile_synthetic_owner_intake(tmp_path)
    manifest["evidence_sources"] = [{
        "source_id": "frozen-plan-docx",
        "source_type": "document",
        "sha256": docx_sha,
        "source_uri": artifact_uri,
        "artifact": _synthetic_data_analysis_artifact(
            artifact_id, "SYNTHETIC_FROZEN_PLAN.docx", docx_sha
        ),
    }]
    manifest["evidence"].append({
        "evidence_id": "ev-frozen-plan-bad-uri",
        "source_id": "frozen-plan-docx",
        "source_type": "document",
        "source_sha256": docx_sha,
        "source_uri": "data-analysis://artifact/ART-OTHER",
        "source": {"part": "word/document.xml", "paragraph": 9},
        "block_kind": "paragraph",
    })
    result = adapt_manifest_for_scientific_planning(
        manifest, project_id="corr_dft_v4_1",
        project_run_id="secondary-evidence-bad-uri",
        manifest_sha256=MANIFEST_SHA,
    )
    assert all(
        ref["evidence_id"] != "ev-frozen-plan-bad-uri"
        for ref in result["evidence_refs"]
    )
    assert any(
        "Evidence source URI does not match its declared source identity"
        in item["reason"]
        for item in result["unresolved_or_unmapped"]
    )

    manifest = _compile_synthetic_owner_intake(tmp_path)
    manifest["evidence_sources"] = [{
        "source_id": "frozen-plan-docx",
        "source_type": "document",
        "sha256": "f" * 64,
        "source_uri": artifact_uri,
        "artifact": _synthetic_data_analysis_artifact(
            artifact_id, "SYNTHETIC_FROZEN_PLAN.docx", docx_sha
        ),
    }]
    manifest["evidence"].append({
        "evidence_id": "ev-frozen-plan-declaration-bad-sha",
        "source_id": "frozen-plan-docx",
        "source_type": "document",
        "source_sha256": docx_sha,
        "source": {"part": "word/document.xml", "paragraph": 9},
        "block_kind": "paragraph",
    })
    result = adapt_manifest_for_scientific_planning(
        manifest, project_id="corr_dft_v4_1",
        project_run_id="secondary-declaration-bad-sha",
        manifest_sha256=MANIFEST_SHA,
    )
    assert all(
        ref["evidence_id"] != "ev-frozen-plan-declaration-bad-sha"
        for ref in result["evidence_refs"]
    )
    assert any(
        "declared source SHA-256 does not match the Data_analysis Artifact SHA-256"
        in item["reason"]
        for item in result["unresolved_or_unmapped"]
    )
