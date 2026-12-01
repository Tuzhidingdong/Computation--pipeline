# CORR DFT v4.1 generic Intake adapter

## Scope and immutable base

This adapter migrates the CORR v4.1 Owner Intake entry point onto the task-agnostic path `pipeline_contracts.intake.compile_intake`. It is project-owned glue; no CORR-specific rules are added to generic Pipeline core.

- Implementation branch: `feat/corr-v41-generic-intake-adapter-20261201`
- Frozen integration base: `6599d4375b41fad741a10ea8ddbae15a86c27925`
- Target: `integration/computational-intake-generic-wave1-20261201`
- Generic foundation: PR #141, CI run #1360 at the exact base above
- Final adapter commit: `e1b4c431ae39412e6d562c587c080e8e3058e0fa`
- Draft PR: #157

The branch is independent of PR #141. The PR remains Draft/open/unmerged; this implementation does not merge into the integration branch or main.

## Canonical SchemaPack mapping

`task_schema_pack.schema-pack.json` defines `org.tuzhidingdong.corr-dft-v4-1@1.0.0`. It maps all 190 canonical field paths in the same order and with exact path strings from `intake_field_catalog.json`: 190/190, without renaming, flattening or removing a path.

`intake_adapter_map.json` is the CORR-owned lossless sidecar for fields not fully represented by the generic `FieldSpec`:
- source `profile_path` aliases;
- original descriptive `applicability` tags;
- original `missing_behavior`, stage, unit, allowed values and scope dimensions;
- object schema status/source/note metadata.

Legacy applicability labels such as `system:Cu-20` and `work_package:WP1` are descriptive selectors, not the generic `all`/`any` predicate grammar. The previous CORR compiler did not evaluate them as predicates. The generic pack therefore uses a neutral `all: []` predicate while preserving every legacy label in the sidecar; no new applicability semantics are inferred.

All 41 legacy object paths remain `unspecified_pending` in the sidecar and `object_schema.status=unspecified` in the SchemaPack. Their raw object payload and canonical object SHA-256 may be retained as pending Evidence, but no object Claim or member schema is inferred.

The generic compiler reserves root identity/version fields before ordinary field extraction. The adapter consequently gives `project_id` and `intake_schema_version` a generic `missing_behavior=pending` while preserving their original `input_error` policy in the sidecar. The adapter separately validates the required identity and restores legacy Owner Claim/Evidence output for explicit values. The optional `plan_version` is preserved when supplied.

## Profile provenance boundary

Only values reached through the exact legacy `profile_path` entry are passed to the generic compiler as field-scoped Profile facts. There is no fallback from Profile to a canonical Intake field path.

The resulting Manifest retains the raw `project_profile.json` object, its source path, schema version and SHA-256 of the original file bytes. Profile-only values never become Owner Claims or Owner Evidence. Conflicts preserve both sources without selecting one; Intake/Profile agreement is not treated as owner approval.

## CORR WP1 Resolver registration

The project registers `corr_dft_v4_1.wp1.v1` through an explicit `IntakeAdapterRegistry`. The callback delegates WP1 authorization to the existing `confirm_v41_resolutions` path in `plan_rules.py`; generic core does not import the CORR project.

Before generic compilation, the adapter validates original DecisionRecords against the original CORR Evidence IDs and existing actor/rationale/reference rules. The temporary generic TOML represents those records as pending with no EvidenceRefs, preventing the generic compiler from independently granting CORR approval. The registered project adapter then applies the exact original decisions through the legacy Resolver.

The preserved PR #66 contract is:
- `orientation_scope=per_catalyst`;
- `fragment_spin_resolution=retain_all_six`;
- exact ordered candidates: `Cu13:M2`, `Cu13:M4`, `Cu13:M6`, `Cu20_support:M1`, `Cu20_support:M3`, `SnCu20_support:M2`;
- exact current `corr_dft_v4_1` Project Profile overlay/version, owner, rationale and source Evidence checks.

This preserves 15 orientations per catalyst (30 total), all six fragment-spin points, shared Cu13 counted once, and 3–4 structurally distinct candidates per catalyst for later CP2K. The Profile's `orientation_scope` remains unresolved until the separate owner decision. This adapter does not generate structures, run ASE/MACE/CP2K, or submit HPC jobs.

## API, CLI, DOCX and Manifest compatibility

- `compile_v41_intake(intake_path, *, plan_version=None) -> CompilationResult` remains the public API and delegates to generic `compile_intake`.
- The `compile-v41-intake` CLI continues to call that public wrapper; `pipeline_contracts/cli.py` is unchanged.
- `compile_v41_docx` / `compile-v41-docx` remain independent and are not routed through TOML.
- Existing Manifest claims, Evidence, pending definitions, provenance/reconciliation, systems/tasks projections and adapter handoff remain compatible with the existing Planner/Inventory path.
- Historical CORR 20-character Evidence IDs, original input byte SHA-256, TOML file name and source line locators are restored in the output. Temporary metadata injection is performed only in a temporary file; the owner's Intake file is not changed.
- Legacy pending sentinels stay pending; opaque objects are not promoted to claims; no scientific readiness is inferred by a successful compile.

## Acceptance coverage and evidence

The adapter-specific tests are in `tests/intake_generalization/test_corr_v41_adapter.py`. The #132 acceptance suite `tests/intake_generalization/test_cross_domain_acceptance.py` remains unchanged and supplies the compatibility characterization for:
- 190 canonical path/type/scope baseline and all 41 object states;
- current template identity and system scopes;
- original source SHA, line/table locators and evidence IDs;
- pending/conflict/DecisionRecord behavior and exact PR #66 candidate order;
- Python API and CLI compatibility;
- independent DOCX Python/CLI compilation;
- Manifest JSON read-back and Planner/Inventory/Selection handoff.

The integrated acceptance matrix also verifies the second synthetic non-CORR pack, Profile provenance, absence of CORR imports/literals from generic core, and that successful compilation does not imply scientific readiness.

At code-validation commit `e1b4c431ae39412e6d562c587c080e8e3058e0fa`, hosted workflow #1381 completed successfully: focused v4.1 Intake compiler suite, focused Manifest handoff regressions, full pytest suite and compileall all passed. The PR remains Draft pending review/integration; this report does not authorize merge or issue closure.
