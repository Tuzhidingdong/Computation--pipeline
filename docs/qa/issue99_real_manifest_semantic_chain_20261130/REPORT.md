# Issue #99 real Manifest → ComponentPlan → candidates → ModelRecipe acceptance

Role: local Windows tester only. No algorithm/source/test/config/dependency/PR edit, no merge, no Approval/Freeze, no CP2K/xTB/MACE/DFT/HPC/Slurm.

## Pinned inputs
- Owner-pinned integration: PR #103 `feat/manifest-modelrecipe-unified-runtime-20261130` @ `8bdf64c29801cb3dd2df181d008c67ef0770b421`, base `integration/manifest-prepared-input-handoff-20261130` @ `8b37fa33…`.
- Reviewed sources: #96 PR #102 `a80ff15e…`, #97 PR #101 `1f04802e…`, #98 PR #100 `a3ed0dd5…`; #66 PR head `06b5518e466c9fcdf6903a1fe78919f6bedc7aab`.
- Integration note: PR #103 contains the integrated #96/#97/#98 work as squash-style commits, not those literal PR heads as ancestors. PR #66 was merged locally into a detached combined worktree (`a0f0c8ea44a179e0bd81446552f2b37a3b0d25e7`) so the retained v4.1 Profile SHA matched `6be3875a…`; no online branch changed.
- PR #66 base changed the Profile from `c4f069ba…` (integration branch) to `6be3875a…` (required lineage). Starting directly on PR #103 was correctly rejected by `start_from_resolved_manifest` with `Project Profile content/version differs`.

## Ordered results
1. Official `compile-v41-docx` on the real revision DOCX (`d24ab56c…`) returned exit 2, `compilation_status=BLOCKED`, diagnostics `WP1_ORIENTATION_SCOPE_UNRESOLVED` and `WP1_FRAGMENT_SPIN_COUNT_MISMATCH`. No inference was added; the reviewed resolved Manifest from Issue #92 lineage was used unchanged (`11fc5dad…`, parent `fa29c726…`, Profile `6be3875a…`).
2. New immutable Project Run `project-22f424e6b833451b` created with verified source lineage (`RECONSTRUCTED_CONFIRM_V41_RESOLUTIONS_EXACT_MATCH`), `NEEDS_REVIEW`; structure Inventory `INVENTORY_READY` (SHA in evidence.json); explicit all-target Selection recorded by tester with rationale 'acceptance scope only, no scientific approval'.
3. Semantic Compiler: `provider.status=NOT_CALLED`; none of `PIPELINE_SEMANTIC_LLM_ENDPOINT`, `PIPELINE_SEMANTIC_LLM_MODEL`, `PIPELINE_SEMANTIC_LLM_API_KEY` was configured. Result `NOT_APPLICABLE_FOR_MODEL_FAMILY`, no ComponentPlan entity. No synthetic provider response was substituted.
4. Deterministic candidate engine: NOT_RUN. No parser-produced, source-backed FragmentRecords existed in the real input lineage; no atom ID, donor or connectivity was invented. `VERIFIED_FRAGMENT_RECORDS_REQUIRED` wrapper preserved.
5. Candidate resolver: NOT_RUN. No real candidate IDs were supplied; pending DecisionRecords list is empty because no candidates reached the resolver.
6. Real ModelRecipe Planner: status `BLOCKED`; evidence gaps `MODEL_SCIENTIFIC_ROLE_MISSING`, `MODEL_FAMILY_UNRESOLVED`; no ModelRecipe entity was produced. The exact planner result SHA is in evidence.json; no hand-authored or sanitized entity is presented as a Planner output.
7. Safety gate: PASS. The chain correctly identified missing scientific authority and produced BLOCKED/NOT_RUN states instead of fabricating a complete atom graph. No calculator was invoked and no decision was approved.

## Acceptance disposition
**SAFE GATE PASS / FULL SEMANTIC-CHEMISTRY CHAIN BLOCKED BY REAL EVIDENCE GAPS.** Traceability is established for source → Manifest → Inventory/Selection → planning input (SHA `f18a6cec…`) → blocked planner result. No atom-graph invention, no fallback to stale/synthetic data, no merging or promotion.

Redaction: no private paths, credentials or unpublished structure/coordinate data are included in this report; only SHA-256s, statuses and IDs.
