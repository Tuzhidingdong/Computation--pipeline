"""Security regressions for non-destructive legacy producer attestations."""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from pipeline_contracts.scientific_planning.legacy_producer_attestation import (
    AUTHORIZATION_SCHEMA_VERSION,
    ATTESTATION_SCHEMA_VERSION,
    LEGACY_BINDING_SCHEMA_VERSION,
    LOCAL_RECEIPT_SCHEMA_VERSION,
    TRUST_STORE_SCHEMA_VERSION,
    canonical_json,
    canonical_sha256,
    make_legacy_producer_binding,
    persist_attestation_append_only,
    validate_local_binding_receipt,
    verify_authorization_envelope,
    verify_legacy_attestation_record,
    verify_legacy_binding_for_validator,
    verify_validator_report_bytes,
)


PROJECT_ID = "SYNTHETIC_TEST_PROJECT_241"
RUN_ID = "SYNTHETIC_TEST_PRODUCER_RUN_241"
TARGET_ID = "SYNTHETIC_TEST_TARGET_241"
CANDIDATE_SET_ID = "SYNTHETIC_TEST_CANDIDATE_SET_241"
CANDIDATE_ID = "SYNTHETIC_TEST_CANDIDATE_241"
SELECTION_SHA = "a" * 64
MANIFEST_SHA = "b" * 64
INVENTORY_SHA = "c" * 64
CANDIDATE_SET_SHA = "d" * 64
CANDIDATE_SHA = "e" * 64
STRUCTURE_SHA = "f" * 64
RECEIPT_CONTENT_SHA = "1" * 64
RECEIPT_FILE_SHA = "2" * 64
VALIDATOR_FILE_SHA = "3" * 64


def _ref() -> dict:
    return {
        "evidence_id": "SYNTHETIC_TEST_EVIDENCE_241",
        "source_type": "SYNTHETIC_TEST",
        "source_uri": "synthetic://issue241/evidence",
        "source_sha256": "4" * 64,
        "locator": {"kind": "fixture", "value": "synthetic-source-page-1"},
    }


def _receipt_bytes() -> bytes:
    body = {
        "schema_version": LOCAL_RECEIPT_SCHEMA_VERSION,
        "status": "FOR_REVIEW_ONLY",
        "classification": "LOCAL_EXECUTION_BINDING",
        "project_id": PROJECT_ID,
        "project_run_binding": {
            "project_run_id": RUN_ID,
            "manifest": {
                "manifest_id": "SYNTHETIC_TEST_MANIFEST_241",
                "project_run_id": RUN_ID,
                "sha256": MANIFEST_SHA,
            },
            "inventory": {
                "inventory_id": "SYNTHETIC_TEST_INVENTORY_241",
                "project_run_id": RUN_ID,
                "sha256": INVENTORY_SHA,
                "selected_target_id": TARGET_ID,
            },
            "selection": {
                "selection_id": "SYNTHETIC_TEST_SELECTION_241",
                "project_run_id": RUN_ID,
                "sha256": SELECTION_SHA,
                "selected_target_id": TARGET_ID,
            },
        },
        "selected_target_id": TARGET_ID,
        "selected_candidate_id": CANDIDATE_ID,
        "candidate_set_id": CANDIDATE_SET_ID,
        "candidate_set_sha256": CANDIDATE_SET_SHA,
    }
    body["receipt_sha256"] = canonical_sha256(body)
    return canonical_json(body).encode("utf-8")


def _verified_local_receipt() -> dict:
    raw = _receipt_bytes()
    return validate_local_binding_receipt(
        raw,
        expected_file_sha256=hashlib.sha256(raw).hexdigest(),
        project_id=PROJECT_ID,
        project_run_id=RUN_ID,
        target_id=TARGET_ID,
        manifest_sha256=MANIFEST_SHA,
        inventory_sha256=INVENTORY_SHA,
        selection_sha256=SELECTION_SHA,
        candidate_set_id=CANDIDATE_SET_ID,
        candidate_set_sha256=CANDIDATE_SET_SHA,
        candidate_id=CANDIDATE_ID,
    )


