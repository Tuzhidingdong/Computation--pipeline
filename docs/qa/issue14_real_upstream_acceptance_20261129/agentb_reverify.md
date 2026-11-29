# Agent B re-verification — Issue #14 step 6

Workspace: `<WORKSPACE>\outputs\audit_real_upstream_20261129`
Date: 2026-11-29. All operations local; no CP2K/HPC/Slurm, no network, no cookies, no code/PR/worktree/main-branch modifications.

## 1. Checkout HEAD and clean status

Verification commands (run with `git -C <checkout>`):

```
git -C "...\checkouts\agentb" rev-parse HEAD
git -C "...\checkouts\agentb" status --porcelain
git -C "...\checkouts\pr10"  rev-parse HEAD
git -C "...\checkouts\pr10"  status --porcelain
```

| Checkout | Expected HEAD | Actual HEAD | `status --porcelain` |
|---|---|---|---|
| `checkouts\agentb` | `19e86b85a81da9dab0f8e065effdbb5e01a40a21` | `19e86b85a81da9dab0f8e065effdbb5e01a40a21` | empty (clean, detached HEAD) |
| `checkouts\pr10` | `097dedba00f3f6c562ca8df57ca06ff639a3794f` | `097dedba00f3f6c562ca8df57ca06ff639a3794f` | empty (clean, detached HEAD) |

Both checkouts were re-checked after all test runs and remained clean.

## 2. Summary of `docs\qa\RESOLVED_MANIFEST_PROJECT_RUN.md` (agentb checkout)

### Real entrypoints
1. **CLI (real entrypoint)**: `python -m pipeline_contracts.cli project start-resolved <resolved_manifest_file> --parent-manifest-file ... --docx-file ... --project-id ... --project-profile ... --state-db ... --output-root ... [--expected-resolved-manifest-sha256 ...] [--expected-parent-manifest-sha256 ...] [--expected-frozen-docx-sha256 ...]`.
2. **Python API**: `ProjectPipeline.start_from_resolved_manifest(resolved_manifest_path, *, parent_manifest_path, frozen_docx_path, project_id, project_profile_path, expected_resolved_manifest_sha256=None, expected_parent_manifest_sha256=None, expected_frozen_docx_sha256=None, pipeline_git_commit=None)`.
3. Existing `project status|review|report <PROJECT_RUN_ID>` commands are used to query the created run; lineage is exposed in all three payloads.

### Required inputs
- Resolved v4.1 Manifest (positional CLI arg / `resolved_manifest_path`).
- Original parent Manifest (`--parent-manifest-file`).
- Frozen DOCX (`--docx-file`).
- Exact v4.1 Project Profile (`--project-profile`; repository copy `projects\corr_dft_v4_1\project_profile.json`).
- `--project-id` (must be `corr_dft_v4_1` for the v4.1 overlay), `--state-db`, `--output-root`.
- Strongly recommended: the three expected SHA-256 flags (verified input set in the doc: parent `89cc15f4…896fa`, resolved `b0b0ee8d…f183c`, DOCX `eaa40442…3ef6`).
- API-only optional `pipeline_git_commit`; if omitted, the **real** `git rev-parse HEAD` of the checkout is used.

### What the entrypoint actually does (no compilation, no approval)
Revalidates JSON Schema, project/profile identity, DOCX SHA and size, exact v4.1 Profile overlay, the six unique fragment-spin candidates and the original Evidence ID sequence; then replays `confirm_v41_resolutions()` against the supplied parent Manifest with the recorded confirmer/rationale and requires an exact object match with the supplied resolved Manifest. It copies all sources independently into a fresh immutable Run root, writes `source_lineage.json`, and transitions only `DOCX_INGEST`/`PLAN_COMPILE`/`EVIDENCE_REVIEW`; `compilation_status` remains `NEEDS_REVIEW`; no workflow execution run, CalculationPlan or model approval is created. Failed creation rolls back the ledger row and removes the new Run directory.

