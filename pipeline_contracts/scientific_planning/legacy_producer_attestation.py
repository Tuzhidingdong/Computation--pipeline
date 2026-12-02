"""Fail-closed, non-destructive post-hoc attestation for legacy producer Runs.

The official historical Selection remains target-only.  Any candidate-level
relationship is kept in this separate, hash-sealed sidecar and is never copied
back into the official Selection record.
"""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

ATTESTATION_SCHEMA_VERSION = "LegacyProducerAttestation/1.0.0"
AUTHORIZATION_SCHEMA_VERSION = "LegacyProducerAttestationAuthorization/1.0.0"
TRUST_STORE_SCHEMA_VERSION = "LegacyProducerAttestationTrustStore/1.0.0"
LEGACY_BINDING_SCHEMA_VERSION = "LegacyProducerBinding/1.0.0"
LOCAL_RECEIPT_SCHEMA_VERSION = "local-qa-candidate-selection-receipt/1.0.0"
_VALIDATOR_ID = "validate_finite_cluster_build_readback"


def canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    )


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError(f"{label} must be a 64-character SHA-256")
    try:
        int(value, 16)
    except ValueError as exc:
        raise ValueError(f"{label} must be a 64-character SHA-256") from exc
    return value.lower()


def _utc_datetime(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise PermissionError(f"{label} is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PermissionError(f"{label} is not an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise PermissionError(f"{label} must include an explicit timezone")
    return parsed.astimezone(timezone.utc)


def _read_json_bytes(payload: bytes, label: str) -> dict:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} must be valid UTF-8 JSON") from exc
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must contain a JSON object")
    return dict(value)


def safe_run_file(run_root: str | Path, value: str | Path, label: str) -> tuple[Path, str, bytes]:
    """Read a regular producer-Run file without following symlinks or escaping the Run."""
    root = Path(run_root).expanduser().resolve(strict=True)
    raw = Path(value).expanduser()
    candidate = raw if raw.is_absolute() else root / raw
    if candidate.is_symlink():
        raise ValueError(f"{label} must not be a symlink")
    resolved = candidate.resolve(strict=True)
    try:
        relative = resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError(f"{label} must remain inside the producer Project Run") from exc
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"{label} path contains a symlink")
    if not resolved.is_file():
        raise ValueError(f"{label} must be a regular file")
    return resolved, relative, resolved.read_bytes()