def _candidate_set() -> dict:
    return {
        "candidate_set_id": CANDIDATE_SET_ID,
        "candidate_set_sha256": CANDIDATE_SET_SHA,
        "geometry_candidates": [{
            "candidate_id": CANDIDATE_ID,
            "candidate_sha256": CANDIDATE_SHA,
        }],
    }


def _binding() -> dict:
    ref = _ref()
    attestation = {
        "attestation_id": "legacy-cu13-attestation-SYNTHETIC_TEST",
        "producer": {
            "project_id": PROJECT_ID,
            "project_run_id": RUN_ID,
            "target_id": TARGET_ID,
        },
        "historical_records": {
            "selection": {
                "schema_version": "structure-selection/v1",
                "status": "CONFIRMED",
                "sha256": SELECTION_SHA,
                "selected_target_ids": [TARGET_ID],
                "candidate_bound": False,
            },
        },
        "original_local_binding_receipt": _verified_local_receipt(),
        "candidate_set": {
            "candidate_set_id": CANDIDATE_SET_ID,
            "candidate_set_sha256": CANDIDATE_SET_SHA,
        },
        "candidate": {
            "candidate_id": CANDIDATE_ID,
            "candidate_sha256": CANDIDATE_SHA,
        },
        "structure": {
            "relative_path": "builder/structure.extxyz",
            "sha256": STRUCTURE_SHA,
            "size_bytes": 6610,
            "embedded_project_run_binding": {
                "project_run_id": RUN_ID,
                "manifest": {"manifest_id": "SYNTHETIC_TEST_MANIFEST_241", "project_run_id": RUN_ID, "sha256": MANIFEST_SHA},
                "inventory": {"inventory_id": "SYNTHETIC_TEST_INVENTORY_241", "project_run_id": RUN_ID, "sha256": INVENTORY_SHA},
                "selection": {"selection_id": "SYNTHETIC_TEST_SELECTION_241", "project_run_id": RUN_ID, "sha256": SELECTION_SHA, "selected_candidate_id": CANDIDATE_ID, "selected_target_id": TARGET_ID},
            },
        },
        "source_evidence_refs": [ref],
    }
    return make_legacy_producer_binding(attestation)


def _make_trust_store(tmp_path, *, scopes=None, status="ACTIVE"):
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    trust_store = {
        "schema_version": TRUST_STORE_SCHEMA_VERSION,
        "trusted_signers": [{
            "provider_id": "SYNTHETIC_TEST_OWNER_IDENTITY_PROVIDER",
            "key_id": "SYNTHETIC_TEST_OWNER_KEY_241",
            "signer_identity": "SYNTHETIC_TEST_PROJECT_OWNER",
            "signer_authority": "PROJECT_OWNER",
            "status": status,
            "public_key_ed25519_base64": base64.b64encode(public_key).decode("ascii"),
            "authorized_scopes": scopes or [{
                "project_id": PROJECT_ID,
                "producer_project_run_id": RUN_ID,
                "target_id": TARGET_ID,
            }],
        }],
    }
    path = tmp_path / "legacy-attestation-trust-store.json"
    path.write_text(json.dumps(trust_store, sort_keys=True), encoding="utf-8")
    return private_key, path


def _sign_claim(private_key, claim):
    signature = private_key.sign(canonical_json(claim).encode("utf-8"))
    return base64.b64encode(signature).decode("ascii")


