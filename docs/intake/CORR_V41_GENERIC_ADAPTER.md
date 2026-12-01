# CORR DFT v4.1 generic Intake adapter

## Scope and immutable base

This adapter migrates the CORR v4.1 Owner Intake entry point onto the repository's task-agnostic generic compiler path: pipeline_contracts.intake.compile_intake. It is project-owned glue; it does not add CORR rules to generic Pipeline core.

- Implementation branch: feat/corr-v41-generic-intake-adapter-20261201
- Required parent/base: 6599d4375b41fad741a10ea8ddbae15a86c27925
- Integration target: integration/computational-intake-generic-wave1-20261201
- Generic foundation: PR #141, CI run #1360 at the exact base above
- Public compatibility entry point: projects.corr_dft_v4_1.intake_compiler.compile_v41_intake

The branch must remain independent of PR #141. This adapter PR is Draft until its CI and review are complete; it is not a request to merge either branch.

## Canonical schema mapping

projects/corr_dft_v4_1/task_schema_pack.schema-pack.json is the versioned generic SchemaPack (org.tuzhidingdong.corr-dft-v4-1@1.0.0). It contains 190 fields in the same order and with the exact canonical field_path strings as intake_field_catalog.json: 190/190, no path aliases or renames.

projects/corr_dft_v4_1/intake_adapter_map.json is the adapter-owned lossless sidecar for metadata that is not part of the generic FieldSpec contract:

- original profile_path aliases;
- original descriptive applicability tags;
- original missing_behavior, stage, unit, allowed values and scope dimensions;
- the source object-schema status and source locator fields.

The legacy applicability entries are descriptive labels such as system:Cu-20 and work_package:WP1; they are not the generic compiler's all/any predicate grammar. The prior CORR compiler did not evaluate them as predicates. The SchemaPack therefore carries a neutral all: [] predicate, while the exact legacy labels remain in the sidecar. No new applicability semantics are inferred.

The 41 legacy object paths all have schema_status=unspecified_pending in the sidecar and object_schema.status=unspecified in the SchemaPack. They can produce source Evidence and a canonical object SHA-256, but never a validated Claim or inferred object-member schema.

Three reserved root metadata paths (project_id, intake_schema_version, and optional plan_version, when present in the catalog) require an adapter-specific projection because generic compile_intake reserves those root keys before ordinary field extraction. Their original catalog missing policy remains in the sidecar. The adapter separately validates the mandatory project/schema identity and restores the historical Owner Claim/Evidence representation for explicit metadata values.

## Project Profile provenance

The only Profile values projected into generic compilation are values reached through the exact profile_path recorded by the legacy catalog. The adapter supplies them as field-scoped Profile facts; it does not use the canonical Intake path as an implicit fallback.

The published Manifest restores the exact raw project_profile.json object, source path, schema version, and SHA-256 of the original file bytes. Profile-only values remain Profile provenance and do not become Owner Claims or Evidence. Owner/Profile conflicts remain explicit and neither side is selected. An Intake value remains unapproved even when it agrees with the Profile.

## WP1 Resolver boundary

The registered CORR-only adapter ID is corr_dft_v4_1.wp1.v1. It calls the existing confirm_v41_resolutions implementation from projects/corr_dft_v4_1/plan_rules.py; generic Pipeline core does not import the CORR project.

Original TOML DecisionRecords are validated with the established CORR evidence-ID and actor/rationale rules before generic compilation. The temporary generic TOML represents them as pending, unlinked records so the generic layer cannot independently confer CORR approval. The registered adapter then evaluates the original owner records and invokes the existing resolver only for the exact approved contract:

- orientation_scope=per_catalyst;
- fragment_spin_resolution=retain_all_six;
- exact ordered candidate IDs: Cu13:M2, Cu13:M4, Cu13:M6, Cu20_support:M1, Cu20_support:M3, SnCu20_support:M2;
- current corr_dft_v4_1 Project Profile overlay and version;
- confirmed owner, rationale and source Evidence references.

This preserves the policy introduced by PR #66: 15 orientations per catalyst (30 total), all six fragment-spin points, shared Cu13 counted once, and 3–4 structurally distinct candidates per catalyst retained for later CP2K. The Profile's orientation_scope remains unresolved until the separate owner decision. The adapter does not generate structures, launch ASE/MACE/CP2K, or submit HPC work.

## Compatibility and source custody

- compile_v41_intake(path, plan_version=...) remains the public API and is now a wrapper over generic compile_intake.
- The existing compile-v41-intake CLI still calls that public wrapper.
- compile_v41_docx and the frozen DOCX path are untouched.
- Manifest claims, evidence, unresolved_structured_fields, unresolved_definitions, field_provenance, profile_field_provenance, profile_reconciliation, systems, tasks, and Planner/Inventory-facing handoff fields remain CORR-compatible.
- Existing CORR 20-character Evidence IDs, file name, original byte SHA-256, and original TOML line locators are restored after generic compilation. The temporary metadata-enriched TOML is never written over the user's intake file.
- Legacy pending sentinels and empty values stay pending; an opaque object stays pending and cannot be promoted into a Claim.
- CORR compatibility retains the previous unresolved-record behavior for stage_blocker catalog entries. The generic engine's own stage-blocker behavior remains unchanged for other packs.

## Acceptance evidence

The focused test file tests/test_v41_generic_intake_adapter.py checks 190-path exact coverage, all 41 opaque object states, generic compiler/registered-adapter usage, exact legacy Evidence IDs and source locators, Profile-only provenance, and pending-sentinel behavior. Existing tests/test_v41_intake_compiler.py continues to exercise the legacy CLI and WP1 resolver parity through the new public wrapper. The repository-wide CI result must be recorded against the final adapter PR HEAD before the issue can be closed.