### Mock dependency
**No step of the `start-resolved` entrypoint depends on Mock.** The new test file contains no `mock`/`patch` references. The real Git commit helper, file hashing, schema validation, SQLite ledger and source copies are used directly. `MockCP2KWorkflowAdapter` / `_RegisteredMockAdapter` still exist in `project_pipeline.py` but belong to the existing downstream `resume_mock()` and workflow-execution boundary (lines ~94–295, 1259, 1430–1522); `report()` has a dormant Mock branch at line 1522 that is not reached because `start-resolved` creates zero `workflow_runs` (asserted by the test at lines 195–200). No CP2K/HPC/Slurm action is invoked.

## 3. New CLI/API code locations (agentb checkout, exact HEAD)

All paths relative to `checkouts\agentb`:

| Item | File:lines |
|---|---|
| CLI `start-resolved` dispatch to API | `pipeline_contracts\cli.py:37-47` (inside `_project_cli`, defined at line 29) |
| CLI `start-resolved` subparser and arguments | `pipeline_contracts\cli.py:180-193` |
| API `ProjectPipeline.start_from_resolved_manifest` | `pipeline_contracts\project_pipeline.py:374-729` |
| Input resolution, SHA checks | `pipeline_contracts\project_pipeline.py:394-412` |
| JSON/schema/project/profile identity checks | `pipeline_contracts\project_pipeline.py:414-459` |
| Parent/resolved relation replay (`confirm_v41_resolutions` exact match, six candidates, Evidence IDs) | `pipeline_contracts\project_pipeline.py:461-535` |
| Immutable source copies and copy-SHA verification | `pipeline_contracts\project_pipeline.py:556-591` |
| `source_lineage.json` construction/write and diagnostics | `pipeline_contracts\project_pipeline.py:593-656` |
| Stage transitions (`DOCX_INGEST`, `PLAN_COMPILE`, `EVIDENCE_REVIEW`) | `pipeline_contracts\project_pipeline.py:674-710` |
| Returned JSON fields (`project_run_root`, three SHAs, `source_lineage_sha256`, `review_status`, blocking diagnostics) | `pipeline_contracts\project_pipeline.py:711-723` |
| Safe rollback (remove Run dir, discard ledger row) | `pipeline_contracts\project_pipeline.py:724-729`; `pipeline_contracts\project_lifecycle.py:60-100` |
| Real Git commit provenance helper | `pipeline_contracts\project_pipeline.py:51-61` |
| Schema validation / mapping loaders | `pipeline_contracts\project_pipeline.py:64-80`, `83-91` |
| Lineage reader and exposure in review/status/report | `pipeline_contracts\project_pipeline.py:314-316`, `739`, `1499`, `1569` |
| WP1 confirmation replay function | `projects\corr_dft_v4_1\plan_rules.py:94` (`confirm_v41_resolutions`) |
| New test suite (7 tests) | `tests\test_resolved_manifest_project_run.py:119-417` |

## 4. Test execution and results

Environment: Python `3.12.4`, pytest `9.2.0`; `TEMP`/`TMP` set to `<SHORT_TEMP>`; working directory = agentb checkout; output captured with a Python `subprocess.run(..., capture_output=True, text=True, encoding='utf-8')` wrapper and written as UTF-8 (no PowerShell `>` redirection).

### 4.1 New test file (required run)

Exact command:

```
python -m pytest -q --basetemp <SHORT_TEMP>\agentb-tests tests/test_resolved_manifest_project_run.py
```

- **Exit code: 0**
- **Result: 7 passed, 0 failed, 0 skipped, 0 errors** (`7 passed in 0.91s`)
- Full stdout: `reports\agentb_new_tests_stdout.txt`
- Full stderr: `reports\agentb_new_tests_stderr.txt`
- stderr contains only an unrelated `PytestDeprecationWarning` from `pytest_asyncio` about unset `asyncio_default_fixture_loop_scope`; **no tracebacks**, so no failure traceback/input-SHA extraction was required.

