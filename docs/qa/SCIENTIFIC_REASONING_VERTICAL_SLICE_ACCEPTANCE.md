# Scientific Reasoning Vertical Slice — Acceptance Status

This report distinguishes implementation, fixture coverage and real-environment evidence.
A committed test is not a passing test. A synthetic artifact registry is not the Data_analysis API. This document records the verified Hosted CI results at the current branch head.

## Scope and fixed ancestry

- Continuation branch: `agent-b/scientific-reasoning-vertical-slice-20261129`
- Required starting commit: `885df9eee2d3233b99de807474bdf190afafd05c`
- Data_analysis API dependency: `489ac0da2999e002add50d8181d8cb92274c7d05`
- Original PR #9 remains a separate Draft PR based on `agent-b/scientific-planning-architecture-20261128`.

## Phase status

| Phase | Implementation state | Execution evidence |
|---|---|---|
| A — Literature Evidence Package identity | Implemented: REGISTERED response now returns `package_id`; LOCAL_UNREGISTERED retains no Artifact claim. | The `package_id` assertion is in the real API integration test, which Hosted CI intentionally skipped. Code review completed; the pinned real API assertion remains pending local execution. |
| B — Data_analysis API chain | Test asserts package identity and WorkflowStore source custody; Windows runbook uses `C:\\t` TEMP/TMP and pytest basetemp. | Hosted CI explicitly reported `1 skipped` for the pinned real API test. Exact Data_analysis API at `489ac0da2999e002add50d8181d8cb92274c7d05` remains **NOT RUN / NOT ACCEPTED** until Local Agent runs it on Windows. SKIP is not PASS. |
| C — host Skill executor | Existing callback contract and no-executor abstention retained. No host executor implementation is present in this repository. | Host-machine discovery is not possible from this GitHub-only execution context. No executor is fabricated and no alternate model/runtime is introduced. **Blocked pending local host discovery.** |
| D — Project Run decision closure | A single synthetic CLI → ProjectPipeline/WorkflowStore vertical-slice test exercises the source → Evidence Package → Dossier Artifact lineage, pending proposal, explicit `project approve-decision`, DecisionRecord, immutable child Run and child Planning Bundle. It includes a separate no-executor Project Run that abstains. | **Hosted CI PASS:** `tests/test_scientific_planning_e2e.py` — 6 passed. A downloadable archive contains the Dossier JSON/Markdown, parent/child/no-executor Run files, both WorkflowStore databases, synthetic registry and child Bundle. Everything in it is `SYNTHETIC_FIXTURE_ONLY`; it is not real literature or scientific assessment. |
| E — acquisition security boundaries | Fail-closed code and offline regression cases added for access denial, SSO/session expiry, Elsevier PII verification before HTML print, HTML_PRINT_RENDERING labelling, and explicit partial status when multiple SI files are not mapped one-to-one. | **Hosted CI PASS:** `tests/test_literature_acquisition.py` — 32 passed. No WebVPN, Cookie or publisher access was attempted. |

## Host executor contract and blocker

`pipeline_contracts/scientific_planning/skills.py` loads an allow-listed, hash-verified Skill instruction and invokes a caller-supplied synchronous callback. The callback contract accepts `skill_name`, `instructions`, `task` and `payload`, and must return a JSON-compatible mapping.

The existing Data_analysis integration factory returns the pinned Artifact API and project root. It does not return `skill_executor`. The CLI's `project research` path passes `integrations.get("skill_executor")` through and retains separate explicit flags:

- `--allow-external-ai`
- `--allow-local-evidence-to-external-ai`

No real executor endpoint, import path, API, permission scope or synchronous callback was found in the repository. The existence of an approved executor on the user's Windows host remains unverified. Do not treat a Skill markdown file or test fixture as an executor. Until a real host executor is identified and reviewed, no-executor operation must remain UNASSESSED / abstain.

## Hosted CI evidence at the current accepted code head

- Code head: `ac1484aa1a9c89db363f3a9c8cba97e90acc18d1`
- Push workflow: [run 46164949211](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46164949211) — **success**
- Draft PR workflow: [run 46164954362](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46164954362) — **success**
- Full pytest suite: **275 passed, 3 skipped, 112 subtests passed**
- Targeted results from the push job:
  - `tests/test_scientific_planning_e2e.py`: 6 passed
  - SourcePreprocessor regressions: 4 passed
  - `tests/test_literature_acquisition.py`: 33 passed
  - `tests/test_scientific_reasoning_engine.py`: 24 passed
  - Real pinned Data_analysis Artifact API test: **1 skipped**, intentionally separated from Hosted CI; this is not a pass.

Synthetic acceptance artifact:
- [GitHub Actions artifact: scientific-reasoning-vertical-slice-synthetic](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46164949211/artifacts/15271351058)
- Artifact ID: `15271351058`
- Archive manifest: `SYNTHETIC_ACCEPTANCE_MANIFEST.json`
- Parent Dossier: `parent_project_run/scientific_research/dossier-b45020ef672133c41c66/decision_dossier.json` and `decision_dossier.md`
- Synthetic Evidence Package: `data_analysis_mock/data/derived/pipeline_literature/evidence_packages/LIT-EV-164ff252ad68afecb5aa.json`
- Synthetic registered Dossier copy: `data_analysis_mock/data/derived/pipeline_literature/dossiers/dossier-b45020ef672133c41c66/269df9509ea00453a10424fbbf52b83f4a1af1841888d042c94e62fd73290c99.json`
- Parent and approved child Project Run folders: `parent_project_run/`, `approved_child_project_run/`
- Negative no-executor Run: `no_executor_project_run/`
- WorkflowStore snapshots: `workflow_store.sqlite`, `no_executor_workflow_store.sqlite`
- Child Bundle: `approved_child_project_run/scientific_planning/bundle-0c69fc997110374ce7c2/planning_bundle.json`

