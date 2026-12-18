---
name: computation-pipeline
description: Routes natural-language scientific-computing requests and supplied project files through the official Computation Pipeline CLI, including persisted clarification, model/profile selection, existing CP2K deck intake, and guarded HPC execution.
compatibility: Python 3.11+ and the repository's configured local integrations. This Skill is a routing and safety guide over the checked-in CLI; it does not replace adapters, scientific evidence, approvals, or backend-owned HPC operations.
metadata:
  version: "1.0.0"
  skill-author: "Tuzhidingdong"
  integration-base: "c0c90d40e4bbbd7bc66bab15b7cb06c4882eddd8"
---

# Computation Pipeline

## Use this Skill when

Use this Skill whenever the user asks in natural language to plan, model, calculate, analyze, resume, or report a computational project, or supplies any of these inputs:

1. a natural-language scientific request;
2. a Word/DOCX plan or source document;
3. a structure file without CP2K input decks;
4. a structure together with one or more existing CP2K `.inp` decks;
5. an existing computational result file or a registered Data_analysis Artifact.

Also use the dedicated USER_SUPPLIED route when the user explicitly wants the Pipeline to import and execute their own original structure/CP2K input package rather than generate new model structures or CP2K inputs.

This Skill is a thin operator guide for `pipeline_contracts/cli.py` on its pinned integration base. Do not implement a parallel router, create a second state store, or call private Python internals when an official CLI entry point exists.

## Non-negotiable operating rules

- Inspect the current checkout's `pipeline_contracts/cli.py` and this Skill before invocation if the checkout may have moved. CLI flags and workflow semantics in the checked-out `main` are authoritative; do not assume this Skill overrides code.
- Use explicit input modes. The router does **not** infer the scientific input type from a filename. Classify from the user's stated intent and the actual supplied files; ask one concise question when the route is ambiguous.
- Preserve exact source bytes and immutable Project/Run identity. Save the returned `project_run_id`; resume that Run instead of creating another one.
- Inspect the full JSON result, blockers, warnings, selected IDs, source hashes, and execution state. A zero process exit code is not proof of scientific readiness, approval, execution, or successful delivery.
- Never fill a missing scientific field with a plausible default. A blocker is a valid result and must remain visible until resolved by source evidence or an authorized user decision.

## Five-way intake routing

The unified entry point is:

```bash
python -m pipeline_contracts.cli project start-input --mode <MODE> --project-id <PROJECT_ID> --state-db <STATE_DB> --output-root <RUNS_ROOT> ...
```

Both `--state-db` and `--output-root` are required. `--mode` is required and must be one of the five literal values below.

| User request or supplied input | Official mode | Required route-specific fields |
|---|---|---|
| Natural-language request | `TEXT` | Exact user wording via `--text` or UTF-8 `--text-file`. This enters SemanticIntent / Planner intake. |
| Word/DOCX document | `DOCX` | `--source-path <DOCX_FILE>`. The source path is retained and the DOCX lifecycle is started. |
| Structure only (for example, CIF/XYZ/PDB supported by the configured intake) | `STRUCTURE_ONLY` | `--structure-path <STRUCTURE_FILE>`; configured Data_analysis project root is required. |
| Structure plus existing CP2K decks | `STRUCTURE_AND_INPUTS` | `--source-root <SOURCE_ROOT> --structure-file <STRUCTURE_FILE> --input-file <DECK>`; repeat `--input-file` for every deck. Configured Data_analysis project root is required. |
| Existing calculation output | `RESULT_FILE` | Exactly one of `--result-file <FILE>` or `--artifact-id <ARTIFACT_ID>`; configured Data_analysis project root is required. Use `--expected-sha256` when the caller already has the expected digest. |

The `TEXT` route can be invoked as:

```bash
python -m pipeline_contracts.cli project start-input --mode TEXT --project-id <PROJECT_ID> --text-file <USER_TEXT_UTF8_FILE> --state-db <STATE_DB> --output-root <RUNS_ROOT>
```

For a concise text request, `--text "<exact user wording>"` is also supported. The dedicated `project start-text` command is another supported text-originated entry point; it takes `--project-id`, exactly one of `--text` / `--text-file`, and the same required state/output roots. When using that dedicated route, use `project resume-text` or the TEXT mode of `project resume-input` to continue its existing Run.

For `NEXT_STEP` TEXT intake, the Project adapter may dispatch the registered molecule Builder when the Planner returns a ready molecule recipe and all execution gates are satisfied. Such output is a generated candidate, not an owner-approved or frozen model. Do not provide invented inputs or interpret Builder execution as scientific approval.

Do not relabel a structure-only input as `STRUCTURE_AND_INPUTS` just because an unrelated `.inp` file is nearby. Do not treat an output/result file as a source structure. If a user supplies a bundle whose role is unclear, ask which file is the structure, which files are input decks, and whether the user wants result analysis or new calculations.

### Project Profile

`--profile-file <LOCAL_JSON>` is supported by `project start-input`, `project resume-input`, and `project start-text`. It selects the built-in strict Project Profile resolver and a trusted, registered ProjectAdapter (or the explicitly supplied bridge). Use only a real local profile supplied or approved by the user. The CLI rejects combining `--profile-file` with legacy `--project-profile`; do not pass both. Do not manufacture a Project Profile or invent its adapter identity/version/API version.

