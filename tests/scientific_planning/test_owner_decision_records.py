from __future__ import annotations

import hashlib

import pytest

from pipeline_contracts.project_pipeline import ProjectPipeline, _write_json
from pipeline_contracts.scientific_planning.model_recipe_planner import plan_model_recipe_from_context


PROJECT = "SYNTHETIC_TEST_OWNER_DECISIONS_PROJECT"
TARGET = "SYNTHETIC_TEST_TARGET"


def _create_run(pipeline):
    raw_source = b"SYNTHETIC_TEST_DOC"
    manifest = {
        "schema_version": "1.0.0",
        "project": {"project_id": PROJECT, "synthetic_test_fixture": "SYNTHETIC_TEST"},
        "claims": [],
        "evidence": [],
        "source_document": {
            "file_name": "source.docx",
            "size_bytes": len(raw_source),
            "sha256": hashlib.sha256(raw_source).hexdigest(),
        },
    }
    run_id = pipeline.lifecycle.create(PROJECT, manifest)
    root = pipeline._run_root(run_id)
    source = root / "source" / "source.docx"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(raw_source)
    manifest_path = _write_json(root / "manifest.json", manifest)
    pipeline.lifecycle.transition(run_id, "DOCX_INGEST", "COMPLETED", outputs={
        "source_docx": str(source),
        "source_sha256": hashlib.sha256(raw_source).hexdigest(),
    })
    pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED", outputs={
        "manifest_path": str(manifest_path),
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
    })
    return run_id


def _evidence():
    return {
        "evidence_id": "SYNTHETIC_TEST_EVIDENCE",
        "source_type": "document",
        "source_uri": "synthetic://owner-decision",
        "source_sha256": "a" * 64,
        "locator": {"kind": "fixture", "value": "SYNTHETIC_TEST"},
        "scope": "SYNTHETIC_TEST only",
    }


def _authorized(**kwargs):
    return {
        "authorized": True,
        "authorization_id": "SYNTHETIC_TEST_AUTHZ",
        "project_id": kwargs["project_id"],
        "project_run_id": kwargs["project_run_id"],
        "target_id": kwargs["target_id"],
        "principal": kwargs["owner_identity"],
        "authority": kwargs["owner_authority"],
        "decision_key": kwargs["decision_key"],
        "provider": "SYNTHETIC_TEST_AUTHORIZER",
        "verified_at": "2026-12-01T00:00:00Z",
    }


def _patch_run_validation(monkeypatch, pipeline):
    evidence = _evidence()
    monkeypatch.setattr(
        "pipeline_contracts.scientific_planning.manifest_adapter.adapt_manifest_for_scientific_planning",
        lambda manifest, **kwargs: {
            "schema_version": "manifest-planning-input/v1",
            "project": {"project_id": kwargs["project_id"], "project_run_id": kwargs["project_run_id"]},
            "provenance": {"manifest_sha256": kwargs["manifest_sha256"]},
            "evidence_refs": [evidence],
        },
    )
    monkeypatch.setattr(pipeline, "validate_structure_selection", lambda _run: {
        "selection": {
            "selected_target_ids": [TARGET],
            "selection_sha256": "b" * 64,
        },
        "inventory": {"inventory_sha256": "c" * 64},
    })


def _submit(pipeline, run_id):
    return pipeline.submit_owner_scientific_decision(
        run_id,
        target_id=TARGET,
        decision_key="model_recipe.model_type",
        decision_value="FINITE_CLUSTER",
        owner_identity="SYNTHETIC_TEST_OWNER",
        owner_authority="PROJECT_OWNER",
        authorization_ref="SYNTHETIC_TEST_AUTHORIZATION_REQUEST",
        rationale="SYNTHETIC_TEST explicit Owner choice.",
        source_evidence_ids=["SYNTHETIC_TEST_EVIDENCE"],
        owner_authorizer=_authorized,
    )


def test_owner_decision_persists_and_reads_back_same_run_target_sha(tmp_path, monkeypatch):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        result = _submit(pipeline, run_id)
        assert result["status"] == "OWNER_DECISION_RECORDED"
        assert result["read_back_verified"] is True
        assert result["builder_invoked"] is False
        assert result["artifact_registered"] is False
        record = pipeline.lifecycle.owner_scientific_decision_record(result["decision_record_id"])
        assert record["project_run_id"] == run_id
        assert record["target_id"] == TARGET
        assert record["record_sha256"] == result["record_sha256"]
        assert record["decision_record"]["selected_value"] == "FINITE_CLUSTER"
        assert record["decision_record"]["approval_ref"]["sha256"] == result["record_sha256"]
        assert record["record"]["owner_identity"] == "SYNTHETIC_TEST_OWNER"
        assert record["record"]["source_refs"][0]["evidence_id"] == "SYNTHETIC_TEST_EVIDENCE"
    finally:
        pipeline.close()