def _complete_attestation(tmp_path):
    private_key, trust_path = _make_trust_store(tmp_path)
    now = datetime.now(timezone.utc)
    attestation = {
        "schema_version": ATTESTATION_SCHEMA_VERSION,
        "attestation_id": "legacy-cu13-attestation-SYNTHETIC_TEST_SIGNED",
        "attestation_kind": "POST_HOC_LEGACY_BINDING",
        "attestation_status": "COMPLETE",
        "created_at": now.isoformat(),
        "producer": {
            "project_id": PROJECT_ID,
            "project_run_id": RUN_ID,
            "target_id": TARGET_ID,
        },
        "historical_records": {
            "manifest": {"schema_version": "1.0.0", "status": "PERSISTED", "sha256": MANIFEST_SHA},
            "inventory": {"schema_version": "structure-inventory/v1", "status": "PERSISTED", "sha256": INVENTORY_SHA, "file_sha256": "5" * 64},
            "selection": {
                "schema_version": "structure-selection/v1",
                "status": "CONFIRMED",
                "sha256": SELECTION_SHA,
                "file_sha256": "6" * 64,
                "selected_target_ids": [TARGET_ID],
                "candidate_bound": False,
            },
        },
        "original_local_binding_receipt": {
            "schema_version": LOCAL_RECEIPT_SCHEMA_VERSION,
            "status": "FOR_REVIEW_ONLY",
            "classification": "LOCAL_EXECUTION_BINDING",
            "file_sha256": RECEIPT_FILE_SHA,
            "content_sha256": RECEIPT_CONTENT_SHA,
        },
        "candidate_set": {
            "candidate_set_id": CANDIDATE_SET_ID,
            "candidate_set_sha256": CANDIDATE_SET_SHA,
            "relative_path": "candidate_sets/source.json",
            "file_sha256": "7" * 64,
        },
        "candidate": {
            "candidate_id": CANDIDATE_ID,
            "candidate_sha256": CANDIDATE_SHA,
            "composition": {"Cu": 13},
            "atom_count": 13,
            "geometry_family": "icosahedron",
        },
        "structure": {
            "relative_path": "builder/cu13.extxyz",
            "path_scope": "PRODUCER_RUN",
            "sha256": STRUCTURE_SHA,
            "size_bytes": 6610,
            "format_id": "extxyz",
            "embedded_project_run_binding": {},
        },
        "original_validator_receipt": {
            "relative_path": "validator/original.json",
            "file_sha256": "8" * 64,
            "recorded_report_id": "validation-report-OLD_RECORDED",
            "recorded_output_report_sha256": "9" * 64,
            "recomputed_report_id": "validation-report-NEW_RECOMPUTED",
            "recomputed_output_report_sha256": "0" * 64,
            "self_consistency": "RECORDED_DIGEST_MISMATCH",
        },
        "independent_validator": {
            "status": "PASS",
            "validator_id": "validate_finite_cluster_build_readback",
            "report_id": "validation-report-SYNTHETIC_TEST",
            "output_report_sha256": "a" * 64,
            "report_file_sha256": VALIDATOR_FILE_SHA,
            "relative_path": "legacy_producer_attestations/validator_reports/report.json",
            "linked_original_validator_receipt_file_sha256": "8" * 64,
        },
        "source_evidence_refs": [_ref()],
        "verification": {
            "software": "SYNTHETIC_TEST registered Validator",
            "pipeline_commit": "SYNTHETIC_TEST_COMMIT",
            "verified_at": now.isoformat(),
            "blockers": [],
        },
        "eligibility": {"import_eligible": True, "reasons": []},
        "approval_state": {
            "official_historical_candidate_selection": False,
            "scientific_approval": False,
            "artifact_approval": False,
            "freeze": False,
        },
        "authorization": None,
        "attestation_payload_sha256": "",
    }
    payload_body = {
        key: value for key, value in attestation.items()
        if key not in {
            "authorization", "attestation_payload_sha256", "attestation_sha256",
            "ledger_revision", "previous_attestation_sha256",
        }
    }
    payload_sha = canonical_sha256(payload_body)
    attestation["attestation_payload_sha256"] = payload_sha
    claim = {
        "schema_version": AUTHORIZATION_SCHEMA_VERSION,
        "provider_id": "SYNTHETIC_TEST_OWNER_IDENTITY_PROVIDER",
        "key_id": "SYNTHETIC_TEST_OWNER_KEY_241",
        "signer_identity": "SYNTHETIC_TEST_PROJECT_OWNER",
        "signer_authority": "PROJECT_OWNER",
        "authorization_ref": "SYNTHETIC_TEST_OWNER_AUTHORIZATION_241",
        "project_id": PROJECT_ID,
        "producer_project_run_id": RUN_ID,
        "target_id": TARGET_ID,
        "attestation_id": attestation["attestation_id"],
        "attestation_payload_sha256": payload_sha,
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(days=1)).isoformat(),
    }
    attestation["authorization"] = {
        **claim,
        "signature_ed25519_base64": _sign_claim(private_key, claim),
    }
    attestation["ledger_revision"] = 1
    attestation["previous_attestation_sha256"] = None
    attestation["attestation_sha256"] = canonical_sha256(attestation)
    return attestation, private_key, trust_path, claim