For a Run that already exists, `project resume-input <PROJECT_RUN_ID> ... --profile-file <LOCAL_JSON>` can resume the same Run with the profile now supplied. The `resume-text` parser exposes the legacy `--project-profile` option, not `--profile-file`; use the unified `resume-input` TEXT route when the built-in `--profile-file` option is needed.

### Resume an existing Run

```bash
python -m pipeline_contracts.cli project resume-input <PROJECT_RUN_ID> --state-db <STATE_DB> --output-root <RUNS_ROOT>
```

The CLI can derive the original mode from the retained Run; `--mode` may be supplied when necessary. For TEXT Runs, this delegates to the text-originated resume contract. For STRUCTURE_ONLY / STRUCTURE_AND_INPUTS, it re-enters the owning structure intake adapter. For RESULT_FILE, it verifies the original stored request and source identity before re-reading; a changed file is blocked, not silently re-imported. For DOCX, the persisted Run and its formal evidence-review lifecycle remain authoritative.

Use `--request-mode NEXT_STEP` by default. Select `FULL_WORKFLOW` only when the user explicitly requested that scope and the required caller-owned WorkflowPlan / integrations are configured. Do not claim that a single `NEXT_STEP` run completed the entire pipeline.

## Owner-Facing Scientific-Only Gate

This is a mandatory interaction boundary for every Agent and every Pipeline entry point. The Project Owner is the decision-maker for **scientific meaning and computational-resource tradeoffs**, not the Pipeline's engineer, CLI operator, JSON author, or workflow debugger.

### What may be escalated to the Owner

Only ask the Owner to decide a genuine scientific or computational-resource issue that cannot be recovered from the Word source, current Manifest/Evidence, an approved Project Profile, a verified capability rule, or a valid existing decision. Examples include model identity/physical role, scientifically consequential method settings (functional, basis, charge, spin, boundary conditions, convergence targets), and a real choice among verified compute/resource profiles or input-generation precision tiers.

Before asking, inspect the source Word/DOCX, Manifest and Evidence references, current Project/Run context, approved profile and relevant contracts. Do not ask the Owner to repeat information already present in those sources. If evidence is not sufficient to recommend a scientific value, say so explicitly; do not turn a guess into a default.

### Engineering and workflow questions are execution-agent-owned

**Never ask the Owner** for any of the following, even when they appear as a blocker or missing field:

- owner_authorizer factory path, callback signature, integration-factory module/path, or how to wire the authorization callback;
- CLI argument/flag names, parameter formatting, command syntax, JSON payload shape, JSON Schema, schema validation, or a request to paste/write/fix JSON;
- Git branch names/strategy, PR/worktree arrangement, code/module/API wiring, test layout, or internal state/database details;
- whether a run should be split into single-target or multi-target batches, how target IDs should be dispatched, or other internal execution partitioning.

The execution agent must inspect pipeline_contracts/, the checked-in CLI/parser, adapters, contracts, tests and existing integration configuration, then implement or configure the required engineering path itself. A factory default, parser mapping, schema adapter, target-scope dispatch or other deterministic wiring is not a scientific decision. If it cannot be resolved safely from repository contracts and authorized local configuration, preserve the technical blocker and report it in ordinary user-safe language; do not convert it into an Owner question.

### Mandatory natural-language choice presentation

Every human-facing clarification gate, formal scientific decision proposal, ResourceProfile choice, and three-tier input-generation confirmation must be presented as a **natural-language scientific/computational choice**, never as a raw field-path list or a request for a JSON object. Use the returned owner_facing presentation contract when present. Each question must include:

1. question_zh / question_en: a clear ordinary-language question;
2. physical/scientific meaning: what the choice changes in the model, electronic structure, boundary conditions, convergence, or compute allocation;
3. Word/source clue: the exact recoverable source locator (document, page, section, table, figure or Manifest evidence); if none exists, say that the execution agent has not yet found a source-backed value;
4. explicit A/B/C options, with the actual candidate value/label and its effect on scientific precision/validity, expected runtime direction, and core-hour/resource consumption;
5. a recommended option and the reason it is recommended. The recommendation is advisory only; it must be grounded in the returned evidence/policy and must never be silently selected.

Do not invent wall-clock estimates, speedups, core-hours, resource allocations, accuracy guarantees or a recommended scientific value. When the contract only supports qualitative comparisons, state the direction (for example, lower/higher relative to Balanced) and explicitly state that absolute runtime/core-hours cannot be estimated without a matching benchmark and verified allocation. For an unresolved scientific parameter, the choices may be (A) recover the exact value from Word/approved evidence, (B) enumerate evidence-backed candidates for the Owner to compare, or (C) defer and keep the Run blocked. Recommend deferral when no evidenced choice exists.

### Fast / Balanced / High-Accuracy input-generation choices

When project input-generation-options (or its returned tier proposal) provides Fast, Balanced, and High-Accuracy, show them as A/B/C in that order. Explain that Fast relaxes numerical/convergence settings for quicker exploration, Balanced retains the frozen Plan baseline, and High-Accuracy tightens numerical/convergence settings and generally costs more. Show the actual tradeoff, estimated_runtime.relative_to_balanced, absolute_estimate, unresolved fields and recommendation returned by the tier proposal; do not replace those values with guessed performance numbers. The current tier contract marks Balanced as recommended, but it still requires an explicit Owner choice. A tier choice does not rewrite the frozen CalculationPlan, revalidate a changed input, approve a model, grant Freeze, or authorize HPC submission. Any changed variant must pass the existing scientific revalidation/review/freeze lifecycle.

