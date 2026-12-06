from __future__ import annotations

from pathlib import Path

import pytest

from pipeline_contracts import cli as cli_module
from pipeline_contracts import project_pipeline as project_pipeline_module
from pipeline_contracts.scientific_planning.bundle import canonical_sha256

from pipeline_contracts.scientific_planning.owner_authorizer import (
    build_local_owner_authorizer_integration,
)


def _factory(**overrides):
    options = {
        "project_root": ".",
        "run_root": ".",
        "owner_identity": "explicit-owner",
        "owner_authority": "PROJECT_OWNER",
        "authorization_ref": "local-request-001",
        "confirm_owner_decision": True,
    }
    options.update(overrides)
    return build_local_owner_authorizer_integration(**options)


def _request(**overrides):
    request = {
        "project_id": "project-a",
        "project_run_id": "run-a",
        "target_id": "target-a",
        "decision_key": "model_recipe.model_type",
        "decision_payload_sha256": "a" * 64,
        "owner_identity": "explicit-owner",
        "owner_authority": "PROJECT_OWNER",
        "authorization_ref": "local-request-001",
    }
    request.update(overrides)
    return request


def test_local_owner_factory_requires_identity_authority_reference_and_confirmation():
    with pytest.raises(ValueError, match="owner_identity"):
        _factory(owner_identity=" ")
    with pytest.raises(ValueError, match="owner_authority"):
        _factory(owner_authority=None)
    with pytest.raises(ValueError, match="authorization_ref"):
        _factory(authorization_ref="")
    with pytest.raises(PermissionError, match="OWNER_CONFIRMATION_REQUIRED"):
        _factory(confirm_owner_decision=False)
    with pytest.raises(PermissionError, match="OWNER_AUTHORITY_NOT_ALLOWED"):
        _factory(owner_authority="UNREGISTERED")


def test_local_owner_authorizer_returns_explicit_non_cryptographic_payload_bound_receipt():
    integration = _factory()
    assert set(integration) == {"owner_authorizer"}
    receipt = integration["owner_authorizer"](**_request())
    assert receipt["authorized"] is True
    assert receipt["explicit_confirmation"] is True
    assert receipt["confirmation_method"] == "CLI_FLAG"
    assert receipt["actor_trust"] == "LOCAL_DECLARATIVE_IDENTITY"
    assert receipt["decision_payload_sha256"] == "a" * 64
    assert receipt["project_run_id"] == "run-a"
    assert receipt["target_id"] == "target-a"
    assert receipt["principal"] == "explicit-owner"
    assert receipt["provider"] == "LOCAL_DECLARATIVE_OWNER_CONFIRMATION"
    assert "signature" not in receipt


@pytest.mark.parametrize(
    "override",
    [
        {"owner_identity": "another-owner"},
        {"owner_authority": "AUTHORIZED_DELEGATE"},
        {"authorization_ref": "different-request"},
        {"target_id": ""},
        {"decision_payload_sha256": "not-a-digest"},
    ],
)
def test_local_owner_authorizer_rejects_changed_or_incomplete_scope(override):
    integration = _factory()
    with pytest.raises((PermissionError, ValueError)):
        integration["owner_authorizer"](**_request(**override))


# The CLI flow below exercises the real local authorization factory and the
# production ProjectPipeline revoke wrapper while keeping WorkflowStore setup
# deterministic and independent of any particular scientific system.