def test_local_binding_receipt_is_only_a_local_non_official_binding():
    raw = _receipt_bytes()
    receipt = _verified_local_receipt()
    assert receipt["status"] == "FOR_REVIEW_ONLY"
    assert receipt["classification"] == "LOCAL_EXECUTION_BINDING"
    assert receipt["historical_official_selection_sha256"] == SELECTION_SHA
    assert receipt["file_sha256"] == hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError, match="file SHA-256 mismatch"):
        validate_local_binding_receipt(
            raw,
            expected_file_sha256="0" * 64,
            project_id=PROJECT_ID,
            project_run_id=RUN_ID,
            target_id=TARGET_ID,
            manifest_sha256=MANIFEST_SHA,
            inventory_sha256=INVENTORY_SHA,
            selection_sha256=SELECTION_SHA,
            candidate_set_id=CANDIDATE_SET_ID,
            candidate_set_sha256=CANDIDATE_SET_SHA,
            candidate_id=CANDIDATE_ID,
        )


def test_legacy_binding_keeps_official_selection_target_only():
    binding = _binding()
    result = verify_legacy_binding_for_validator(
        binding,
        project_id=PROJECT_ID,
        project_run_id=RUN_ID,
        target_id=TARGET_ID,
        candidate_set=_candidate_set(),
        candidate_id=CANDIDATE_ID,
        structure_sha256=STRUCTURE_SHA,
        structure_size_bytes=6610,
        source_evidence_refs=[_ref()],
        official_selection={
            "schema_version": "structure-selection/v1",
            "status": "CONFIRMED",
            "selection_sha256": SELECTION_SHA,
            "selected_target_ids": [TARGET_ID],
            "candidate_selection_status": "NOT_SELECTED",
        },
    )
    assert result["producer_binding_mode"] == "LEGACY_ATTESTED"
    assert result["historical_selection_mode"] == "TARGET_ONLY"

    forged_selection = {
        "schema_version": "structure-selection/v1",
        "status": "CONFIRMED",
        "selection_sha256": SELECTION_SHA,
        "selected_target_ids": [TARGET_ID],
        "selected_candidate_id": CANDIDATE_ID,
    }
    with pytest.raises(ValueError, match="target-only"):
        verify_legacy_binding_for_validator(
            binding,
            project_id=PROJECT_ID,
            project_run_id=RUN_ID,
            target_id=TARGET_ID,
            candidate_set=_candidate_set(),
            candidate_id=CANDIDATE_ID,
            structure_sha256=STRUCTURE_SHA,
            structure_size_bytes=6610,
            source_evidence_refs=[_ref()],
            official_selection=forged_selection,
        )