def validate_local_binding_receipt(
    receipt_bytes: bytes, *, expected_file_sha256: str,
    project_id: str, project_run_id: str, target_id: str,
    manifest_sha256: str, inventory_sha256: str, selection_sha256: str,
    candidate_set_id: str, candidate_set_sha256: str, candidate_id: str,
) -> dict:
    """Validate the raw local QA receipt while preserving its non-official classification."""
    actual_file_sha = sha256_bytes(receipt_bytes)
    if actual_file_sha != _digest(expected_file_sha256, "expected local receipt file SHA"):
        raise ValueError("raw local binding receipt file SHA-256 mismatch")
    receipt = _read_json_bytes(receipt_bytes, "raw local binding receipt")
    if receipt.get("schema_version") != LOCAL_RECEIPT_SCHEMA_VERSION:
        raise ValueError("unsupported local binding receipt schema")
    if receipt.get("status") != "FOR_REVIEW_ONLY" or receipt.get("classification") != "LOCAL_EXECUTION_BINDING":
        raise ValueError("local binding receipt must remain LOCAL_EXECUTION_BINDING / FOR_REVIEW_ONLY")
    declared = _digest(receipt.get("receipt_sha256"), "local receipt receipt_sha256")
    body = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
    calculated = canonical_sha256(body)
    if declared != calculated:
        raise ValueError("local binding receipt canonical content SHA-256 mismatch")

    binding = receipt.get("project_run_binding")
    if not isinstance(binding, Mapping):
        raise ValueError("local binding receipt project_run_binding is missing")
    if str(binding.get("project_run_id") or "") != project_run_id:
        raise ValueError("local binding receipt producer Run identity mismatch")
    expected_records = {
        "manifest": (manifest_sha256, None),
        "inventory": (inventory_sha256, target_id),
        "selection": (selection_sha256, target_id),
    }
    for name, (sha, selected_target) in expected_records.items():
        item = binding.get(name)
        if not isinstance(item, Mapping):
            raise ValueError(f"local binding receipt {name} reference is missing")
        if item.get("project_run_id") != project_run_id or _digest(item.get("sha256"), f"receipt {name} SHA") != sha:
            raise ValueError(f"local binding receipt {name} identity/SHA mismatch")
        if selected_target is not None and item.get("selected_target_id") != selected_target:
            raise ValueError(f"local binding receipt {name} target mismatch")
    if receipt.get("project_id") not in (None, project_id):
        raise ValueError("local binding receipt Project identity mismatch")
    if receipt.get("selected_target_id") != target_id:
        raise ValueError("local binding receipt selected target mismatch")
    if receipt.get("selected_candidate_id") != candidate_id:
        raise ValueError("local binding receipt candidate identity mismatch")
    if receipt.get("candidate_set_id") != candidate_set_id:
        raise ValueError("local binding receipt CandidateSet identity mismatch")
    if _digest(receipt.get("candidate_set_sha256"), "receipt CandidateSet SHA") != candidate_set_sha256:
        raise ValueError("local binding receipt CandidateSet SHA mismatch")
    return {
        "schema_version": receipt["schema_version"],
        "status": receipt["status"],
        "classification": receipt["classification"],
        "file_sha256": actual_file_sha,
        "content_sha256": calculated,
        "declared_content_sha256": declared,
        "project_run_id": project_run_id,
        "target_id": target_id,
        "candidate_id": candidate_id,
        "candidate_set_id": candidate_set_id,
        "candidate_set_sha256": candidate_set_sha256,
        "historical_official_selection_sha256": selection_sha256,
        "declared_project_run_binding": {
            name: {
                "project_run_id": str(_mapping(binding.get(name)).get("project_run_id") or ""),
                "sha256": str(_mapping(binding.get(name)).get("sha256") or "").lower(),
                **(
                    {"selected_target_id": target_id}
                    if name in {"inventory", "selection"} else {}
                ),
            }
            for name in ("manifest", "inventory", "selection")
        },
        "declared_selected_candidate_id": candidate_id,
        "declared_candidate_set_id": candidate_set_id,
        "declared_candidate_set_sha256": candidate_set_sha256,
        "notes": "LOCAL_EXECUTION_BINDING_ONLY_NOT_OFFICIAL_SELECTION_OR_ARTIFACT",
    }


def _trusted_signer(trust_store: Mapping[str, Any], authorization: Mapping[str, Any], scope: Mapping[str, str]) -> Mapping[str, Any]:
    if trust_store.get("schema_version") != TRUST_STORE_SCHEMA_VERSION:
        raise PermissionError("unsupported LegacyProducerAttestation trust-store schema")
    signers = trust_store.get("trusted_signers")
    if not isinstance(signers, list):
        raise PermissionError("trust store trusted_signers must be an array")
    matches = [
        item for item in signers
        if isinstance(item, Mapping)
        and item.get("provider_id") == authorization.get("provider_id")
        and item.get("key_id") == authorization.get("key_id")
        and item.get("signer_identity") == authorization.get("signer_identity")
        and item.get("signer_authority") == authorization.get("signer_authority")
        and item.get("status") == "ACTIVE"
    ]
    if len(matches) != 1:
        raise PermissionError("LEGACY_ATTESTATION_TRUST_ANCHOR_UNAVAILABLE_OR_AMBIGUOUS")
    signer = matches[0]
    scopes = signer.get("authorized_scopes")
    if not isinstance(scopes, list):
        raise PermissionError("trusted signer has no explicit authorized_scopes")
    exact = any(
        isinstance(item, Mapping)
        and item.get("project_id") == scope["project_id"]
        and item.get("producer_project_run_id") == scope["producer_project_run_id"]
        and item.get("target_id") == scope["target_id"]
        for item in scopes
    )
    if not exact:
        raise PermissionError("LEGACY_ATTESTATION_SIGNER_SCOPE_DENIED")
    return signer