def test_owner_decision_requires_external_authorization_and_exact_scope(tmp_path, monkeypatch):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        kwargs = dict(
            target_id=TARGET,
            decision_key="model_recipe.model_type",
            decision_value="FINITE_CLUSTER",
            owner_identity="SYNTHETIC_TEST_OWNER",
            owner_authority="PROJECT_OWNER",
            authorization_ref="SYNTHETIC_TEST_AUTHORIZATION_REQUEST",
            rationale="SYNTHETIC_TEST explicit Owner choice.",
            source_evidence_ids=["SYNTHETIC_TEST_EVIDENCE"],
        )
        with pytest.raises(PermissionError, match="OWNER_AUTHORIZATION_PROVIDER_UNAVAILABLE"):
            pipeline.submit_owner_scientific_decision(run_id, **kwargs, owner_authorizer=None)

        def foreign(**values):
            result = _authorized(**values)
            result["project_run_id"] = "SYNTHETIC_TEST_FOREIGN_RUN"
            return result

        with pytest.raises(PermissionError, match="OWNER_AUTHORIZATION_DENIED"):
            pipeline.submit_owner_scientific_decision(run_id, **kwargs, owner_authorizer=foreign)

        def wrong_decision_key(**values):
            result = _authorized(**values)
            result["decision_key"] = "model_recipe.target_definition.scientific_role"
            return result

        with pytest.raises(PermissionError, match="OWNER_AUTHORIZATION_DENIED"):
            pipeline.submit_owner_scientific_decision(
                run_id, **kwargs, owner_authorizer=wrong_decision_key,
            )
        assert pipeline.lifecycle.owner_scientific_decision_records_for_run(run_id) == []
    finally:
        pipeline.close()


def test_wrong_target_missing_source_and_unregistered_authority_are_rejected(tmp_path, monkeypatch):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        with pytest.raises(ValueError, match="not selected"):
            pipeline.submit_owner_scientific_decision(
                run_id, target_id="SYNTHETIC_TEST_OTHER_TARGET",
                decision_key="model_recipe.model_type", decision_value="FINITE_CLUSTER",
                owner_identity="SYNTHETIC_TEST_OWNER", owner_authority="PROJECT_OWNER",
                authorization_ref="SYNTHETIC_TEST_AUTHORIZATION_REQUEST",
                rationale="SYNTHETIC_TEST", source_evidence_ids=["SYNTHETIC_TEST_EVIDENCE"],
                owner_authorizer=_authorized,
            )
        with pytest.raises(ValueError, match="at least one exact same-Run"):
            pipeline.submit_owner_scientific_decision(
                run_id, target_id=TARGET,
                decision_key="model_recipe.model_type", decision_value="FINITE_CLUSTER",
                owner_identity="SYNTHETIC_TEST_OWNER", owner_authority="PROJECT_OWNER",
                authorization_ref="SYNTHETIC_TEST_AUTHORIZATION_REQUEST",
                rationale="SYNTHETIC_TEST", source_evidence_ids=[],
                owner_authorizer=_authorized,
            )
        with pytest.raises(ValueError, match="registered PROJECT_OWNER"):
            pipeline.submit_owner_scientific_decision(
                run_id, target_id=TARGET,
                decision_key="model_recipe.model_type", decision_value="FINITE_CLUSTER",
                owner_identity="SYNTHETIC_TEST_OWNER", owner_authority="UNREGISTERED",
                authorization_ref="SYNTHETIC_TEST_AUTHORIZATION_REQUEST",
                rationale="SYNTHETIC_TEST", source_evidence_ids=["SYNTHETIC_TEST_EVIDENCE"],
                owner_authorizer=_authorized,
            )
        assert pipeline.lifecycle.owner_scientific_decision_records_for_run(run_id) == []
    finally:
        pipeline.close()


def test_duplicate_active_record_is_rejected_and_tampered_sha_fails_readback(tmp_path, monkeypatch):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        first = _submit(pipeline, run_id)
        with pytest.raises(RuntimeError, match="active Owner DecisionRecord"):
            _submit(pipeline, run_id)
        pipeline.lifecycle.db.execute(
            "UPDATE scientific_decision_records SET record_sha256=? WHERE decision_record_id=?",
            ("0" * 64, first["decision_record_id"]),
        )
        with pytest.raises(ValueError, match="SHA-256 read-back verification failed"):
            pipeline.lifecycle.owner_scientific_decision_record(first["decision_record_id"])
    finally:
        pipeline.close()