def test_new_validator_report_checks_persisted_digest_and_exact_structure():
    report = {
        "schema_version": "StructureValidationReport/1.0.0",
        "validator_id": "validate_finite_cluster_build_readback",
        "operation_id": "validate_finite_cluster_build_readback",
        "status": "PASS",
        "candidate_id": CANDIDATE_ID,
        "violations": [],
        "blockers": [],
        "input_sha256s": {
            "manifest": MANIFEST_SHA,
            "inventory": INVENTORY_SHA,
            "selection": SELECTION_SHA,
            "candidate_set": CANDIDATE_SET_SHA,
            "legacy_producer_binding": "b" * 64,
        },
        "output_sha256s": {"builder_structure": STRUCTURE_SHA},
        "provenance": {
            "producer_binding_mode": "LEGACY_ATTESTED",
            "legacy_producer_binding_sha256": "b" * 64,
        },
    }
    report["report_id"] = "validation-report-" + canonical_sha256(report)[:24]
    report["output_report_sha256"] = canonical_sha256(report)
    raw = canonical_json(report).encode("utf-8")
    summary = verify_validator_report_bytes(
        raw,
        expected_file_sha256=hashlib.sha256(raw).hexdigest(),
        expected_structure_sha256=STRUCTURE_SHA,
        expected_candidate_id=CANDIDATE_ID,
        expected_manifest_sha256=MANIFEST_SHA,
        expected_inventory_sha256=INVENTORY_SHA,
        expected_selection_sha256=SELECTION_SHA,
        expected_candidate_set_sha256=CANDIDATE_SET_SHA,
        legacy_binding_sha256="b" * 64,
    )
    assert summary["status"] == "PASS"
    report["output_sha256s"]["builder_structure"] = "0" * 64
    report["report_id"] = "validation-report-" + canonical_sha256({
        key: value for key, value in report.items()
        if key not in {"report_id", "output_report_sha256"}
    })[:24]
    report["output_report_sha256"] = canonical_sha256({
        key: value for key, value in report.items() if key != "output_report_sha256"
    })
    tampered = canonical_json(report).encode("utf-8")
    with pytest.raises(ValueError, match="output SHA"):
        verify_validator_report_bytes(
            tampered,
            expected_file_sha256=hashlib.sha256(tampered).hexdigest(),
            expected_structure_sha256=STRUCTURE_SHA,
            expected_candidate_id=CANDIDATE_ID,
            expected_manifest_sha256=MANIFEST_SHA,
            expected_inventory_sha256=INVENTORY_SHA,
            expected_selection_sha256=SELECTION_SHA,
            expected_candidate_set_sha256=CANDIDATE_SET_SHA,
            legacy_binding_sha256="b" * 64,
        )


def test_owner_authorization_requires_exact_ed25519_scope_and_active_trust(tmp_path):
    attestation, _, trust_path, _ = _complete_attestation(tmp_path)
    verified = verify_legacy_attestation_record(attestation, trust_store_path=trust_path)
    assert verified["producer_binding_mode"] == "LEGACY_ATTESTED"
    assert verified["authorization"]["signature_algorithm"] == "Ed25519"

    private_key, wrong_scope_path = _make_trust_store(
        tmp_path,
        scopes=[{
            "project_id": "SYNTHETIC_TEST_OTHER_PROJECT",
            "producer_project_run_id": RUN_ID,
            "target_id": TARGET_ID,
        }],
    )
    with pytest.raises(PermissionError, match="TRUST_ANCHOR_UNAVAILABLE"):
        verify_legacy_attestation_record(attestation, trust_store_path=wrong_scope_path)

    _, revoked_path = _make_trust_store(tmp_path, status="REVOKED")
    with pytest.raises(PermissionError, match="TRUST_ANCHOR_UNAVAILABLE"):
        verify_legacy_attestation_record(attestation, trust_store_path=revoked_path)