def verify_authorization_envelope(
    authorization: Mapping[str, Any], *, trust_store_path: str | Path,
    expected_payload_sha256: str, project_id: str, producer_project_run_id: str,
    target_id: str, attestation_id: str, now: datetime | None = None,
) -> dict:
    """Verify an Ed25519 signature against an operator-provisioned exact-scope trust store."""
    if authorization.get("schema_version") != AUTHORIZATION_SCHEMA_VERSION:
        raise PermissionError("unsupported legacy attestation authorization envelope")
    claim = {key: value for key, value in authorization.items() if key != "signature_ed25519_base64"}
    expected = {
        "project_id": project_id,
        "producer_project_run_id": producer_project_run_id,
        "target_id": target_id,
        "attestation_id": attestation_id,
        "attestation_payload_sha256": _digest(expected_payload_sha256, "expected attestation payload SHA"),
    }
    if any(claim.get(key) != value for key, value in expected.items()):
        raise PermissionError("LEGACY_ATTESTATION_AUTHORIZATION_SCOPE_OR_PAYLOAD_MISMATCH")
    for key in ("provider_id", "key_id", "signer_identity", "signer_authority", "authorization_ref"):
        if not isinstance(claim.get(key), str) or not claim[key].strip():
            raise PermissionError(f"legacy authorization {key} is required")
    if claim.get("signer_authority") not in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}:
        raise PermissionError("legacy signer authority is not an accepted Owner authority")
    issued = _utc_datetime(claim.get("issued_at"), "authorization issued_at")
    expires = _utc_datetime(claim.get("expires_at"), "authorization expires_at")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if expires <= issued or expires <= current:
        raise PermissionError("LEGACY_ATTESTATION_AUTHORIZATION_EXPIRED_OR_INVALID")
    if issued > current.replace(microsecond=0) and (issued - current).total_seconds() > 300:
        raise PermissionError("legacy authorization issued_at is in the future")

    trust_path = Path(trust_store_path).expanduser()
    if trust_path.is_symlink() or not trust_path.is_file():
        raise PermissionError("LEGACY_ATTESTATION_TRUST_STORE_UNAVAILABLE")
    trust_store = _read_json_bytes(trust_path.read_bytes(), "LegacyProducerAttestation trust store")
    signer = _trusted_signer(trust_store, authorization, {
        "project_id": project_id,
        "producer_project_run_id": producer_project_run_id,
        "target_id": target_id,
    })
    key_text = signer.get("public_key_ed25519_base64")
    signature_text = authorization.get("signature_ed25519_base64")
    if not isinstance(key_text, str) or not isinstance(signature_text, str):
        raise PermissionError("trusted Ed25519 public key and signature are required")
    try:
        public_key = base64.b64decode(key_text, validate=True)
        signature = base64.b64decode(signature_text, validate=True)
    except (ValueError, TypeError) as exc:
        raise PermissionError("legacy attestation public key/signature is not valid base64") from exc
    if len(public_key) != 32 or len(signature) != 64:
        raise PermissionError("Ed25519 public key/signature has an invalid byte length")
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            signature, canonical_json(claim).encode("utf-8"),
        )
    except ImportError as exc:
        raise PermissionError("LEGACY_ATTESTATION_CRYPTO_PROVIDER_UNAVAILABLE") from exc
    except Exception as exc:
        raise PermissionError("LEGACY_ATTESTATION_SIGNATURE_INVALID") from exc
    return {
        "verification_status": "VERIFIED",
        "provider_id": str(claim["provider_id"]),
        "key_id": str(claim["key_id"]),
        "signer_identity": str(claim["signer_identity"]),
        "signer_authority": str(claim["signer_authority"]),
        "authorization_ref": str(claim["authorization_ref"]),
        "issued_at": str(claim["issued_at"]),
        "expires_at": str(claim["expires_at"]),
        "signature_algorithm": "Ed25519",
        "trust_store_schema_version": TRUST_STORE_SCHEMA_VERSION,
        "authorization_claim_sha256": canonical_sha256(claim),
    }


