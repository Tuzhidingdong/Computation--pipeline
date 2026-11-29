# Manifest-driven Structure Inventory and Explicit Scope Selection

Date: 2026-11-29

## Purpose

The standard Manifest-first flow is now split into two separately auditable actions:

1. **Inventory**: enumerate model/structure targets from one exact Project Run's retained Manifest, Frozen DOCX, Task 1 projection and Project Profile. This action does not build a structure.
2. **Selection**: the user explicitly selects `ALL` or one/more listed target IDs. This action persists a scope choice only; it is not scientific approval and does not invoke a Builder.

The previous idea of silently treating all detected unary entries as an automatic first batch is superseded. No first target is chosen by Pipeline.

## Source and identity requirements

The public ProjectPipeline method `build_structure_inventory(run_id)` reads only the requested Project Run:

- `<output-root>/<project_run_id>/manifest.json` must match the Manifest held by that Run's WorkflowStore record.
- The `DOCX_INGEST` retained source path and SHA-256 must match the exact Frozen DOCX bytes and `Manifest.source_document.sha256`.
- The Project Profile must come from a run-owned retained copy or the exact `Manifest.profile_overlay.values`. An external file supplied by the caller is copied into the Run's `source/` directory as `structure_inventory_project_profile.json` and hash-checked before use.
- Task 1 is regenerated from the current Manifest through the existing `adapt_manifest_for_scientific_planning` public API. Its Project ID, Project Run ID, Manifest SHA and Frozen DOCX SHA are checked.
- EvidenceRefs are accepted only when their exact evidence IDs, document source type, Frozen DOCX SHA and explicit locator are present. Missing or ambiguous references remain unverified; no EvidenceRef is invented.

An inventory cannot be built from a newly created empty database or a guessed output root. The read-only CLI checks that both the existing database file and existing Run output directory are present before opening ProjectPipeline.

## Inventory schema and interpretation

Schema version: `structure-inventory/v1`.

Each target carries a deterministic target ID, name, role, model family (when explicitly identified or conservatively exposed by its source path), normalized composition/atom count when available, charge/spin facts, Builder route, parameter completeness, source records with their source SHA, DOCX Evidence IDs/Refs, evidence status and blocking reasons.

Repeated names such as `cluster` are not identity. When no explicit source target ID exists, the source path is part of identity. Separate systems therefore remain separate. Cross-source records are reconciled only when they share an explicit target/system ID and role/name; conflicts in that same target are marked `NEEDS_SCIENTIFIC_DECISION`, without propagating the conflict to other targets.

Roles distinguish at least:
- `complete_supported_model`
- `isolated_fragment`
- `support_fragment`
- `reference_molecule`
- `adsorbed_state`
- `model_target` / `system_scope` where the source does not define a more specific role

A formula parser may expose an exact element-count mapping from an explicit formula string. This is only a lossless inventory projection; it is not chemical validation, topology inference, or scientific approval.

Status meanings:

| Status | Meaning |
|---|---|
| `READY` | Exact target source EvidenceRefs are verifiable, a Builder route is registered, composition/atom count agree, and required Builder parameters are present. |
| `MISSING_SOURCE_EVIDENCE` | At least one required source reference is absent, ambiguous, or not pinned to the exact Frozen DOCX SHA. Profile-only facts cannot be promoted to verified DOCX evidence. |
| `MISSING_PARAMETERS` | The registered Builder exists, but one or more explicit required parameters are missing. |
| `NEEDS_SCIENTIFIC_DECISION` | The same explicit target ID has conflicting source-backed model family, composition, atom count or parameter values. |
| `NEEDS_CLASSIFICATION` | The available source does not identify a model family sufficiently to select a Builder. |
| `TOOL_UNAVAILABLE` | No compatible registered Builder is available, or the current route cannot handle the requested composition (for example, the registered finite-cluster Builder is unary-only). |

`READY` means “complete enough to enter the next review/approval gate”; it does **not** mean the geometry has been generated, the target is scientifically approved, or a DFT calculation is authorized.

## Persisted records

Inventory revisions are append-only under:

- `structure_inventory_revisions/inventory_revision_####.json`
- `structure_inventory_revisions/inventory_revision_####.md`
- `structure_inventory_revisions/task1_input_revision_####.json`