def test_expired_or_missing_trust_store_fails_closed(tmp_path):
    private_key, trust_path = _make_trust_store(tmp_path)
    now = datetime.now(timezone.utc)
    claim = {
        "schema_version": AUTHORIZATION_SCHEMA_VERSION,
        "provider_id": "SYNTHETIC_TEST_OWNER_IDENTITY_PROVIDER",
        "key_id": "SYNTHETIC_TEST_OWNER_KEY_241",
        "signer_identity": "SYNTHETIC_TEST_PROJECT_OWNER",
        "signer_authority": "PROJECT_OWNER",
        "authorization_ref": "SYNTHETIC_TEST_OWNER_AUTHORIZATION_241",
        "project_id": PROJECT_ID,
        "producer_project_run_id": RUN_ID,
        "target_id": TARGET_ID,
        "attestation_id": "SYNTHETIC_TEST_EXPIRED",
        "attestation_payload_sha256": "c" * 64,
        "issued_at": (now - timedelta(days=2)).isoformat(),
        "expires_at": (now - timedelta(days=1)).isoformat(),
    }
    envelope = {
        **claim,
        "signature_ed25519_base64": _sign_claim(private_key, claim),
    }
    with pytest.raises(PermissionError, match="EXPIRED"):
        verify_authorization_envelope(
            envelope,
            trust_store_path=trust_path,
            expected_payload_sha256="c" * 64,
            project_id=PROJECT_ID,
            producer_project_run_id=RUN_ID,
            target_id=TARGET_ID,
            attestation_id="SYNTHETIC_TEST_EXPIRED",
        )
    fresh_claim = dict(claim)
    fresh_claim["attestation_id"] = "SYNTHETIC_TEST_MISSING_TRUST"
    fresh_claim["issued_at"] = now.isoformat()
    fresh_claim["expires_at"] = (now + timedelta(days=1)).isoformat()
    fresh_envelope = {
        **fresh_claim,
        "signature_ed25519_base64": _sign_claim(private_key, fresh_claim),
    }
    with pytest.raises(PermissionError, match="TRUST_STORE_UNAVAILABLE"):
        verify_authorization_envelope(
            fresh_envelope,
            trust_store_path=tmp_path / "missing-trust.json",
            expected_payload_sha256="c" * 64,
            project_id=PROJECT_ID,
            producer_project_run_id=RUN_ID,
            target_id=TARGET_ID,
            attestation_id="SYNTHETIC_TEST_MISSING_TRUST",
        )


def test_attestation_signature_and_record_hash_are_reverified_on_every_read(tmp_path):
    attestation, _, trust_path, _ = _complete_attestation(tmp_path)
    verified = verify_legacy_attestation_record(attestation, trust_store_path=trust_path)
    assert verified["attestation_id"] == attestation["attestation_id"]
    tampered = json.loads(json.dumps(attestation))
    tampered["candidate"]["candidate_sha256"] = "0" * 64
    with pytest.raises(PermissionError, match="content SHA-256 mismatch"):
        verify_legacy_attestation_record(tampered, trust_store_path=trust_path)


def test_attestation_ledger_is_append_only_and_detects_rewrite(tmp_path):
    run_root = tmp_path / "producer-run"
    run_root.mkdir()
    first = {"attestation_id": "SYNTHETIC_TEST_REVISION_1", "attestation_status": "INCOMPLETE"}
    first_path = run_root / persist_attestation_append_only(run_root, first)
    first_record = json.loads(first_path.read_text(encoding="utf-8"))
    second = {"attestation_id": "SYNTHETIC_TEST_REVISION_2", "attestation_status": "INCOMPLETE"}
    second_path = run_root / persist_attestation_append_only(run_root, second)
    second_record = json.loads(second_path.read_text(encoding="utf-8"))
    assert first_record["ledger_revision"] == 1
    assert second_record["ledger_revision"] == 2
    assert second_record["previous_attestation_sha256"] == first_record["attestation_sha256"]

    first_path.write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="modified"):
        persist_attestation_append_only(run_root, {
            "attestation_id": "SYNTHETIC_TEST_REVISION_3",
            "attestation_status": "INCOMPLETE",
        })