def make_legacy_producer_binding(attestation: Mapping[str, Any]) -> dict:
    """Create a separate binding object; never add candidate fields to historical Selection."""
    producer = attestation.get("producer") or {}
    historical = attestation.get("historical_records") or {}
    local_receipt = attestation.get("original_local_binding_receipt") or {}
    candidate_set = attestation.get("candidate_set") or {}
    candidate = attestation.get("candidate") or {}
    structure = attestation.get("structure") or {}
    refs = attestation.get("source_evidence_refs") or []
    binding = {
        "schema_version": LEGACY_BINDING_SCHEMA_VERSION,
        "attestation_id": attestation.get("attestation_id"),
        "project_id": producer.get("project_id"),
        "project_run_id": producer.get("project_run_id"),
        "target_id": producer.get("target_id"),
        "historical_selection": {
            "schema_version": (historical.get("selection") or {}).get("schema_version"),
            "status": (historical.get("selection") or {}).get("status"),
            "selection_sha256": (
                (historical.get("selection") or {}).get("sha256")
                or (historical.get("selection") or {}).get("sha")
            ),
            "selected_target_ids": list((historical.get("selection") or {}).get("selected_target_ids") or []),
            "candidate_bound": False,
        },
        "original_local_binding_receipt": {
            "schema_version": local_receipt.get("schema_version"),
            "status": local_receipt.get("status"),
            "classification": local_receipt.get("classification"),
            "file_sha256": local_receipt.get("file_sha256"),
            "content_sha256": local_receipt.get("content_sha256"),
        },
        "candidate_set": {
            "candidate_set_id": candidate_set.get("candidate_set_id"),
            "candidate_set_sha256": candidate_set.get("candidate_set_sha256"),
        },
        "candidate": {
            "candidate_id": candidate.get("candidate_id"),
            "candidate_sha256": candidate.get("candidate_sha256"),
        },
        "structure": {
            "relative_path": structure.get("relative_path"),
            "sha256": structure.get("sha256"),
            "size_bytes": structure.get("size_bytes"),
        },
        "source_evidence_refs_sha256": canonical_sha256(refs),
        "embedded_project_run_binding": structure.get("embedded_project_run_binding"),
    }
    binding["binding_sha256"] = canonical_sha256(binding)
    return binding


