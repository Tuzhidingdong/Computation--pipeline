"""Synthetic-only regressions for the read-only Manifest Evidence Review API.

Every Manifest and DecisionRecord in this module is a SYNTHETIC_TEST fixture.
These tests do not constitute acceptance of a real CORR scientific structure.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.manifest_adapter import (
    adapt_manifest_for_scientific_planning,
)
from pipeline_contracts.scientific_planning.manifest_evidence_review import (
    build_manifest_evidence_review,
)


PROJECT_ID = "SYNTHETIC_TEST_PROJECT"
PROJECT_RUN_ID = "SYNTHETIC_TEST_RUN"
MANIFEST_SHA = "b" * 64
DOCX_SHA = "a" * 64


def _evidence(evidence_id: str, paragraph: int, text: str | None = None) -> dict:
    return {
        "evidence_id": evidence_id,
        "source": {"part": "SYNTHETIC_TEST", "paragraph": paragraph},
        "block_kind": "paragraph",
        "text": text or f"SYNTHETIC_TEST source excerpt for {evidence_id}",
    }


def _claim(field: str, value, evidence_id: str, status: str = "EXTRACTED") -> dict:
    return {
        "claim_id": f"SYNTHETIC_TEST-{field}-{evidence_id}",
        "field": field,
        "value": value,
        "status": status,
        "evidence_ids": [evidence_id],
        "source_text": f"SYNTHETIC_TEST excerpt for {field}",
    }


def _base_manifest(
    claims: list[dict] | None = None,
    *,
    extra_evidence: list[dict] | None = None,
    extra: dict | None = None,
) -> dict:
    evidence = [
        _evidence("ev-goal", 1),
        _evidence("ev-model", 2),
        _evidence("ev-smiles", 3),
        _evidence("ev-seed", 4),
        _evidence("ev-task", 5),
    ]
    evidence.extend(deepcopy(extra_evidence or []))
    manifest = {
        "schema_version": "1.0.0",
        "project": {
            "project_id": PROJECT_ID,
            "synthetic_test_fixture": "SYNTHETIC_TEST",
            "source_format": "docx",
        },
        "systems": [],
        "models": [],
        "method": {},
        "tasks": [{
            "task_id": "SYNTHETIC_TEST-task-1",
            "name": "SYNTHETIC_TEST planning task",
            "status": "CONFIRMED",
            "evidence_ids": ["ev-task"],
        }],
        "claims": claims if claims is not None else [
            _claim("research_goal", "SYNTHETIC_TEST scientific objective", "ev-goal", "CONFIRMED"),
            _claim("model_type", "MOLECULE", "ev-model", "CONFIRMED"),
            _claim("smiles", "C", "ev-smiles", "CONFIRMED"),
            _claim("random_seed", 17, "ev-seed", "CONFIRMED"),
        ],
        "evidence": evidence,
        "diagnostics": [],
        "compilation_status": "NEEDS_REVIEW",
        "source_document": {
            "file_name": "SYNTHETIC_TEST_frozen.docx",
            "size_bytes": 123,
            "sha256": DOCX_SHA,
            "parser": "SYNTHETIC_TEST parser",
        },
        "field_provenance": {},
        "profile_overlay": {
            "source_kind": "profile",
            "profile_source": "SYNTHETIC_TEST profile",
            "profile_version": "SYNTHETIC_TEST/1",
            "values": {},
        },
        "profile_field_provenance": {},
        "profile_reconciliation": [],
        "unresolved_structured_fields": [],
        "unresolved_definitions": [],
    }
    if extra:
        manifest.update(deepcopy(extra))
    return manifest


def _planning_input(
    manifest: dict,
    *,
    manifest_sha: str = MANIFEST_SHA,
    docx_sha: str = DOCX_SHA,
) -> dict:
    planning = adapt_manifest_for_scientific_planning(
        manifest,
        project_id=PROJECT_ID,
        project_run_id=PROJECT_RUN_ID,
        manifest_sha256=manifest_sha,
    )
    source_document = manifest.get("source_document", {})
    source_identity = {
        "file_name": source_document.get("file_name"),
        "sha256": source_document.get("sha256"),
    }
    planning["owner_approvals"] = [{
        "approval_id": "SYNTHETIC_TEST-source-document-owner-approval",
        "field_path": "source_document.identity",
        "selected_value": source_identity,
        "status": "OWNER_APPROVED",
        "approved_by": "SYNTHETIC_TEST project owner",
        "rationale": "SYNTHETIC_TEST: explicitly approve this exact source file identity.",
        "evidence_ids": [],
        "manifest_sha256": manifest_sha,
        "frozen_docx_sha256": source_document.get("sha256"),
    }]
    return planning


def _build(
    manifest: dict,
    planning_input: dict | None = None,
    *,
    manifest_sha: str = MANIFEST_SHA,
    docx_sha: str = DOCX_SHA,
    capability_routes: dict | None = None,
    selected_target_id: str | None = None,
    selected_target_evidence_ids: list[str] | None = None,
    target_owner_reviews: list[dict] | None = None,
) -> dict:
    planning_input = planning_input or _planning_input(
        manifest, manifest_sha=manifest_sha, docx_sha=docx_sha
    )
    return build_manifest_evidence_review(
        manifest,
        planning_input,
        expected_manifest_sha256=manifest_sha,
        expected_frozen_docx_sha256=docx_sha,
        capability_routes=capability_routes,
        selected_target_id=selected_target_id,
        selected_target_evidence_ids=selected_target_evidence_ids or [],
        target_owner_reviews=target_owner_reviews or [],
    )


def _items(package: dict, category: str) -> list[dict]:
    return [item for item in package["review_items"] if item["category"] == category]


def _decision_record(ref: dict, selected_value: str = "MOLECULE") -> dict:
    return {
        "decision_id": "SYNTHETIC_TEST-approved-model-family",
        "subject": "model_recipe.model_type",
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "status": "APPROVED_BY_USER",
        "selected_value": selected_value,
        "source_evidence_refs": [deepcopy(ref)],
        "policy_ref": None,
        "applicable_scope": f"Project Run {PROJECT_RUN_ID}",
        "candidates": [
            {
                "candidate_id": "candidate-molecule",
                "value": "MOLECULE",
                "evidence_refs": [deepcopy(ref)],
                "compatibility_status": "EVIDENCE_BACKED",
            }
        ],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": True,
        "approval_ref": {
            "object_type": "SYNTHETIC_TEST_APPROVAL",
            "object_id": "SYNTHETIC_TEST-approval-1",
            "schema_version": "1",
            "sha256": "d" * 64,
        },
        "missing_information": [],
        "minimum_questions": [],
    }


def test_source_locator_and_exact_sha_do_not_confirm_an_unconfirmed_claim():
    manifest = _base_manifest(claims=[
        _claim("method.xc_functional", "PBE", "ev-goal", "EXTRACTED"),
        _claim("research_goal", "SYNTHETIC_TEST objective", "ev-model", "CONFIRMED"),
    ])
    package = _build(manifest)

    item = next(item for item in package["review_items"] if item["field_path"] == "method.xc_functional")
    assert item["category"] == "SOURCE_BACKED_FACT"
    assert item["current_state"]["manifest_status"] == "EXTRACTED"
    assert item["resolution_status"] == "SOURCE_BACKED_UNCONFIRMED"
    assert item["evidence_ref_ids"] == ["ev-goal"]
    assert item["source_locators"] == [{
        "evidence_id": "ev-goal",
        "locator": {"kind": "paragraph", "value": "SYNTHETIC_TEST#paragraph=1"},
        "source_uri": "SYNTHETIC_TEST_frozen.docx",
    }]
    assert item["source_text_excerpts"][0]["text"].startswith("SYNTHETIC_TEST")
    assert item["blocks_evidence_review"] is True
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"


def test_frozen_docx_sha_mismatch_is_a_blocking_source_conflict():
    manifest = _base_manifest()
    package = _build(manifest, docx_sha="c" * 64)

    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert _items(package, "SOURCE_CONFLICT")
    assert package["model_recipe_planner"]["status"] == "BLOCKED"


def test_missing_source_locator_blocks_and_does_not_fabricate_a_locator():
    manifest = _base_manifest()
    target = next(item for item in manifest["evidence"] if item["evidence_id"] == "ev-model")
    target["source"] = {}
    package = _build(manifest)

    missing = _items(package, "SOURCE_EVIDENCE_MISSING")
    assert any(item["field_path"] == "evidence[1]" for item in missing)
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert all(
        locator["evidence_id"] != "ev-model"
        for item in package["review_items"]
        for locator in item["source_locators"]
    )


def test_duplicate_evidence_id_with_conflicting_locator_or_text_is_blocked():
    manifest = _base_manifest(extra_evidence=[
        _evidence("ev-model", 99, "SYNTHETIC_TEST conflicting duplicate source")
    ])
    package = _build(manifest)

    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert any(
        item["category"] == "SOURCE_CONFLICT"
        and "duplicate" in item["why_unresolved"].lower()
        for item in package["review_items"]
    )
    assert all(ref["evidence_id"] != "ev-model" for ref in package["evidence_refs"])


def test_two_source_backed_values_for_one_field_require_a_scientific_decision():
    claims = [
        _claim("research_goal", "SYNTHETIC_TEST objective", "ev-goal", "CONFIRMED"),
        _claim("model_type", "MOLECULE", "ev-model", "CONFIRMED"),
        _claim("model_type", "CRYSTAL", "ev-smiles", "CONFIRMED"),
        _claim("smiles", "C", "ev-seed", "CONFIRMED"),
    ]
    package = _build(_base_manifest(claims=claims))

    decisions = [
        item for item in _items(package, "SCIENTIFIC_DECISION_REQUIRED")
        if item["field_path"] == "model_type"
    ]
    assert decisions
    assert len(decisions[0]["source_backed_candidates"]) == 2
    proposal = next(
        item for item in package["decision_dossier_proposal_inputs"]
        if item["affected_fields"] and item["affected_fields"][0].endswith("model_type")
    )
    assert len(proposal["options"]) == 2
    assert proposal["recommended_option_id"] is None
    assert proposal["option_enumeration_status"] == "DECLARED"
    assert decisions[0]["blocks_evidence_review"] is False
    assert decisions[0]["blocks_downstream_execution"] is True
    assert package["gate"]["pending_scientific_decisions"] >= 1
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_READY"


def test_stale_approved_decision_with_wrong_source_sha_is_rejected():
    manifest = _base_manifest(claims=[
        _claim("research_goal", "SYNTHETIC_TEST objective", "ev-goal", "CONFIRMED"),
        _claim("model_type", "MOLECULE", "ev-model", "CONFIRMED"),
        _claim("model_type", "CRYSTAL", "ev-smiles", "CONFIRMED"),
        _claim("smiles", "C", "ev-seed", "CONFIRMED"),
    ])
    planning = _planning_input(manifest)
    stale_ref = deepcopy(planning["evidence_refs"][1])
    stale_ref["source_sha256"] = "c" * 64
    planning["approved_decisions"] = [_decision_record(stale_ref)]

    package = _build(manifest, planning)

    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert package["gate"]["approved_decision_record_ids"] == []
    assert package["gate"]["rejected_decisions"]
    assert any(item["category"] == "SOURCE_CONFLICT" for item in package["review_items"])


def test_current_approved_decision_record_resolves_the_existing_planner_choice():
    manifest = _base_manifest(claims=[
        _claim("research_goal", "SYNTHETIC_TEST objective", "ev-goal", "CONFIRMED"),
        _claim("model_type", "MOLECULE", "ev-model", "CONFIRMED"),
        _claim("model_type", "CRYSTAL", "ev-smiles", "CONFIRMED"),
        _claim("smiles", "C", "ev-seed", "CONFIRMED"),
        _claim("random_seed", 17, "ev-task", "CONFIRMED"),
    ])
    planning = _planning_input(manifest)
    molecule_ref = next(ref for ref in planning["evidence_refs"] if ref["evidence_id"] == "ev-model")
    planning["approved_decisions"] = [_decision_record(molecule_ref)]

    package = _build(manifest, planning)

    assert package["gate"]["approved_decision_record_ids"] == ["SYNTHETIC_TEST-approved-model-family"]
    model_type_items = [item for item in package["review_items"] if item["field_path"] == "model_type"]
    assert not any(item["category"] == "SCIENTIFIC_DECISION_REQUIRED" and item["blocks_evidence_review"] for item in model_type_items)


def test_one_model_target_does_not_hide_a_pending_scientific_decision():
    claims = [
        _claim("research_goal", "SYNTHETIC_TEST objective", "ev-goal", "CONFIRMED"),
        _claim("model_type", "MOLECULE", "ev-model", "CONFIRMED"),
        _claim("model_type", "TRANSITION_STATE_PATH", "ev-smiles", "CONFIRMED"),
        _claim("smiles", "C", "ev-seed", "CONFIRMED"),
    ]
    manifest = _base_manifest(claims=claims, extra={
        "model_targets": [{
            "target_id": "SYNTHETIC_TEST-single-target",
            "name": "SYNTHETIC_TEST single target",
            "evidence_ids": ["ev-task"],
        }],
    })

    package = _build(manifest)

    assert not any(
        item.get("code") == "TARGET_SCOPED_MODEL_RECIPE_DEFERRED"
        for item in package["model_recipe_planner"].get("implementation_gaps", [])
    )
    assert any(
        item["category"] == "SCIENTIFIC_DECISION_REQUIRED"
        and item["field_path"] == "model_type"
        for item in package["review_items"]
    )
    pending = next(
        item for item in package["review_items"]
        if item["category"] == "SCIENTIFIC_DECISION_REQUIRED"
        and item["field_path"] == "model_type"
    )
    assert pending["blocks_evidence_review"] is False
    assert pending["blocks_downstream_execution"] is True
    assert package["gate"]["pending_scientific_decisions"] >= 1
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_READY"


def test_multiple_manifest_model_targets_defer_project_recipe_but_keep_each_scope_visible():
    manifest = _base_manifest(extra={
        "model_targets": [
            {
                "target_id": "SYNTHETIC_TEST-target-cu",
                "name": "SYNTHETIC_TEST Cu target",
                "evidence_ids": ["ev-goal"],
            },
            {
                "target_id": "SYNTHETIC_TEST-target-sn",
                "name": "SYNTHETIC_TEST Sn target",
                "evidence_ids": ["ev-model"],
            },
        ],
    })

    package = _build(manifest)

    gaps = package["model_recipe_planner"]["implementation_gaps"]
    assert any(item["code"] == "TARGET_SCOPED_MODEL_RECIPE_DEFERRED" for item in gaps)
    selections = [
        item for item in package["review_items"]
        if item["field_path"].endswith(".selection")
    ]
    assert {item["field_path"] for item in selections} == {
        "model_targets.SYNTHETIC_TEST-target-cu.selection",
        "model_targets.SYNTHETIC_TEST-target-sn.selection",
    }
    assert all(item["blocks_evidence_review"] is False for item in selections)
    assert all(item["blocks_downstream_execution"] is True for item in selections)
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_READY"


def test_nested_project_system_clusters_are_target_scope_records():
    manifest = _base_manifest(extra={
        "systems": [{
            "name": "SYNTHETIC_TEST Cu/Sn catalyst system",
            "clusters": [
                {
                    "name": "SYNTHETIC_TEST Cu13 cluster",
                    "formula": "Cu13",
                    "atom_count": 13,
                    "evidence_ids": ["ev-goal"],
                },
                {
                    "name": "SYNTHETIC_TEST Sn13 cluster",
                    "formula": "Sn13",
                    "atom_count": 13,
                    "evidence_ids": ["ev-model"],
                },
            ],
        }],
    })

    package = _build(manifest)

    gaps = package["model_recipe_planner"]["implementation_gaps"]
    assert any(item["code"] == "TARGET_SCOPED_MODEL_RECIPE_DEFERRED" for item in gaps)
    selections = [
        item for item in package["review_items"]
        if item["field_path"].endswith(".selection")
    ]
    assert {item["field_path"] for item in selections} == {
        "systems[0].clusters[0].selection",
        "systems[0].clusters[1].selection",
    }
    assert all(item["blocks_evidence_review"] is False for item in selections)
    assert all(item["blocks_downstream_execution"] is True for item in selections)


def test_builder_unavailable_is_a_downstream_tool_gap_not_a_scientific_decision():
    package = _build(
        _base_manifest(),
        capability_routes={
            "MOLECULE": {
                "status": "TOOL_UNAVAILABLE",
                "reason": "SYNTHETIC_TEST Builder package is not installed.",
            }
        },
    )

    assert package["model_recipe_planner"]["status"] == "TOOL_UNAVAILABLE"
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_READY"
    tool_items = _items(package, "TOOL_UNAVAILABLE")
    assert tool_items
    assert all(item["blocks_evidence_review"] is False for item in tool_items)
    assert any(item["blocks_downstream_execution"] for item in tool_items)
    assert not any(
        item["category"] == "SCIENTIFIC_DECISION_REQUIRED"
        and "builder" in item["why_unresolved"].lower()
        for item in package["review_items"]
    )


def test_existing_wp1_owner_approvals_are_reused_not_asked_again():
    resolutions = {
        "wp1_orientation_scope": "per_catalyst",
        "wp1_fragment_spin_count_resolution": "retain_all_six",
        "wp1_selected_fragment_spin_candidates": [
            "Cu13:M2", "Cu13:M4", "Cu13:M6",
            "Cu20_support:M1", "Cu20_support:M3", "SnCu20_support:M2",
        ],
    }
    claims = [
        _claim("research_goal", "SYNTHETIC_TEST objective", "ev-goal", "CONFIRMED"),
        _claim("model_type", "MOLECULE", "ev-seed", "CONFIRMED"),
        _claim("model_type", "CRYSTAL", "ev-task", "CONFIRMED"),
        _claim("tasks.WP1.orientation_scope", "per_catalyst", "ev-model", "EXTRACTED"),
        _claim("tasks.WP1.orientation_scope", "shared_scope", "ev-smiles", "EXTRACTED"),
        _claim("tasks.WP1.fragment_spin_count_resolution", "retain_all_six", "ev-smiles", "EXTRACTED"),
    ]
    manifest = _base_manifest(claims=claims, extra={
        "confirmed_resolutions": resolutions,
        "project_decision_records": [{
            "confirmed_by": "SYNTHETIC_TEST owner",
            "rationale": "SYNTHETIC_TEST recorded baseline decision.",
            "resolutions": deepcopy(resolutions),
        }],
        "diagnostics": [
            {
                "code": "WP1_ORIENTATION_SCOPE_UNRESOLVED",
                "severity": "error",
                "field": "tasks.WP1.orientation_scope",
                "message": "SYNTHETIC_TEST diagnostic should be cleared by the matching owner record.",
                "blocks_execution": True,
            },
            {
                "code": "WP1_FRAGMENT_SPIN_COUNT_MISMATCH",
                "severity": "error",
                "field": "tasks.WP1.isolated_fragment_spin_candidate_count",
                "message": "SYNTHETIC_TEST spin-count mismatch should be cleared only by the complete matching owner resolution.",
                "candidate_ids": [
                    "Cu13:M2", "Cu13:M4", "Cu13:M6",
                    "Cu20_support:M1", "Cu20_support:M3", "SnCu20_support:M2",
                ],
                "detailed_list_count": 6,
                "summary_count": 4,
                "blocks_execution": True,
            },
        ],
    })
    package = _build(manifest)

    assert {item["field_path"] for item in package["owner_approvals"]} >= {
        "confirmed_resolutions.wp1_orientation_scope",
        "confirmed_resolutions.wp1_fragment_spin_count_resolution",
    }
    # Existing owner resolution clears only its baseline field. It does not
    # approve the independent model-family choice.
    assert any(
        item["field_path"] == "model_type"
        and item["category"] == "SCIENTIFIC_DECISION_REQUIRED"
        and item["blocks_evidence_review"] is False
        and item["blocks_downstream_execution"] is True
        for item in package["review_items"]
    )
    spin_diagnostic = [
        item for item in package["review_items"]
        if item.get("source_manifest_path") == "diagnostics[1]"
    ]
    assert len(spin_diagnostic) == 1
    assert spin_diagnostic[0]["category"] == "OWNER_CONFIRMATION_REQUIRED"
    assert spin_diagnostic[0]["current_state"]["owner_approval_status"] == "OWNER_APPROVED"
    assert spin_diagnostic[0]["blocks_evidence_review"] is False

    for field in (
        "tasks.WP1.orientation_scope",
        "tasks.WP1.fragment_spin_count_resolution",
    ):
        matching = [item for item in package["review_items"] if item["field_path"] == field]
        assert matching
        assert all(item["current_state"].get("resolution_status") == "OWNER_APPROVED" for item in matching)
        assert not any(item["blocks_evidence_review"] for item in matching)


def test_bare_confirmed_resolutions_without_owner_decision_record_do_not_count_as_approved():
    manifest = _base_manifest(extra={
        "confirmed_resolutions": {"wp1_orientation_scope": "per_catalyst"},
        "project_decision_records": [],
    })
    package = _build(manifest)

    assert any(
        item["field_path"] == "confirmed_resolutions.wp1_orientation_scope"
        and item["current_state"].get("owner_approval_status") == "PENDING"
        and item["blocks_evidence_review"]
        for item in package["review_items"]
    )


def test_unknown_manifest_fields_remain_visible_and_partial_manifests_fail_closed():
    manifest = _base_manifest(claims=[])
    manifest["future_science_extension"] = {"value": "SYNTHETIC_TEST unknown"}
    package = _build(manifest)

    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert any(
        item.get("source_manifest_path") == "future_science_extension"
        for item in package["review_items"]
    )
    assert any(item["field_path"] == "claims" for item in package["review_items"])


def test_empty_and_repeated_inputs_have_deterministic_package_hashes():
    manifest = _base_manifest()
    first = _build(manifest)
    second = _build(deepcopy(manifest))

    assert first["package_id"] == second["package_id"]
    assert first["evidence_review_package_sha256"] == second["evidence_review_package_sha256"]
    assert first["markdown_summary"] == second["markdown_summary"]
    unsigned = deepcopy(first)
    digest = unsigned.pop("evidence_review_package_sha256")
    assert digest == __import__(
        "pipeline_contracts.scientific_planning.bundle",
        fromlist=["canonical_sha256"],
    ).canonical_sha256(unsigned)


def test_invalid_identity_and_non_json_input_fail_closed_or_raise_typed_errors():
    manifest = _base_manifest()
    planning = _planning_input(manifest)
    planning["project"]["project_run_id"] = ""
    package = _build(manifest, planning)
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"

    with pytest.raises(TypeError):
        build_manifest_evidence_review(
            [],
            {},
            expected_manifest_sha256=MANIFEST_SHA,
            expected_frozen_docx_sha256=DOCX_SHA,
        )
    with pytest.raises(ValueError):
        build_manifest_evidence_review(
            manifest,
            _planning_input(manifest),
            expected_manifest_sha256="not-a-sha",
            expected_frozen_docx_sha256=DOCX_SHA,
        )


def test_missing_required_manifest_schema_fields_are_reported_as_blocking():
    manifest = _base_manifest()
    del manifest["source_document"]
    package = _build(manifest)

    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert any(
        item["category"] == "SOURCE_EVIDENCE_MISSING"
        and "source_document" in item["why_unresolved"]
        for item in package["review_items"]
    )
    assert package["model_recipe_planner"]["status"] == "BLOCKED"


def test_output_package_satisfies_its_published_json_schema():
    package = _build(_base_manifest())
    schema_path = (
        Path(__file__).resolve().parents[2]
        / "docs" / "architecture" / "schemas"
        / "manifest-evidence-review.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    errors = sorted(
        Draft202012Validator(schema).iter_errors(package),
        key=lambda error: (list(error.absolute_path), error.message),
    )
    assert not errors, [
        f"{'.'.join(str(part) for part in error.absolute_path)}: {error.message}"
        for error in errors
    ]


def test_approved_decision_with_unknown_evidence_id_is_rejected():
    manifest = _base_manifest(claims=[
        _claim("research_goal", "SYNTHETIC_TEST objective", "ev-goal", "CONFIRMED"),
        _claim("model_type", "MOLECULE", "ev-model", "CONFIRMED"),
        _claim("model_type", "CRYSTAL", "ev-smiles", "CONFIRMED"),
        _claim("smiles", "C", "ev-seed", "CONFIRMED"),
    ])
    planning = _planning_input(manifest)
    unknown_ref = deepcopy(planning["evidence_refs"][1])
    unknown_ref["evidence_id"] = "SYNTHETIC_TEST-missing-evidence"
    planning["approved_decisions"] = [_decision_record(unknown_ref)]

    package = _build(manifest, planning)

    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert package["gate"]["approved_decision_record_ids"] == []
    assert package["gate"]["rejected_decisions"]
    assert any(
        item["category"] == "SOURCE_CONFLICT"
        and "EvidenceRef" in item["why_unresolved"]
        for item in package["review_items"]
    )


def test_approved_decision_from_another_project_run_is_rejected():
    manifest = _base_manifest(claims=[
        _claim("research_goal", "SYNTHETIC_TEST objective", "ev-goal", "CONFIRMED"),
        _claim("model_type", "MOLECULE", "ev-model", "CONFIRMED"),
        _claim("model_type", "CRYSTAL", "ev-smiles", "CONFIRMED"),
        _claim("smiles", "C", "ev-seed", "CONFIRMED"),
    ])
    planning = _planning_input(manifest)
    record = _decision_record(planning["evidence_refs"][1])
    record["applicable_scope"] = "Project Run SYNTHETIC_TEST_OLD_RUN"
    planning["approved_decisions"] = [record]

    package = _build(manifest, planning)

    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert package["gate"]["approved_decision_record_ids"] == []
    assert any("different or unspecified Project Run" in item["why_unresolved"] for item in package["review_items"])


def test_explicit_top_level_goal_is_reviewed_without_a_fake_empty_claim_blocker():
    manifest = _base_manifest(claims=[])
    manifest["research_goal"] = {
        "value": "SYNTHETIC_TEST explicit top-level goal",
        "status": "CONFIRMED",
        "evidence_ids": ["ev-goal"],
    }
    package = _build(manifest)

    assert any(item["field_path"] == "research_goal" and item["category"] == "SOURCE_BACKED_FACT" for item in package["review_items"])
    assert not any(item["field_path"] == "claims" for item in package["review_items"])


def test_profile_reconciliation_conflict_is_a_blocking_source_conflict():
    manifest = _base_manifest(extra={
        "profile_reconciliation": [{
            "field": "model_type",
            "status": "conflict",
            "profile_value": "MOLECULE",
            "profile_source": "SYNTHETIC_TEST profile",
            "docx_status": "present",
            "docx_evidence_ids": ["ev-model"],
        }],
    })
    package = _build(manifest)

    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    conflicts = [
        item for item in _items(package, "SOURCE_CONFLICT")
        if item.get("source_manifest_path") == "profile_reconciliation[0]"
    ]
    assert len(conflicts) == 1


def test_source_document_identity_requires_owner_approval_separate_from_sha_validation():
    manifest = _base_manifest()
    planning = _planning_input(manifest)
    planning["owner_approvals"] = []
    package = _build(manifest, planning)

    identity = next(
        item for item in package["review_items"]
        if item["field_path"] == "source_document.identity"
    )
    assert identity["category"] == "OWNER_CONFIRMATION_REQUIRED"
    assert identity["current_state"]["owner_approval_status"] == "PENDING"
    assert identity["blocks_evidence_review"] is True
    assert "bytes and SHA are verified" in identity["why_unresolved"]


def test_declared_project_plan_version_requires_an_explicit_owner_approval():
    manifest = _base_manifest(extra={
        "project": {
            "project_id": PROJECT_ID,
            "source_format": "docx",
            "plan_version": "SYNTHETIC_TEST/v3",
        }
    })
    package = _build(manifest)

    version_item = next(
        item for item in package["review_items"]
        if item["field_path"] == "project.plan_version"
    )
    assert version_item["category"] == "OWNER_CONFIRMATION_REQUIRED"
    assert version_item["current_state"]["owner_approval_status"] == "PENDING"
    assert version_item["blocks_evidence_review"] is True


def test_generated_synthetic_package_has_valid_schema_and_canonical_hashes():
    # Build the example from the checked-in contract fixture. Do not reference a
    # sample JSON file that is not part of this branch; the package itself is
    # the object whose schema and content-addressed identity must be verified.
    example = _build(_base_manifest())
    schema_path = (
        Path(__file__).resolve().parents[2]
        / "docs" / "architecture" / "schemas"
        / "manifest-evidence-review.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    errors = list(Draft202012Validator(schema).iter_errors(example))
    assert not errors, [error.message for error in errors]

    digest = example.pop("evidence_review_package_sha256")
    assert digest == canonical_sha256(example)
    package_id = example.pop("package_id")
    assert package_id == "evidence-review-" + canonical_sha256(example)[:20]


def test_wp1_spin_count_diagnostic_stays_blocked_without_complete_owner_candidate_list():
    resolutions = {
        "wp1_orientation_scope": "per_catalyst",
        "wp1_fragment_spin_count_resolution": "retain_all_six",
        "wp1_selected_fragment_spin_candidates": [
            "Cu13:M2", "Cu13:M4", "Cu13:M6",
            "Cu20_support:M1", "Cu20_support:M3", "SnCu20_support:M2",
        ],
    }
    manifest = _base_manifest(extra={
        "confirmed_resolutions": resolutions,
        "project_decision_records": [{
            "confirmed_by": "SYNTHETIC_TEST owner",
            "rationale": "SYNTHETIC_TEST recorded baseline decision.",
            "resolutions": deepcopy(resolutions),
        }],
        "diagnostics": [{
            "code": "WP1_FRAGMENT_SPIN_COUNT_MISMATCH",
            "severity": "error",
            "field": "tasks.WP1.isolated_fragment_spin_candidate_count",
            "message": "SYNTHETIC_TEST spin count still inconsistent.",
            "candidate_ids": ["Cu13:M2", "Cu13:M4", "Cu13:M6"],
            "blocks_execution": True,
        }],
    })
    package = _build(manifest)

    diagnostic = next(
        item for item in package["review_items"]
        if item.get("source_manifest_path") == "diagnostics[0]"
    )
    assert diagnostic["category"] == "OWNER_CONFIRMATION_REQUIRED"
    assert diagnostic["current_state"]["owner_approval_status"] == "PENDING"
    assert diagnostic["blocks_evidence_review"] is True


OWNER_INTAKE_SHA = "c" * 64


def _owner_intake_manifest() -> dict:
    manifest = _base_manifest()
    manifest["project"]["source_format"] = "toml"
    manifest["source_document"].update({
        "file_name": "SYNTHETIC_TEST_owner_intake.toml",
        "sha256": OWNER_INTAKE_SHA,
        "size_bytes": 64,
    })
    manifest["intake_source"] = {
        "source_type": "owner_intake",
        "file_name": "SYNTHETIC_TEST_owner_intake.toml",
        "size_bytes": 64,
        "sha256": OWNER_INTAKE_SHA,
        "profile_sha256": "d" * 64,
    }
    return manifest


def _owner_intake_planning_input(manifest: dict) -> dict:
    planning = adapt_manifest_for_scientific_planning(
        manifest,
        project_id=PROJECT_ID,
        project_run_id=PROJECT_RUN_ID,
        manifest_sha256=MANIFEST_SHA,
    )
    identity = {
        "file_name": manifest["intake_source"]["file_name"],
        "sha256": OWNER_INTAKE_SHA,
        "source_type": "owner_intake",
    }
    planning["owner_approvals"] = [{
        "approval_id": "SYNTHETIC_TEST-owner-intake-approval",
        "field_path": "intake_source.identity",
        "selected_value": identity,
        "status": "OWNER_APPROVED",
        "approved_by": "SYNTHETIC_TEST project owner",
        "rationale": "SYNTHETIC_TEST: approve this exact TOML source identity.",
        "evidence_ids": [],
        "manifest_sha256": MANIFEST_SHA,
        "source_type": "owner_intake",
        "source_sha256": OWNER_INTAKE_SHA,
    }]
    return planning


def test_owner_intake_review_preserves_toml_source_type_and_sha_without_docx_alias():
    manifest = _owner_intake_manifest()
    planning = _owner_intake_planning_input(manifest)
    package = build_manifest_evidence_review(
        manifest,
        planning,
        expected_manifest_sha256=MANIFEST_SHA,
        expected_source_sha256=OWNER_INTAKE_SHA,
        source_type="owner_intake",
    )

    lineage = package["source_lineage"]
    assert lineage["source_type"] == "owner_intake"
    assert lineage["source_sha256"] == OWNER_INTAKE_SHA
    assert "frozen_docx_sha256" not in lineage
    assert all(ref["source_type"] == "owner_intake" for ref in package["evidence_refs"])
    assert all(ref["source_sha256"] == OWNER_INTAKE_SHA for ref in package["evidence_refs"])
    identity = next(item for item in package["review_items"] if item["field_path"] == "intake_source.identity")
    assert identity["current_state"]["owner_approval_status"] == "OWNER_APPROVED"

    schema_path = (
        Path(__file__).resolve().parents[2]
        / "docs" / "architecture" / "schemas"
        / "manifest-evidence-review.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert not list(Draft202012Validator(schema).iter_errors(package))


def test_owner_intake_review_rejects_an_evidenceref_from_another_source_type():
    manifest = _owner_intake_manifest()
    planning = _owner_intake_planning_input(manifest)
    planning["evidence_refs"][0]["source_type"] = "document"
    package = build_manifest_evidence_review(
        manifest,
        planning,
        expected_manifest_sha256=MANIFEST_SHA,
        expected_source_sha256=OWNER_INTAKE_SHA,
        source_type="owner_intake",
    )

    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert any(
        item["category"] == "SOURCE_CONFLICT"
        and item["field_path"].startswith("planning_input.evidence_refs")
        for item in package["review_items"]
    )


OWNER_INTAKE_SHA = "c" * 64
SECONDARY_DOCX_SHA = "d" * 64
SECONDARY_PDF_SHA = "e" * 64
OWNER_INTAKE_FILE = "SYNTHETIC_TEST_owner_intake.toml"


def _synthetic_data_analysis_artifact(artifact_id: str, file_name: str, sha256: str) -> dict:
    relative_path = f"data/original_received/SYNTHETIC_TEST/{file_name}"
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


def _mixed_source_owner_intake_manifest(*, mixed_sources: bool = True) -> dict:
    """A synthetic TOML-primary Manifest with optional custody-verified attachments."""
    manifest = _base_manifest(claims=[
        _claim("research_goal", "SYNTHETIC_TEST owner research goal", "ev-owner-goal", "CONFIRMED"),
    ])
    manifest["project"]["source_format"] = "toml"
    manifest["project"]["project_run_id"] = PROJECT_RUN_ID
    manifest["source_document"] = {
        "file_name": OWNER_INTAKE_FILE,
        "size_bytes": 256,
        "sha256": OWNER_INTAKE_SHA,
        "parser": "python.tomllib",
        "source_format": "toml",
    }
    manifest["intake_source"] = {
        "source_type": "owner_intake",
        "file_name": OWNER_INTAKE_FILE,
        "size_bytes": 256,
        "sha256": OWNER_INTAKE_SHA,
        "parser": "python.tomllib",
        "catalog_schema_version": "SYNTHETIC_TEST/1",
        "intake_schema_version": "SYNTHETIC_TEST/1",
    }
    manifest["evidence"] = [{
        "evidence_id": "ev-owner-goal",
        "source_id": "manifest-primary",
        "source_type": "owner_intake",
        "source_sha256": OWNER_INTAKE_SHA,
        "source_uri": OWNER_INTAKE_FILE,
        "field_path": "project.research_goal",
        "source": {
            "file": OWNER_INTAKE_FILE,
            "line": 3,
            "record": "line=3;field=project.research_goal",
        },
        "block_kind": "toml_field",
        "raw_value": "SYNTHETIC_TEST owner research goal",
        "parsed_value": "SYNTHETIC_TEST owner research goal",
    }]
    manifest["tasks"] = []
    manifest["profile_reconciliation"] = [{
        "field": "project.research_goal",
        "profile_value": "SYNTHETIC_TEST owner research goal",
        "profile_source": "SYNTHETIC_TEST profile",
        "profile_path": "project.research_goal",
        "intake_value": "SYNTHETIC_TEST owner research goal",
        "intake_evidence_ids": ["ev-owner-goal"],
        "intake_status": "explicit",
        "decision_status": "pending",
        "status": "intake_only",
    }]
    if mixed_sources:
        manifest["evidence_sources"] = [
            {
                "source_id": "secondary-frozen-plan",
                "source_type": "document",
                "sha256": SECONDARY_DOCX_SHA,
                "source_uri": "data-analysis://artifact/ART-SYNTHETIC-DOCX",
                "file_name": "SYNTHETIC_TEST_frozen_plan.docx",
                "artifact": _synthetic_data_analysis_artifact(
                    "ART-SYNTHETIC-DOCX", "SYNTHETIC_TEST_frozen_plan.docx", SECONDARY_DOCX_SHA
                ),
            },
            {
                "source_id": "secondary-literature-pdf",
                "source_type": "literature",
                "sha256": SECONDARY_PDF_SHA,
                "source_uri": "data-analysis://artifact/ART-SYNTHETIC-PDF",
                "file_name": "SYNTHETIC_TEST_literature.pdf",
                "artifact": _synthetic_data_analysis_artifact(
                    "ART-SYNTHETIC-PDF", "SYNTHETIC_TEST_literature.pdf", SECONDARY_PDF_SHA
                ),
            },
        ]
        manifest["evidence"].extend([
            {
                "evidence_id": "ev-secondary-docx",
                "source_id": "secondary-frozen-plan",
                "source_type": "document",
                "source_sha256": SECONDARY_DOCX_SHA,
                "source_uri": "data-analysis://artifact/ART-SYNTHETIC-DOCX",
                "source": {"part": "word/document.xml", "paragraph": 9},
                "block_kind": "paragraph",
                "text": "SYNTHETIC_TEST source excerpt",
            },
            {
                "evidence_id": "ev-secondary-pdf",
                "source_id": "secondary-literature-pdf",
                "source_type": "literature",
                "source_sha256": SECONDARY_PDF_SHA,
                "source_uri": "data-analysis://artifact/ART-SYNTHETIC-PDF",
                "source": {"page": 4},
                "block_kind": "pdf_page",
                "text": "SYNTHETIC_TEST source excerpt",
            },
        ])
    return manifest


def _mixed_source_owner_intake_planning_input(manifest: dict, *, run_id: str = PROJECT_RUN_ID) -> dict:
    return adapt_manifest_for_scientific_planning(
        manifest,
        project_id=PROJECT_ID,
        project_run_id=run_id,
        manifest_sha256=MANIFEST_SHA,
    )


def _build_owner_intake_review(manifest: dict, planning_input: dict | None = None) -> dict:
    planning_input = planning_input or _mixed_source_owner_intake_planning_input(manifest)
    return build_manifest_evidence_review(
        manifest,
        planning_input,
        expected_manifest_sha256=MANIFEST_SHA,
        expected_source_sha256=OWNER_INTAKE_SHA,
        source_type="owner_intake",
    )


def test_owner_intake_and_custody_verified_docx_pdf_sources_share_one_review_lineage():
    manifest = _mixed_source_owner_intake_manifest(mixed_sources=True)
    planning_input = _mixed_source_owner_intake_planning_input(manifest)
    package = _build_owner_intake_review(manifest, planning_input)

    refs = {item["evidence_id"]: item for item in package["evidence_refs"]}
    owner_ref = refs["ev-owner-goal"]
    docx_ref = refs["ev-secondary-docx"]
    pdf_ref = refs["ev-secondary-pdf"]

    assert owner_ref["source_id"] == "manifest-primary"
    assert owner_ref["source_type"] == "owner_intake"
    assert owner_ref["source_sha256"] == OWNER_INTAKE_SHA
    assert owner_ref["locator"] == {
        "kind": "field",
        "value": "project.research_goal@line=3",
    }
    assert docx_ref["source_id"] == "secondary-frozen-plan"
    assert docx_ref["source_type"] == "document"
    assert docx_ref["source_sha256"] == SECONDARY_DOCX_SHA
    assert docx_ref["source_uri"] == "data-analysis://artifact/ART-SYNTHETIC-DOCX"
    assert docx_ref["locator"]["kind"] == "paragraph"
    assert pdf_ref["source_id"] == "secondary-literature-pdf"
    assert pdf_ref["source_type"] == "literature"
    assert pdf_ref["source_sha256"] == SECONDARY_PDF_SHA
    assert pdf_ref["source_uri"] == "data-analysis://artifact/ART-SYNTHETIC-PDF"
    assert pdf_ref["locator"] == {"kind": "page", "value": "4"}

    source_registry = {
        item["source_id"]: item
        for item in package["source_lineage"]["evidence_sources"]
    }
    assert source_registry["secondary-frozen-plan"]["artifact_id"] == "ART-SYNTHETIC-DOCX"
    assert source_registry["secondary-frozen-plan"]["schema_version"] == "1.0.0"
    assert source_registry["secondary-frozen-plan"]["custody_class"] == "original_as_received"
    assert source_registry["secondary-frozen-plan"]["parse_status"] == "parsed"
    assert source_registry["secondary-frozen-plan"]["quality_status"] == "not_assessed"
    assert source_registry["secondary-frozen-plan"]["analysis_eligibility"] == "not_assessed"
    assert source_registry["secondary-frozen-plan"]["use_status"] == "undecided"
    assert source_registry["secondary-literature-pdf"]["artifact_id"] == "ART-SYNTHETIC-PDF"
    assert package["source_lineage"]["source_type"] == "owner_intake"
    assert package["source_lineage"]["source_sha256"] == OWNER_INTAKE_SHA
    assert all(
        not (
            item["field_path"] in {
                "evidence.ev-owner-goal",
                "evidence.ev-secondary-docx",
                "evidence.ev-secondary-pdf",
            }
            and item["category"] in {"SOURCE_EVIDENCE_MISSING", "SOURCE_CONFLICT"}
        )
        for item in package["review_items"]
    )


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("source_sha256", "f" * 64),
        ("source_uri", "data-analysis://artifact/ART-FOREIGN"),
        ("source_id", "manifest-primary"),
    ],
)
def test_mixed_source_evidence_ref_mutation_is_a_blocking_source_conflict(field, bad_value):
    manifest = _mixed_source_owner_intake_manifest(mixed_sources=True)
    planning_input = _mixed_source_owner_intake_planning_input(manifest)
    target = next(
        item for item in planning_input["evidence_refs"]
        if item["evidence_id"] == "ev-secondary-pdf"
    )
    target[field] = bad_value

    package = _build_owner_intake_review(manifest, planning_input)
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert any(
        item["category"] == "SOURCE_CONFLICT"
        and "ev-secondary-pdf" in item.get("evidence_ref_ids", [])
        for item in package["review_items"]
    )


def test_secondary_artifact_identity_or_custody_mutation_fails_closed():
    manifest = _mixed_source_owner_intake_manifest(mixed_sources=True)
    manifest["evidence_sources"][0]["artifact"]["artifact_id"] = "ART-FOREIGN"
    package = _build_owner_intake_review(manifest)

    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert any(
        item["category"] in {"SOURCE_CONFLICT", "SOURCE_EVIDENCE_MISSING"}
        and "ev-secondary-docx" in item.get("evidence_ref_ids", [])
        for item in package["review_items"]
    )

    manifest = _mixed_source_owner_intake_manifest(mixed_sources=True)
    manifest["evidence_sources"][0].pop("artifact")
    package = _build_owner_intake_review(manifest)
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert any(
        item["category"] in {"SOURCE_CONFLICT", "SOURCE_EVIDENCE_MISSING"}
        and "ev-secondary-docx" in item.get("evidence_ref_ids", [])
        for item in package["review_items"]
    )


def test_missing_owner_intake_field_locator_and_cross_run_manifest_fail_closed():
    manifest = _mixed_source_owner_intake_manifest(mixed_sources=False)
    manifest["evidence"][0]["source"].pop("line")
    package = _build_owner_intake_review(manifest)
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert any(
        item["category"] == "SOURCE_EVIDENCE_MISSING"
        and "ev-owner-goal" in item.get("evidence_ref_ids", [])
        for item in package["review_items"]
    )

    manifest = _mixed_source_owner_intake_manifest(mixed_sources=False)
    manifest["project"]["project_run_id"] = "SYNTHETIC_TEST_FOREIGN_RUN"
    package = _build_owner_intake_review(manifest)
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"
    assert any(
        item["category"] == "SOURCE_CONFLICT"
        and item["field_path"] == "manifest.project.project_run_id"
        for item in package["review_items"]
    )



def test_issue206_run_metadata_without_manifest_secondary_registry_is_not_promoted():
    """Read-only replay of sanitized #206 metadata; no private source bytes or coordinates.

    The #206 comment supplied the source Artifact IDs, SHA values and locators,
    but its Run Manifest had no evidence_sources registry. The references below
    must therefore remain unresolved rather than borrowing a separate Artifact
    registration into this Project Run.
    """
    manifest = _mixed_source_owner_intake_manifest(mixed_sources=False)
    manifest["evidence"].extend([
        {
            "evidence_id": "SYNTHETIC_TEST_issue206_frozen_docx",
            "source_id": "SYNTHETIC_TEST_issue206_frozen_docx_source",
            "source_type": "document",
            "source_sha256": "39b9573f7c4a0e7acb5310546b8422fdad2059cbe14b1b8174ce46c1c0386315",
            "source_uri": "data-analysis://artifact/ART-E438DC49CFF44C83",
            "source": {"paragraph": 17},
            "block_kind": "paragraph",
            "text": "SYNTHETIC_TEST: source excerpt intentionally omitted",
        },
        {
            "evidence_id": "SYNTHETIC_TEST_issue206_literature_pdf",
            "source_id": "SYNTHETIC_TEST_issue206_literature_pdf_source",
            "source_type": "literature",
            "source_sha256": "64071af2b1e46cb0705f29a53ae29768e018993b10039a119a732118e78da06e",
            "source_uri": "data-analysis://artifact/ART-3B045D7D61BA4FBB",
            "source": {"section": "3.3.1"},
            "block_kind": "pdf_page",
            "text": "SYNTHETIC_TEST: source excerpt intentionally omitted",
        },
    ])
    assert "evidence_sources" not in manifest

    planning_input = _mixed_source_owner_intake_planning_input(manifest)
    package = build_manifest_evidence_review(
        manifest,
        planning_input,
        expected_manifest_sha256=MANIFEST_SHA,
        expected_source_sha256=OWNER_INTAKE_SHA,
        source_type="owner_intake",
    )

    refs = {item["evidence_id"]: item for item in package["evidence_refs"]}
    for evidence_id in (
        "SYNTHETIC_TEST_issue206_frozen_docx",
        "SYNTHETIC_TEST_issue206_literature_pdf",
    ):
        assert evidence_id not in refs
        assert any(
            item["category"] in {"SOURCE_CONFLICT", "SOURCE_EVIDENCE_MISSING"}
            and evidence_id in item.get("evidence_ref_ids", [])
            for item in package["review_items"]
        )
    registry = {
        item["source_id"]: item
        for item in package["source_lineage"]["evidence_sources"]
    }
    assert set(registry) == {"manifest-primary"}


def test_mention_only_is_target_scoped_and_owner_review_binds_exact_payload():
    manifest = _base_manifest()
    manifest["claims"].extend([
        {
            **_claim("model_recipe.selected_fact", "SYNTHETIC_TEST target fact", "ev-goal", "mention_only"),
            "claim_id": "SYNTHETIC_TEST-target-mention",
            "target_id": "SYNTHETIC_TEST-target-selected",
        },
        {
            "claim_id": "SYNTHETIC_TEST-target-mention-without-evidence",
            "field": "model_recipe.owner_confirmed_fact",
            "value": "SYNTHETIC_TEST explicitly assigned target fact without EvidenceRef",
            "status": "mention_only",
            "evidence_ids": [],
            "source_text": "SYNTHETIC_TEST explicit target fact; no source EvidenceRef exists.",
            "target_id": "SYNTHETIC_TEST-target-selected",
        },
        {
            **_claim("literature.context", "SYNTHETIC_TEST unrelated mention", "ev-task", "mention_only"),
            "claim_id": "SYNTHETIC_TEST-unrelated-mention",
            "target_id": "SYNTHETIC_TEST-other-target",
        },
    ])
    for index in range(147):
        manifest["claims"].append({
            "claim_id": f"SYNTHETIC_TEST-unrelated-mention-{index:03d}",
            "field": f"literature.unrelated_context_{index:03d}",
            "value": f"SYNTHETIC_TEST literature mention {index:03d}",
            "status": "mention_only",
            "evidence_ids": [],
            "source_text": f"SYNTHETIC_TEST unrelated source mention {index:03d}",
            "target_id": "SYNTHETIC_TEST-other-target",
        })
    target_id = "SYNTHETIC_TEST-target-selected"
    package = _build(
        manifest,
        selected_target_id=target_id,
        selected_target_evidence_ids=["ev-goal"],
    )
    pending = next(
        item for item in package["review_items"]
        if item.get("claim_id") == "SYNTHETIC_TEST-target-mention"
    )
    unbacked = next(
        item for item in package["review_items"]
        if item.get("claim_id") == "SYNTHETIC_TEST-target-mention-without-evidence"
    )
    unrelated = next(
        item for item in package["review_items"]
        if item.get("claim_id") == "SYNTHETIC_TEST-unrelated-mention"
    )
    assert pending["category"] == "MENTION_ONLY_REQUIRES_OWNER_REVIEW"
    assert pending["blocks_evidence_review"] is True
    assert pending["blocks_downstream_execution"] is True
    assert unbacked["category"] == "MENTION_ONLY_REQUIRES_OWNER_REVIEW"
    assert unbacked["source_evidence_status"] == "NO_COMPLETE_VERIFIABLE_EVIDENCE_REFS"
    assert unbacked["evidence_ref_ids"] == []
    assert unbacked["blocks_evidence_review"] is True
    assert unbacked["blocks_downstream_execution"] is True
    assert unrelated["category"] == "MENTION_ONLY_OUT_OF_SCOPE"
    assert unrelated["blocks_evidence_review"] is False
    assert unrelated["blocks_downstream_execution"] is False
    unrelated_mentions = [
        item for item in package["review_items"]
        if item.get("category") == "MENTION_ONLY_OUT_OF_SCOPE"
    ]
    assert len(unrelated_mentions) == 148
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_BLOCKED"

    item_identity = {
        "selected_target_id": target_id,
        "claim_id": pending["claim_id"],
        "field_path": pending["field_path"],
        "raw_value": pending["raw_value"],
        "evidence_ref_ids": list(pending["evidence_ref_ids"]),
        "source_manifest_path": pending["source_manifest_path"],
    }
    item_sha = canonical_sha256(item_identity)
    unbacked_identity = {
        "selected_target_id": target_id,
        "claim_id": unbacked["claim_id"],
        "field_path": unbacked["field_path"],
        "raw_value": unbacked["raw_value"],
        "evidence_ref_ids": list(unbacked["evidence_ref_ids"]),
        "source_manifest_path": unbacked["source_manifest_path"],
    }
    unbacked_sha = canonical_sha256(unbacked_identity)
    payload = {
        "schema_version": "evidence-review-mention-only-owner-decision/v1",
        "project_id": PROJECT_ID,
        "project_run_id": PROJECT_RUN_ID,
        "target_id": target_id,
        "package_id": package["package_id"],
        "package_sha256": package["evidence_review_package_sha256"],
        "manifest_sha256": MANIFEST_SHA,
        "source_sha256": DOCX_SHA,
        "decision_key": "evidence_review.mention_only_review",
        "disposition": "APPROVE",
        "items": sorted([
            {"item_id": pending["item_id"], "review_item_sha256": item_sha},
            {"item_id": unbacked["item_id"], "review_item_sha256": unbacked_sha},
        ], key=lambda item: item["item_id"]),
        "owner_identity": "SYNTHETIC_TEST owner",
        "owner_authority": "PROJECT_OWNER",
        "authorization_ref": "SYNTHETIC_TEST exact review authorization",
        "rationale": "SYNTHETIC_TEST explicit review of the selected target fact.",
    }
    payload_sha = canonical_sha256(payload)
    authorization = {
        "authorized": True,
        "project_id": PROJECT_ID,
        "project_run_id": PROJECT_RUN_ID,
        "target_id": target_id,
        "principal": payload["owner_identity"],
        "authority": payload["owner_authority"],
        "decision_key": payload["decision_key"],
        "decision_payload_sha256": payload_sha,
        "explicit_confirmation": True,
        "authorization_id": "SYNTHETIC_TEST-authorization-id",
        "provider": "SYNTHETIC_TEST owner authorizer",
        "confirmation_method": "CLI_FLAG",
        "actor_trust": "SYNTHETIC_TEST_DECLARED_IDENTITY",
        "verified_at": "2026-12-06T00:00:00Z",
    }
    owner_review = {
        "project_run_id": PROJECT_RUN_ID,
        "review_record_id": "SYNTHETIC_TEST-review-record",
        "payload": payload,
        "decision_payload_sha256": payload_sha,
        "authorization": authorization,
    }
    approved = _build(
        manifest,
        selected_target_id=target_id,
        selected_target_evidence_ids=["ev-goal"],
        target_owner_reviews=[owner_review],
    )
    approved_item = next(
        item for item in approved["review_items"]
        if item.get("claim_id") == "SYNTHETIC_TEST-target-mention"
    )
    assert approved_item["item_id"] == pending["item_id"]
    assert approved_item["target_owner_review_status"] == "OWNER_APPROVED_FOR_TARGET"
    assert approved_item["blocks_evidence_review"] is False
    assert approved_item["blocks_downstream_execution"] is False
    approved_unbacked = next(
        item for item in approved["review_items"]
        if item.get("claim_id") == "SYNTHETIC_TEST-target-mention-without-evidence"
    )
    assert approved_unbacked["item_id"] == unbacked["item_id"]
    assert approved_unbacked["target_owner_review_status"] == "OWNER_APPROVED_FOR_TARGET"
    assert approved_unbacked["evidence_ref_ids"] == []
    assert approved_unbacked["source_evidence_status"] == "NO_COMPLETE_VERIFIABLE_EVIDENCE_REFS"
    assert approved_unbacked["blocks_evidence_review"] is False
    assert approved_unbacked["blocks_downstream_execution"] is False
    assert approved["gate"]["status"] == "EVIDENCE_REVIEW_READY"


def test_planner_decision_proposal_is_pending_downstream_not_evidence_review_blocker(monkeypatch):
    import pipeline_contracts.scientific_planning.manifest_evidence_review as module

    manifest = _base_manifest()
    planning = _planning_input(manifest)
    evidence_ref = planning["evidence_refs"][1]
    proposal = {
        "decision_record": {
            "decision_id": "SYNTHETIC_TEST-ase-vibrations-cp2k",
            "status": "PROPOSED",
            "subject": "method.ase_vibrations_cp2k",
        },
        "subject": "method.ase_vibrations_cp2k",
        "issue_id": "SYNTHETIC_TEST-ase-vibrations-cp2k",
        "question": "SYNTHETIC_TEST choose whether to enable ASE vibrations with CP2K.",
        "source_evidence_refs": [evidence_ref],
        "options": [
            {
                "option_id": "enable",
                "label": "SYNTHETIC_TEST enable",
                "value": True,
                "supporting_evidence_ids": [evidence_ref["evidence_id"]],
                "supporting_evidence_refs": [evidence_ref],
            },
            {
                "option_id": "defer",
                "label": "SYNTHETIC_TEST defer",
                "value": False,
                "challenging_evidence_ids": [evidence_ref["evidence_id"]],
                "challenging_evidence_refs": [evidence_ref],
            },
        ],
    }
    monkeypatch.setattr(
        module,
        "plan_model_recipe_from_context",
        lambda *args, **kwargs: {
            "status": "DECISION_REQUIRED",
            "model_recipe": None,
            "decision_records": [],
            "decision_proposals": [proposal],
            "evidence_gaps": [],
            "implementation_gaps": [],
            "required_capabilities": [],
            "provenance": {"planner": "SYNTHETIC_TEST"},
        },
    )
    package = _build(manifest, planning)
    item = next(
        value for value in package["review_items"]
        if value["category"] == "SCIENTIFIC_DECISION_REQUIRED"
        and value.get("dossier_proposal_issue_id") == proposal["issue_id"]
    )
    assert item["blocks_evidence_review"] is False
    assert item["blocks_downstream_execution"] is True
    assert package["gate"]["status"] == "EVIDENCE_REVIEW_READY"
    assert package["gate"]["pending_scientific_decisions"] == 1
    dossier_proposal = next(
        value for value in package["decision_dossier_proposal_inputs"]
        if value["issue_id"] == proposal["issue_id"]
    )
    assert len(dossier_proposal["options"]) == 2
