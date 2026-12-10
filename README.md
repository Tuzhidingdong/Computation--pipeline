# Coordination DFT Publication Pipeline

Reusable scientific-computing orchestration for approved atomistic structures and deterministic CP2K calculation protocols.

## Governing objective

TASK_PLAN_v1.0.0.md remains unchanged and authoritative. The target lifecycle is:

**CalculationPlan → task DAG → CP2K input generation → existing HPC Skill → monitoring/retrieval → CST validation → Data_analysis → result-driven next tasks → complete report.**

The original synchronous PipelineRunner remains the foundational post-processing node.

## Top-level Agent Skill

Local Agents routing natural-language requests and project inputs through the unified Pipeline CLI should follow the [Computation Pipeline Agent Skill](skills/computation-pipeline/SKILL.md). It defines the five input modes, same-Run clarification/resume, USER_SUPPLIED CP2K deck intake, and execution/privacy gates.

## Implemented on `main` (Wave 1 + Wave 2 + CLI `--profile-file`)

- **Wave 1 (Route B unified pipeline, PR [#309](https://github.com/Tuzhidingdong/Computation--pipeline/pull/309))**: Unified intake (`project start-input`, `project resume-input`, `project start-text`), modeling Q&A / Planner baseline, molecule/conformer execution, and `Data_analysis` artifact read-back and reporting.
- **Wave 2 (Native HPC callable boundary, PR [#310](https://github.com/Tuzhidingdong/Computation--pipeline/pull/310))**: Native callable boundary (`pipeline_contracts/hpc_callable.py`, removing legacy `hpc_runtime.py`) for `BeiLong_HPC` and `UCAS_hpc`; each backend owns its complete SSH/SCP/Slurm/job-record lifecycle.
- **CLI `--profile-file` (PR [#311](https://github.com/Tuzhidingdong/Computation--pipeline/pull/311))**: `project start-input`, `project resume-input`, and `project start-text` accept `--profile-file <path>` to pass an explicit local Project Profile JSON file.
- Versioned CalculationPlan v1.0 with required scientific method, input, runtime, output and QC validation.
- Stable GEO_OPT task identity includes the SHA-256 of the resolved input Artifact bytes.
- SQLite Workflow Run, task, attempt, submission-intent, Job ID, event and recovery state.
- Dynamic ENERGY creation only after CST confirms GEO_OPT convergence and a registered optimized-structure Artifact exists.
- Real adapter factory and local-only runtime configuration; Real execution never falls back to Mock. Compute backends remain `enabled: false` by default in `.pipeline/runtime.local.example.json` pending local configuration.
- Existing Data_analysis APIs for input intake, Artifact resolution, derived Artifact registration, Analysis Run and Evidence Package.
- CLI: plan, validate, preflight, run, status, resume, report, and `project` subcommands (`start-input`, `resume-input`, `start-text`, etc.).
- Explicit Fake/Mock adapter tests, including the Real adapter lifecycle from GEO_OPT to ENERGY and Data_analysis Evidence.

**Real adapter code is implemented, but it has not been run against a live cluster or a real CP2K calculation.** Passing injected tests does not certify the user's local installation, credentials, cluster status or scientific results.

The Pipeline-side callable adapter is implemented on a stacked Draft PR. UCAS [Draft PR #2](https://github.com/Tuzhidingdong/UCAS_hpc/pull/2) remains a read-only first slice, without `validate_input` or the prepare/submit/collect lifecycle. BeiLong [Draft PR #5](https://github.com/Tuzhidingdong/BeiLong_HPC/pull/5) now advertises the full native callable lifecycle, including `validate_input`, headless `submit` gated by digest-verified persisted USER_SUPPLIED authorization evidence, and `collect.local_path` plus SHA-256 for same-workstation output verification. Its current head is `8920acc228e1bc11c059500ba3aced8e35b686fd`; exact-head CI run [`47026789164`](https://github.com/Tuzhidingdong/BeiLong_HPC/actions/runs/47026789164) is queued and native Windows acceptance remains pending. Both backends remain disabled; there is not yet an accepted end-to-end live backend connection. See [Native HPC Callable Contract](docs/NATIVE_HPC_CALLABLE_CONTRACT_V1.md) and [real CP2K/HPC integration guide](docs/REAL_CP2K_HPC_INTEGRATION.md).

## Frozen plan compilation and v4.1 model lifecycle

The independent development branch `agent-b/plan-compiler-v41-model-plugin-20261127` adds:
- `pipeline_contracts.plan_compiler`: standard-library DOCX extraction with paragraph/table source locations, evidence-backed claims, and conflict diagnostics.
- `projects.corr_dft_v4_1.plan_compiler.compile_v41_docx()`: project-profile injection and v4.1 planning blockers.
- `projects.corr_dft_v4_1.model_plugin`: explicit atom/bond graph contract, deterministic coordinate-transform candidate generation, structure validation, Data_analysis Artifact registration bridge, review package and hash-pinned approval.
- `pipeline_contracts.project_lifecycle.ProjectLifecycle`: pre-model stages persisted in the existing WorkflowStore SQLite database; approved Artifact ID/SHA handoff into the existing CalculationPlan controller.

Known v4.1 blockers are intentionally reported rather than guessed: the scope of the 15 WP1 orientations is unresolved, and the detailed isolated-fragment spin list contains six candidates while the summary says four. The project profile preserves both statements. Model construction also requires the actual frozen source definitions, explicit chemical topology/donor assignments and reproducible 3D construction constraints; formulas alone are not treated as a structure.

The current builder transforms a fully specified atom graph. It is not yet a topology inference engine or a substitute for a missing v4.1 atom graph. No real v4.1 model candidate has been claimed or approved.

### Plan compiler CLI

```bash
computation-pipeline compile-v41-docx frozen-plan.docx --plan-version v4.1 --output project-manifest.json
computation-pipeline confirm-manifest project-manifest.json --evidence-id docx-block-000012 --confirmed-by "project owner" --rationale "Confirmed against frozen source table" --output confirmed-manifest.json
computation-pipeline resolve-v41-planning confirmed-manifest.json --orientation-scope per_catalyst --fragment-spin-resolution preserve_detailed_six_correct_summary --confirmed-by "project owner" --rationale "Preserve all six detailed spin cases and correct the summary" --output resolved-manifest.json
computation-pipeline compile-calculation-plan resolved-manifest.json approved-calculation-plan.json
```

The two v4.1 resolutions above are explicit owner decisions; the CLI never applies them automatically.

The v4.1 model plugin exposes `generate_validate_review()` to run deterministic candidate generation, validation, Data_analysis Artifact registration and review. It stops at `AWAITING_APPROVAL`; call `approve_candidate()` only after the owner has reviewed the package. `ProjectLifecycle.create_calculation_run()` then verifies the immutable approval and hands the exact Artifact ID/SHA to the existing CalculationPlan DAG.

## Owner Intake secondary Evidence registration

An Owner Intake Project Run keeps its TOML as the immutable primary source. DOCX/PDF
sources already registered in the pinned Data_analysis Artifact Registry can be
attached to that exact Run with an append-only, hash-chained binding revision.
The official binding API can now produce Evidence rows from `claim_bindings`;
callers no longer need to invent Manifest Evidence IDs for secondary paragraphs or
pages.

The request contains Artifact IDs and explicit target/field relationships only.
It does not contain document bytes, excerpts, parser locators, local paths or
caller-supplied claim values:

```json
{
  "sources": [
    {
      "source_id": "frozen-plan-docx",
      "source_type": "document",
      "artifact_id": "ART-0123456789ABCDEF",
      "claim_bindings": [
        {
          "target_id": "target-id-from-this-run-inventory",
          "field_path": "systems.Cu-20.cluster.shape"
        }
      ]
    },
    {
      "source_id": "supporting-literature-pdf",
      "source_type": "document",
      "artifact_id": "ART-FEDCBA9876543210",
      "claim_bindings": [
        {
          "target_id": "target-id-from-this-run-inventory",
          "field_path": "systems.Cu-20.cluster.atom_count"
        }
      ]
    }
  ]
}
```

The `target_id` must come from the pre-binding Inventory of the same Run. The
expected claim value and target composition are read from that exact Inventory;
they are not accepted from the request. DOCX paragraphs/table cells are parsed by
the Pipeline's deterministic DOCX reader. PDF pages are parsed with PyMuPDF
(`PyMuPDF` is listed in `requirements-literature-acquisition.txt`). A row is emitted only
when the exact target value and composition occur together in a parser-derived
block/page and the value is not locally negated. IDs are stable over Artifact,
locator, target and claim field, and never alias legacy `docx-art-*` names or
`docx-block-*` compiler IDs.

Build the initial Inventory first so the request can name its target IDs, then
register sources and rebuild the formal review and Inventory:

    python -m pipeline_contracts.cli project structure-inventory PROJECT_RUN_ID --state-db STATE_DB --output-root RUNS_ROOT
    python -m pipeline_contracts.cli project bind-secondary-evidence PROJECT_RUN_ID --state-db STATE_DB --output-root RUNS_ROOT --binding-json secondary-evidence.json --expected-manifest-sha256 MANIFEST_SHA256 --data-analysis-source-root DATA_ANALYSIS_CHECKOUT --data-analysis-project-root DATA_ANALYSIS_PROJECT
    python -m pipeline_contracts.cli project evidence-review PROJECT_RUN_ID --state-db STATE_DB --output-root RUNS_ROOT
    python -m pipeline_contracts.cli project structure-inventory PROJECT_RUN_ID --state-db STATE_DB --output-root RUNS_ROOT

Every EvidenceRef is tied to a real `original_as_received` Data_analysis Artifact
record, its public resolver path, basename, size and SHA-256, and the actual parser
locator. Generated rows and target/claim bindings are stored only in the immutable
Run-local `secondary_evidence_bindings/binding_revision_NNNN.json` chain and are
replayed into the in-memory Manifest overlay. The retained TOML, Manifest bytes
and Manifest SHA are not modified.

A matching row is attached only to the Inventory `target_id` and claim explicitly
bound to it. Unrelated DOCX paragraphs and PDF pages are not attached. If no
parsed block/page contains the exact value and composition, the registry retains
`SOURCE_EVIDENCE_MISSING`, creates no EvidenceRef for that claim, and the target
becomes `MISSING_SOURCE_EVIDENCE`. Do not generate a CandidateSet or attempt
Selection for that blocked target. When support exists, regenerate the
CandidateSet from the updated target's exact `source_evidence_refs`; the existing
CandidateSet-bound Selection gate still requires exact EvidenceRef equality.

The legacy `evidence_ids` input remains supported for already-existing Manifest
rows. It is not a parser shortcut: each ID must already resolve exactly once in
the same Run and its locator/source identity must pass the same custody checks.
Historical DOCX-only and Owner Intake-only Runs are not rewritten. The operation
does not register another Artifact, make Owner decisions, invoke a Builder, or
approve/freeze a scientific model.


**Compatibility boundary:** caller-supplied `evidence_rows` are not accepted. Use `claim_bindings` for new parser-backed claim Evidence; use `evidence_ids` only for rows already present in the retained Manifest. See [Issue #239 integration and migration notes](docs/architecture/ISSUE_239_SECONDARY_EVIDENCE_OWNER_DAG_INTEGRATION.md).

## Quick start

    python -m pipeline_contracts.cli plan .\calculation-plan.json
    python -m pipeline_contracts.cli validate .\calculation-plan.json
    python -m pipeline_contracts.cli preflight .\calculation-plan.json --runtime-config .\.pipeline\runtime.local.json
    python -m pipeline_contracts.cli run .\calculation-plan.json --mock
    python -m pipeline_contracts.cli run .\calculation-plan.json --runtime-config .\.pipeline\runtime.local.json

Copy .pipeline/runtime.local.example.json to .pipeline/runtime.local.json inside the Data_analysis project root. Configure each backend-owned native CLI as an argv array using its exact protocol. UCAS uses `ucas_hpc_cli_v1` for capability and known-job status/reconcile only; keep calculation execution disabled while prepare/submit/collect/validate_input are missing. BeiLong uses `beilong_hpc_cli_v1` with the installed `.agents/skills/bscc-a-hpc-workflow/scripts/bscc_a_interface.py` entry point; PR #5 now advertises `validate_input`, receipt-gated headless submission and `collect.local_path` with SHA-256, but exact-head CI and native Windows acceptance are pending. Keep both `enabled` flags false until the relevant backend acceptance is complete. Keep backend-specific SSH, credential, cluster-path, account/QoS and scheduler settings inside those backend repositories; the Pipeline config must not duplicate them. The populated file is Git-ignored and must not be committed.

The CalculationPlan project_root must match data_analysis.project_root in the runtime config. The example plan contains illustrative settings only; replace them with the user's approved scientific method and resources.

## Resume and reporting

    python -m pipeline_contracts.cli status WORKFLOW_RUN_ID --state-db STATE_DB_PATH
    python -m pipeline_contracts.cli resume WORKFLOW_RUN_ID --state-db STATE_DB_PATH --runtime-config .\.pipeline\runtime.local.json
    python -m pipeline_contracts.cli report WORKFLOW_RUN_ID --state-db STATE_DB_PATH --output workflow_report.json

Resume queries a known opaque backend Job reference and never resubmits that task. A lost submit response is reconciled by the same persisted idempotency key; unresolved submission state remains SUBMISSION_UNKNOWN. FAILED_PERMANENT, FAILED_INFRASTRUCTURE and CANCELLED are not restarted by ordinary resume. Monitoring is one backend status operation per resume invocation, not a resident background poller.

## Ownership boundaries

- Computation--pipeline: CalculationPlan, task DAG, workflow state, routing, recovery and report.
- chem-scitoolkit: CP2K input generation and CP2K input/output validation.
- BeiLong_HPC / UCAS_hpc: native callable entrypoint plus their own cluster-specific SSH/SCP/Slurm, templates, permitted paths and Job Record lifecycle.
- Data_analysis: Artifact intake/resolution, derived Artifact registration, Analysis Runs, provenance and Evidence.

No second Artifact Store, parser, SSH/SCP client, scheduler or persistent service is introduced. Upstream HPC repositories and Data_analysis remain read-only dependencies.

## External workflow library decision

jobflow was evaluated for dynamic Flow expansion. It was not adopted because persistent storage and remote execution would introduce another store/manager stack without directly binding the existing HPC Skills. The focused controller uses SQLite for workflow-control state only. See [docs/WORKFLOW_ENGINE_MVP.md](docs/WORKFLOW_ENGINE_MVP.md).

## Verification

    python -m unittest discover -s tests -v
    python -m compileall -q pipeline_contracts tests examples

Latest GitHub Actions evidence: 74 tests, 72 passed, 2 optional live upstream tests skipped; compileall passed. CI does not connect to either HPC system or run production calculations. See STATUS.md.


## Universal Calculation Reporting Framework

All calculation Agents must use the shared, engine-neutral reporting contract and deterministic renderer. The framework defines a four-state metric envelope, a common physics core, eight composable calculation-family sections, four trigger-specific report views, and a registered parser interface. CP2K is the initial adapter; other engines can be added without changing the report envelope.

- Contract and operator protocol: [Universal Calculation Reporting Framework](docs/UNIVERSAL_CALCULATION_REPORTING.md)
- Schema and parser implementation: `pipeline_contracts/reporting.py`, `pipeline_contracts/reporting_registry.py`, `pipeline_contracts/cp2k_reporting.py`
- Render one job or a repeated-input batch: `python -m pipeline_contracts.cli render-report --input-file <OUTPUT> --input-deck <INPUT> --trigger-mode TERMINAL_SUMMARY --output-dir <REPORT_DIR>`
- Export the versioned schema: `python -m pipeline_contracts.cli export-report-schema --output schemas/universal_calculation_report.schema.json`

The report of record is always report.json plus report.md with SHA-256 receipts. Missing measurements remain explicitly NOT_PRINTED / NOT_APPLICABLE / PENDING_INCOMPLETE; Agents must not replace them with zero or freehand a competing report.
