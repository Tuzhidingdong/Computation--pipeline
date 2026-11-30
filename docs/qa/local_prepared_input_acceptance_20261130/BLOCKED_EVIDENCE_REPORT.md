# Issue #38 — local prepared-input acceptance: evidence-access BLOCKER

Status: **BLOCKED (evidence not accessible)** — acceptance was **not rerun**.

This is an evidence-only publication. It contains no Pipeline, Data_analysis or
chem-scitoolkit source, tests, Manifest, CalculationPlan, runtime configuration,
credentials, tokens, private keys or absolute user paths. No Project Run, Artifact,
approval, evidence record, preparation report or successful output was fabricated.

## Provenance fixed by the issue

- Repository: `Tuzhidingdong/Computation--pipeline`
- Integration PR: [#37](https://github.com/Tuzhidingdong/Computation--pipeline/pull/37) (draft, open, unmerged, untouched)
- Exact Pipeline HEAD used for this evidence branch: `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c`
- PR base: `integration/t1-t4-evidence-dossier-20261129` @ `29bb11cbf6ab20f5ca8857ff85f3fdf5d13515b4`
- Pinned Data_analysis source: `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`
- Pinned chem-scitoolkit source: `fcdb0405b0336a50bab46947039a700505a2a00a`
- Runbook: `docs/qa/PREPARED_CP2K_INPUT_TO_HPC_ACCEPTANCE.md` on the integration branch

Owner instruction recorded on the issue: Windows real-environment acceptance has
passed; do not rerun it; publish/link the **existing** sanitized PASS evidence with
the exact Run / Plan / Artifact IDs and hashes, pinned checkout SHAs, command exit
code and `PREFLIGHT_READY` / `LOCAL_PREPARED_INPUT_VERIFIED` invariants. No new
preparation, duplicate Artifact registration, SSH/SCP, HPC or scheduler operation
was authorized by that instruction.

## Why this publication is BLOCKED rather than PASS

The required already-produced PASS evidence could not be located in any accessible
source. The following checks were performed; all are read-only.

| # | Check | Result |
|---|---|---|
| 1 | Recursive scan of the entire local Windows workspace for files containing `PREFLIGHT_READY` and `LOCAL_PREPARED_INPUT_VERIFIED` (all text-like extensions, then all extensions) | Only runbook documentation, unit-test source and issue-analysis text matched. No acceptance report JSON/stdout with the required status fields was found. |
| 2 | Search for `runs/<PROJECT_RUN_ID>/cp2k_input_preparation.json` under the workspace | No such preparation report exists locally. |
| 3 | Local Pipeline Git object database (all refs plus unreachable objects) | No evidence-only branch or dangling commit containing a prepared-input acceptance report. The only blobs containing the status strings are source/test files. |
| 4 | All local SQLite workflow state databases | None contain a `cp2k_input` Artifact record, a preparation receipt, or the frozen `MODEL_APPROVAL` / `MODEL_ARTIFACT_FREEZE` / `CALCULATION_PLAN` stages for a prepared-input run. |
| 5 | Previously published local QA reports for adjacent Windows tasks | Their prepared-input stages are `BLOCKED` or `NOT RUN`; they contain no approved structure Artifact ID and no generated CP2K input. They cannot be substituted for Issue #38 evidence. |
| 6 | GitHub API: branches, pull requests, issue/PR comments, code search, gists, and the private Data_analysis repository branches | No `qa/local-prepared-input-acceptance-20261130` branch, no evidence-only PR for Issue #38, and no comment containing the required Run/Plan/Artifact IDs or preflight JSON fields. The only Issue #38 comment is the owner's confirmation/reminder. |
| 7 | Temporary/session directories on the local machine | No acceptance evidence file found. |

Consequently none of the values required by the owner can be quoted truthfully:

| Required value | State |
|---|---|
| Project Run ID with completed approval/freeze/plan stages | NOT AVAILABLE |
| Frozen Plan ID, canonical SHA-256, on-disk file SHA-256 | NOT AVAILABLE |
| Approved structure Artifact ID and SHA-256 | NOT AVAILABLE |
| Registered `cp2k_input` Artifact ID and SHA-256, parent lineage | NOT AVAILABLE |
| Pinned checkout SHA verification and cleanliness results | NOT AVAILABLE |
| Exact command, exit code and redacted preflight stdout/stderr | NOT AVAILABLE |
| Top-level `PREFLIGHT_READY`, `workflow_run_created=false`, `submission_authorized=false` | NOT AVAILABLE |
| Nested `LOCAL_PREPARED_INPUT_VERIFIED`, `ready=true`, `ssh_or_scp_opened=false`, `scheduler_submission=NOT_REQUESTED` | NOT AVAILABLE |
| Before/after Artifact and WorkflowStore counts | NOT AVAILABLE |
| Basis / potential basenames, sizes and SHA-256 values | NOT AVAILABLE |

These are marked unavailable, not guessed, inferred, copied from a different run, or
synthesised from a mock.

## What was **not** done

- No `project prepare-inputs`, `project preflight-prepared-inputs`,
  `project execute-prepared-inputs`, real `project run`, generic HPC preflight or
  `resume` was executed.
- No `ssh.exe`, `scp.exe`, `sbatch`, `squeue`, `sacct` or CP2K executable was invoked.
- No Workflow Run was created; no Artifact was registered; no files were staged.
- No source code, test, tracked configuration, Manifest, approval, CalculationPlan or
  runtime configuration was modified. PR #37 and its history were not touched;
  nothing was merged.
- No private runtime JSON, SSH configuration, credential, token, key or absolute user
  path is reproduced here.

## Resolution required

The owner (or the environment that performed the completed run) needs to provide the
existing sanitized PASS evidence — either as a local file path/content or as a GitHub
branch/PR/gist/comment link — so a truthful PASS report can be published. Until then
this issue remains **BLOCKED for evidence access**, not failed and not rerun.