The archive's own manifest explicitly sets `real_literature_acquisition`, `real_data_analysis_api`, `real_host_skill_executor` and `real_scientific_assessment` to false. The mock registry is only lineage evidence for the synthetic test; it must not be cited as real Data_analysis registration.

Key synthetic IDs and SHA values:
- Parent Run: `project-d4cc3d17ccd74863`
- Approved child Run: `project-cdfb20ca856748dc`
- No-executor Run: `project-17991c0683f842a8`
- DecisionRecord: `decision-record-a0ef22da7b684702`
- Dossier canonical SHA-256: `269df9509ea00453a10424fbbf52b83f4a1af1841888d042c94e62fd73290c99`
- Dossier JSON file SHA-256: `55c7258b40b633e40fdc3c2bd2936531a6560fd7241cbaf9e467939a5ad125dc`
- Dossier Markdown file SHA-256: `a296646c00aaa34f1f97e8fc7a460cbe540edfd3521660627f60a4d7674f6607`
- Parent Frozen source SHA-256: `dc0c88dbad9cc306fa24bcbea22890ec342861a0fa5bdfab86ba713399c418cd`
- Parent Planning Bundle SHA-256: `0f54cbd393cc47f443d4a1b9273691d35c1f9c02d55762a508956cf31981c238`
- Child Planning Bundle SHA-256: `56eec03f505bb80c649970e9b311807ad55b0d355b0e413e57c4cae1ec396aaa`

The Dossier contains three synthetic Evidence IDs: two abstract-only records (one SUPPORTS, one CHALLENGES) and one synthetic full-text page. The target dispersion decision is PROPOSED/PENDING with a LOW-confidence fixture recommendation; a separate unresolved `MethodPlan.parameters.dispersion` issue remains `NO_RECOMMENDATION_INSUFFICIENT_EVIDENCE`. No decision is approved by the test itself; the explicit synthetic CLI approval is what creates the child Run.

## Required local verification

Run from the Pipeline repository root in the user's Windows environment.

### 1. Real Data_analysis API — separately labelled

Use the exact checkout and short TEMP paths from `LITERATURE_ACQUISITION_WINDOWS_ACCEPTANCE_RUNBOOK.md`:

```powershell
$env:PIPELINE_DATA_ANALYSIS_SOURCE_ROOT = (Resolve-Path ..\\Data_analysis_PR11).Path
$oldTemp = $env:TEMP; $oldTmp = $env:TMP
New-Item -ItemType Directory -Force C:\\t | Out-Null
$env:TEMP = 'C:\\t'; $env:TMP = 'C:\\t'
try {
    python -m pytest -q --basetemp C:\\t\\da-api tests/integration/test_data_analysis_pr11_artifact_chain.py
    if ($LASTEXITCODE -ne 0) { throw "Real Data_analysis API integration failed: exit $LASTEXITCODE" }
} finally {
    $env:TEMP = $oldTemp; $env:TMP = $oldTmp
    Remove-Item Env:PIPELINE_DATA_ANALYSIS_SOURCE_ROOT
}
```

The command must report PASS, not SKIP. Retain the complete command output and resolver/WorkflowStore evidence. The exact source checkout must have HEAD `489ac0da2999e002add50d8181d8cb92274c7d05`.

### 2. Synthetic Project Run and scientific-engine regressions

```powershell
python -m pytest -q tests/test_scientific_reasoning_engine.py
python -m pytest -q tests/test_scientific_planning_e2e.py::TestScientificReasoningVerticalSliceE2E
```

The test passed Hosted CI at the recorded head and exports the synthetic Dossier and parent/child/no-executor Run snapshot when `SCIENTIFIC_REASONING_VERTICAL_SLICE_ARTIFACT_DIR` is set. Its Dossier and child Run are not user project artifacts and must remain labelled SYNTHETIC.

### 3. Synthetic literature security regressions

```powershell
python -m pytest -q tests/test_literature_acquisition.py
```

These tests use fakes and must not contact a publisher or load Cookie files.

### 4. Existing host Skill executor discovery

Before creating a host factory, identify an already-installed and approved host executor and provide:
- exact host product/runtime and installed version;
- supported callable/import/IPC interface;
- synchronous-call compatibility and timeout/error behaviour;
- input/output schema and how instructions are bound to the selected Skill;
- permission and data-egress boundaries;
- proof that local full text/Frozen DOCX is excluded unless the separate local-evidence consent is supplied.

Only after this evidence exists should the formal host factory compose that executor with the pinned Data_analysis API and Project Run root. Do not write a placeholder executor or default to another model.

## Safety and execution boundaries

- No real WebVPN login, publisher download, Cookie injection or browser-profile access was performed.
- No CP2K, Slurm, HPC, model generation approval or CalculationPlan execution was performed.
- Dossier approval remains an explicit user action through `project approve-decision`; research output remains PROPOSED / PENDING.
- The fixture evaluator's provenance is recorded as `SYNTHETIC_FIXTURE`; this is not a real host Skill executor.
- Agent A's independent read-only review is pending; no Agent A conclusion is claimed.

## Artifact paths

The synthetic acceptance archive listed above is an actual Hosted CI output. Its Dossier, package registry and parent/child/no-executor Run artifacts are downloadable and reviewable, but are all synthetic fixtures. No real user's Project Run or real Data_analysis registry row was created.