### Compact replies and automatic mapping

The Owner may reply only with short choices such as 1A, 2B (or 1B for one question). Match every answer by its displayed question number and question_id, then map the selected option's source-backed value to the corresponding internal field in the existing InformationGap/Plan contract. The system, not the Owner, assembles the structured answer/JSON. Reject unknown, duplicate, out-of-range or unavailable choices; a lookup/defer option with no resolved scientific value must trigger agent-side follow-up, not a fabricated value. Do not expose raw field paths as the Owner-facing label.

A compact conversational choice is only a clarification answer. It is not Evidence, an Owner DecisionRecord, formal authorization, approval, Freeze, or --authorize-submit. Keep every existing SHA-256 dependency, evidence review, Owner authorization, model approval, Freeze, exact-package confirmation, and backend submission gate unchanged.

## Progressive clarification and same-Run continuation

Treat statuses and blocker codes as machine-readable workflow state, not as a reason to guess. Read the returned question, choices, missing field paths, source references, Run ID, and relevant digests. Explain only the next unresolved item in plain language and ask the smallest useful question.

### `MODEL_SELECTION_REQUIRED`

- Present only the candidates returned by the current SemanticIntent/model registry, including the supplied labels and relevant availability information.
- Ask the user to select one. Do not choose the first, most familiar, cheapest, or apparently best model.
- After the user's explicit choice, continue the **same** Run with `--selected-model-candidate-id <RETURNED_CANDIDATE_ID>` on `project resume-input`. This flag is also supported by `start-input` and the dedicated text commands. Never invent a candidate ID.

### `PROJECT_PROFILE_MISSING`

The registered adapter's project context is not available yet. First inspect the official profile resolver and existing approved local profiles/configuration yourself. Do not ask the Owner to author, paste, debug, or format a Project Profile JSON file. If a genuine scientific/project fact is missing, ask only for that fact in natural language using the scientific-only choice contract; otherwise preserve the technical blocker and report the missing approved integration/configuration in user-safe language. Resume the same Run only through the supported Project route after the approved profile is available.

### `NEEDS_USER_DECISION` and `WAITING_FOR_NEXT_STEP_INPUT`

- Display only the returned pending_questions[].owner_facing.question_zh (or question_en) and its A/B/C options, recommendation, source clue, precision/runtime/core-hour impact. Do not expose raw field_path, blocker codes, accepted JSON shapes, source payloads, schema names, CLI requirements or internal integration details as an Owner prompt.
- For isomer / conformer / topology ambiguity, explain that the alternatives are chemically distinct. Show only the exact candidate identifiers and source-backed distinguishing information already returned by the Planner, rendered in the scientific-only choice format. Ask which one the Owner intends; never choose based on a name, a guessed SMILES, a generated coordinate set, or model preference.
- If the returned blocker is an engineering, workflow, parser, integration, schema, CLI, provenance plumbing or target-dispatch issue, do not ask the Owner to fix it. Inspect pipeline_contracts/ and solve it within the execution boundary, or report a technical blocker without escalating implementation details.
- Once the user answers, pass the answer through the configured official InformationGapLoop and shared ScientificContextStore contract so it is recorded and verified as a `USER_ANSWER` for the matching session, Project Run, Profile digest, and planning-input digest. Then invoke `project resume-input <PROJECT_RUN_ID> ...` with the same state DB and output root.
- The CLI does **not** expose a generic `--answer` or `--user-answer` flag. Do not invent one and do not write directly into internal SQLite tables or Run files. If the official InformationGapLoop / ScientificContextStore integration is unavailable, stop and report that the answer cannot yet be safely attached to the Run.
- A `USER_ANSWER` is clarification context only. It is not scientific Evidence, not an Owner DecisionRecord, not approval, and not Freeze.

Important distinction: a formal DOCX Manifest evidence confirmation, Owner authorization, model approval, or Freeze is **not** an ordinary `USER_ANSWER`. The DOCX next-step adapter explicitly separates its formal evidence-review gate from user clarification. Use the corresponding official Project operation and actual authorization boundary; never downgrade an approval gate into a conversational answer.

### Input-generation tier decision (mandatory before CP2K deck generation)

Whenever the workflow is preparing a new CP2K input deck (including `project prepare-inputs`), first obtain the source-derived comparison from the official `project input-generation-options` command. The comparison is based on the exact approved structure and frozen CalculationPlan and must show atom count, element composition, system type, periodic/non-periodic boundary conditions, and all three Fast / Balanced / High-Accuracy proposals.

Present the complete comparison to the user before generating any input:

| Dimension | Fast (exploration) | Balanced (default recommendation) | High-Accuracy (benchmark) |
|---|---|---|---|
| Vacuum / box margin | Source-derived margin when geometry permits; otherwise unresolved | Same source-derived margin; no invented padding | Same source-derived margin; no invented padding |
| CUTOFF / REL_CUTOFF | Lower relative proposal from the frozen Plan baseline | Preserve the frozen Plan baseline | Higher relative proposal from the frozen Plan baseline |
| EPS_SCF | Looser relative threshold | Preserve the frozen Plan threshold | Tighter relative threshold |
| SCF strategy | Preserve the Plan's OT / DIAGONALIZATION choice; lower iteration budget | Preserve the Plan strategy and iteration budget | Preserve the Plan strategy; larger iteration budget |
| Geometry optimization | Show source-derived maximum steps and force criterion; missing values remain unresolved | Same Plan baseline | Show tighter / larger relative values only when the Plan supplies a baseline |
| Estimated runtime | Relative-to-Balanced heuristic only | Approximately 1.0× comparison baseline | Relative-to-Balanced heuristic only |

