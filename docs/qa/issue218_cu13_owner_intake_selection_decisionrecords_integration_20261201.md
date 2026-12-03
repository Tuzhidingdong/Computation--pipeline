# Issue #218 — Cu13 Owner Intake / Selection / DecisionRecord integration

## Status

An isolated integration candidate has been prepared on
`integration/cu13-owner-intake-selection-decisionrecords-20261201`.
The candidate is intended to remain a **Draft, open, unmerged** pull request.
The three source pull requests and `main` are not modified.

## Exact source pins

| Source | Required head | Result |
|---|---|---|
| [Issue #212 / PR #214](https://github.com/Tuzhidingdong/Computation--pipeline/pull/214) | `86cbeb61f43256b896fb20627fa29459f56168be` | Integrated as first merge parent |
| [Issue #209 / PR #215](https://github.com/Tuzhidingdong/Computation--pipeline/pull/215) | `41549b6834c213756d0d7666d8f5c931f7c2d7fd` | Integrated as second merge parent |
| [Issue #213 / PR #216](https://github.com/Tuzhidingdong/Computation--pipeline/pull/216) | `241fbab453b19f0de62015f002be8b40fafea6b2` | Integrated as second merge parent of the next merge |
| Target base | `c22dba8f7635059f9e085ea6c9440b9eae4ed8e` | Exact target branch head at integration preflight |

## Commit graph

The integration uses real merge commits; source heads are not cherry-picked, squashed, rebased, or replaced with copied patches.

1. `d4f891d066a7f3e7fcda1906d133655a838a8582`
   - First parent: exact PR #214 head `86cbeb61f43256b896fb20627fa29459f56168be`
   - Second parent: exact PR #215 head `41549b6834c213756d0d7666d8f5c931f7c2d7fd`
2. `fd686dbd47a4e62454d3620d865090ff5e872d81`
   - First parent: merge commit `d4f891d066a7f3e7fcda1906d133655a838a8582`
   - Second parent: exact PR #216 head `241fbab453b19f0de62015f002be8b40fafea6b2`

The PR #214 lineage retains the exact #179 Lifecycle head
`0255236947327357e0e1f881048973fdb43e3895` and #195 Cu13 Builder head
`7e0f2da27bfd897cfd94bca0a412828166495404` as the parents of
`a231a7d183bf60baca075d7db962c2017f2e2c8d`. The source graph also retains the
#186/#187 integration lineage already present in PR #214.

GitHub commit-object parent inspection and compare endpoints confirmed that
both exact #214/#215 heads are ancestors of the first merge commit, and that
the exact #216 head is an ancestor of the second merge commit. A compare from
the second merge commit to the target branch reported the target SHA as the
merge base. These checks were performed against GitHub's Git Data/commit APIs;
a local native `git fetch`/checkout was not available in this execution
environment, so no claim of a local native-Git run is made.

## Merge review

### #214 + #215

The exact #214 and #215 integration-base trees were compared by blob SHA.
The #214 and #215 feature edits were disjoint at the file-blob level against
their common #179/#195 integration tree. Ten #215-only paths were added to
the #214 tree, including:
- CandidateSet-bound, target-bound Selection schema and persistence/read-back;
- UTF-8 extxyz output and independent structure validation;
- Windows UTF-8-disabled / code-page-936 acceptance workflow and tests.

The full #214 Owner Intake and mixed-source Evidence Review tree was retained:
the canonical Manifest adapter, per-source SHA/locator identity, custody checks,
legacy DOCX compatibility, and partial ComponentPlan behavior.

### #216 added to the integration

Five #216-only files were imported directly: the Owner DecisionRecord schema,
the #213 diagnostic, the existing Lifecycle ledger migration/implementation,
the planning-orchestrator handoff, and Owner DecisionRecord tests.

Four shared files were merged by applying the independent source hunks to the
common base and verifying each hunk's exact context:
- `pipeline_contracts/cli.py`: candidate Selection options plus Owner submit/revoke commands;
- `pipeline_contracts/project_pipeline.py`: candidate-bound Selection persistence plus authorized Owner submit/revoke APIs;
- `docs/architecture/schemas/scientific-planning.schema.json`: #214 source locator/source identity extensions plus #216 target/Owner fields;
- `pipeline_contracts/scientific_planning/model_recipe_planner.py`: #214 deterministic partial finite-cluster facts plus #216 exact-target Owner DecisionRecord consumption.

No conflict was resolved by discarding either source's behavior. In particular,
the integration keeps the single existing Lifecycle decision ledger; it does
not add a second database or infer Owner values.

## Contract and safety boundaries

- Owner Intake profile-only values, unresolved fields, conflicting sources,
  and pending owner choices remain pending; schema acceptance is not approval.
- Each secondary source requires its own custody-verified identity and SHA.
  EvidenceRefs remain tied to source IDs and explicit source locators.
- Selection binds one exact target and, when selected, one CandidateSet and
  candidate ID/SHA to the same Project Run. Selection is not scientific approval.
- Owner DecisionRecords require a trusted authorization verifier and exact
  Project / Run / target / decision-key scope. Self-asserted Owner identity is
  not authorization.
- Planner consumption checks the active record, target, source EvidenceRefs,
  and Manifest / Inventory / Selection context. Missing or stale decisions
  remain blockers.
- This integration has not submitted an Owner decision, created an approval or
  freeze, invoked a production Builder, registered a production Artifact,
  executed a calculation, or submitted HPC/Slurm work.
- The historical #206 Run/Manifest is not rewritten.

## Validation evidence and limits

The source PRs carried their own validation evidence before integration:
- PR #214: 791 passed, 19 skipped, 140 subtests passed, 7 warnings, plus
  compileall; one pinned real Data_analysis API integration was explicitly
  left for separate local acceptance.
- PR #216: 771 passed, 19 skipped, 140 subtests passed, 7 warnings, plus
  compileall; six listed GitHub Actions checks passed on its pinned source head.
- PR #215 includes the Windows acceptance for `PYTHONUTF8=0`, disabled UTF-8
  mode and code page 936.

Those source-head results are **not** represented as proof that the combined
integration passes. The authoritative combined result is the GitHub Actions
run attached to the final integration-branch / Draft-PR head. See the
[branch-specific Actions runs](https://github.com/Tuzhidingdong/Computation--pipeline/actions?query=branch%3Aintegration%2Fcu13-owner-intake-selection-decisionrecords-20261201)
and the Draft PR's Checks tab. Real Data_analysis custody acceptance remains
a local handoff item and must not be replaced by a Mock test.

## Local handoff

Use `docs/qa/issue218_local_readonly_acceptance_runbook_20261201.md`.
It requires a disposable new Project Run, real custody resolution when
available, no Owner decision submission, no production Builder or scientific
execution, and a sanitized evidence-only delivery.