The covered cases (all passing) are: CLI creation + byte-identical source copies + lineage + stage gates + status/review/report + caller files unchanged (`test_start_resolved_cli_preserves_source_lineage_and_review_gates`); DOCX SHA mismatch rejection; parent SHA/content mismatch rejection; evidence-loss rejection; incomplete/duplicate six-candidate rejection; changed WP1 decision and schema violation rejection; duplicate creation without overwrite.

### 4.2 Related existing tests (optional regression check, distinct basetemps)

```
python -m pytest -q --basetemp <SHORT_TEMP>\agentb-lifecycle-tests tests/test_project_lifecycle.py
```
- **Exit code: 0** — `2 passed in 0.22s` (same pytest_asyncio warning only).

```
python -m pytest -q --basetemp <SHORT_TEMP>\agentb-e2e-tests tests/test_project_pipeline_e2e.py
```
- **Exit code: 0** — `3 passed in 1.06s` (same pytest_asyncio warning only).

No regressions observed in the closely related lifecycle/E2E suites.

## 5. Real WP1 inputs — local read-only hash check

Hashes computed locally by reading file bytes only (no entrypoint executed, no files written to these inputs):

| Input | Local path | Size | SHA-256 | Matches doc |
|---|---|---:|---|---|
| Resolved Manifest | `<WORKSPACE>\outputs\wp1_resolution_20261128\manifest_wp1_resolved.json` | 1,375,040 | `b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c` | yes (also matches the SHA named in the task) |
| Parent Manifest | `<WORKSPACE>\hyy\real_docx_data_analysis_acceptance_20261128\outputs\project-1020e2056fa24f06\manifest.json` | 1,375,664 | `89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa` | yes |
| Frozen DOCX | `<WORKSPACE>\hyy\real_docx_data_analysis_acceptance_20261128\outputs\project-1020e2056fa24f06\source\CORR_DFT_Computational_Plan_v4.1_Frozen.docx` | 330,696 | `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6` | yes |
| Project Profile | `checkouts\agentb\projects\corr_dft_v4_1\project_profile.json` | — | used by code/tests | matches repo v4.1 canonical overlay |

All three production inputs named by the doc are present locally with the exact documented hashes, so a real-input acceptance run is feasible; it was **not** performed in this re-verification because the task scope was limited to the test runs above.

## 6. Verdict and remaining gaps

**Verdict: TESTED — not BLOCKED.** At exact HEAD `19e86b85a81da9dab0f8e065effdbb5e01a40a21`, the new `start-resolved` CLI/API, source-lineage exposure, SHA mismatch rejections, review gates and rollback are exercised by 7 passing tests, with 5 additional related lifecycle/E2E tests passing. No Mock is used by the new path; the real Git HEAD is recorded in lineage.

**Remaining gaps:**
1. **Real-input end-to-end acceptance is UNVERIFIED here.** `docs\qa\RESOLVED_MANIFEST_PROJECT_RUN.md` §"Test classification" explicitly states the tests use `SYNTHETIC_TEST` fixtures and that "Local Agent must separately run the entrypoint against the actual three input files on Windows and attach output hashes, Project Run ID, status/review/report JSON and source-lineage SHA evidence." This re-verification did not run the entrypoint against the real WP1 resolved Manifest (`b0b0ee8d…f183c`), so no real Project Run ID, `source_lineage_sha256`, or real status/review/report JSON was produced. The real binary inputs are available locally with matching hashes (§5), so this gap can be closed by a separate real-input run.
2. The `project report` implementation still references `MockCP2KWorkflowAdapter` at `project_pipeline.py:1522`, but that branch is inert for `start-resolved` runs (no workflow run is created); production `resume_mock()` remains Mock-only by design. No Mock artifact can be produced by the new entrypoint.
3. Cosmetic: the doc title contains two U+FFFD replacement characters (`# Resolved Manifest \uFFFD\uFFFD Project Run`) instead of a dash/arrow — no functional impact.
4. No changes were made to any checkout; `git status --porcelain` was empty for both checkouts before and after testing.

