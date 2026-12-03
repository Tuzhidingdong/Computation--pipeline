# Issue #218 — local read-only / disposable-Run acceptance runbook

## Role and purpose

This is a tester handoff, not a development task. Check the integrated
contracts against a **new disposable Project Run** and publish only sanitized
diagnostics. Do not change algorithms, edit source files, or repair failures
locally. Report a failure with the smallest reproducible evidence.

Repository: `Tuzhidingdong/Computation--pipeline`

Branch: `integration/cu13-owner-intake-selection-decisionrecords-20261201`

Do not use `main`, do not amend source PR branches, and do not merge the
Draft PR.

## Hard stop rules

- Never modify, migrate, replay-write, or otherwise rewrite the historical
  #206 Project Run or its Manifest.
- Create a fresh disposable state database / output root and a new Run for
  every stateful acceptance.
- Do not submit an Owner DecisionRecord. Do not enter or infer either
  `model_recipe.model_type` or
  `model_recipe.target_definition.scientific_role`.
- Do not create an approval, freeze, production Artifact, or production
  Selection for a real scientific Run.
- Do not invoke a production Builder, calculator, DFT, HPC, or Slurm job.
  Synthetic contract tests already in the repository may run in their
  isolated temporary directories.
- Do not replace a real Data_analysis connector/custody lookup with a Mock
  and report it as live acceptance. If the real connector or custody service
  is unavailable, stop that acceptance and report the exact missing
  capability; retain the hosted Mock results as Mock-only evidence.
- Do not upload private TOML, DOCX, PDF, source bytes, full logs, structures,
  coordinates, or other private research materials to GitHub.

## 1. Pin and preserve the checkout

Record the repository, branch, and checked-out SHA before testing. Confirm the
three source pins are in the ancestry:

- #214: `86cbeb61f43256b896fb20627fa29459f56168be`
- #215: `41549b6834c213756d0d7666d8f5c931f7c2d7fd`
- #216: `241fbab453b19f0de62015f002be8b40fafea6b2`

Do not reset or force-push the integration branch. Do not create a commit on
the integration branch from the local tester machine.

## 2. Static and focused contract checks

Run from the repository root:

```powershell
python -m compileall -q pipeline_contracts
python -m pytest -q tests/scientific_planning/test_manifest_adapter.py tests/scientific_planning/test_manifest_evidence_review.py tests/scientific_planning/test_owner_decision_records.py tests/scientific_planning/test_structure_inventory.py tests/model_plugins/structure/test_finite_cluster_cartesian_seed.py
```

Record the exact interpreter version, command, exit code, concise test
summary, and checked-out commit SHA. These are synthetic contract tests; they
are not evidence of live custody integration or a production structure run.

## 3. Real mixed-source custody acceptance — disposable Run only

Use a new test Project/Run and a sanitized Owner Intake fixture. If a secondary
DOCX/PDF is needed, it must first be registered in Data_analysis through the
real connector and carry a real custody record. Use the production adapter /
resolver, not a test double.

Verify, without publishing source bytes:
- the primary TOML source is identified as the Run's primary source;
- every secondary source has its own source ID, type, registered Artifact ID,
  SHA-256, canonical custody path, size, and explicit source locator;
- each resulting EvidenceRef resolves back to exactly one declared source;
- mutating a source SHA, changing the Run, removing custody, or substituting a
  locator causes fail-closed rejection;
- legacy DOCX-only review remains compatible.

If real Data_analysis is unavailable, do not fabricate an Artifact record or
claim this section passed. Return `BLOCKED_REAL_CUSTODY_UNAVAILABLE` with the
sanitized connector error and stop the live-custody section.

## 4. Candidate-bound Selection contract — no production Builder

Use only a disposable Run and an already-produced synthetic/test CandidateSet
fixture. Do not generate a scientific structure or invoke a production
Builder.

Verify:
- Selection identifies exactly one selected target;
- the selected CandidateSet ID/SHA and candidate ID/SHA are persisted with the
  same Run, Manifest SHA and Inventory SHA;
- read-back revalidates the CandidateSet digest, uniqueness, candidate
  fingerprint and exact selected ID/SHA;
- a foreign Run, wrong target, missing candidate, duplicate ID, changed SHA,
  or tampered candidate file is rejected;
- target-only legacy Selection records remain readable only under their
  historical no-candidate contract, and contradictory candidate fields
  without a candidate-selection status fail closed.

Keep the temporary state database and fixture outside the shared research
workspace. Delete only the disposable test root after preserving sanitized
diagnostics.

## 5. Owner DecisionRecord handoff — read-only

Do not call the submit or revoke command. Do not configure a permissive
`owner_authorizer` for this acceptance.

On the fresh disposable Run, inspect the Planner output and verify:
- both Owner requirements remain `NEEDS_OWNER_DECISION` when no formal
  authorized record exists;
- no value is filled from a profile, LLM output, or a default;
- there is no Builder invocation, Artifact registration, approval, freeze,
  workflow creation, or scientific execution;
- the read-only diagnostic reports the outstanding keys and the exact Run
  scope without changing the historical #206 data.

If an existing test harness creates synthetic Owner records internally,
keep it in its isolated unit-test directory. Do not submit any real owner
decision or authorization receipt.

## 6. Windows GBK acceptance

The integrated GitHub Actions workflow is the primary evidence for the
Windows case. Confirm that the final PR head has a successful Windows job
running with `PYTHONUTF8=0`, UTF-8 mode disabled, and code page 936. Capture
the run URL, job name, final tested SHA, and step result.

Do not treat an older source-PR run as proof for the final integration SHA.
Do not run a production Builder locally as a workaround.

## 7. Delivery

Publish sanitized acceptance results on a **separate QA evidence branch**,
not on the integration branch. The delivery must include:
- repository and QA branch;
- exact tested integration SHA;
- commands, exit codes, test summary and timestamps;
- real connector/custody status (PASS or BLOCKED, never inferred from Mock);
- concise sanitized diagnostics and artifact links.

Do not upload source files, their contents, full console logs, structure
coordinates, or raw scientific artifacts. Do not overwrite `main`, the
integration branch, existing PRs, or the source PRs. Do not merge the Draft PR.

The final report should state the actual deliverable and its GitHub links,
not just a changing dashboard count. If any section is blocked, name the
specific blocker and leave the unverified acceptance clearly marked as
not run.
