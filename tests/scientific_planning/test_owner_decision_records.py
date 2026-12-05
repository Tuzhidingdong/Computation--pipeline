from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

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


def _submit(pipeline, run_id, *, expires_at=None):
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
        expires_at=expires_at,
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
        with pytest.raises(ValueError, match="exact same-Run source EvidenceRef"):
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


def test_tampered_nested_planner_decision_record_is_rejected_on_readback(tmp_path, monkeypatch):
    import json

    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        first = _submit(pipeline, run_id)
        row = pipeline.lifecycle.db.execute(
            "SELECT record_json FROM scientific_decision_records WHERE decision_record_id=?",
            (first["decision_record_id"],),
        ).fetchone()
        record = json.loads(row["record_json"])
        # The outer record SHA deliberately excludes the nested Planner record
        # to avoid a circular approval_ref; read-back must cross-check its fields.
        record["decision_record"]["subject"] = "model_recipe.target_definition.scientific_role"
        pipeline.lifecycle.db.execute(
            "UPDATE scientific_decision_records SET record_json=? WHERE decision_record_id=?",
            (json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
             first["decision_record_id"]),
        )
        with pytest.raises(ValueError, match="read-back identity or column integrity mismatch"):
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



def test_owner_can_supply_registered_builder_parameter_via_verified_lifecycle_record(tmp_path, monkeypatch):
    from pipeline_contracts.scientific_planning.model_recipe_planner import plan_model_recipe_from_context

    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        evidence = _evidence()
        manifest_path = pipeline._run_root(run_id) / "manifest.json"
        manifest_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        source_document_path = pipeline._run_root(run_id) / "source" / "source.docx"
        source_document_sha = hashlib.sha256(source_document_path.read_bytes()).hexdigest()
        owner_model_type_result = pipeline.submit_owner_scientific_decision(
            run_id,
            target_id=TARGET,
            decision_key="model_recipe.model_type",
            decision_value="MOLECULE",
            owner_identity="SYNTHETIC_TEST_OWNER",
            owner_authority="PROJECT_OWNER",
            authorization_ref="SYNTHETIC_TEST_MODEL_TYPE_AUTHORIZATION",
            rationale="SYNTHETIC_TEST Owner selects the molecular model family.",
            source_evidence_ids=[evidence["evidence_id"]],
            owner_authorizer=_authorized,
        )
        owner_result = pipeline.submit_owner_scientific_decision(
            run_id,
            target_id=TARGET,
            decision_key="model_recipe.construction_steps.parameters.smiles",
            decision_value="CCO",
            owner_identity="SYNTHETIC_TEST_OWNER",
            owner_authority="PROJECT_OWNER",
            authorization_ref="SYNTHETIC_TEST_PARAMETER_AUTHORIZATION_REQUEST",
            rationale="SYNTHETIC_TEST explicit Owner-supplied molecular representation.",
            source_evidence_ids=[],
            owner_authorizer=_authorized,
        )
        owner_seed_result = pipeline.submit_owner_scientific_decision(
            run_id,
            target_id=TARGET,
            decision_key="model_recipe.construction_steps.parameters.random_seed",
            decision_value=17,
            owner_identity="SYNTHETIC_TEST_OWNER",
            owner_authority="PROJECT_OWNER",
            authorization_ref="SYNTHETIC_TEST_RANDOM_SEED_AUTHORIZATION",
            rationale="SYNTHETIC_TEST explicit Owner-selected deterministic conformer seed.",
            source_evidence_ids=[],
            owner_authorizer=_authorized,
        )

        assert owner_model_type_result["status"] == "OWNER_DECISION_RECORDED"
        assert owner_model_type_result["read_back_verified"] is True
        assert owner_result["status"] == "OWNER_DECISION_RECORDED"
        assert owner_result["read_back_verified"] is True
        assert owner_result["builder_invoked"] is False
        assert owner_result["artifact_registered"] is False
        assert owner_seed_result["status"] == "OWNER_DECISION_RECORDED"
        assert owner_seed_result["read_back_verified"] is True
        assert owner_seed_result["builder_invoked"] is False
        assert owner_seed_result["artifact_registered"] is False

        stored_model_type = pipeline.lifecycle.owner_scientific_decision_record(
            owner_model_type_result["decision_record_id"]
        )
        stored = pipeline.lifecycle.owner_scientific_decision_record(
            owner_result["decision_record_id"]
        )
        stored_seed = pipeline.lifecycle.owner_scientific_decision_record(
            owner_seed_result["decision_record_id"]
        )
        model_type_decision = owner_model_type_result["planner_decision_record"]
        decision = owner_result["planner_decision_record"]
        seed_decision = owner_seed_result["planner_decision_record"]
        assert stored_model_type["record_sha256"] == owner_model_type_result["record_sha256"]
        assert model_type_decision["selected_value"] == "MOLECULE"
        assert stored["record_sha256"] == owner_result["record_sha256"]
        assert stored["decision_record"]["approval_ref"]["sha256"] == stored["record_sha256"]
        assert decision["owner_identity"] == "SYNTHETIC_TEST_OWNER"
        assert decision["owner_authority"] == "PROJECT_OWNER"
        assert decision["target_id"] == TARGET
        assert decision["project_id"] == PROJECT
        assert decision["project_run_id"] == run_id
        assert decision["source_evidence_refs"] == []
        assert decision["approval_ref"]["sha256"] == stored["record_sha256"]
        assert decision["applicable_scope"].find(run_id) >= 0
        assert stored_seed["record_sha256"] == owner_seed_result["record_sha256"]
        assert seed_decision["selected_value"] == 17
        assert seed_decision["approval_ref"]["sha256"] == stored_seed["record_sha256"]
        assert seed_decision["subject"] == (
            "model_recipe.construction_steps.parameters.random_seed"
        )

        planning_input = {
            "schema_version": "manifest-planning-input/v1",
            "project": {
                "project_id": PROJECT,
                "project_run_id": run_id,
                "manifest_sha256": manifest_sha,
                "source_document_sha256": source_document_sha,
                "frozen_docx_sha256": source_document_sha,
                "source_type": "document",
            },
            "scientific_goals": [{
                "field_path": "scientific_goals.scientific_role",
                "value": "SYNTHETIC_TEST molecular conformer input",
                "claim_status": "CONFIRMED",
                "evidence_ids": [evidence["evidence_id"]],
            }],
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
        from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY

        capability_routes = {
            "MOLECULE": {
                **MODEL_PLUGIN_REGISTRY.route("MOLECULE"),
                "status": "SUPPORTED",
            }
        }
        result = plan_model_recipe_from_context(
            planning_input,
            capability_routes=capability_routes,
            approved_decisions=[model_type_decision, decision, seed_decision],
            target_id=TARGET,
        )

        assert result["status"] == "READY"
        recipe = result["model_recipe"]
        assert recipe["model_type"] == "MOLECULE"
        step = recipe["construction_steps"][0]
        assert step["parameters"] == {"smiles": "CCO", "random_seed": 17}
        source_row = next(
            row for row in step["parameter_sources"] if row["parameter_path"] == "smiles"
        )
        assert source_row["source_kind"] == "APPROVED_DECISION"
        assert source_row["decision_id"] == decision["decision_id"]
        assert source_row["decision_subject"] == (
            "model_recipe.construction_steps.parameters.smiles"
        )
        seed_source_row = next(
            row for row in step["parameter_sources"]
            if row["parameter_path"] == "random_seed"
        )
        assert seed_source_row["source_kind"] == "APPROVED_DECISION"
        assert seed_source_row["decision_id"] == seed_decision["decision_id"]
        assert seed_source_row["decision_subject"] == (
            "model_recipe.construction_steps.parameters.random_seed"
        )
        assert "evidence_ids" not in source_row
        assert "evidence_ids" not in seed_source_row
        stored_decision = next(
            row for row in recipe["decision_records"]
            if row["decision_id"] == decision["decision_id"]
        )
        assert stored_decision["approval_ref"] == decision["approval_ref"]
        assert stored_decision["owner_identity"] == "SYNTHETIC_TEST_OWNER"
        assert stored_decision["owner_authority"] == "PROJECT_OWNER"
        assert stored_decision["target_id"] == TARGET
        assert stored_decision["project_id"] == PROJECT
        assert stored_decision["project_run_id"] == run_id
        assert stored_decision["source_evidence_refs"] == []
        stored_seed_decision = next(
            row for row in recipe["decision_records"]
            if row["decision_id"] == seed_decision["decision_id"]
        )
        assert stored_seed_decision["approval_ref"] == seed_decision["approval_ref"]
        assert stored_seed_decision["selected_value"] == 17
        assert stored_seed_decision["source_evidence_refs"] == []
        assert model_type_decision["project_run_id"] == run_id

        foreign_run_decision = dict(decision)
        foreign_run_decision["project_run_id"] = "SYNTHETIC_TEST_OTHER_RUN"
        foreign_run = plan_model_recipe_from_context(
            planning_input,
            capability_routes=capability_routes,
            approved_decisions=[foreign_run_decision],
            target_id=TARGET,
        )
        assert any(
            item["code"] == "OWNER_DECISION_RUN_BINDING_MISSING"
            for item in foreign_run["evidence_gaps"]
        )
        # A foreign-run model-family choice is rejected before any ModelRecipe
        # can be assembled; unresolved model identity must not yield a placeholder.
        assert foreign_run["status"] == "BLOCKED"
        assert foreign_run["model_recipe"] is None
    finally:
        pipeline.close()


def test_expired_owner_decisions_are_marked_expired_without_mutating_record_sha(tmp_path, monkeypatch):
    import time

    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        expires_at = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
        first = _submit(pipeline, run_id, expires_at=expires_at)
        original_time = time.time
        with monkeypatch.context() as patch_time:
            patch_time.setattr(
                "pipeline_contracts.project_lifecycle.time.time",
                lambda: original_time() + 7200,
            )
            expired = pipeline.lifecycle.owner_scientific_decision_record(first["decision_record_id"])
        assert expired["status"] == "EXPIRED"
        assert expired["expires_at"] == expires_at
        assert expired["record_sha256"] == first["record_sha256"]
        assert expired["record"]["status"] == "APPROVED"
        assert pipeline.lifecycle.owner_scientific_decision_records_for_run(run_id)[0]["status"] == "EXPIRED"
    finally:
        pipeline.close()


def test_owner_decision_rejects_an_expiry_in_the_past(tmp_path, monkeypatch):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        expired_at = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        with pytest.raises(ValueError, match="expires_at must be later"):
            _submit(pipeline, run_id, expires_at=expired_at)
        assert pipeline.lifecycle.owner_scientific_decision_records_for_run(run_id) == []
    finally:
        pipeline.close()


def test_planner_blocks_when_manifest_inventory_or_selection_context_changed(tmp_path, monkeypatch):
    from pipeline_contracts.scientific_planning import planning_orchestrator

    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        _submit(pipeline, run_id)

        # Simulate a later immutable Selection revision in the same Project Run.
        monkeypatch.setattr(pipeline, "validate_structure_selection", lambda _run: {
            "selection": {
                "selected_target_ids": [TARGET],
                "selection_sha256": "e" * 64,
            },
            "inventory": {
                "inventory_sha256": "c" * 64,
                "targets": [{
                    "target_id": TARGET,
                    "status": "READY",
                    "model_family": "FINITE_CLUSTER",
                    "role": "model_target",
                    "identity_sha256": "d" * 64,
                    "source_evidence_ids": ["SYNTHETIC_TEST_EVIDENCE"],
                    "source_evidence_refs": [_evidence()],
                    "source_records": [],
                }],
            },
        })
        adapter_evidence = _evidence()

        def task1_adapter(manifest, *, project_id, project_run_id, manifest_sha256):
            return {
                "schema_version": "manifest-planning-input/v1",
                "project": {"project_id": project_id, "project_run_id": project_run_id},
                "provenance": {"manifest_sha256": manifest_sha256},
                "evidence_refs": [adapter_evidence],
            }

        def load_api(module_name, function_name):
            if module_name.endswith("manifest_adapter"):
                return task1_adapter
            if module_name.endswith("model_recipe_planner"):
                return lambda *_args, **_kwargs: pytest.fail(
                    "SYNTHETIC_TEST stale Owner decision must block before Planner consumption"
                )
            return None

        monkeypatch.setattr(
            planning_orchestrator, "_semantic_component_context",
            lambda *_args, **_kwargs: {},
        )
        monkeypatch.setattr(
            planning_orchestrator, "_load_required_model_flow_function", load_api,
        )
        # Multi-target planning requires the exact selected Inventory target;
        # then the stale Selection SHA must fail the persisted Owner context check.
        result = planning_orchestrator.prepare_manifest_model_planning(
            pipeline, run_id, target_id=TARGET,
        )
        assert result["status"] == "BLOCKED"
        assert result["stage"] == "OWNER_DECISION_VALIDATION"
        assert any(
            item["code"] == "OWNER_DECISION_CONTEXT_MISMATCH"
            for item in result["diagnostics"]
        )
        assert result["no_builder_invoked"] is True
        assert result["no_artifact_registered"] is True
    finally:
        pipeline.close()


def test_owner_approved_cu13_construction_parameters_and_spin_set_enter_model_recipe(tmp_path, monkeypatch):
    from copy import deepcopy

    from pipeline_contracts.scientific_planning.model_recipe_planner import plan_model_recipe_from_context
    from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
    from pipeline_contracts.model_plugins.structure.operation_policy import (
        validate_operation_descriptor_provenance,
    )
    from pipeline_contracts.scientific_planning.contracts import validate_object

    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        evidence = _evidence()

        def submit(key, value, evidence_ids=()):
            result = pipeline.submit_owner_scientific_decision(
                run_id,
                target_id=TARGET,
                decision_key=key,
                decision_value=value,
                owner_identity="SYNTHETIC_TEST_OWNER",
                owner_authority="PROJECT_OWNER",
                authorization_ref="SYNTHETIC_TEST_AUTHORIZATION_REQUEST",
                rationale="SYNTHETIC_TEST explicit Owner construction/electronic-state decision.",
                source_evidence_ids=list(evidence_ids),
                owner_authorizer=_authorized,
            )
            assert result["status"] == "OWNER_DECISION_RECORDED"
            assert result["read_back_verified"] is True
            assert result["builder_invoked"] is False
            assert result["artifact_registered"] is False
            return result["planner_decision_record"]

        decisions = [
            submit("model_recipe.model_type", "FINITE_CLUSTER", [evidence["evidence_id"]]),
            submit("model_recipe.construction_mode", "OWNER_APPROVED_BUILDER_GENERATION"),
            submit("model_recipe.topology", {
                "type": "icosahedron",
                "connectivity": "ASE_NEAREST_NEIGHBOR_TEMPLATE_V1",
            }),
            submit("model_recipe.construction_steps.parameters.shape", "icosahedron"),
            submit("model_recipe.construction_steps.parameters.element", "Cu"),
            submit("model_recipe.construction_steps.parameters.lattice_constant_angstrom", 3.615),
            submit("model_recipe.construction_steps.parameters.vacuum_padding_per_side_angstrom", 5.0),
            submit("model_recipe.construction_steps.parameters.number_of_shells", 2),
            submit("model_recipe.electronic_state.charge", 0),
            submit("model_recipe.electronic_state.multiplicity", 2),
            submit("model_recipe.electronic_state.multiplicities", [2, 4, 6]),
        ]

        planning_input = {
            "schema_version": "manifest-planning-input/v1",
            "project": {
                "project_id": PROJECT,
                "project_run_id": run_id,
                "manifest_sha256": hashlib.sha256(
                    (pipeline._run_root(run_id) / "manifest.json").read_bytes()
                ).hexdigest(),
                "frozen_docx_sha256": hashlib.sha256(
                    (pipeline._run_root(run_id) / "source" / "source.docx").read_bytes()
                ).hexdigest(),
            },
            "scientific_goals": [{
                "field_path": "scientific_goals.scientific_role",
                "value": "isolated, idealized, unrelaxed Cu13 finite metal cluster",
                "claim_id": "SYNTHETIC_TEST_ROLE",
                "claim_status": "CONFIRMED",
                "evidence_ids": [evidence["evidence_id"]],
            }],
            "systems": [{
                "field_path": "systems.model_type",
                "value": "FINITE_CLUSTER",
                "claim_id": "SYNTHETIC_TEST_FAMILY",
                "claim_status": "CONFIRMED",
                "evidence_ids": [evidence["evidence_id"]],
            }],
            "task_intents": [],
            "model_requirements": [{
                "field_path": "model_requirements.composition",
                "value": {"Cu": 13},
                "claim_id": "SYNTHETIC_TEST_COMPOSITION",
                "claim_status": "CONFIRMED",
                "evidence_ids": [evidence["evidence_id"]],
            }],
            "scientific_constraints": [],
            "method_requirements": [],
            "evidence_refs": [evidence],
            "input_artifact_refs": [],
            "source_artifact_refs": [],
            "unresolved_or_unmapped": [],
        }
        route = MODEL_PLUGIN_REGISTRY.route("FINITE_CLUSTER")
        if str(route.get("status") or "").upper() not in {
            "SUPPORTED", "AVAILABLE", "READY", "INTEGRATED",
        }:
            route = MODEL_PLUGIN_REGISTRY.route("finite metal cluster")
        capability_routes = {"FINITE_CLUSTER": {**route, "status": "SUPPORTED"}}
        result = plan_model_recipe_from_context(
            planning_input,
            capability_routes=capability_routes,
            approved_decisions=decisions,
            target_id=TARGET,
        )

        assert result["status"] == "READY", {
            "evidence_gaps": result.get("evidence_gaps"),
            "implementation_gaps": result.get("implementation_gaps"),
            "required_capabilities": result.get("required_capabilities"),
        }
        recipe = result["model_recipe"]
        validate_object(recipe, "ModelRecipe")
        validate_operation_descriptor_provenance(recipe)
        assert recipe["status"] == "READY_FOR_REVIEW"
        assert recipe["composition"] == {"Cu": 13}
        assert recipe["topology"] == {
            "type": "icosahedron",
            "connectivity": "ASE_NEAREST_NEIGHBOR_TEMPLATE_V1",
        }
        assert recipe["electronic_state"]["charge"] == 0
        assert recipe["electronic_state"]["multiplicity"] == 2
        assert recipe["electronic_state"]["multiplicities"] == [2, 4, 6]
        assert len(recipe["construction_steps"]) == 1
        step = recipe["construction_steps"][0]
        assert step["operation_id"] == "invoke_registered_structure_builder"
        assert step["builder_capability_ref"]["plugin_id"] == "owner_approved_cu13_icosahedron"
        assert step["builder_capability_ref"]["capability_id"] == (
            "structure.builder.owner_approved_cu13_icosahedron"
        )
        assert len(step["builder_capability_ref"]["implementation_sha256"]) == 64
        assert len(step["builder_capability_ref"]["parameter_schema_sha256"]) == 64
        assert step["parameters"] == {
            "shape": "icosahedron",
            "element": "Cu",
            "lattice_constant_angstrom": 3.615,
            "number_of_shells": 2,
            "vacuum_padding_per_side_angstrom": 5.0,
        }
        source_by_path = {row["parameter_path"]: row for row in step["parameter_sources"]}
        for field in (
            "shape", "element", "lattice_constant_angstrom",
            "number_of_shells", "vacuum_padding_per_side_angstrom",
        ):
            assert source_by_path[field]["source_kind"] == "APPROVED_DECISION"
            assert source_by_path[field]["decision_id"]
        assert source_by_path["vacuum_padding_per_side_angstrom"]["decision_subject"] == (
            "model_recipe.construction_steps.parameters.vacuum_padding_per_side_angstrom"
        )
        assert all(
            record["approval_ref"]["object_type"] == "LifecycleOwnerDecisionRecord"
            for record in recipe["decision_records"]
        )

        from pipeline_contracts.scientific_planning.structure_generation_adapter import (
            STRUCTURES_BUILT,
            execute_model_recipe,
        )
        registered_artifact = {}

        def registrar(artifact, validation_report, run_binding):
            registered_artifact.update({
                "artifact": dict(artifact),
                "validation_report": dict(validation_report),
                "run_binding": dict(run_binding),
            })
            return {
                "object_type": "DataAnalysisArtifact",
                "object_id": "SYNTHETIC_OWNER_CU13_ARTIFACT",
                "schema_version": "1.0.0",
                "sha256": artifact["sha256"],
            }

        execution = execute_model_recipe(
            recipe,
            output_dir=tmp_path / "owner-approved-cu13",
            structure_artifact_registrar=registrar,
        )
        assert execution["status"] == STRUCTURES_BUILT, execution.get("diagnostics")
        assert len(execution["candidate_structures"]) == 1
        candidate = execution["candidate_structures"][0]
        candidate_path = Path(candidate["path"])
        assert candidate_path.is_file()
        assert hashlib.sha256(candidate_path.read_bytes()).hexdigest() == candidate["sha256"]
        assert candidate["composition"] == {"Cu": 13}
        assert candidate["atom_count"] == 13
        assert candidate.get("topology_path") and Path(candidate["topology_path"]).is_file()
        topology = json.loads(Path(candidate["topology_path"]).read_text(encoding="utf-8"))
        assert topology["type"] == "icosahedron"
        assert len(topology["atom_ids"]) == 13
        assert len(topology["bonds"]) == 42
        from ase.io import read as ase_read
        built_atoms = ase_read(str(candidate_path), index=0)
        assert [str(item) for item in built_atoms.arrays["atom_id"].tolist()] == topology["atom_ids"]
        assert candidate["validation"]["status"] == "PASS"
        assert candidate["validation"]["readback"] == "PASS"
        assert candidate["validation"]["independent_report"]["validator_id"] == (
            "structure_builder_runtime.ase_readback"
        )
        assert candidate["data_analysis_artifact_ref"]["object_id"] == (
            "SYNTHETIC_OWNER_CU13_ARTIFACT"
        )
        assert registered_artifact["validation_report"]["artifact_sha256"] == candidate["sha256"]
        assert registered_artifact["run_binding"]["project_run_id"] == run_id
        assert registered_artifact["run_binding"]["target_id"] == TARGET

        from pipeline_contracts.scientific_planning.runtime_target_readiness import (
            evaluate_target_runtime_readiness,
        )
        inventory_target = {
            "target_id": TARGET,
            "model_family": "FINITE_CLUSTER",
            "status": "MISSING_SOURCE_EVIDENCE",
            "blocking_reasons": ["SOURCE_EVIDENCE_MISSING"],
            "source_evidence_missing_claims": [{
                "field_path": "systems.Cu13.cluster.cartesian_coordinates",
                "status": "MISSING",
            }],
            "composition": {"Cu": 13},
            "atom_count": 13,
            "parameters": {},
            "parameter_completeness": {"missing": []},
        }
        ready = evaluate_target_runtime_readiness(
            inventory_target, recipe, inventory_sha256="d" * 64,
        )
        assert ready["status"] == "READY"
        assert ready["runtime_readiness"]["source_evidence_status_preserved"] is True
        assert ready["runtime_readiness"]["inventory_mutated"] is False

        # The same coordinate gap remains blocking without the explicit Owner
        # construction-mode decision, even though the parameter decisions exist.
        unapproved_recipe = deepcopy(recipe)
        unapproved_recipe["decision_records"] = [
            row for row in unapproved_recipe["decision_records"]
            if row.get("subject") != "model_recipe.construction_mode"
        ]
        blocked = evaluate_target_runtime_readiness(
            inventory_target, unapproved_recipe, inventory_sha256="d" * 64,
        )
        assert blocked["status"] == "BLOCKED"
        assert blocked["diagnostics"][0]["code"] == (
            "TARGET_READINESS_INVENTORY_HAS_NON_PARAMETER_BLOCKERS"
        )

        non_coordinate_target = deepcopy(inventory_target)
        non_coordinate_target["source_evidence_missing_claims"] = [{
            "field_path": "systems.Cu13.cluster.oxidation_state",
            "status": "MISSING",
        }]
        non_coordinate_blocked = evaluate_target_runtime_readiness(
            non_coordinate_target, recipe, inventory_sha256="d" * 64,
        )
        assert non_coordinate_blocked["status"] == "BLOCKED"

    finally:
        pipeline.close()


def test_owner_decision_api_rejects_unsupported_builder_field_and_invalid_spin_set(tmp_path, monkeypatch):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = _create_run(pipeline)
        _patch_run_validation(monkeypatch, pipeline)
        _submit(pipeline, run_id)

        kwargs = dict(
            target_id=TARGET,
            owner_identity="SYNTHETIC_TEST_OWNER",
            owner_authority="PROJECT_OWNER",
            authorization_ref="SYNTHETIC_TEST_AUTHORIZATION_REQUEST",
            rationale="SYNTHETIC_TEST invalid decision must fail closed.",
            source_evidence_ids=[],
            owner_authorizer=_authorized,
        )
        with pytest.raises(ValueError, match="not declared by registered capability"):
            pipeline.submit_owner_scientific_decision(
                run_id,
                decision_key="model_recipe.construction_steps.parameters.unregistered_field",
                decision_value=1,
                **kwargs,
            )
        with pytest.raises(ValueError, match="unique list"):
            pipeline.submit_owner_scientific_decision(
                run_id,
                decision_key="model_recipe.electronic_state.multiplicities",
                decision_value=[2, 2, 4],
                **kwargs,
            )
        assert len(pipeline.lifecycle.owner_scientific_decision_records_for_run(run_id)) == 1
    finally:
        pipeline.close()