def verify_legacy_binding_for_validator(
    legacy_binding: Mapping[str, Any], *, project_id: str, project_run_id: str,
    target_id: str, candidate_set: Mapping[str, Any], candidate_id: str,
    structure_sha256: str, structure_size_bytes: int,
    source_evidence_refs: list[Mapping[str, Any]], official_selection: Mapping[str, Any],
) -> dict:
    """Validate a legacy sidecar without promoting its candidate claim into Selection."""
    if legacy_binding.get("schema_version") != LEGACY_BINDING_SCHEMA_VERSION:
        raise ValueError("unsupported LegacyProducerBinding schema")
    supplied = _digest(legacy_binding.get("binding_sha256"), "LegacyProducerBinding SHA-256")
    body = {key: value for key, value in legacy_binding.items() if key != "binding_sha256"}
    if canonical_sha256(body) != supplied:
        raise ValueError("LegacyProducerBinding content SHA-256 mismatch")
    if (
        legacy_binding.get("project_id") != project_id
        or legacy_binding.get("project_run_id") != project_run_id
        or legacy_binding.get("target_id") != target_id
    ):
        raise ValueError("LegacyProducerBinding Project/Run/target scope mismatch")
    forbidden = {
        "candidate_set_id", "candidate_set_sha256",
        "candidate_set_path", "selected_candidate_id", "selected_candidate_sha256",
    }
    if any(key in official_selection for key in forbidden):
        raise ValueError("official historical Selection must remain target-only")
    if official_selection.get("candidate_selection_status") not in (None, "NOT_SELECTED"):
        raise ValueError("official historical Selection must remain explicitly target-only")
    historical = legacy_binding.get("historical_selection") or {}
    if (
        historical.get("candidate_bound") is not False
        or historical.get("selection_sha256") != official_selection.get("selection_sha256")
        or historical.get("selected_target_ids") != [target_id]
    ):
        raise ValueError("LegacyProducerBinding does not reference the exact target-only historical Selection")
    set_record = legacy_binding.get("candidate_set") or {}
    candidate_record = legacy_binding.get("candidate") or {}
    if (
        set_record.get("candidate_set_id") != candidate_set.get("candidate_set_id")
        or set_record.get("candidate_set_sha256") != candidate_set.get("candidate_set_sha256")
    ):
        raise ValueError("LegacyProducerBinding CandidateSet identity mismatch")
    matches = [
        item for item in candidate_set.get("geometry_candidates", [])
        if isinstance(item, Mapping) and item.get("candidate_id") == candidate_id
    ]
    if len(matches) != 1 or (
        candidate_record.get("candidate_id") != candidate_id
        or candidate_record.get("candidate_sha256") != matches[0].get("candidate_sha256")
    ):
        raise ValueError("LegacyProducerBinding candidate fingerprint mismatch")
    structure = legacy_binding.get("structure") or {}
    if (
        structure.get("sha256") != structure_sha256
        or structure.get("size_bytes") != structure_size_bytes
    ):
        raise ValueError("LegacyProducerBinding structure bytes identity mismatch")
    if legacy_binding.get("source_evidence_refs_sha256") != canonical_sha256(source_evidence_refs):
        raise ValueError("LegacyProducerBinding source EvidenceRefs identity mismatch")
    receipt = legacy_binding.get("original_local_binding_receipt") or {}
    if (
        receipt.get("schema_version") != LOCAL_RECEIPT_SCHEMA_VERSION
        or receipt.get("status") != "FOR_REVIEW_ONLY"
        or receipt.get("classification") != "LOCAL_EXECUTION_BINDING"
        or not _digest(receipt.get("file_sha256"), "local binding receipt file SHA")
        or not _digest(receipt.get("content_sha256"), "local binding receipt content SHA")
    ):
        raise ValueError("LegacyProducerBinding lacks the exact non-official local receipt identities")
    return {
        "binding_sha256": supplied,
        "attestation_id": legacy_binding.get("attestation_id"),
        "producer_binding_mode": "LEGACY_ATTESTED",
        "historical_selection_mode": "TARGET_ONLY",
    }


