# Issue #92 — real Manifest → ModelRecipe generation (redacted evidence)

Status: **REAL MODELRECIPE ENTITY GENERATED — `BLOCKED`** (not READY_FOR_REVIEW).
Acceptance is tester-only: no algorithm development, no source change, no builder,
calculator, Artifact registration, Approval/Freeze, HPC or Slurm operation. Synthetic
fixtures were not used; the real Frozen DOCX lineage and resolved Project Run were used.

## Code provenance (exact)

- PR #87 Planner head: `b374928a69961936a0bca7fa2a8eb460bbb00c4f`
- PR #66 WP1 resolver/profile head: `06b5518e466c9fcdf6903a1fe78919f6bedc7aab`
- Isolated combined HEAD (two-parent ancestry-preserving merge, no conflicts): `58959db71de326c156e13e7c764823f323c2ceac`
- This evidence branch starts from integration baseline `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c`.

## Real input and run lineage (hashes only)

| Item | SHA-256 |
|---|---|
| Original Frozen DOCX (unchanged) | `eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6` |
| Initial Manifest from prior acceptance | `0b269cff2cb517705241b22145abd375e3abee1b1a8cc4c011d4b659da359f9f` |
| WP1-count revision DOCX (single-cell correction only) | `d24ab56cbc8a411102b431858cbf47a8742b1fdf8727e8b0dc2cbc95b1c1f7ee` |
| Parent Manifest produced by recompilation | `fa29c7266fbf6e70973d0673651a11fc0cb50eca23b03a04175e11e2f5b3ccba` |
| Resolved Manifest from official resolver | `11fc5dad75ff71abb7ec67b10dfc77769ebd8ee4e783f42f9fe9e2eb3227fffc` |
| Project Profile (PR #66 head) | `6be3875aeaf7b4c9a3440567974c8414330a11b2637f49cd21a22dc3ee5d728b` |
| Structure Inventory | `676e8fbaa8e904abb04e29c1c6866901797df13dbfbfd58ba4dc3b055d553fd7` |
| Generated `model_recipe.json` | `319563fda05f6c91575392e4a72c139e45ec28c83d56480560000ee0afd71f3e` |
| `model_recipe_planning_result.json` | `0d732a08b1f3699b4e63fd69b375e21c5a12142fd312eefa088877d9ec3a62af` |
| `manifest_planning_input.json` | `5ae5612b5f46c42031396c763b9b874e52b64ff6a2e032f14395775e157537b0` |

Resolved Project Run ID: `project-e87e25fd62fa4136`. Lifecycle: resolved Manifest has
`NEEDS_REVIEW` with zero blocking diagnostics; Inventory `INVENTORY_READY` with 14
targets retaining their original blocking statuses; all-target Selection recorded
without scientific approval; Evidence Review status `RUNNING`.

## Generated ModelRecipe entity

- Recipe ID: `model-2aab43600d5e5c641211`
- Schema version: `1.0.0`; status: `BLOCKED`; schema validation: `PASS`
- First-level operation DAG: `step-001` → `load_structure_model`
- Evidence gaps: `MODEL_ARTIFACT_MISSING`, `MODEL_COMPOSITION_MISSING`,
  `MODEL_ELECTRONIC_STATE_MISSING`, `MODEL_FAMILY_UNRESOLVED`,
  `MODEL_SCIENTIFIC_ROLE_MISSING`, `MODEL_TARGET_DEFINITION_MISSING`,
  `MODEL_TOPOLOGY_MISSING`, `MODEL_TYPE_MISSING_OR_INVALID`
- Decision records: 0; no missing field was silently filled.

The PR #87 `plan_model_recipe_from_context` returned `BLOCKED` with **no** recipe
(`MODEL_FAMILY_UNRESOLVED`, `MODEL_SCIENTIFIC_ROLE_MISSING`), because the real Manifest
does not supply a uniquely confirmed model family or scientific role. The existing
Task 4 planning path (`prepare_manifest_model_planning` → `plan_project_run` with
`defer_model_generation=True`) then generated the schema-valid blocked ModelRecipe
placeholder that is the delivered `model_recipe.json`. It is a real generated entity,
not a hand-written file or a synthetic-test artifact, and it is **not** claimed to be
`READY_FOR_REVIEW`.

## Unresolved implementation defect (reported, not repaired)

`planning_metadata.object_sha256` of the generated entity is
`69e72f4c521a2c58f06c6f2c5fe6fba1009e34f0d32950500dea663b6ec68355`, while the
canonical SHA-256 recomputed from the serialized body is
`bc6d52a77a7d1905db996d70dc150c4375a4c167e0854bf48a76eb4a17b87f2b` — they do not
match. Read-only inspection of `pipeline_contracts/scientific_planning/planning_orchestrator.py`
shows planner evidence gaps being appended to the already-sealed `evidence_gaps` list
without resealing the object. This is a genuine immutability defect; the tester-only
boundary prohibited repairing it, so both values and the exact bytes are preserved.

## Privacy and file handling

The exact `model_recipe.json`, `model_recipe_planning_result.json`,
`manifest_planning_input.json`, `REPORT.md` and `evidence.json` contain real unpublished
source lineage and a private absolute path inside one EvidenceRef `source_uri`. Per the
issue privacy rule they are kept in the local run folder and returned to the user as
task attachments; **only this redacted report and SHA-256 values are published**. The
entity was not altered to make it publishable.