Use exact numeric values from the returned tier catalog; do not manually invent or silently substitute missing values. Include each tier's trade-offs, unresolved fields, and runtime caveats. Absolute minutes / hours / days may be stated only when same-system historical timing evidence and the actual resource profile are available. Otherwise report only the relative heuristic and state that absolute timing is unknown. For finite clusters, slabs, wires, or other non-periodic systems, show a vacuum margin only when it can be computed from resolved coordinates and an orthogonal cell; otherwise mark it unresolved and ask for an explicit value if required.

Ask the user to select exactly one tier (`Fast`, `Balanced`, or `High-Accuracy`) and collect any explicit allow-listed overrides. Do not run `project prepare-inputs` before that choice. The CLI accepts `--input-generation-tier` and an optional UTF-8 JSON object via `--input-generation-overrides-file`. The current allow-list covers vacuum / cell dimensions, `cutoff_ry`, `rel_cutoff_ry`, `eps_scf`, `max_scf`, `max_opt_steps`, and `max_force_hartree_per_bohr`; unknown fields, non-finite values, values outside defined ranges, non-integers, inadequate vacuum clearance, and contradictory vacuum / cell overrides are rejected.

Example sequence (retain the exact project Run and existing integration arguments):

```bash
python -m pipeline_contracts.cli project input-generation-options <PROJECT_RUN_ID> --state-db <STATE_DB> --output-root <RUNS_ROOT> --integration-factory <MODULE:FACTORY> --data-analysis-source-root <DATA_ANALYSIS_SOURCE>
python -m pipeline_contracts.cli project prepare-inputs <PROJECT_RUN_ID> --state-db <STATE_DB> --output-root <RUNS_ROOT> --integration-factory <MODULE:FACTORY> --data-analysis-source-root <DATA_ANALYSIS_SOURCE> --chem-scitoolkit-source-root <CHEM_SCITOOLKIT_SOURCE> --input-generation-tier Balanced --input-generation-overrides-file <OVERRIDES_JSON>
```

The `cp2k_input_preparation.json` record and Data_analysis derived Artifact provenance retain the schema version, selected tier, frozen Plan baseline, preset values, explicit overrides, effective builder values, system summary, unresolved fields, relative runtime estimate, and the approved candidate's `target_id` when the Project Run is target-scoped. The same `target_id` is also exposed in the tier catalog's `system` object. The frozen CalculationPlan is not silently rewritten.

**Multi-target boundary:** #330 isolates Manifest-first planning and Builder artifacts per selected target, but the current model-approval / CalculationPlan freeze / CP2K input-preparation lifecycle still binds one approved candidate and one frozen Plan per Project Run. Do not treat one `project input-generation-options` or `project prepare-inputs` call as a batch over all selected targets. Until per-target approval and Plan freezing are supported, run the input-generation lifecycle against a separately selected and approved target-bound Project Run; retain and verify its exact `target_id` in the preparation report and Artifact provenance. Tier selection is not model approval, scientific validation, Freeze, backend authorization, or HPC submission. A parameter variant that differs from the frozen Plan is marked `requires_scientific_revalidation`; it cannot be submitted through `project execute-prepared-inputs` until the variant has been scientifically reviewed and represented by a newly reviewed / frozen Plan. Preserve every existing approval, exact Artifact lineage, parser/linter, `--authorize-submit`, and backend-issued authorization gate.

## Original user-supplied CP2K package

Use `user-supplied {import,validate,confirm,run,resume}` only when the user intends to preserve and execute original supplied structure / CP2K decks. This is a separate path from generating a new model or preparing generated inputs.

Prerequisites: the exact Project Run must already have a current Structure Inventory and an explicit selection identifying exactly one `READY` target. The intake checks the selected target's composition and atom count against the supplied structure and binds the import to that Project / Run / target. Do not bypass this prerequisite or import into a different Run.

The official sequence is:

1. **Import original bytes:** `user-supplied import` with `--source-root`, `--structure-file`, one or more repeated `--input-file`, `--store-root`, `--project-id`, `--run-id`, and `--imported-by`. Treat the source structure and decks as user-authored immutable inputs; do not edit or regenerate them during import.
2. **Technical validation only:** `user-supplied validate` with `--package`, `--runtime-config`, `--backend {ucas,beilong}`, `--resource-profile`, `--cp2k-version`, `--structure-target-id`, and `--output`. Continue only from the returned current validation report and exact package digest.
3. **Explicit exact-package authorization:** `user-supplied confirm` with the same `--package`, `--report`, selected runtime/backend/resource profile, `--actor`, and the required `--confirm-exact-package` flag. This is an execution authorization for that digest-bound package only. The CLI explicitly marks scientific review as `NOT_ASSESSED` and scientific approval as `NOT_CLAIMED`; it is not model approval or Freeze.
4. **Execution:** `user-supplied run` requires the exact package/report/authorization, local runtime, backend/resource profile, Data_analysis roots, structure custody root, and the required `--authorize-submit` flag. It can submit a real HPC job. Invoke it only after the user explicitly authorizes submission of that exact validated package to the identified backend/resource profile.
5. **Recovery:** `user-supplied resume <WORKFLOW_RUN_ID>` resumes the persisted Workflow Run and also has a required `--authorize-submit` gate. It is not a new-package execution shortcut; use only with the exact existing Run and an existing user authorization.

