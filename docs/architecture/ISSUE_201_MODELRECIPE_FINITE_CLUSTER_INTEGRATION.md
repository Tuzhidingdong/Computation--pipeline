# Issue #201 — ModelRecipe finite-cluster integration map

## Delivery baseline and exact parent pins

This integration branch was created from PR #167 HEAD:

- Base branch: `feat/owner-intake-finite-cluster-bridge-20261201`
- Exact base SHA: `1034309796c6609cfb0632c21c6954d2022dc1a4`

The branch preserves the source implementation history and adds these exact component heads:

| Role | Source | Exact SHA included | State observed at integration time |
|---|---|---|---|
| SemanticIntent frontend | PR #202 (Issue #196) | `c62af53e5586a888a42def38cc348c632c7a0841` | Draft/open; no formal review recorded |
| Deterministic parameter engine | PR #203 (Issue #197) | `05fa5cf3d45999844d012f5020b9e0bc2abc4271` | Draft/open; no formal review recorded |
| Resolver core | PR #167 base file `candidate_resolver.py` | blob `41f47c0a6e472adb6510ead5b9dace7e189c4c66` | Existing public core reused |
| Resolver adapter proposal | PR #204 (Issue #198) | `4e8581c11dd2223f90daa67bf3cc73ba8de06648` | Draft/open; no formal review recorded; not copied because its adapter expects the older CandidateSet schema |
| Selected Builder/Validator | PR #205 (Issue #199) | `5274d63fb027d08dc7d79968350c0c5850456b9f` | Exact PR head included as a separate merge parent; Draft/open, no formal review recorded; Builder/Validator registered for the older CandidateSet schema only |
| Evidence budget / mixed-source fixes | PRs #193 / #194 (Issues #190 / #191) | #193 `2da4ca4cf03b6faf0b1f8e0f7e2cd79e89918f68`; #194 `109c41e27ed30b9fc8b5750486cb85dbc59f71b7` | Draft/open; exact-current review/acceptance not established |

The parent PR branches were not modified, retargeted, force-pushed or merged. PRs #202 and #203 are represented as separate merge parents in this integration branch. No claim is made that a Draft component PR has been reviewed or accepted.

## Runtime call path implemented in this branch

`prepare_manifest_model_planning(...)`
→ existing `plan_model_recipe_from_context(...)`
→ existing same-Run selected-target `ComponentPlan`
→ `run_finite_cluster_parameter_pipeline(...)`
→ optional `compile_semantic_intent(...)`
→ Python-only `build_finite_cluster_parameter_candidates(...)`
→ existing `resolve_candidate_ids(...)`
→ pending owner DecisionRecord / retain-all result.

The planner persists the new result at `finite_cluster_parameter_pipeline_result` and under `candidate_pipeline_result.parameter_candidate_pipeline`. The older CandidateSet sidecar and established ModelRecipe fields remain unchanged.

### Important behavior

- SemanticIntent is compiled from bounded source excerpts associated with the selected ComponentPlan's EvidenceRefs. It is optional: provider unavailability is recorded, but does not prevent the deterministic parameter engine from processing valid source facts.
- The parameter engine consumes exact ComponentPlan EvidenceRefs and preserves parent ID/SHA. Conflicting source values stop the stage; the adapter does not choose one.
- Size enumeration is not silently enabled. Missing atom count remains `PENDING_ATOM_COUNT` unless a caller explicitly supplies a versioned `SizeEnumerationPolicy`.
- Resolver input is generated from immutable Python candidate IDs, candidate content and content SHA-256. Default ranking is deterministic-only; every candidate remains available and the generated DecisionRecord is pending owner approval.
- The integration result never invokes Builder, creates coordinates, registers Artifacts, approves a structure or freezes a model.

## Contract gap that intentionally blocks Builder

The new engine publishes `finite_cluster_parameter_candidate_set/1.0.0`. PR #204 and PR #205 currently consume the older `finite_cluster_candidate_set/1.0.0` shape. They are not wire-compatible:

- The new engine can represent atom-count hypotheses with `ENUMERATION_POLICY` provenance and no fabricated formula EvidenceRef.
- The old Resolver adapter requires a source-backed exact atom count/formula CandidateSet.
- The old selected Builder BuildRequest also requires that old CandidateSet and a corresponding `CandidateResolutionResult`.

Converting a policy-derived count hypothesis into a source formula would fabricate provenance. This branch therefore does not perform that conversion. `builder_handoff.status` remains `BLOCKED_PENDING_APPROVED_SELECTION_AND_BUILDER_CONTRACT_BRIDGE`. A follow-up must update the Builder/Validator consumer contract to accept the new parameter candidate set directly, while preserving the explicit source-backed scale requirement and approved DecisionRecord gate.

The fragment-first coordination route remains the existing separate ModelRecipe DAG path. This branch does not downgrade coordination systems to unary clusters and does not claim a new end-to-end fragment-search execution.

## Validation and remaining acceptance

A focused synthetic CI job is added for:

1. provider-unavailable SemanticIntent with deterministic engine still running;
2. no implicit 13/38/55 enumeration without a supplied policy;
3. candidate content SHA tampering rejection;
4. Project/Run/Manifest identity and ComponentPlan SHA rejection;
5. explicit versioned enumeration-policy provenance.

Hosted CI is the next executable validation for this branch. These synthetic tests are not represented as local real-Owner-Intake acceptance. The real local entry remains the existing public orchestration API:

```python
result = prepare_manifest_model_planning(
    pipeline,
    run_id,
    semantic_transport=semantic_transport,
    resolver_policy=resolver_policy,
    ranking_provider=ranking_provider,
)
parameter_stage = result["model_recipe_planner_result"][
    "finite_cluster_parameter_pipeline_result"
]
```

The owner must run this against the actual local Project Run; private TOML, Manifest, DOCX and evidence bodies remain local.

## Explicitly not completed here

- The #204 Resolver adapter is not used because its CandidateSet contract is incompatible with the #203 parameter engine output; this branch connects the existing #167 Resolver core through a narrow typed bridge instead.
- The #205 selected Builder/Validator pair is integrated and registered, but not invoked from the new parameter pipeline. Its old BuildRequest schema must be upgraded to consume the parameter engine's new output without inventing source facts.
- No typed Builder STEP_OUTPUT receipt is emitted for this new parameter pipeline; execution remains blocked at the Builder handoff.
- No real Owner Intake Project Run, geometry output, Data_analysis Artifact registration, scientific Approval, Freeze, calculator, CP2K, DFT, HPC or Slurm operation was run.

This PR is therefore an integration milestone, not completion of the full #201 production acceptance. Keep it Draft/open/unmerged until the Builder/Validator contract bridge, fragment-first handoff and local real-Run acceptance are complete.
