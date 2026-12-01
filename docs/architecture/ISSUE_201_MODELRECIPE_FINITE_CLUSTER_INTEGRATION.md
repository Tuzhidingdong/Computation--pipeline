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
| Selected Builder/Validator | PR #205 (Issue #199) | `5274d63fb027d08dc7d79968350c0c5850456b9f` | Exact PR head included as a separate merge parent; Draft/open, no formal review recorded; V2 parameter-candidate adapter added in this integration branch |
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
- The Builder remains dormant until exactly one candidate is approved through the existing DecisionRecord lifecycle. The V2 adapter consumes the new parameter-candidate CandidateSet directly; no conversion into the legacy CandidateSet or fabricated formula EvidenceRef is performed.
- Current verified V2 scope is deliberately narrow: Cu13 13-atom icosahedron, ASE `number_of_shells=2`, plus an explicit source-backed nearest-neighbour distance. Other element/count/geometry combinations remain fail-closed.
- After independent Validator PASS, the orchestrator registers the exact extxyz bytes through the existing Data_analysis `register_derived_artifact()` API and resolves the registered path to recheck SHA-256. Without that API, registration remains `NOT_PERFORMED`; it is not mislabeled as a registered Artifact.

## Remaining scope boundaries after the V2 Builder bridge

The new engine publishes `finite_cluster_parameter_candidate_set/1.0.0`. PR #204's original Resolver adapter still consumes the older CandidateSet shape and is not used; the integration branch calls the existing #167 Resolver core through a narrow typed adapter. The #205 V2 Builder bridge now directly consumes the new parameter CandidateSet, but only for the verified Cu13 scope:

- The new engine can represent atom-count hypotheses with `ENUMERATION_POLICY` provenance and no fabricated formula EvidenceRef.
- Policy-derived atom counts remain tagged `ENUMERATION_POLICY` and are never converted into source facts. Current V2 Cu13 route uses a source-backed Cu13 formula/count and a separate source-backed nearest-neighbour scale.
- Unverified geometries, alloys, unsupported counts and missing physical scale remain blocked by the registered V2 adapter. The old #205 BuildRequest remains available for its existing verified scopes but is not used to down-convert the new parameter CandidateSet.

The fragment-first coordination route remains the existing separate ModelRecipe DAG path. This branch does not downgrade coordination systems to unary clusters and does not claim a new end-to-end fragment-search execution.

## Validation and remaining acceptance

A focused synthetic CI job is added for:

1. provider-unavailable SemanticIntent with deterministic engine still running;
2. no implicit 13/38/55 enumeration without a supplied policy;
3. candidate content SHA tampering rejection;
4. Project/Run/Manifest identity and ComponentPlan SHA rejection;
5. explicit versioned enumeration-policy provenance.

Hosted CI validates the synthetic unary path and integration adapters on the exact PR head; it does not replace a local real-Owner-Intake/Data_analysis acceptance run. These synthetic tests are not represented as local real-Owner-Intake acceptance. The real local entry remains the existing public orchestration API (pass the existing Data_analysis API to enable registered Artifact custody):

```python
result = prepare_manifest_model_planning(
    pipeline,
    run_id,
    semantic_transport=semantic_transport,
    resolver_policy=resolver_policy,
    ranking_provider=ranking_provider,
    data_analysis_api=data_analysis_api,
    data_analysis_project_root=data_analysis_project_root,
)
parameter_stage = result["model_recipe_planner_result"][
    "finite_cluster_parameter_pipeline_result"
]
```

The owner must run this against the actual local Project Run; private TOML, Manifest, DOCX and evidence bodies remain local.

## Explicitly not completed here

- The #204 Resolver adapter is not used because its CandidateSet contract is incompatible with the #203 parameter engine output; this branch connects the existing #167 Resolver core through a narrow typed bridge instead.
- The #205 V2 Builder/Validator pair is integrated and invoked only after owner-approved selection; CI verifies the Cu13 path through exact-byte independent read-back.
- The exact generated extxyz is registered only when the existing Data_analysis API is provided; the helper is covered with a fake-API integration test. A real Owner Intake/Data_analysis-backed run has not yet been executed.
- No typed Builder STEP_OUTPUT receipt, construction DAG fan-out/fan-in receipt set or end-to-end fragment-first STEP_OUTPUT join is emitted for this unary parameter pipeline.
- No real Owner Intake Project Run or live Data_analysis Artifact API registration has yet been performed. Hosted tests exercise the registration helper with a fake Data_analysis API; the exact extxyz bytes and SHA are preserved in that test.
- No scientific Approval/Freeze, calculator, CP2K, DFT, HPC or Slurm calculation was run.

This PR is an integration milestone, not completion of full #201 production acceptance. Keep it Draft/open/unmerged until typed STEP_OUTPUT receipts/fan-out-fan-in joins, the full fragment-first handoff and local real-Run/Data_analysis acceptance are complete.
