# Finite-cluster Candidate Resolver Adapter v1

## Purpose and boundary

This adapter connects the already-published finite-cluster candidate registry to the existing ID-only Resolver. It does not generate candidates, rewrite constructor parameters, choose a scientifically preferred geometry, create coordinates, or approve/freeze a model.

Public Python entry point:

```python
from pipeline_contracts.scientific_planning.finite_cluster_candidate_resolver import (
    resolve_finite_cluster_candidate_set,
)
```

The adapter delegates ranking and DecisionRecord lifecycle checks to
`pipeline_contracts.scientific_planning.candidate_resolver.resolve_candidate_ids`.
The existing Resolver core is not copied or modified by this change.

## Pinned input contracts

The adapter accepts these exact v1 objects:

| Input | Contract | Pinned source |
|---|---|---|
| `semantic_intent` | `semantic_intent/1.0.0` | Issue #196 / PR #202, `pipeline_contracts/scientific_planning/semantic_intent_frontend.py`, blob `0c61fc1ddb8ac660ba52b76a0e68e562ea57927e`; canonical `intent_id` + `intent_sha256`, full source EvidenceRefs and source excerpt digests |
| `component_plan` | `component_plan/1.0.0` | PR #193, `schemas/component_plan.schema.json`, blob `cf8b3734717ad251a797a1c060a7618d019b84fa` |
| `candidate_set` | `finite_cluster_candidate_set/1.0.0` | PR #117, `docs/architecture/schemas/finite-cluster-candidate-set.schema.json`, blob `e3717daae14ac67fd7f177e9d675b76e9cf91b7c` |

The upstream PRs remain independently reviewable. This adapter does not edit their branches or duplicate their schema owners' implementations. The adapter pins the v1 field sets and performs cross-object checks at the integration boundary.

The upstream CandidateSet v1 contract currently represents unary finite clusters (`is_alloy=false`). Alloy/site-ordering alternatives and coordinate publication are outside this adapter version.

## Parent binding

Callers supply `parent_refs` with exactly these fields:

```json
{
  "semantic_intent_id": "...",
  "semantic_intent_sha256": "...",
  "component_plan_id": "...",
  "component_plan_sha256": "...",
  "candidate_set_id": "...",
  "candidate_set_sha256": "...",
  "project_id": "...",
  "project_run_id": "..."
}
```

All IDs and SHA-256 values must exactly match the supplied immutable parent objects. The ComponentPlan project ID and Project Run ID are the lineage authority for this boundary; SemanticIntent v1 deliberately does not duplicate Project/Run identifiers. Every SemanticIntent EvidenceRef must be an exact full-object match in the same-Run ComponentPlan EvidenceRef set. CandidateSet EvidenceRefs must also be exact members of that ComponentPlan set. The adapter verifies the SemanticIntent canonical body SHA/ID, source excerpt identity digest, per-claim EvidenceRef bindings, execution-authority flags, and the exact parameter-projection/source/unresolved-slot correspondence.

Each CandidateSet EvidenceRef must be the exact same EvidenceRef object in the ComponentPlan for that Project Run. The formula EvidenceRef, explicit shape EvidenceRef, and any additional candidate EvidenceRefs are checked. Candidate IDs and fingerprints are recomputed from candidate content; the CandidateSet ID and SHA are recomputed from the full set body. ComponentPlan, SemanticIntent and CandidateSet hashes are rechecked after provider execution, including the caller-owned input objects rather than only defensive copies.

The shared EvidenceRef schema adds two backward-compatible enum values required by the published finite-cluster intake path: `source_type=owner_intake` and `locator.kind=line`. These values are preserved exactly; the adapter never relabels Owner Intake evidence as a generic document or rewrites its locator. The three upstream contracts are consumed as separate typed objects; the adapter does not confuse the older Resolver PlanningMetadata/ScientificIntent object with the Issue #196 SemanticIntent frontend output.

## Resolver behavior

The adapter derives bounded unresolved slots from the finite-cluster uncertainty fields in ComponentPlan and CandidateSet. It also preserves exact same-Run EvidenceRefs cited by those slots and relevant finite-cluster source facts. EvidenceRefs from unrelated planning topics are not sent to the ranking provider.

