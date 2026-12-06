"""Fail-closed local Owner confirmation integration.

This factory records an explicitly declared local interaction identity. It does
not authenticate an operating-system account and does not create a cryptographic
signature; its receipt is bound to the exact Project/Run/target/decision digest.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
import uuid
from typing import Any


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_AUTHORITIES = {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
_PROVIDER = "LOCAL_DECLARATIVE_OWNER_CONFIRMATION"
_ACTOR_TRUST = "LOCAL_DECLARATIVE_IDENTITY"


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be an explicit non-empty string")
    return value.strip()


def build_local_owner_authorizer_integration(
    *,
    project_root: str,
    run_root: str,
    owner_identity: str | None = None,
    owner_authority: str | None = None,
    authorization_ref: str | None = None,
    confirm_owner_decision: bool = False,
) -> dict[str, Any]:
    """Build a local declaration-based authorizer for one explicit CLI confirmation.

    The CLI confirmation flag is mandatory. Identity and authority are caller
    declarations, not independently authenticated credentials. No authorization
    is issued for a different principal, authority, request reference or payload.
    """
    del project_root, run_root  # The local declaration factory creates no external client.
    actor = _required_text(owner_identity, "owner_identity")
    authority = _required_text(owner_authority, "owner_authority")
    request_ref = _required_text(authorization_ref, "authorization_ref")
    if authority not in _ALLOWED_AUTHORITIES:
        raise PermissionError("OWNER_AUTHORITY_NOT_ALLOWED")
    if confirm_owner_decision is not True:
        raise PermissionError(
            "OWNER_CONFIRMATION_REQUIRED: pass --confirm-owner-decision for this exact decision payload"
        )

    def owner_authorizer(
        *,
        project_id: str,
        project_run_id: str,
        target_id: str,
        decision_key: str,
        decision_payload_sha256: str,
        owner_identity: str,
        owner_authority: str,
        authorization_ref: str,
    ) -> dict[str, Any]:
        actual_actor = _required_text(owner_identity, "owner_identity")
        actual_authority = _required_text(owner_authority, "owner_authority")
        actual_reference = _required_text(authorization_ref, "authorization_ref")
        _required_text(project_id, "project_id")
        _required_text(project_run_id, "project_run_id")
        _required_text(target_id, "target_id")
        _required_text(decision_key, "decision_key")
        if actual_actor != actor:
            raise PermissionError("OWNER_AUTHORIZATION_DENIED: declared actor changed after confirmation")
        if actual_authority != authority or actual_authority not in _ALLOWED_AUTHORITIES:
            raise PermissionError("OWNER_AUTHORIZATION_DENIED: authority changed after confirmation")
        if actual_reference != request_ref:
            raise PermissionError("OWNER_AUTHORIZATION_DENIED: authorization reference changed after confirmation")
        if not isinstance(decision_payload_sha256, str) or not _SHA256_RE.fullmatch(decision_payload_sha256):
            raise PermissionError("OWNER_AUTHORIZATION_DENIED: exact decision payload SHA-256 is required")

        return {
            "authorized": True,
            "authorization_id": "local-owner-authorization-" + uuid.uuid4().hex,
            "project_id": project_id,
            "project_run_id": project_run_id,
            "target_id": target_id,
            "principal": actor,
            "authority": authority,
            "decision_key": decision_key,
            "decision_payload_sha256": decision_payload_sha256,
            "explicit_confirmation": True,
            "confirmation_method": "CLI_FLAG",
            "actor_trust": _ACTOR_TRUST,
            "provider": _PROVIDER,
            "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        }

    return {"owner_authorizer": owner_authorizer}
