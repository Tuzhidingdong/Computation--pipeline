# Bounded Candidate-ID Resolver v1.0.0

## Purpose and trust boundary

The resolver consumes an already-generated, bounded candidate inventory. It can return an advisory order over the supplied candidate IDs and structured reason codes. It cannot generate a candidate, edit candidate content, select a scientific hypothesis by model preference, or approve/freeze anything.

The only callable operation in policy v1.0.0 is:

- Operation: `rank_candidate_ids`
- Python API: `pipeline_contracts.scientific_planning.candidate_resolver.resolve_candidate_ids`
- Result schema: `docs/architecture/schemas/candidate-resolution-result.schema.json`
- Schema version: `candidate_resolution_result/1.0.0`

LLM output is a strict object containing only:
- `ranked_candidate_ids`: a permutation of every supplied candidate ID, with no duplicates;
- `reason_codes_by_candidate`: allow-listed reason codes for those IDs;
- `evidence_ids_by_candidate`: IDs from the supplied EvidenceRefs only.

Free-form rationale, candidate objects, atom IDs, bonds, donor IDs, coordinates, charge/spin edits, provider IDs, scores, confidence values, approval flags and lifecycle mutations are not accepted in provider output. Evidence-related reason codes require at least one supplied EvidenceRef ID. An unknown ID, duplicate ID, missing ID, extra field, unsupported reason code or invented EvidenceRef makes the response unavailable; no partial ranking is retained.

The provider sees deep-copied candidate content for comparison, while the application retains its immutable input snapshot. The candidate's canonical SHA-256 is checked before and after the call. The model response cannot write to the candidate set.

## Input adapter boundary

Issues #96 and #97 have not yet published their ComponentPlan and StructureCandidateSet schemas at the time this branch was created. As required by Issue #98, this PR implements the bounded core against the fields defined here and leaves the raw-contract adapter explicitly pending. It does not guess either upstream field layout.

The normalized core currently accepts:
- ComponentPlan ID and SHA-256;
- StructureCandidateSet ID and SHA-256;
- candidate records shaped as `{candidate_id, content, content_sha256}`;
- the supplied EvidenceRefs and already-approved DecisionRecords;
- unresolved slot records shaped as `{slot_id, question, candidate_ids, evidence_ids}`;
- an explicit resolver policy and an optional injectable structured-output provider.

The candidate record content is hash-checked using the repository's existing `canonical_sha256`. The ComponentPlan and StructureCandidateSet parent hashes are format-checked and carried into result provenance; the future #96/#97 adapter must verify those parent object hashes against the published upstream object before calling this normalized core.

No raw ComponentPlan/StructureCandidateSet parser or implicit fallback is provided while the upstream schema is unpublished. The result marks `runtime_adapter_status=PENDING_UPSTREAM_SCHEMA_PUBLICATION`. The #90 integration lane must bind the published schemas through a separately reviewed adapter.

## Policy v1.0.0

The strict policy object requires:
- `policy_id` and `policy_version`;
- `allowed_operations` exactly `["rank_candidate_ids"]`;
- `model_ranking_enabled`;
- bounded `max_candidates` (1–128) and `max_unresolved_slots` (1–32);
- `timeout_seconds` (1–60).

Candidate payloads are additionally capped at 2 MiB. Additional policy keys are rejected.

An optional `deterministic_selection` has exactly `decision_id`, `decision_subject`, `candidate_id` and `applicable_scope`. It is not a free-form rule: the resolver accepts it only when it exactly matches an input DecisionRecord that:
1. validates against the repository's existing DecisionRecord schema;
2. has `status=APPROVED_BY_USER`, a non-null `approval_ref`, and a non-null `selected_value`;
3. has a non-policy-free selection mode (`A_EVIDENCE_OR_APPROVED_FACT` or `B_APPROVED_POLICY`);
4. selects the same candidate ID and has the exact configured subject and CandidateSet scope, and its candidate options exactly cover the current alternatives for that scope.

The resolver never turns a pending DecisionRecord into an approved one. The approved record must also list that candidate among its candidate options. An advisory LLM ordering can never satisfy deterministic selection.

## Scientific ambiguity and lifecycle

Unresolved scientific slots remain explicit. The caller passes each slot's options as candidate IDs only. The resolver emits pending records using the existing DecisionRecord structure and validates each against the existing schema. A multi-candidate set with no more specific unresolved slot receives a generic candidate-selection DecisionRecord rather than silently discarding alternatives.

Metal-core/topology, metal-site assignment, ligand identity, protonation, denticity, donor atom, bridging/terminal coordination, oxidation state, total charge and spin/multiplicity remain decision slots when upstream evidence/policy has not uniquely established them. A ranking, model confidence or generic score does not resolve them. No parity or steric heuristic is introduced.

The only accepted lifecycle is the existing Review → explicit Approval → Freeze path. The resolver returns proposed DecisionRecord data with `status=AWAITING_USER_APPROVAL`, `selected_value=null`, `requires_user_approval=true` and `approval_ref=null`. It has no API that writes an approval, freezes a candidate or makes a blocked ModelRecipe executable.

## Provider and no-model behavior

The provider is injected through the small callable protocol and receives a policy-bounded timeout. No credentials or provider-specific SDK are added here. The caller owns runtime secret configuration and transport setup.

- Policy disables model ranking: `DETERMINISTIC_ONLY`; all unresolved candidate IDs and pending decisions are retained.
- Policy enables ranking but no provider is configured: `BLOCKED / PROVIDER_NOT_CONFIGURED`.
- Provider timeout: `BLOCKED / PROVIDER_TIMEOUT`.
- Provider transport failure: `BLOCKED / PROVIDER_UNAVAILABLE`.
- Malformed or out-of-set provider output: `BLOCKED / MALFORMED_PROVIDER_RESPONSE`.
- Valid response: `RANKED_ADVISORY`; this remains advisory and does not populate `selected_candidate_ids`.

A blocked/unavailable result keeps the candidate options and unresolved DecisionRecords. It does not replace them with an invented default ranking.

## Hashes and provenance

Each candidate content hash is recomputed before use. The result records:
- parent ComponentPlan and StructureCandidateSet IDs/SHA-256;
- every candidate content SHA-256;
- the policy SHA-256;
- normalized input SHA-256 and output SHA-256;
- provider response SHA-256 when canonicalizable;
- input approved DecisionRecord IDs;
- resolver ID/version and the model ID when a valid model ranking exists;
- the pending adapter status and lifecycle handoff identifier.

The output SHA-256 is computed over the complete result with the output hash field omitted, avoiding self-reference.

## Test evidence and scope

`tests/scientific_planning/test_candidate_resolver.py` uses explicitly synthetic candidate payloads. It covers valid ranking, unknown/duplicate/incomplete IDs, invented EvidenceRefs, candidate hash tampering, topology/donor/charge/spin ambiguity, mutation isolation, no provider, timeout, deterministic no-model mode, pending-vs-approved DecisionRecord behavior, out-of-set slot references, extra output fields and stable hashes.

These tests do not claim real chemistry validation or upstream runtime integration. The raw schema adapters and an end-to-end Manifest → ComponentPlan → StructureCandidateSet → CandidateResolutionResult execution remain the #90 handoff after #96/#97 publish their stable schemas and APIs.