The generated-input Project route is separate: `project prepare-inputs` prepares/registers inputs and does not execute them; `project preflight-prepared-inputs` is the read-only preflight; `project execute-prepared-inputs` is the submission route and requires `--authorize-submit` plus the backend-issued authorization reference. Never replace these steps with direct SCP, SSH, Slurm, or a backend shell command.

## 按需后处理路由规则

Post-processing is an explicit, stage-gated operation. The five independent stages are `collect`, `qc`, `analyze`, `plot`, and `report`. The default for `project postprocess` is only `collect,qc`; an unselected stage must not run as a side effect. Every invocation must declare `--engine-name cp2k`, `--engine-name orca`, or `--engine-name lammps`. An omitted or unsupported engine is rejected; the CLI never guesses from filenames and never falls back to CP2K.

- **The user only asks to retrieve/download results:** run only `collect`. Synchronize the persisted job/task state, retrieve only requested/declared outputs within the configured collection bounds, verify SHA-256, and register/verify the Artifacts. Do not run QC, analysis, plotting, or report generation.
- **The user asks whether a calculation finished, converged, or what its energy is:** run `qc` only when the required outputs have already been collected; otherwise run `collect` followed by `qc`. QC performs RealCSTAdapter validation, standardized CP2K summary and convergence checks, then refreshes task progress/dedup state. Do not plot or generate the four-piece report.
- **The user asks to retrieve and plot PDOS or SCF:** run `collect` plus `plot`, and name only the requested plot kinds, for example `--stages collect,plot --plots pdos` or `--stages collect,plot --plots scf,pdos`. PDOS inputs are grouped per subtask and projection family. Every completed plot must have a companion Source Data Artifact independently read back from Data_analysis and linked by Artifact ID, SHA-256 and format. A `MISSING_PLOT_SOURCE_DATA` warning means journal-grade reproducibility is not satisfied.
- **The user asks for the final report/four deliverables:** only then select `report`. Report generation does not redraw every available chart by default. Add `--plots <explicit-list>` only when the user also explicitly requested figures. A report-only request must not trigger plotting.

For ORCA/LAMMPS, `collect` verifies already-persisted, byte-verified engine output Artifacts; this route does not submit or retrieve a new HPC job. `qc` parses ORCA termination/SCF/geometry convergence and vibrational frequencies, or LAMMPS version, build-package evidence, required thermo columns, and normal termination. `analyze` uses Project Result Intake plus the Data_analysis engine API; `plot` delegates publication figures and their Source Data/figure manifests; `report` writes methods prose and a structured summary. Keep the engine declaration consistent with the persisted Workflow Plan.

Examples (retain the exact Project Run and local Data_analysis roots):

```bash
# Retrieve only (runtime config is used only to attach to already-persisted Job IDs and retrieve outputs; this command never submits a new job)
python -m pipeline_contracts.cli project postprocess <PROJECT_RUN_ID> --engine-name cp2k --stages collect --state-db <STATE_DB> --output-root <RUNS_ROOT> --data-analysis-source-root <DATA_ANALYSIS_SOURCE> --data-analysis-project-root <DATA_ANALYSIS_PROJECT> --runtime-config <RUNTIME_JSON>

# Check completion / convergence / energy; collect first if necessary
python -m pipeline_contracts.cli project postprocess <PROJECT_RUN_ID> --engine-name cp2k --stages collect,qc --state-db <STATE_DB> --output-root <RUNS_ROOT> --data-analysis-source-root <DATA_ANALYSIS_SOURCE> --data-analysis-project-root <DATA_ANALYSIS_PROJECT> --runtime-config <RUNTIME_JSON>

# Retrieve and plot only PDOS
python -m pipeline_contracts.cli project postprocess <PROJECT_RUN_ID> --engine-name cp2k --stages collect,plot --plots pdos --state-db <STATE_DB> --output-root <RUNS_ROOT> --data-analysis-source-root <DATA_ANALYSIS_SOURCE> --data-analysis-project-root <DATA_ANALYSIS_PROJECT>

# Explicitly requested four-piece final report; no implicit chart discovery
python -m pipeline_contracts.cli project postprocess <PROJECT_RUN_ID> --engine-name cp2k --stages report --state-db <STATE_DB> --output-root <RUNS_ROOT> --data-analysis-source-root <DATA_ANALYSIS_SOURCE> --data-analysis-project-root <DATA_ANALYSIS_PROJECT>

# Run all five ORCA post-processing stages on persisted outputs
python -m pipeline_contracts.cli project postprocess <PROJECT_RUN_ID> --engine-name orca --stages collect,qc,analyze,plot,report --analyses engine_results --plots publication_figures --state-db <STATE_DB> --output-root <RUNS_ROOT> --data-analysis-source-root <DATA_ANALYSIS_SOURCE> --data-analysis-project-root <DATA_ANALYSIS_PROJECT>

# Run all five LAMMPS post-processing stages on persisted outputs
python -m pipeline_contracts.cli project postprocess <PROJECT_RUN_ID> --engine-name lammps --stages collect,qc,analyze,plot,report --analyses engine_results --plots publication_figures --state-db <STATE_DB> --output-root <RUNS_ROOT> --data-analysis-source-root <DATA_ANALYSIS_SOURCE> --data-analysis-project-root <DATA_ANALYSIS_PROJECT>
```

