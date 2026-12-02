# Issue #241 — LegacyProducerAttestation / 1.0.0

This path is deliberately separate from the current producer/consumer Selection contract.
It supports a **post-hoc, non-destructive proof** for a historical producer Run whose
official Selection is still target-only. It does not promote the historical Selection,
the local QA receipt, or the producer Validator report into an official candidate
selection or approval.

## Safety model

- The original Manifest, Inventory, Selection, CandidateSet, extxyz and original
  Validator receipt are read-only inputs. The original Validator receipt's recorded
  and recomputed `report_id` / `output_report_sha256` are both retained; a mismatch is
  recorded as `RECORDED_DIGEST_MISMATCH`, never repaired in place.
- The old local receipt is accepted only as
  `LOCAL_EXECUTION_BINDING / FOR_REVIEW_ONLY`. Its raw file SHA and canonical content
  SHA are independently checked. It is never written into the official Selection.
- Candidate-level legacy identity lives in a separate
  `LegacyProducerBinding/1.0.0` object. The official producer Selection remains
  `selected_target_ids=[target_id]` with no candidate identity fields.
- The registered `validate_finite_cluster_build_readback` operation rereads the
  unchanged extxyz bytes and persists a **new** canonical Validator report in the
  attestation sidecar directory. Only this new PASS report may support import.
- An operator-provisioned Ed25519 trust store is required. The trust store must name
  one ACTIVE signer key and an exact `project_id + producer_project_run_id + target_id`
  scope. Wildcard scopes are not supported. A signer callback must sign the canonical
  UTF-8 JSON authorization claim. Missing trust store, signer, valid signature,
  source EvidenceRefs or new Validator PASS leaves the sidecar INCOMPLETE/ineligible.
- Import is a second, explicit consumer-Run operation. It requires a modern official
  candidate-bound consumer Selection and unchanged matching EvidenceRefs in both
  producer and consumer Inventories. It creates only
  `IMPORTED_PENDING_UNAPPROVED`; it does not run Builder, register an Artifact, mark
  Model Generate/Validate complete, approve science, or Freeze.

## Operator trust store

Provision the file outside Project Run directories with restrictive OS permissions.
Example structure (replace all synthetic values using the Owner's identity provider):

```json
{
  "schema_version": "LegacyProducerAttestationTrustStore/1.0.0",
  "trusted_signers": [
    {
      "provider_id": "owner-identity-provider",
      "key_id": "project-owner-ed25519-key-2026",
      "signer_identity": "verified-project-owner-subject",
      "signer_authority": "PROJECT_OWNER",
      "status": "ACTIVE",
      "public_key_ed25519_base64": "<32-byte Ed25519 public key in base64>",
      "authorized_scopes": [
        {
          "project_id": "<exact Project ID>",
          "producer_project_run_id": "<exact producer Run ID>",
          "target_id": "<exact target ID>"
        }
      ]
    }
  ]
}
```

For an authorized delegate use `signer_authority: "AUTHORIZED_DELEGATE"` only when
the trust provider explicitly provisions that identity and exact scope. Do not put
private keys in the repository, Project Run, attestation, workflow logs, or CI
secrets. The signer callback receives a canonical claim dictionary and returns the
base64-encoded 64-byte Ed25519 signature over
`canonical_json(claim).encode("utf-8")`.

## API sequence

The application entrypoint exposes these two explicit APIs:

```python
attestation_result = pipeline.attest_legacy_producer_candidate(
    source_run_id=producer_run_id,
    target_id=target_id,
    candidate_set_path="structure_candidate_sets/<candidate-set-id>.json",
    source_structure_path="<producer-run-relative-path-to-extxyz>",
    original_validator_receipt_path="<producer-run-relative-path-to-original-validator.json>",
    local_binding_receipt_path="<read-only-local-qa-receipt-path>",
    expected_local_binding_receipt_file_sha256="<pinned raw local receipt SHA-256>",
    expected_candidate_set_id="<pinned CandidateSet ID>",
    expected_candidate_set_sha256="<pinned CandidateSet SHA-256>",
    candidate_id="<pinned candidate ID>",
    expected_candidate_sha256="<pinned candidate SHA-256>",
    expected_structure_sha256="<pinned extxyz SHA-256>",
    expected_structure_size_bytes=<pinned byte count>,
    expected_original_validator_receipt_file_sha256="<pinned original receipt file SHA-256>",
    trust_store_path="<operator-provisioned trust-store path>",
    authorization_signer=owner_identity_provider.sign_ed25519,
    provider_id="<trusted provider ID>",
    key_id="<ACTIVE trust-store key ID>",
    signer_identity="<verified Owner/delegate identity>",
    signer_authority="PROJECT_OWNER",
    authorization_ref="<durable Owner authorization reference>",
    expires_at="<timezone-aware ISO-8601 expiry>",
)

# Only for a COMPLETE, verified attestation and a separately prepared consumer Run:
import_result = pipeline.import_legacy_attested_structure_candidate(
    consumer_run_id,
    source_run_id=producer_run_id,
    attestation_path=attestation_result["attestation_path"],
    expected_attestation_sha256=attestation_result["attestation_file_sha256"],
    trust_store_path="<same operator-provisioned trust-store path>",
)
```

The signer is an injected provider integration, not a local boolean approval callback.
The import API revalidates the attestation signature and trust scope, all source byte
identities, the original receipt's unchanged bytes, the new Validator report's
persisted digest/report ID, official target-only producer Selection, and same-target
EvidenceRef custody before it writes any consumer-side record.

## Current #206 gate

A known #219 audit finding is that a CandidateSet source EvidenceRef is not retained
unchanged by the historical Inventory target. This implementation intentionally
records `CANDIDATE_SET_EVIDENCEREF_NOT_RETAINED_BY_OFFICIAL_INVENTORY_TARGET` and does
not run the independent Validator or enable import until that custody gap is resolved
through legitimate source evidence and a new official Inventory revision. It does
not patch the old Selection or manufacture a replacement EvidenceRef.

The online repository also does not contain a provisioned Owner trust root or private
signing integration. With no trust store/signer supplied at runtime, the attestation
is written as `INCOMPLETE` with `TRUST_STORE_NOT_CONFIGURED` and/or
`TRUSTED_ED25519_SIGNER_NOT_CONFIGURED`; the import verifier rejects it. Synthetic
keypair tests exercise the cryptographic contract only and are not authorization for
the real Project.

All four approval fields remain false:
`official_historical_candidate_selection`,
`scientific_approval`, `artifact_approval`, and `freeze`.