def test_revoked_record_stays_immutable_and_is_not_active_for_planner(tmp_path, monkeypatch):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        first = _submit(pipeline, run_id)
        with pytest.raises(PermissionError, match="OWNER_AUTHORIZATION_PROVIDER_UNAVAILABLE"):
            pipeline.revoke_owner_scientific_decision(
                run_id, first["decision_record_id"], revoked_by="SYNTHETIC_TEST_OWNER",
                owner_authority="PROJECT_OWNER", authorization_ref="SYNTHETIC_TEST_AUTHORIZATION_REQUEST",
                reason="SYNTHETIC_TEST revoke", owner_authorizer=None,
            )
        revoked = pipeline.revoke_owner_scientific_decision(
            run_id, first["decision_record_id"], revoked_by="SYNTHETIC_TEST_OWNER",
            owner_authority="PROJECT_OWNER", authorization_ref="SYNTHETIC_TEST_AUTHORIZATION_REQUEST",
            reason="SYNTHETIC_TEST revoke", owner_authorizer=_authorized,
        )
        assert revoked["status"] == "REVOKED"
        rows = pipeline.lifecycle.owner_scientific_decision_records_for_run(run_id)
        assert len(rows) == 1
        assert rows[0]["status"] == "REVOKED"
        assert rows[0]["record_sha256"] == first["record_sha256"]
        with pytest.raises(ValueError, match="does not belong"):
            pipeline.revoke_owner_scientific_decision(
                "SYNTHETIC_TEST_FOREIGN_RUN", first["decision_record_id"],
                revoked_by="SYNTHETIC_TEST_OWNER", owner_authority="PROJECT_OWNER",
                authorization_ref="SYNTHETIC_TEST_AUTHORIZATION_REQUEST",
                reason="SYNTHETIC_TEST", owner_authorizer=_authorized,
            )
    finally:
        pipeline.close()


def test_planner_exposes_pending_owner_requirements_and_applies_only_exact_target_decisions():
    evidence = _evidence()
    target = "SYNTHETIC_TEST_SELECTED_TARGET"
    planning_input = {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "SYNTHETIC_TEST_PROJECT",
            "project_run_id": "SYNTHETIC_TEST_RUN",
            "manifest_sha256": "b" * 64,
            "source_document_sha256": "c" * 64,
            "source_type": "document",
            "target_id": target,
        },
        "scientific_goals": [],
        "systems": [],
        "task_intents": [],
        "model_requirements": [],
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": [evidence],
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "unresolved_or_unmapped": [],
    }
    missing = plan_model_recipe_from_context(planning_input, target_id=target)
    assert missing["status"] == "BLOCKED"
    assert {x["decision_key"] for x in missing["owner_decision_requirements"]} >= {
        "model_recipe.model_type",
        "model_recipe.target_definition.scientific_role",
    }

    def approved(key, value, target_id=target):
        return {
            "decision_id": "SYNTHETIC_TEST_" + key.rsplit(".", 1)[-1],
            "subject": key,
            "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
            "status": "APPROVED_BY_USER",
            "selected_value": value,
            "source_evidence_refs": [evidence],
            "applicable_scope": "SYNTHETIC_TEST exact Run and target",
            "target_id": target_id,
            "candidates": [],
            "excluded_candidates": [],
            "assumptions": [],
            "uncertainties": [],
            "requires_user_approval": False,
            "approval_ref": {
                "object_type": "LifecycleOwnerDecisionRecord",
                "object_id": "SYNTHETIC_TEST_RECORD_" + key.rsplit(".", 1)[-1],
                "schema_version": "1.0.0",
                "sha256": "d" * 64,
            },
            "owner_identity": "SYNTHETIC_TEST_OWNER",
            "owner_authority": "PROJECT_OWNER",
        }

    wrong_target = plan_model_recipe_from_context(
        planning_input,
        approved_decisions=[approved("model_recipe.model_type", "FINITE_CLUSTER", "SYNTHETIC_TEST_OTHER_TARGET")],
        target_id=target,
    )
    assert any(x["code"] == "OWNER_DECISION_TARGET_MISMATCH" for x in wrong_target["evidence_gaps"])

    accepted = plan_model_recipe_from_context(
        planning_input,
        approved_decisions=[
            approved("model_recipe.model_type", "FINITE_CLUSTER"),
            approved("model_recipe.target_definition.scientific_role", "SYNTHETIC_TEST target role"),
        ],
        target_id=target,
    )
    assert accepted["model_recipe"]["model_type"] == "FINITE_CLUSTER"
    assert accepted["model_recipe"]["target_definition"]["scientific_role"] == "SYNTHETIC_TEST target role"
    assert accepted["owner_decision_requirements"] == []