`--analyses bader,thermo` and `--plots scf,pdos` are explicit operation lists, not shorthand for "all". When the corresponding list is empty, the stage is skipped. `user-supplied resume` and existing Workflow recovery default to collection plus QC/recovery state refresh only; they must not auto-run analyses, figures, or four-piece reports. Do not add post-processing stages merely because their dependencies happen to be available.

## Other Project lifecycle entry points

Use these commands only when the retained Run state and the returned next-step contract call for them; do not skip stages or infer success from a command name.

- **Inspect existing state:** `project status`, `project review`, `project report`, and `project decisions`.
- **Inventory and scope:** `project structure-inventory`, `project select-structures`, and `project bind-secondary-evidence`.
- **Evidence and explicit decisions:** `project evidence-review`, `project confirm`, `project approve-evidence-owner`, `project submit-owner-decision`, `project approve-decision`, `project revoke-owner-decision`, and `project attach-validation-reports`.
- **Model and calculation preparation:** `project plan`, `project generate-models`, `project approve`, `project freeze-plan`, `project input-generation-options`, and `project prepare-inputs`.
- **Execution boundary:** `project preflight-prepared-inputs` is read-only; `project execute-prepared-inputs` is the explicit submission operation and has a required authorization gate.
- **Research:** `project research` performs the configured bounded literature-research route; honor its external-AI, PaperQA2, full-text, and local-evidence consent flags independently.

These names are verified against the current CLI parser. Read the exact `--help` or the corresponding parser in `pipeline_contracts/cli.py` for each command's arguments. Inventory selection, evidence confirmation, Owner decisions, model approval, Freeze, and execution authorization are different state transitions; never substitute one for another.

## Scientific, approval, and HPC safety gates

- Never fabricate or silently infer scientific parameters, coordinates, cell data, charge, multiplicity/spin, atom/bond topology, SMILES, conformer identity, isomer identity, model type, basis/pseudopotential, functional/dispersion, cutoff, convergence criteria, k-points, boundary conditions, or resource requirements. Use only source-backed values, registered policy, or explicit user decisions. Otherwise leave the field unresolved and ask.
- Never fabricate an approver, owner identity, authority, EvidenceRef, DecisionRecord, approval receipt, Freeze receipt, package digest, backend authorization reference, or user consent. Do not impersonate the Project Owner or an authorized delegate.
- Never call model `approve`, `approve-decision`, `freeze-plan`, `user-supplied confirm`, `project execute-prepared-inputs`, `user-supplied run`, or `user-supplied resume` on implied or assumed consent. An instruction to “work on the model” or “run the pipeline” is not, by itself, authorization to incur HPC charges.
- Never bypass `--confirm-exact-package` or `--authorize-submit`. Do not turn on a disabled backend or alter local runtime settings to make a blocked submission pass. The selected backend, resource profile, exact package/input digest, and charge-bearing action must be clear to the user before asking for approval.
- `SUBMISSION_UNKNOWN` means the remote submission outcome is unresolved. Do **not** run the package again, create a new Workflow Run, change the idempotency key, or submit a replacement job. Only use the existing backend-owned `reconcile` operation against the persisted submission intent / idempotency identity. The Pipeline CLI has no standalone top-level `reconcile` subcommand; do not invent one. If the configured backend does not expose its official reconciliation path, stop, preserve the unknown state, and ask for operator intervention. Resume/recovery must not turn into a fresh submission.
- Ordinary `resume` is not permission to restart terminal failures or re-submit. Respect the returned workflow state and backend contract. Do not retry an unknown, failed-permanent, or cancelled calculation by changing its identity.

## Privacy, secrets, and publication hygiene

Never write any of the following to Git, tracked test fixtures, commit messages, PR descriptions/comments, CI logs, or public reports:

- API keys, access tokens, passwords, cookies, private SSH material, or credentials;
- private workstation/project paths, mounted drive letters, usernames, hostnames, internal URLs, or account identifiers;
- real cluster account / QoS / partition allocations, scheduler settings, or other private execution configuration;
- real system atom coordinates, private structure files, user-authored input decks, unpublished model geometry, or private scientific source excerpts.

Keep sensitive configuration in the user's local-only ignored runtime/profile files and local secret store. When reporting progress publicly, report only sanitized command categories, non-sensitive statuses, changed repository paths, commit / PR identifiers, and CI links. Never paste full local JSON results if they contain private paths, identity snapshots, coordinates, or backend details.

## CLI surface checked for this Skill

The checked-in CLI exposes these relevant route names:

- `project start-input`, `project resume-input`, `project postprocess`;
- `project start-text`, `project resume-text`;
- `project input-generation-options`, `project prepare-inputs`;
- `user-supplied import`, `user-supplied validate`, `user-supplied confirm`, `user-supplied run`, `user-supplied resume`.

The unified `start-input` modes are `DOCX`, `TEXT`, `STRUCTURE_ONLY`, `STRUCTURE_AND_INPUTS`, and `RESULT_FILE`. Re-check `pipeline_contracts/cli.py` before relying on any future flag or newly added subcommand.

## CP2K comparison-group contracts and generation-time advisor (mandatory default)