def verify_validator_report_bytes(
    report_bytes: bytes, *, expected_file_sha256: str, expected_structure_sha256: str,
    expected_candidate_id: str, expected_manifest_sha256: str,
    expected_inventory_sha256: str, expected_selection_sha256: str,
    expected_candidate_set_sha256: str, legacy_binding_sha256: str,
) -> dict:
    """Independently verify a NEW persisted Validator report, not the old receipt."""
    actual_file_sha = sha256_bytes(report_bytes)
    if actual_file_sha != _digest(expected_file_sha256, "new Validator report file SHA"):
        raise ValueError("new independent Validator report file SHA-256 mismatch")
    report = _read_json_bytes(report_bytes, "new independent Validator report")
    if report_bytes != canonical_json(report).encode("utf-8"):
        raise ValueError("new Validator report is not the canonical persisted byte representation")
    if (
        report.get("schema_version") != "StructureValidationReport/1.0.0"
        or report.get("validator_id") != _VALIDATOR_ID
        or report.get("operation_id") != _VALIDATOR_ID
        or report.get("status") != "PASS"
        or report.get("candidate_id") != expected_candidate_id
        or report.get("violations")
        or report.get("blockers")
    ):
        raise ValueError("new independent Validator report is not PASS for the exact candidate")
    report_digest = canonical_sha256({
        key: value for key, value in report.items() if key != "output_report_sha256"
    })
    report_id = "validation-report-" + canonical_sha256({
        key: value for key, value in report.items()
        if key not in {"report_id", "output_report_sha256"}
    })[:24]
    if report.get("output_report_sha256") != report_digest or report.get("report_id") != report_id:
        raise ValueError("new independent Validator report digest/report_id self-consistency failed")
    inputs = report.get("input_sha256s") or {}
    for key, expected in (
        ("manifest", expected_manifest_sha256),
        ("inventory", expected_inventory_sha256),
        ("selection", expected_selection_sha256),
        ("candidate_set", expected_candidate_set_sha256),
        ("legacy_producer_binding", legacy_binding_sha256),
    ):
        if _digest(inputs.get(key), f"new Validator input_sha256s.{key}") != expected:
            raise ValueError(f"new Validator report has an incorrect {key} input binding")
    outputs = report.get("output_sha256s") or {}
    if _digest(outputs.get("builder_structure"), "new Validator builder_structure SHA") != expected_structure_sha256:
        raise ValueError("new Validator report output SHA does not bind the unchanged historical structure")
    provenance = report.get("provenance") or {}
    if provenance.get("producer_binding_mode") != "LEGACY_ATTESTED":
        raise ValueError("new Validator report does not preserve LEGACY_ATTESTED producer mode")
    if provenance.get("legacy_producer_binding_sha256") != legacy_binding_sha256:
        raise ValueError("new Validator report does not bind the exact LegacyProducerBinding")
    return {
        "schema_version": report["schema_version"],
        "validator_id": report["validator_id"],
        "status": report["status"],
        "report_id": report_id,
        "output_report_sha256": report_digest,
        "report_file_sha256": actual_file_sha,
        "structure_sha256": expected_structure_sha256,
        "candidate_id": expected_candidate_id,
    }


def verify_legacy_attestation_record(
    attestation: Mapping[str, Any], *, trust_store_path: str | Path,
    now: datetime | None = None,
) -> dict:
    """Re-verify the complete content and signer proof every time an import is attempted."""
    if attestation.get("schema_version") != ATTESTATION_SCHEMA_VERSION:
        raise PermissionError("unsupported LegacyProducerAttestation schema")
    supplied_record_sha = _digest(attestation.get("attestation_sha256"), "attestation_sha256")
    record_body = {key: value for key, value in attestation.items() if key != "attestation_sha256"}
    if canonical_sha256(record_body) != supplied_record_sha:
        raise PermissionError("LegacyProducerAttestation content SHA-256 mismatch")
    try:
        from jsonschema import Draft202012Validator, FormatChecker
        schema_path = Path(__file__).resolve().parents[2] / "docs" / "architecture" / "schemas" / "legacy-producer-attestation.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        errors = list(Draft202012Validator(
            schema, format_checker=FormatChecker(),
        ).iter_errors(dict(attestation)))
        if errors:
            raise PermissionError(
                "LegacyProducerAttestation schema validation failed: "
                + "; ".join(item.message for item in errors[:10])
            )
    except PermissionError:
        raise
    except Exception as exc:
        raise PermissionError("LegacyProducerAttestation schema verifier unavailable: " + type(exc).__name__) from exc
    payload_body = {
        key: value for key, value in attestation.items()
        if key not in {
            "authorization", "attestation_payload_sha256", "attestation_sha256",
            "ledger_revision", "previous_attestation_sha256",
        }
    }
    payload_sha = canonical_sha256(payload_body)
    if _digest(attestation.get("attestation_payload_sha256"), "attestation_payload_sha256") != payload_sha:
        raise PermissionError("LegacyProducerAttestation signed payload SHA-256 mismatch")
    if (
        attestation.get("attestation_kind") != "POST_HOC_LEGACY_BINDING"
        or attestation.get("attestation_status") != "COMPLETE"
        or not (attestation.get("eligibility") or {}).get("import_eligible")
    ):
        raise PermissionError("LegacyProducerAttestation is incomplete or ineligible")
    flags = attestation.get("approval_state") or {}
    if any(flags.get(key) is not False for key in (
        "official_historical_candidate_selection", "scientific_approval",
        "artifact_approval", "freeze",
    )):
        raise PermissionError("LegacyProducerAttestation must keep all historical/approval flags false")
    producer = attestation.get("producer") or {}
    authorization = attestation.get("authorization")
    if not isinstance(authorization, Mapping):
        raise PermissionError("LegacyProducerAttestation has no verified authorization proof")
    verified = verify_authorization_envelope(
        authorization,
        trust_store_path=trust_store_path,
        expected_payload_sha256=payload_sha,
        project_id=str(producer.get("project_id") or ""),
        producer_project_run_id=str(producer.get("project_run_id") or ""),
        target_id=str(producer.get("target_id") or ""),
        attestation_id=str(attestation.get("attestation_id") or ""),
        now=now,
    )
    independent = attestation.get("independent_validator") or {}
    if independent.get("status") != "PASS" or not independent.get("report_file_sha256"):
        raise PermissionError("LegacyProducerAttestation lacks a PASS independent read-back receipt")
    return {
        "attestation_id": str(attestation.get("attestation_id") or ""),
        "attestation_sha256": supplied_record_sha,
        "attestation_payload_sha256": payload_sha,
        "authorization": verified,
        "producer_binding_mode": "LEGACY_ATTESTED",
    }