The current machine-readable Inventory is materialized at `structure_inventory.json`; the human-readable all-target table (including source EvidenceRef locators and SHAs) is materialized at `structure_inventory.md`. Both paths are returned by the command.

Selection revisions are append-only under:

- `structure_selections/selection_revision_####.json`

The latest explicit selection is materialized at `structure_selection.json`.

The selection record contains the Project/Run identity, monotonically increasing revision, `ALL` or `SPECIFIED` mode, selected and excluded target IDs, the exact Manifest and Inventory SHA-256, selector, rationale, timestamp, and:

```json
"scientific_approval": "NOT_GRANTED_BY_SCOPE_SELECTION"
```

Changing the Manifest, Frozen DOCX, Project Profile or Inventory invalidates the previous selection. A new Inventory and new explicit Selection Record are required; the prior revisions are retained for audit.

## CLI

Use the **existing** WorkflowStore database and Project Run output root. Do not substitute a new database, do not re-ingest the DOCX, and do not use a synthetic fixture for live acceptance.

Read-only inventory:

```powershell
python -m pipeline_contracts.cli project structure-inventory <PROJECT_RUN_ID> `
  --state-db "<EXISTING_WORKFLOW_SQLITE>" `
  --output-root "<EXISTING_PROJECT_RUN_OUTPUT_ROOT>" `
  --project-profile "<EXACT_RUN_PROJECT_PROFILE>"
```

Omit `--project-profile` only when the Run contains the exact Profile copy or the Manifest carries the verified Profile overlay. The command writes inventory/provenance files under the same Project Run; it does not create structure files or invoke a Builder.

After reviewing the generated target IDs, explicitly select a subset:

```powershell
python -m pipeline_contracts.cli project select-structures <PROJECT_RUN_ID> `
  --state-db "<EXISTING_WORKFLOW_SQLITE>" `
  --output-root "<EXISTING_PROJECT_RUN_OUTPUT_ROOT>" `
  --mode specified `
  --target-id "<TARGET_ID_TO_SELECT>" `
  --selected-by "<USER_OR_AUTHORIZED_OPERATOR>" `
  --rationale "<WHY_THIS_SCOPE_IS_SELECTED>" `
  --expected-inventory-sha256 "<SHA256_FROM_CURRENT_INVENTORY>" `
  --confirm-selection
```

To explicitly select every listed target, use `--mode all` and do not pass any `--target-id` values. The CLI requires `--confirm-selection` and the exact current Inventory SHA; a stale or unknown ID is rejected. `SPECIFIED` must be a strict subset; use `ALL` when every target is intended.

Neither command invokes a structure Builder, registers a Data_analysis Artifact, creates a CalculationPlan, or starts a workflow.

## Current execution boundary

The currently integrated Manifest-first Builder route is deliberately fail-closed:

- No valid current Selection Record: Builder execution is blocked.
- A selected target not in `READY`: Builder execution is blocked with its missing evidence/parameters.
- More than one inventory target, or a selected subset of a multi-target inventory: Builder execution is blocked with `TARGET_SCOPED_EXECUTOR_NOT_IMPLEMENTED`. The existing Task 2/Builder path is still whole-Manifest/single-target and must not be allowed to consume a selected subset as if it were already target-isolated.
- Only a one-target Inventory whose sole target is `READY` and explicitly selected can pass the current single-target gate.

This is intentional: inventory and selection are now the standard front door, but a true per-target Task 1/Task 2 projection and downstream isolated Builder run for multi-target Manifests remain a separate integration step. Selection by itself never triggers that step.

## Live acceptance status

CI uses synthetic-only fixtures to validate the Inventory/Selection contracts. The real CORR Project Run's WorkflowStore database, retained Manifest and Frozen DOCX are not present in this GitHub branch. Therefore the repository tests do **not** claim that a live CORR target list has been produced. Live acceptance must run the read-only inventory command above against the actual local Project Run, then publish the exact Project Run ID, Manifest/Profile/DOCX SHAs, Inventory SHA, target table and diagnostics. Do not run a Builder or CP2K during that acceptance.