For every newly generated CP2K deck, classify the exact target with classify_cp2k_system(...) and resolve its comparison policy with resolve_comparison_group_policy(...) before proposing Fast / Balanced / High-Accuracy settings. When the calculation belongs to a group, pass the same resolved group policy to every member; do not infer a group from a filename or silently change its scientific scope. When there is no cross-task energy difference, use one standalone_single_target contract for that independent target.

The five supported energy-comparability contracts are:

1. **Adsorption energy (adsorption_cycle)** — keep substrate, gas adsorbate and adsorbed complex on one functional/dispersion, element-wise basis and pseudopotential, CUTOFF/REL_CUTOFF/grid, EPS_SCF, energy quantity, electrostatics and SCF/occupation protocol. If any member is metallic or open-shell, use the resolved group-wide DIAGONALIZATION + identical SMEAR policy for the gas reference as well as the cluster/complex. Do not switch only the isolated molecule to direct OT.
2. **Transition-state pathway (transition_state_pathway)** — keep IS, FS, CI-NEB or DIMER path replicas and TS on one electronic/grid/boundary/spin/SCF baseline. Lock the chosen path algorithm and its own parameters. CI-NEB image count, spring convention and endpoint constraints must match; do not impose NEB-only controls on DIMER. A highest-energy NEB image is not by itself a verified first-order saddle.
3. **Implicit solvation (implicit_solvation)** — retain the explicit gas-reference / solvated-target role switch while locking the electronic method and all SCCS physical parameters, including dielectric, method, ALPHA/BETA/GAMMA/DELTA_RHO, derivative/core-fill convention and method-specific cavity controls. SCCS MIXING and MAX_ITER are target-adaptive only if the same declared convergence thresholds are met.
4. **Frequency thermochemistry (thermochemistry_vib)** — lock the energy-reference method and geometry policy, finite-difference displacement DX and unit, temperature, pressure/standard-state convention, frozen-atom policy and the declared harmonic/low-frequency treatment before combining ZPE/Gibbs terms.
5. **Independent task (standalone_single_target)** — impose no cross-task energy-difference lock, but still classify the system and run the per-target convergence, grid, memory and resource checks.

Keep group-locked scientific fields distinct from target-adaptive settings. Functional, dispersion, basis/pseudopotential for a shared element, CUTOFF, REL_CUTOFF, grid setup, EPS_SCF, SCF route/smearing, spin-treatment protocol, energy quantity, electrostatic convention, periodic supercell and k-point mesh are not resource-tuning knobs. MPI ranks, nodes and memory allocation; compact finite-system box lengths subject to the density-boundary rule; preconditioner, mixing, restart and iteration budget may adapt only within the resolved contract. An isolated finite-box size may change between group members when the Poisson/density criterion is satisfied; a periodic supercell may not.

### One-pass CP2K draft health check

Before an input-generation tier is presented, audit each tier draft with refine_cp2k_draft_once(...) using the resolved system geometry, comparison-group policy and available resource profile. The same one-pass check is mandatory again on the actual CP2K deck returned by the pinned Builder immediately before it is written or registered.

- The automated rewrite budget is **at most one**. Accept only PASS or PASS_AFTER_REWRITE; record the before/after diagnostics, change summary, cell/grid/FFT estimate, MPI ranks and memory per rank.
- For PSOLVER MT with PERIODIC NONE, clearly label the FFT volume as **MT × 8**: CP2K's three doubled dimensions multiply the grid volume by eight. Report both the estimated grid scale and memory estimate; one complex FFT array is not a full-process memory estimate.
- For a small independent closed-shell molecule, the advisor may propose a compact 12–15 Å-class box when its coordinate/density extent supports that choice, fewer MPI ranks, and direct &SCF / &OT. These are generated-draft performance recommendations, not silent edits to a frozen Plan or proof of scientific convergence.
- In a metal/open-shell adsorption or pathway group, preserve the resolved group-wide DIAGONALIZATION and identical SMEAR policy; the isolated adsorbate is not an exception. Do not rewrite a locked SCF/occupation field to OT.
- On NEEDS_OWNER_DECISION, a scientific comparability conflict, unresolved post-rewrite diagnostic or genuine hardware/memory ceiling must be returned as a structured Owner decision. Do not throw a fatal generation exception, write/register a deck as prepared, create a Workflow Run, or submit anything. Present the explicit scientific-vs-resource trade-off and wait for the Owner's decision through the existing decision contract.
- Persist the optional cp2k_advisor_receipt alongside the existing preparation report and Artifact provenance without changing existing Artifact or handoff schema versions. The receipt is evidence of a generation-time technical check only; it is not scientific approval, model approval, Plan Freeze, or submission authorization.

The advisor never changes the frozen CalculationPlan, does not waive MODEL_VALIDATE, does not bind a new SHA to old approval, and does not grant --authorize-submit. Preserve the existing exact-package/input SHA-256, Artifact parent lineage, evidence/approval/Freeze, backend authorization and execution gates. A changed energy-sensitive field still requires scientific revalidation and a newly reviewed/frozen Plan.



## CP2K runtime health watchdog and bounded recovery (mandatory while polling)

Every monitoring / execution Agent polling a running CP2K job must inspect the latest
available CP2K output with the read-only health command on each polling cycle:

    python -m pipeline_contracts.cli inspect-cp2k-health --output-file <CP2K_OUTPUT_FILE> --job-id <ORIGINAL_SCHEDULER_JOB_ID> --attempt-index <ZERO_BASED_REMEDIATION_INDEX> --max-remediations 2 --json