def test_owner_decision_cli_submit_revoke_requires_confirmation_then_resubmits(
    tmp_path, monkeypatch, capsys,
):
    state = {"records": {}, "next_record": 1}
    project_id = "owner-cli-project"
    project_run_id = "owner-cli-run"
    target_id = "owner-cli-target"

    class FakeLifecycle:
        def owner_scientific_decision_record(self, decision_record_id):
            try:
                return state["records"][decision_record_id]
            except KeyError as exc:
                raise KeyError(f"unknown Owner DecisionRecord: {decision_record_id}") from exc

        def run_info(self, run_id):
            assert run_id == project_run_id
            return {"project_id": project_id}

        def revoke_owner_scientific_decision_record(
            self, run_id, decision_record_id, *, revoked_by, owner_authority,
            authorization_ref, reason, owner_authorizer,
        ):
            item = self.owner_scientific_decision_record(decision_record_id)
            assert run_id == project_run_id
            assert item["status"] == "APPROVED"
            authorization = owner_authorizer(
                project_id=project_id,
                project_run_id=run_id,
                target_id=item["target_id"],
                decision_key=item["field_path"],
                owner_identity=revoked_by,
                owner_authority=owner_authority,
                authorization_ref=authorization_ref,
            )
            state["last_revoke_authorization"] = authorization
            item["status"] = "REVOKED"
            item["revocation_reason"] = reason
            return {"decision_record_id": decision_record_id, "status": "REVOKED"}

    class FakeProjectPipeline(project_pipeline_module.ProjectPipeline):
        def __init__(self, state_db, output_root):
            self.lifecycle = FakeLifecycle()
            self.run_root = Path(output_root) / project_run_id
            self.run_root.mkdir(parents=True, exist_ok=True)

        def _run_root(self, run_id):
            assert run_id == project_run_id
            return self.run_root

        def close(self):
            return None

        def submit_owner_scientific_decision(
            self, run_id, *, target_id, decision_key, decision_value,
            owner_identity, owner_authority, authorization_ref, rationale,
            source_evidence_ids, owner_authorizer, expires_at=None,
        ):
            payload_sha256 = canonical_sha256({
                "schema_version": "owner-decision-authorization-payload/v1",
                "project_id": project_id,
                "project_run_id": run_id,
                "target_id": target_id,
                "decision_key": decision_key,
                "decision_value": decision_value,
                "owner_identity": owner_identity.strip(),
                "owner_authority": owner_authority.strip(),
                "authorization_ref": authorization_ref.strip(),
            })
            authorization = owner_authorizer(
                project_id=project_id,
                project_run_id=run_id,
                target_id=target_id,
                decision_key=decision_key,
                decision_payload_sha256=payload_sha256,
                owner_identity=owner_identity.strip(),
                owner_authority=owner_authority.strip(),
                authorization_ref=authorization_ref.strip(),
            )
            assert authorization["explicit_confirmation"] is True
            record_id = f"owner-decision-{state['next_record']}"
            state["next_record"] += 1
            state["records"][record_id] = {
                "project_run_id": run_id,
                "target_id": target_id,
                "field_path": decision_key,
                "selected_value": decision_value,
                "status": "APPROVED",
            }
            state["last_submit_authorization"] = authorization
            return {"status": "OWNER_DECISION_RECORDED", "decision_record_id": record_id}

    monkeypatch.setattr(project_pipeline_module, "ProjectPipeline", FakeProjectPipeline)
    factory_spec = (
        "pipeline_contracts.scientific_planning.owner_authorizer:"
        "build_local_owner_authorizer_integration"
    )
    shared = [
        "--state-db", str(tmp_path / "state.sqlite"),
        "--output-root", str(tmp_path / "runs"),
    ]

    def invoke_submit():
        return cli_module.main([
            "project", "submit-owner-decision", project_run_id, *shared,
            "--target-id", target_id,
            "--decision-key", "model_recipe.model_type",
            "--decision-value-json", '"MOLECULE"',
            "--owner-identity", "explicit-owner",
            "--owner-authority", "PROJECT_OWNER",
            "--authorization-ref", "local-request-001",
            "--rationale", "SYNTHETIC_TEST explicit decision",
            "--integration-factory", factory_spec,
            "--confirm-owner-decision",
        ])

    def invoke_revoke(record_id, confirm):
        argv = [
            "project", "revoke-owner-decision", project_run_id, *shared,
            "--decision-record-id", record_id,
            "--revoked-by", "explicit-owner",
            "--owner-authority", "PROJECT_OWNER",
            "--authorization-ref", "local-request-001",
            "--reason", "SYNTHETIC_TEST revoke exact decision",
            "--integration-factory", factory_spec,
        ]
        if confirm:
            argv.append("--confirm-owner-decision")
        return cli_module.main(argv)

    assert invoke_submit() == 0
    first_record_id = "owner-decision-1"
    assert state["records"][first_record_id]["status"] == "APPROVED"
    capsys.readouterr()

    with pytest.raises(PermissionError, match="OWNER_CONFIRMATION_REQUIRED"):
        invoke_revoke(first_record_id, confirm=False)
    assert state["records"][first_record_id]["status"] == "APPROVED"

    assert invoke_revoke(first_record_id, confirm=True) == 0
    assert state["records"][first_record_id]["status"] == "REVOKED"
    revoked_auth = state["last_revoke_authorization"]
    expected_revoke_sha256 = canonical_sha256({
        "schema_version": "owner-decision-authorization-payload/v1",
        "project_id": project_id,
        "project_run_id": project_run_id,
        "target_id": target_id,
        "decision_key": "model_recipe.model_type",
        "decision_value": "MOLECULE",
        "owner_identity": "explicit-owner",
        "owner_authority": "PROJECT_OWNER",
        "authorization_ref": "local-request-001",
    })
    assert revoked_auth["decision_payload_sha256"] == expected_revoke_sha256
    assert revoked_auth["explicit_confirmation"] is True
    assert revoked_auth["confirmation_method"] == "CLI_FLAG"
    assert revoked_auth["actor_trust"] == "LOCAL_DECLARATIVE_IDENTITY"
    capsys.readouterr()

    assert invoke_submit() == 0
    assert state["records"]["owner-decision-2"]["status"] == "APPROVED"
    assert state["last_submit_authorization"]["explicit_confirmation"] is True
