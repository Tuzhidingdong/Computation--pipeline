# Scientific Reasoning Vertical Slice — Acceptance Status

This report distinguishes implementation, fixture coverage and real-environment evidence.
A committed test is not a passing test. A synthetic artifact registry is not the Data_analysis API.

## Scope and fixed ancestry

- Continuation branch: `agent-b/scientific-reasoning-vertical-slice-20261129`
- Required starting commit: `885df9eee2d3233b99de807474bdf190afafd05c`
- Data_analysis API dependency: `489ac0da2999e002add50d8181d8cb92274c7d05`
- Original PR #9 remains a separate Draft PR based on `agent-b/scientific-planning-architecture-20261128`.

## Phase status

| Phase | Implementation state | Execution evidence |
|---|---|---|
| A — Literature Evidence Package identity | Implemented: REGISTERED response now returns `package_id`; LOCAL_UNREGISTERED retains no Artifact claim. | Regression assertion committed; not executed in this environment. |
| B — Data_analysis API chain | Test asserts package identity and WorkflowStore source custody; Windows runbook uses `C:\\t` TEMP/TMP and pytest basetemp. | Exact pinned Data_analysis integration has **not** been run here. Local Windows acceptance is required; SKIP is not PASS. |
| C — host Skill executor | Existing callback contract and no-executor abstention retained. No host executor implementation is present in this repository. | Host-machine discovery is not possible from this GitHub-only execution context. No executor is fabricated and no alternate model/runtime is introduced. **Blocked pending local host discovery.** |
| D — Project Run decision closure | A single synthetic vertical-slice test exercises ProjectPipeline, WorkflowStore, source/Evidence Package/Dossier Artifact lineage, pending proposal, explicit approval, DecisionRecord, child Run and child Planning Bundle. Includes no-executor abstention. | Test is fixture-only and has **not** been executed here. Its search, acquisition, evaluator and Data_analysis adapters are synthetic. It is not real literature/scientific assessment. |
| E — acquisition security boundaries | Fail-closed code and offline regression cases added for access denial, SSO/session expiry, Elsevier PII verification before HTML print, HTML_PRINT_RENDERING labelling, and multi-SI partial status. | Static review only; synthetic tests have **not** been executed. No WebVPN, Cookie or publisher access was attempted. |

## Host executor contract and blocker

`pipeline_contracts/scientific_planning/skills.py` loads an allow-listed, hash-verified Skill instruction and invokes a caller-supplied synchronous callback. The callback contract accepts `skill_name`, `instructions`, `task` and `payload`, and must return a JSON-compatible mapping.

The existing Data_analysis integration factory returns the pinned Artifact API and project root. It does not return `skill_executor`. The CLI's `project research` path passes `integrations.get("skill_executor")` through and retains separate explicit flags:

- `--allow-external-ai`
- `--allow-local-evidence-to-external-ai`

No real executor endpoint, import path, API, permission scope or synchronous callback was found in the repository. The existence of an approved executor on the user's Windows host remains unverified. Do not treat a Skill markdown file or test fixture as an executor. Until a real host executor is identified and reviewed, no-executor operation must remain UNASSESSED / abstain.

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
python -m pytest -q tests/test_scientific_planning_e2e.py::ScientificReasoningVerticalSliceE2ETests
```

The second test creates an isolated fixture Project Run and fake Data_analysis registry. Its resulting Dossier and child Run are not user project artifacts and must remain labelled SYNTHETIC.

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

The code and tests are committed in this branch. Actual generated Dossier JSON/Markdown, Data_analysis registry rows and a real parent/child Project Run do not yet exist from this execution. The synthetic test will create them under its temporary directory when run. Do not report a path as an existing deliverable until the local test actually emits it.