Pass --expected-multiplicity <M> when the frozen calculation record declares it,
and pass --has-bs when the exact approved input contains a broken-symmetry section. Always pass the scheduler's original job ID with --job-id; CP2K stdout does not reliably contain that identifier, and the audit record must stay linked to the original job.
The command reads output text only and emits health evidence, metrics, a deterministic
remediation plan and an audit record. It does not query Slurm, cancel jobs, edit decks,
register Artifacts or submit anything.

- HEALTHY / COMPLETED: keep polling or close the completed monitoring loop as
  appropriate. Do not infer calculation health from Slurm RUNNING / COMPLETED alone.
- ABORT_AND_REMEDIATE: cancel the original scheduler job through the configured
  native HPC cancellation operation (Slurm scancel where applicable). Apply only the
  returned allow-listed parameter_diff through apply_cp2k_runtime_overrides or the
  official input-preparation route. Then repeat technical validation, immutable
  Artifact registration and all applicable scientific approval / Owner authorization
  checks. Actual submission must use the existing --authorize-submit main path.
  Never hand-edit an .inp, call sbatch directly, or reuse approval bound to another
  input digest.
- SOFT_TIMEOUT_RESUME: this graceful CP2K walltime stop takes precedence over warning-only stall / spin findings; it is not a pathology retry.
  Verify restart / WFN Artifact bytes, SHA-256 and parent_run_id; bind them using the
  #374 project prepare-inputs --resume-from-restart <binding.json> --parent-run-id <id>
  path. Continue only through normal prepared-input validation and
  project execute-prepared-inputs --authorize-submit. Never invent a restart name or
  infer missing SHA / parent lineage. This decision sets consumes_retry_budget=false.
- WARNING / STOP_AND_ESCALATE / FAILED_TERMINAL: preserve evidence and escalate;
  do not automatically resubmit.

The remediation hard fuse is max_auto_remediations=2 (zero-based indices 0 and 1
only). Once attempt_index >= 2, the planner must return STOP_AND_ESCALATE regardless
of pathology. No Agent may reset the counter to continue an automatic retry loop.
Soft-timeout resumes do not increment the remediation index, but still obey the
hard-fuse decision.

The watcher does not weaken existing scientific approval, exact-input SHA-256,
Artifact custody, model validation, backend authorization or --authorize-submit
gates. If a runtime override changes an energy-sensitive field and current approval
does not bind the exact new input digest, stop and obtain the required review /
authorization through the existing lifecycle before resubmission.


## Universal Calculation Reporting Protocol (mandatory)

Every Agent that emits a calculation status, monitoring update, manual diagnosis, terminal recovery summary or incident/gate decision **must use the shared renderer**. Freehand report tables and ad-hoc field lists are not accepted as the report of record.

Use python -m pipeline_contracts.cli render-report with one of the four exact modes:

- MONITORING_SNAPSHOT for every periodic monitoring/watchdog poll; keep the report compact.
- MANUAL_INSPECTION when the Owner requests a one-off diagnosis or metric explanation.
- TERMINAL_SUMMARY when a job is collected/recovered and its final state is known.
- INCIDENT_GATE_REPORT for runtime pathologies, missing lineage, failed QC, a blocked downstream gate, or other incidents requiring an explicit action.

Use `python -m pipeline_contracts.cli render-report` as a **top-level, standalone, multi-engine command** (not a `project` subcommand). It supports `CP2K`, `ORCA`, and `LAMMPS`, and does not depend on a Pipeline Workflow Run or Project Run. Pass the output/log from an independently executed job directly; the renderer writes the standard `report.json` and `report.md` artifacts.

For one output, pass `--input-file <OUTPUT_FILE>`; repeat `--input-file` for each job in a batch. Supply `--input-deck <EXACT_INPUT>` whenever available so declared settings can be compared with measured output. Pass trusted `--job-id`, `--scheduler-json`, `--pipeline-commit-sha` and `--parent-continuation-sha256` metadata when available. Never fabricate these values. When continuation lineage is genuinely inapplicable, leave it absent; when it is applicable but unavailable, keep it unresolved rather than substituting a new parent.

The `--engine` default is `CP2K`. When processing ORCA or LAMMPS logs, explicitly pass `--engine ORCA` or `--engine LAMMPS`; otherwise the renderer uses CP2K.

Standalone ORCA example (`job.out` with `job.inp`):

~~~bash
python -m pipeline_contracts.cli render-report --engine ORCA --trigger-mode TERMINAL_SUMMARY --input-file job.out --input-deck job.inp --output-dir reports/orca
~~~

Standalone LAMMPS example (`log.lammps` with `in.lammps`):

~~~bash
python -m pipeline_contracts.cli render-report --engine LAMMPS --trigger-mode TERMINAL_SUMMARY --input-file log.lammps --input-deck in.lammps --output-dir reports/lammps
~~~

The official outputs are report.json and report.md; include the CLI's returned paths and SHA-256 receipts in the handoff. Use export-report-schema to generate the versioned schema for external Agent integrations. For multiple jobs, pass each output file as a repeated --input-file; the renderer creates the horizontal inspection view.

Never turn NOT_PRINTED, NOT_APPLICABLE or PENDING_INCOMPLETE into numeric zero, an empty string, or a guessed value. A process-end marker alone does not prove SCF, geometry, TS, frequency, sampling or other scientific convergence. Do not edit the renderer's report after generation; provide factual interpretation separately and preserve the JSON/Markdown receipts unchanged.
