"""Synthetic integration regressions for Manifest Evidence Review in ProjectLifecycle."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from pipeline_contracts.project_pipeline import ProjectPipeline, _write_json


PROJECT_ID = "SYNTHETIC_TEST_EVIDENCE_REVIEW_PROJECT"


def _manifest(docx_bytes: bytes, *, target: str | None = None) -> dict:
    docx_sha = hashlib.sha256(docx_bytes).hexdigest()
    evidence = [
        {
            "evidence_id": "ev-goal",
            "source": {"part": "SYNTHETIC_TEST", "paragraph": 1},
            "block_kind": "paragraph",
            "text": "SYNTHETIC_TEST research objective",
        },
        {
            "evidence_id": "ev-model",
            "source": {"part": "SYNTHETIC_TEST", "paragraph": 2},
            "block_kind": "paragraph",
            "text": "SYNTHETIC_TEST model type",
        },
        {
            "evidence_id": "ev-smiles",
            "source": {"part": "SYNTHETIC_TEST", "paragraph": 3},
            "block_kind": "paragraph",
            "text": "SYNTHETIC_TEST molecular identity",
        },
        {
            "evidence_id": "ev-seed",
            "source": {"part": "SYNTHETIC_TEST", "paragraph": 4},
            "block_kind": "paragraph",
            "text": "SYNTHETIC_TEST deterministic seed",
        },
        {
            "evidence_id": "ev-task",
            "source": {"part": "SYNTHETIC_TEST", "paragraph": 5},
            "block_kind": "paragraph",
            "text": "SYNTHETIC_TEST task",
        },
    ]
    claims = [
        {
            "claim_id": "SYNTHETIC_TEST-goal",
            "field": "research_goal",
            "value": "SYNTHETIC_TEST scientific objective",
            "status": "CONFIRMED",
            "evidence_ids": ["ev-goal"],
            "source_text": "SYNTHETIC_TEST research objective",
        },
        {
            "claim_id": "SYNTHETIC_TEST-model",
            "field": "model_type",
            "value": "MOLECULE",
            "status": "CONFIRMED",
            "evidence_ids": ["ev-model"],
            "source_text": "SYNTHETIC_TEST model type",
        },
        {
            "claim_id": "SYNTHETIC_TEST-smiles",
            "field": "smiles",
            "value": "C",
            "status": "CONFIRMED",
            "evidence_ids": ["ev-smiles"],
            "source_text": "SYNTHETIC_TEST molecular identity",
        },
        {
            "claim_id": "SYNTHETIC_TEST-seed",
            "field": "random_seed",
            "value": 17,
            "status": "CONFIRMED",
            "evidence_ids": ["ev-seed"],
            "source_text": "SYNTHETIC_TEST deterministic seed",
        },
    ]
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
            "task_id": "SYNTHETIC_TEST-task",
            "name": "SYNTHETIC_TEST planning task",
            "status": "CONFIRMED",
            "evidence_ids": ["ev-task"],
        }],
        "claims": claims,
        "evidence": evidence,
        "diagnostics": [],
        "compilation_status": "NEEDS_REVIEW",
        "source_document": {
            "file_name": "source.docx",
            "size_bytes": len(docx_bytes),
            "sha256": docx_sha,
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
    if target:
        manifest["models"] = [{
            "model_id": target,
            "name": target,
            "source_type": "SYNTHETIC_TEST",
            "evidence_ids": ["ev-model"],
        }]
    return manifest


def _create_run(
    pipeline: ProjectPipeline,
    *,
    docx_bytes: bytes = b"SYNTHETIC_TEST frozen DOCX bytes",
    manifest: dict | None = None,
    parent_run_id: str | None = None,
) -> tuple[str, Path, Path]:
    manifest = manifest or _manifest(docx_bytes)
    run_id = pipeline.lifecycle.create(PROJECT_ID, manifest)
    run_root = pipeline._run_root(run_id)
    source_path = run_root / "source" / "source.docx"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(docx_bytes)
    manifest_path = _write_json(run_root / "manifest.json", manifest)
    pipeline.lifecycle.transition(run_id, "DOCX_INGEST", "COMPLETED", outputs={
        "source_docx": str(source_path),
        "source_sha256": hashlib.sha256(docx_bytes).hexdigest(),
        "source_size_bytes": len(docx_bytes),
        "parent_project_run_id": parent_run_id,
    })
    pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED", outputs={
        "manifest_path": str(manifest_path),
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "revision_of": parent_run_id,
    })
    pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "RUNNING", outputs={
        "manifest_path": str(manifest_path),
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
    })
    return run_id, run_root, source_path


def _approve_source_identity(pipeline: ProjectPipeline, run_id: str) -> dict:
    first = pipeline.build_manifest_evidence_review(run_id)
    package = first["package"]
    item = next(
        item for item in package["review_items"]
        if item["field_path"] == "source_document.identity"
        and item["category"] == "OWNER_CONFIRMATION_REQUIRED"
    )
    return pipeline.approve_evidence_review_owner(
        run_id,
        field_path="source_document.identity",
        selected_value=item["raw_value"],
        approved_by="SYNTHETIC_TEST project owner",
        rationale="SYNTHETIC_TEST: explicitly approve this exact Frozen DOCX identity.",
    )


def test_decision_dossier_quarantines_unbacked_proposal_without_blocking_backed_one(tmp_path):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id, _root, _docx = _create_run(pipeline)
        source_sha = hashlib.sha256(b"SYNTHETIC_TEST frozen DOCX bytes").hexdigest()
        evidence_ref = {
            "evidence_id": "SYNTHETIC_TEST-supported-evidence",
            "source_sha256": source_sha,
            "locator": {"kind": "fixture", "value": "SYNTHETIC_TEST paragraph 1"},
        }
        dossier = pipeline._persist_manifest_decision_dossier(
            run_id,
            {"evidence_refs": [evidence_ref], "decision_evidence_refs": []},
            [
                {
                    "issue_id": "SYNTHETIC_TEST-supported-issue",
                    "decision_id": "SYNTHETIC_TEST-supported-decision",
                    "subject": "synthetic.supported_field",
                    "question": "SYNTHETIC_TEST supported proposal",
                    "source_evidence_refs": [evidence_ref],
                    "options": [{
                        "option_id": "supported",
                        "value": "supported",
                        "supporting_evidence_ids": ["SYNTHETIC_TEST-supported-evidence"],
                    }],
                },
                {
                    "issue_id": "SYNTHETIC_TEST-unbacked-issue",
                    "decision_id": "SYNTHETIC_TEST-unbacked-decision",
                    "subject": "synthetic.unbacked_field",
                    "question": "SYNTHETIC_TEST unsupported proposal",
                    "evidence_ids": ["SYNTHETIC_TEST-unknown-evidence-id"],
                    "options": [{
                        "option_id": "unbacked",
                        "value": "unbacked",
                        "supporting_evidence_ids": ["SYNTHETIC_TEST-unknown-evidence-id"],
                    }],
                },
                {
                    "issue_id": "SYNTHETIC_TEST-no-evidence-issue",
                    "decision_id": "SYNTHETIC_TEST-no-evidence-decision",
                    "subject": "synthetic.no_evidence_field",
                    "question": "SYNTHETIC_TEST proposal with no evidence fields",
                    "options": [{"option_id": "empty", "value": "empty"}],
                },
            ],
            manifest_sha256=hashlib.sha256(
                (pipeline._run_root(run_id) / "manifest.json").read_bytes()
            ).hexdigest(),
            origin="SYNTHETIC_TEST",
        )
        assert dossier["dossier_created"] is True
        assert dossier["decision_ids"] == ["SYNTHETIC_TEST-supported-decision"]
        rejected = {
            item["decision_id"]: item for item in dossier["rejected_proposals"]
        }
        assert set(rejected) == {
            "SYNTHETIC_TEST-unbacked-decision",
            "SYNTHETIC_TEST-no-evidence-decision",
        }
        assert rejected["SYNTHETIC_TEST-unbacked-decision"]["status"] == (
            "REJECTED_UNVERIFIABLE_SOURCE_EVIDENCE"
        )
        assert rejected["SYNTHETIC_TEST-no-evidence-decision"]["status"] == (
            "REJECTED_NO_SOURCE_EVIDENCE"
        )
        persisted = json.loads(Path(dossier["json_path"]).read_text(encoding="utf-8"))
        assert persisted["dossier_sha256"] == dossier["dossier_sha256"]
        assert persisted["rejected_proposals"] == dossier["rejected_proposals"]
        assert persisted["decisions"][0]["decision_id"] == "SYNTHETIC_TEST-supported-decision"
    finally:
        pipeline.close()


def test_evidence_review_persists_immutable_package_and_owner_approval_in_existing_lifecycle(tmp_path):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id, _root, _docx = _create_run(pipeline)
        blocked = pipeline.build_manifest_evidence_review(run_id)

        assert blocked["status"] == "EVIDENCE_REVIEW_BLOCKED"
        assert blocked["no_builder_invoked"] is True
        assert blocked["no_artifact_registered"] is True
        package = blocked["package"]
        assert any(
            item["field_path"] == "source_document.identity"
            and item["category"] == "OWNER_CONFIRMATION_REQUIRED"
            and item["blocks_evidence_review"] is True
            for item in package["review_items"]
        )
        review_stage = pipeline.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
        assert review_stage["status"] == "BLOCKED"
        assert review_stage["outputs"]["evidence_review_package_id"] == package["package_id"]
        assert Path(review_stage["outputs"]["evidence_review_package_path"]).is_file()

        ready = _approve_source_identity(pipeline, run_id)
        assert ready["status"] == "EVIDENCE_REVIEW_READY"
        assert ready["gate"]["ready"] is True
        assert pipeline.lifecycle.stage(run_id, "EVIDENCE_REVIEW")["status"] == "COMPLETED"

        stage_outputs = pipeline.lifecycle.stage(run_id, "EVIDENCE_REVIEW")["outputs"]
        approval = stage_outputs["owner_approvals"][0]
        assert approval["project_run_id"] == run_id
        assert approval["status"] == "OWNER_APPROVED"
        assert approval["manifest_sha256"] == ready["package"]["source_lineage"]["manifest_sha256"]
        assert approval["frozen_docx_sha256"] == ready["package"]["source_lineage"]["frozen_docx_sha256"]
        package_path = Path(ready["package_path"])
        assert hashlib.sha256(package_path.read_bytes()).hexdigest() == stage_outputs["evidence_review_package_file_sha256"]

        repeated = pipeline.build_manifest_evidence_review(run_id)
        assert repeated["status"] == "EVIDENCE_REVIEW_READY"
        assert repeated["package_id"] == ready["package_id"]
        assert repeated["package_sha256"] == ready["package_sha256"]
    finally:
        pipeline.close()


def test_generate_models_blocks_before_any_builder_or_artifact_call(tmp_path, monkeypatch):
    class SideEffectTrap:
        calls = 0

        def register_inputs(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("SYNTHETIC_TEST Builder/Artifact side effect must not run")

        def read_artifact_record(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("SYNTHETIC_TEST Artifact readback must not run before the gate")

        def register_derived_artifact(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("SYNTHETIC_TEST Builder/Artifact side effect must not run")

        def resolve_artifact_path(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("SYNTHETIC_TEST Artifact resolution must not run before the gate")

    monkeypatch.setattr(
        "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning",
        lambda *_args, **_kwargs: {
            "status": "READY",
            "planning": {"status": "READY", "synthetic_test": True},
            "model_recipe": {"model_type": "MOLECULE"},
            "model_recipe_sha256": "a" * 64,
        },
    )
    data_root = tmp_path / "data-analysis"
    data_root.mkdir()
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    api = SideEffectTrap()
    try:
        run_id, run_root, _docx = _create_run(pipeline)
        result = pipeline.generate_models(
            run_id,
            data_analysis_api=api,
            preview_renderer=lambda *_args, **_kwargs: None,
            data_analysis_project_root=data_root,
        )
        assert result["status"] == "EVIDENCE_REVIEW_BLOCKED"
        assert result["stage"] == "EVIDENCE_REVIEW"
        assert result["no_builder_invoked"] is True
        assert result["no_artifact_registered"] is True
        assert result["workflow_created"] is False
        assert result["calculation_plan_created"] is False
        assert api.calls == 0
        flow_status = json.loads(
            (run_root / "manifest_model_flow_status.json").read_text(encoding="utf-8")
        )
        assert flow_status["status"] == "EVIDENCE_REVIEW_BLOCKED"
        assert flow_status["stage"] == "EVIDENCE_REVIEW"
    finally:
        pipeline.close()


def test_owner_approval_from_another_run_is_rejected_even_when_source_hashes_match(tmp_path):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        first_run, _first_root, _first_docx = _create_run(pipeline)
        approved = _approve_source_identity(pipeline, first_run)
        assert approved["status"] == "EVIDENCE_REVIEW_READY"
        foreign_approvals = pipeline.lifecycle.stage(first_run, "EVIDENCE_REVIEW")["outputs"]["owner_approvals"]

        # Both Project Runs deliberately share identical Manifest and DOCX bytes.
        second_run, _second_root, _second_docx = _create_run(pipeline)
        pipeline.lifecycle.transition(
            second_run, "EVIDENCE_REVIEW", "BLOCKED",
            outputs={"owner_approvals": foreign_approvals},
            error="SYNTHETIC_TEST inject a foreign Run approval.",
        )
        blocked = pipeline.build_manifest_evidence_review(second_run)

        assert blocked["status"] == "EVIDENCE_REVIEW_BLOCKED"
        assert any(
            item["field_path"] == "source_document.identity"
            and item["category"] == "OWNER_CONFIRMATION_REQUIRED"
            and item["blocks_evidence_review"] is True
            for item in blocked["package"]["review_items"]
        )
        assert pipeline.lifecycle.stage(second_run, "EVIDENCE_REVIEW")["status"] == "BLOCKED"
    finally:
        pipeline.close()


def test_changed_frozen_docx_blocks_before_builder_and_records_source_conflict(tmp_path, monkeypatch):
    class SideEffectTrap:
        calls = 0

        def register_inputs(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("SYNTHETIC_TEST Builder/Artifact side effect must not run")

        def read_artifact_record(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("SYNTHETIC_TEST Artifact readback must not run before the gate")

        def register_derived_artifact(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("SYNTHETIC_TEST no Artifact registration is allowed")

        def resolve_artifact_path(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("SYNTHETIC_TEST no Artifact resolution is allowed")

    monkeypatch.setattr(
        "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning",
        lambda *_args, **_kwargs: {
            "status": "READY",
            "planning": {"status": "READY", "synthetic_test": True},
            "model_recipe": {"model_type": "MOLECULE"},
            "model_recipe_sha256": "a" * 64,
        },
    )
    data_root = tmp_path / "data-analysis"
    data_root.mkdir()
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    api = SideEffectTrap()
    try:
        run_id, _root, docx_path = _create_run(pipeline)
        docx_path.write_bytes(b"SYNTHETIC_TEST mutated DOCX")
        result = pipeline.generate_models(
            run_id, data_analysis_api=api,
            preview_renderer=lambda *_args, **_kwargs: None,
            data_analysis_project_root=data_root,
        )
        assert result["status"] == "EVIDENCE_REVIEW_BLOCKED"
        assert result["stage"] == "EVIDENCE_REVIEW"
        assert result["no_builder_invoked"] is True
        assert result["no_artifact_registered"] is True
        assert api.calls == 0
        evidence_review = result["evidence_review"]
        assert evidence_review["status"] == "EVIDENCE_REVIEW_BLOCKED"
        assert any(
            item["code"] == "FROZEN_DOCX_SHA_MISMATCH"
            for item in evidence_review["diagnostics"]
        )
    finally:
        pipeline.close()


def test_attached_decision_record_must_belong_to_the_exact_child_run(tmp_path, monkeypatch):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id, _root, _docx = _create_run(pipeline)
        monkeypatch.setattr(
            pipeline.lifecycle,
            "approved_scientific_decisions_for_revision",
            lambda _run_id: [{
                "status": "APPROVED",
                "project_run_id": "SYNTHETIC_TEST_other_parent",
                "new_project_run_id": "SYNTHETIC_TEST_other_child",
            }],
        )
        result = pipeline.build_manifest_evidence_review(run_id)
        assert result["status"] == "EVIDENCE_REVIEW_BLOCKED"
        assert result["no_builder_invoked"] is True
        assert result["no_artifact_registered"] is True
        assert any(
            item["code"] == "EVIDENCE_REVIEW_BUILD_FAILED"
            for item in result["diagnostics"]
        )
        assert pipeline.lifecycle.stage(run_id, "EVIDENCE_REVIEW")["status"] == "BLOCKED"
    finally:
        pipeline.close()


def test_target_child_inherits_only_unchanged_source_and_profile_baseline_approvals(tmp_path):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        parent_docx_bytes = b"SYNTHETIC_TEST frozen DOCX bytes"
        profile_path = tmp_path / "SYNTHETIC_TEST-profile.json"
        profile_path.write_text(json.dumps({"project_id": PROJECT_ID}), encoding="utf-8")
        profile_sha = hashlib.sha256(profile_path.read_bytes()).hexdigest()
        parent_manifest = _manifest(parent_docx_bytes)
        parent_manifest["profile_overlay"] = {
            "source_kind": "profile",
            "profile_source": str(profile_path),
            "profile_version": profile_sha,
            "values": {"project_id": PROJECT_ID},
        }
        parent_id, _parent_root, _parent_docx = _create_run(
            pipeline, docx_bytes=parent_docx_bytes, manifest=parent_manifest,
        )
        approved = _approve_source_identity(pipeline, parent_id)
        assert approved["status"] == "EVIDENCE_REVIEW_BLOCKED"
        profile_review = pipeline.build_manifest_evidence_review(parent_id)
        profile_item = next(
            item for item in profile_review["package"]["review_items"]
            if item["field_path"] == "profile_overlay.values.project_id"
            and item["category"] == "OWNER_CONFIRMATION_REQUIRED"
            and item["blocks_evidence_review"] is True
        )
        approved = pipeline.approve_evidence_review_owner(
            parent_id,
            field_path="profile_overlay.values.project_id",
            selected_value=profile_item["raw_value"],
            approved_by="SYNTHETIC_TEST project owner",
            rationale="SYNTHETIC_TEST: approve this exact Profile baseline value.",
        )
        assert approved["status"] == "EVIDENCE_REVIEW_READY"

        child_manifest = _manifest(parent_docx_bytes, target="SYNTHETIC_TEST-target-2")
        child_manifest["profile_overlay"] = dict(parent_manifest["profile_overlay"])
        child_id, _child_root, _child_docx = _create_run(
            pipeline,
            docx_bytes=parent_docx_bytes,
            manifest=child_manifest,
            parent_run_id=parent_id,
        )
        inherited = pipeline._inherit_source_identity_owner_approvals(parent_id, child_id)

        assert {item["field_path"] for item in inherited} == {
            "source_document.identity",
            "profile_overlay.values.project_id",
        }
        child_manifest_sha = hashlib.sha256(
            (pipeline._run_root(child_id) / "manifest.json").read_bytes()
        ).hexdigest()
        child_docx_sha = hashlib.sha256(_child_docx.read_bytes()).hexdigest()
        for approval in inherited:
            assert approval["project_run_id"] == child_id
            assert approval["inherited_from_project_run_id"] == parent_id
            assert approval["manifest_sha256"] == child_manifest_sha
            assert approval["frozen_docx_sha256"] == child_docx_sha
            assert approval["source_kind"].endswith("inherited_profile_baseline") or (
                approval["field_path"] == "source_document.identity"
                and approval["source_kind"].endswith("inherited_source_identity")
            )

        pipeline.lifecycle.transition(
            child_id, "EVIDENCE_REVIEW", "BLOCKED",
            outputs={"owner_approvals": inherited},
            error="SYNTHETIC_TEST direct child starts its own Evidence Review.",
        )
        child_review = pipeline.build_manifest_evidence_review(child_id)
        assert child_review["package"]["project"]["project_run_id"] == child_id
        assert child_review["package"]["source_lineage"]["manifest_sha256"] != approved["package"]["source_lineage"]["manifest_sha256"]
        assert not any(
            item["field_path"] in {
                "source_document.identity",
                "profile_overlay.values.project_id",
            }
            and item["category"] == "OWNER_CONFIRMATION_REQUIRED"
            and item["blocks_evidence_review"] is True
            for item in child_review["package"]["review_items"]
        )
    finally:
        pipeline.close()


def test_explicit_confirmation_updates_only_structured_records_covered_by_selected_evidence(tmp_path):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        manifest = _manifest(b"SYNTHETIC_TEST frozen DOCX bytes")
        manifest["claims"] = [
            {
                **item,
                "status": "requires_confirmation" if item.get("field") == "model_type" else item.get("status"),
            }
            for item in manifest.get("claims", [])
        ]
        manifest["unresolved_structured_fields"] = [
            {
                "field_path": "models",
                "raw_value": {"name": "SYNTHETIC_TEST preserved source model record"},
                "status": "UNCONFIRMED",
                "evidence_ids": ["ev-model"],
            },
            {
                "field_path": "models",
                "raw_value": {"name": "SYNTHETIC_TEST incomplete record"},
                "status": "UNCONFIRMED",
                "evidence_ids": ["SYNTHETIC_TEST_missing_evidence"],
            },
        ]
        manifest["models"] = [
            {
                "model_id": "SYNTHETIC_TEST-confirmed-model",
                "status": "UNCONFIRMED",
                "evidence_ids": ["ev-model"],
            },
            {
                "model_id": "SYNTHETIC_TEST-unselected-model",
                "status": "UNCONFIRMED",
                "evidence_ids": ["ev-smiles"],
            },
            {
                "model_id": "SYNTHETIC_TEST-unverifiable-model",
                "status": "UNCONFIRMED",
                "evidence_ids": ["SYNTHETIC_TEST_missing_evidence"],
            },
        ]
        run_id, _root, _docx = _create_run(pipeline, manifest=manifest)

        pipeline.confirm_evidence(
            run_id,
            evidence_ids=["ev-model"],
            confirmer="SYNTHETIC_TEST project owner",
            rationale="Confirm only the structured model record supported by this exact source excerpt.",
            changes={"confirmed_field": "SYNTHETIC_TEST-confirmed-model"},
        )

        updated = pipeline.lifecycle.manifest(run_id)
        statuses = {item["model_id"]: item["status"] for item in updated["models"]}
        assert statuses == {
            "SYNTHETIC_TEST-confirmed-model": "CONFIRMED",
            "SYNTHETIC_TEST-unselected-model": "UNCONFIRMED",
            "SYNTHETIC_TEST-unverifiable-model": "UNCONFIRMED",
        }
        confirmation = updated["models"][0]["source_confirmation"]
        assert confirmation["confirmed_by"] == "SYNTHETIC_TEST project owner"
        unresolved_statuses = [
            item["status"] for item in updated["unresolved_structured_fields"]
        ]
        assert unresolved_statuses == ["CONFIRMED", "UNCONFIRMED"]
        assert updated["unresolved_structured_fields"][0]["source_confirmation"]["evidence_ids"] == ["ev-model"]
        assert confirmation["evidence_ids"] == ["ev-model"]
        assert "SYNTHETIC_TEST_missing_evidence" not in confirmation["evidence_ids"]
    finally:
        pipeline.close()