The provider sees only:
- The closed set of Candidate IDs.
- Immutable descriptions projected from each candidate: constructor/version, shape/family, formula/composition, atom count and existing constructor parameters, plus the candidate content SHA. The adapter first validates the full published GeometryCandidate field set and the per-constructor parameter allowlist (Icosahedron shells, Decahedron p/q/r, Octahedron length/cutoff, or the evidence-bound Wulff parameter set); count probes must explicitly state that no coordinates were exported.
- Exact relevant source EvidenceRefs and concise source-backed snippets.
- The unresolved slots, their complete Candidate ID lists and their evidence IDs.

It does not receive a writable candidate object or a place to propose constructor changes, coordinates, selected Candidate IDs, approvals, or freeze state.

The adapter provider response has exactly four top-level fields:

```json
{
  "ranked_candidate_ids": ["an-existing-candidate-id"],
  "reason_codes_by_candidate": {
    "an-existing-candidate-id": ["INSUFFICIENT_EVIDENCE"]
  },
  "evidence_ids_by_candidate": {
    "an-existing-candidate-id": []
  },
  "unresolved_slots": [
    {
      "slot_id": "construction.shape",
      "resolution": "UNRESOLVED / RETAIN_ALL",
      "candidate_ids": ["all-existing-option-ids"],
      "evidence_ids": ["exact-existing-evidence-ids"]
    }
  ]
}
```

`ranked_candidate_ids` may be a unique subset or permutation of supplied IDs. The allowed reason codes are:

- `EVIDENCE_SUPPORT`
- `EVIDENCE_CONTRADICTION`
- `POLICY_MATCH`
- `UNRESOLVED_ALTERNATIVE`
- `INSUFFICIENT_EVIDENCE`

Evidence-related reason codes require at least one exact supplied EvidenceRef ID. Every unresolved slot must be echoed with the exact same candidate/evidence IDs and `UNRESOLVED / RETAIN_ALL`. The provider cannot shrink or resolve an unresolved slot.

The reused Resolver core currently expects a full permutation. Therefore, IDs omitted from a valid model subset are appended in deterministic CandidateSet order and marked `UNRESOLVED_ALTERNATIVE`. No admissible candidate is discarded. A model rank is advisory only.

The upstream deterministic generator may already have filtered candidates using source-backed shape constraints. That is the only kind of shape narrowing performed here. A source-backed shape constraint remains `NOT_SELECTED`; the adapter does not convert compatibility into scientific approval. The Resolver core can select only through its existing validation of an explicit, matching, final user-approved DecisionRecord. A pending DecisionRecord is not an approval.

## Failure behavior and output

Missing provider configuration, provider timeout, malformed output, invented IDs or EvidenceRefs, changed candidate content, incorrect parent SHA/ID, mismatched source identity, and cross-Run reference mismatches fail closed. On provider failure, the core returns `BLOCKED`, retains the complete candidate option set, and keeps any required DecisionRecord pending.

The public function returns an envelope with:

- `schema_version=finite_cluster_candidate_resolver_adapter/1.0.0`
- `parent_refs` — the exact verified parent identifiers and SHAs
- `unresolved_scientific_slots` — full unresolved option/evidence sets
- `retention_policy=UNRESOLVED / RETAIN_ALL`
- `resolver_result` — the existing Core Resolver result, including advisory ranking and pending DecisionRecords
- `provenance.input_sha256` and `provenance.output_sha256`

No DecisionRecord is auto-approved. No scientific approval, Artifact registration, coordinate export, Builder execution, DFT, HPC, or Freeze is performed.

## Version and ancestry

- Resolver base branch: `feat/bounded-candidate-resolver-20261130`
- Exact Resolver base commit: `a3ed0dd5a89cf6e219f86bf9e014419d3f9a7801` (PR #100 head)
- Adapter branch: `feat/finite-cluster-candidate-resolver-adapter-20261201`
- Issue: #198

This is an additive adapter. It does not modify PR #100, PR #117, PR #193, PR #194, the SemanticIntent frontend in PR #202, the ComponentPlan compiler, the candidate generator, or the model/parameter engine. PR #202 is currently a separate draft dependency; this adapter pins its published typed v1 output and does not copy its frontend implementation.
