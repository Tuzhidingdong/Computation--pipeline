# Manifest-first Project Run → Prepared CP2K Input → Explicit HPC Execution

## Ownership boundary

| Layer | Owns | Must not take over |
|---|---|---|
| Pipeline 001 — this repository | Manifest interpretation, scientific decision workflow, target inventory/selection, global Plan/DAG, lifecycle, handoff and execution control | Reimplementing chemistry builders or becoming the Artifact/Evidence store |
| Pipeline 002 — chem-scitoolkit | Reusable structure/cluster builders, ASE read-back/validation, CP2K input builder/linter and scientific analysis tools | Global Project Run lifecycle, scientific approval, CalculationPlan/DAG or Slurm orchestration |
| HPC adapters / HPC Skill | Backend-specific runtime, SSH/SCP, staging, scheduler submission/status and output retrieval | Scientific decisions or source Artifact ownership |
| Pipeline 003 — Data_analysis | Artifact registration/resolution, immutable bytes/SHA, QC/Evidence and archival lineage | Global scheduling or scientific approvals |

## One intended path

```mermaid
flowchart TD
  A[Source DOCX] --> B[DOCX ingest and frozen SHA]
  B --> C[Confirmed Manifest and evidence]
  C --> D[Read-only Structure Inventory]
  D --> E[Explicit target selection]
  E --> F[Task 1 Manifest adapter]
  F --> G[Task 2 ModelRecipe planner]
  G --> H[Task 3 structure adapter / Pipeline 002]
  H --> I[ASE read-back and topology validation]
  I --> J[Pipeline 003 registers structure Artifact]
  J --> K[Human model review and approval]
  K --> L[Freeze approved structure]
  L --> M[DFT profile resolution and CalculationPlan]
  M --> N{All scientific / input fields resolved?}
  N -- no --> X[BLOCKED / DECISION_REQUIRED; no input preparation]
  N -- yes --> O[Prepare CP2K input once]
  O --> P[Pipeline 003 registers cp2k_input Artifact]
  P --> Q[Persist registration receipt and report hashes]
  Q --> R[Local prepared-input preflight]
  R --> S{Explicit submit authorization?}
  S -- no --> T[PREFLIGHT_READY; no Workflow Run, SSH/SCP or scheduler]
  S -- yes --> U[Revalidate same Artifact IDs, bytes and dependencies]
  U --> V[Existing RealCP2KWorkflowAdapter]
  V --> W[HPC staging and one durable submission-intent path]
  W --> Y[Poll, retrieve and hash outputs]
  Y --> Z[Pipeline 002 validation / Pipeline 003 QC and Artifact registration]
  Z --> AA[Scientific completion report]
```

The default Project Run path is Manifest-first: Inventory and Selection are read-only gates before the structure Builder is invoked. Selection is not scientific approval. The Dossier bridge validates exact parent/child Run identity, frozen DOCX lineage, Dossier identity/SHA and approved option values before Task 1/Task 2 side effects. No automatic target selection, model approval, charge/spin, cell, boundary, XC, dispersion, cutoff, KIND mapping or convergence evidence is inferred.

## DFT profile semantics

The reusable profile library is a source of candidates and provenance, not a default-value injector. The resolver keeps these states distinct:

- `REFERENCE_ONLY` / candidate: visible as a candidate; cannot make CalculationPlan ready.
- `APPROVED_FOR_PROJECT_NOT_RUNTIME_VALIDATED`: exact Project Run approval exists; local runtime compatibility and convergence are still unverified.
- `VALIDATED_FOR_SCOPE`: only when the exact supported CP2K version, compatibility evidence, runtime evidence, basis/potential file hashes, target family/task coverage and convergence evidence all validate.
- Missing/conflicting fields remain unresolved or blocked. A profile does not silently fill scientifically decisive project fields.

## PreparedInputHandoff contract (schema 1.0.0)

The handoff is built from the frozen CalculationPlan and the existing input registration receipt. Key fields include:

| Field | Meaning / invariant |
|---|---|
| `project_run_id`, `task_id`, `stage_id` | Exact Project/Workflow task identity |
| `plan_id`, `plan_sha256`, `plan_path`, `plan_file_sha256` | Canonical and on-disk frozen Plan identity |
| `structure_artifact_id`, `structure_sha256` | Exact approved structure Artifact |
| `input_artifact_id`, `input_sha256`, `input_format_id` | Existing Data_analysis CP2K input Artifact; format must be `cp2k_input` |
| `input_parent_artifact_ids` | Must equal the one approved structure Artifact ID |
| `input_artifact_record`, `input_artifact_record_sha256` | Immutable Data_analysis registration receipt and its canonical SHA-256 |
| `preparation_report_sha256` | Hash binding the handoff to the immutable preparation report |
| `input_linter_result` | Must be a passing pinned CST parser/linter result |
| `data_analysis_project_root` | Same project root used during model approval/input preparation |
| `backend_id`, `resource_profile`, `resource_profile_sha256` | Explicit backend/profile identity and exact profile content hash |
| `dependencies` | Exactly one basis and potential file with path, basename, size and SHA-256 each |

The consumer re-resolves both the prepared input and approved structure through Data_analysis and checks the bytes again. It also revalidates Plan bytes, report/receipt identity, linter result, runtime profile and basis/potential dependency bytes. A second CP2K input Artifact is never built or registered by this consumer.

## Local versus remote boundaries

| Command / stage | Permitted work | Explicitly not performed |
|---|---|---|
| `project prepare-inputs` | Build/validate once, register one CP2K input Artifact, persist immutable provenance | SSH/SCP, scheduler submission |
| `project preflight-prepared-inputs` | Verify local runtime JSON, Plan/Artifact resolver, receipt, input/dependency hashes and backend/profile selection | HPC preflight, SSH/SCP, Workflow Run creation, `sbatch`, CP2K |
| `project execute-prepared-inputs ... --authorize-submit` | Revalidate handoff; pass the same Artifact to the existing real adapter; stage and use durable submission-intent/Job-ID/reconciliation path | Rebuild/re-register CP2K input, silently switch backend or auto-resubmit after uncertain submission |
| Output verification | Verify allocation exit code, retrieved file hashes, CST validation/QC and Data_analysis registration | Treat scheduler COMPLETED alone as scientific success |

The execute command is a separate, explicitly authorized operation. The integration/CI acceptance in this PR does not call it against an HPC host.
