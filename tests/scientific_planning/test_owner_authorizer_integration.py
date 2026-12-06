from __future__ import annotations

import pytest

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