def persist_attestation_append_only(producer_run_root: str | Path, attestation: Mapping[str, Any]) -> str:
    """Append a versioned sidecar revision; existing revisions are never replaced."""
    root = Path(producer_run_root).expanduser().resolve(strict=True)
    directory = root / "legacy_producer_attestations"
    if directory.is_symlink():
        raise ValueError("legacy attestation sidecar directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True)
    revisions = sorted(directory.glob("attestation_revision_*.json"))
    expected_index = 1
    previous_sha = None
    for path in revisions:
        if path.is_symlink() or path.name != f"attestation_revision_{expected_index:04d}.json":
            raise ValueError("legacy attestation ledger revisions are not a contiguous append-only sequence")
        prior = _read_json_bytes(path.read_bytes(), "prior LegacyProducerAttestation")
        try:
            supplied = _digest(prior.get("attestation_sha256"), "prior attestation SHA")
        except ValueError as exc:
            raise ValueError("prior LegacyProducerAttestation ledger entry was modified or is unverifiable") from exc
        body = {key: value for key, value in prior.items() if key != "attestation_sha256"}
        if canonical_sha256(body) != supplied:
            raise ValueError("prior LegacyProducerAttestation ledger entry has been modified")
        if prior.get("ledger_revision") != expected_index or prior.get("previous_attestation_sha256") != previous_sha:
            raise ValueError("prior LegacyProducerAttestation ledger chain is invalid")
        previous_sha = supplied
        expected_index += 1
    record = dict(attestation)
    record["ledger_revision"] = expected_index
    record["previous_attestation_sha256"] = previous_sha
    record.pop("attestation_sha256", None)
    record["attestation_sha256"] = canonical_sha256(record)
    path = directory / f"attestation_revision_{expected_index:04d}.json"
    payload = (json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    with path.open("xb") as stream:
        stream.write(payload)
        stream.flush()
    return path.relative_to(root).as_posix()


__all__ = [
    "ATTESTATION_SCHEMA_VERSION", "AUTHORIZATION_SCHEMA_VERSION",
    "TRUST_STORE_SCHEMA_VERSION", "LEGACY_BINDING_SCHEMA_VERSION",
    "canonical_json", "canonical_sha256", "sha256_bytes", "safe_run_file",
    "validate_local_binding_receipt", "verify_authorization_envelope",
    "make_legacy_producer_binding", "verify_legacy_binding_for_validator",
    "verify_validator_report_bytes", "verify_legacy_attestation_record",
    "persist_attestation_append_only",
]
