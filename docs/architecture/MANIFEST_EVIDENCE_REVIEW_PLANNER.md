# Manifest Evidence Review Planner (read-only)

## Purpose

**build_manifest_evidence_review** turns the existing Project Manifest and the normalized output of **adapt_manifest_for_scientific_planning** into one deterministic, read-only Evidence Review Package.

It is the review boundary between Manifest compilation and downstream model planning. It answers:

1. Which execution-critical statements are backed by a verifiable source locator?
2. Which source-backed statements have actually been confirmed, and which are only extracted?
3. Which fields require explicit project-owner confirmation?
4. Which alternatives constitute a scientific decision that must remain unselected until a valid **DecisionRecord** is approved?
5. Which blockers are software/Builder capability gaps rather than scientific decisions?
6. Is the evidence/decision review gate ready, independently of whether every downstream Builder is available?

The package is proposal/audit data. It is **not** a Scientific Decision Dossier, approval record, lifecycle mutation, Builder request, Artifact, CalculationPlan, Workflow Run, or structure.

## Scope and non-goals

The module only reads its two mapping inputs. It does not write to ProjectLifecycle or any filesystem path; does not call the CLI; does not perform literature/network searches; does not invoke a Builder; does not register an Artifact; does not create or approve a Dossier/DecisionRecord; and does not generate coordinates, atom graphs, bonds, topology, charge, multiplicity, adsorption sites, or model geometry.

The API is intentionally a standalone module import. It does not alter ProjectPipeline, CLI, Manifest adapter, ModelRecipe Planner, Planner orchestrator, capability registry, Builder adapters, or ACAT.

## API

~~~python
from hashlib import sha256
import json

from pipeline_contracts.scientific_planning.manifest_adapter import (
    adapt_manifest_for_scientific_planning,
)
from pipeline_contracts.scientific_planning.manifest_evidence_review import (
    build_manifest_evidence_review,
)

manifest_bytes = manifest_path.read_bytes()
manifest = json.loads(manifest_bytes)
manifest_sha256 = sha256(manifest_bytes).hexdigest()
frozen_docx_sha256 = manifest["source_document"]["sha256"]

planning_input = adapt_manifest_for_scientific_planning(
    manifest,
    project_id=project_id,
    project_run_id=project_run_id,
    manifest_sha256=manifest_sha256,
)

package = build_manifest_evidence_review(
    manifest,
    planning_input,
    expected_manifest_sha256=manifest_sha256,
    expected_frozen_docx_sha256=frozen_docx_sha256,
    capability_routes=capability_routes,
)
~~~

Signature:

~~~python
build_manifest_evidence_review(
    manifest: Mapping[str, Any],
    planning_input: Mapping[str, Any],
    *,
    expected_manifest_sha256: str,
    expected_frozen_docx_sha256: str,
    capability_routes: Mapping[str, Any] | None = None,
) -> dict
~~~

**planning_input** should be the existing **manifest-planning-input/v1** adapter output. The API calls the existing **plan_model_recipe_from_context**; it does not fork ModelRecipe planning logic.

### SHA boundary

The function receives a parsed **Mapping**, not the original Manifest bytes. It therefore cannot independently reconstruct the Manifest file's exact byte digest. The caller must compute **expected_manifest_sha256** from the original bytes and pass the same digest to the existing Manifest adapter. The API cross-checks that exact value against the adapter's recorded provenance and emits a separate **manifest_mapping_canonical_sha256** for the parsed mapping.

The function independently checks:

- **Manifest.source_document.sha256** against **expected_frozen_docx_sha256**;
- adapter provenance's **frozen_docx_sha256** against the same expected value;
- every Manifest evidence ID against exactly one schema-valid **EvidenceRef**;
- every EvidenceRef's source SHA-256 against the Frozen DOCX SHA-256;
- every EvidenceRef locator against the locator derived from its own Manifest evidence row;
- any Manifest evidence source SHA field, when present, against the same Frozen DOCX SHA-256;
- any supplied EvidenceRef **source_uri** against **Manifest.source_document.file_name**;
- Project ID and Project Run ID consistency;
- the existing **schemas/project_manifest.schema.json** contract.

A digest supplied by a caller is an assertion about the bytes it read. The Mapping API can validate consistency with that assertion, but cannot prove the caller hashed the correct file. The call site must calculate the byte digest from the actual file it parsed.

## Classification contract

Each **review_items[]** entry contains:

- stable **item_id** and **field_path**;
- unmodified **raw_value** (or the diagnostic/structured record);
- **evidence_ref_ids**, exact locators and source text excerpts when available;
- **current_state** and **why_unresolved**;
- checks already performed in **automatic_checks**;
- **required_decision** and/or **required_software_capability**;
- **execution_critical**, **blocks_evidence_review**, and **blocks_downstream_execution**.

The categories are deliberately distinct.

| Category | Meaning | Gate behavior |
|---|---|---|
| SOURCE_BACKED_FACT | A Manifest value has a verifiable EvidenceRef. This means the source contains the statement; it does **not** mean the scientific proposition is true. A non-confirmed claim remains blocked. | Confirmed source claims may pass; extracted/unconfirmed claims block. |
| OWNER_CONFIRMATION_REQUIRED | A project baseline, profile, budget, scope, or other owner-controlled field needs an explicit owner record. | Pending owner confirmation blocks; a valid current owner approval is retained as OWNER_APPROVED and is not asked again. |
| SCIENTIFIC_DECISION_REQUIRED | Multiple source-backed candidates or an explicit ModelRecipe Planner proposal requires scientific selection. | Blocks until a schema-valid, current, APPROVED_BY_USER DecisionRecord resolves it. |
| SOURCE_EVIDENCE_MISSING | Missing evidence ID, locator, source reference, malformed source item, unsupported mapping, or incomplete input. | Blocks. No locator or scientific value is fabricated. |
| SOURCE_CONFLICT | Different source content/locator for one evidence ID, SHA mismatch, stale decision EvidenceRef, or explicit DOCX/Profile conflict. | Blocks. Neither side is silently preferred. |
| IMPLEMENTATION_GAP | A required Pipeline path is not integrated or cannot be represented by current software. | Does not block the Evidence Review gate, but remains a downstream execution blocker. |
| TOOL_UNAVAILABLE | A requested registered Builder/tool is absent or unavailable. | Does not become a scientific decision; remains a downstream execution blocker. |

A single source-backed but unconfirmed value is not automatically promoted to **SCIENTIFIC_DECISION_REQUIRED**. That category is reserved for a real choice (for example, multiple alternatives) or an explicit decision proposal from the existing ModelRecipe Planner. The package never chooses the first candidate.

### Owner approval reuse

Two existing input forms are supported.

The Manifest's own source identity is also treated as an owner-controlled baseline. The exact `source_document.file_name` + `source_document.sha256` pair must have a current `source_document.identity` owner approval. Hash validation establishes byte identity; it does not establish that the owner selected that file as the governing project input. A declared `project.plan_version` (and any explicit source-document `version`, `document_version`, or `revision`) is separately listed for owner confirmation.

1. **planning_input.owner_approvals[]** may carry an explicit owner record. The record must contain **approval_id**, **field_path**, **selected_value** (or **value**), an approved status, **approved_by**, **rationale**, both exact SHA-256 values, and EvidenceRef IDs that resolve in the current package. A stale SHA or missing EvidenceRef is rejected.
2. Existing Manifest **confirmed_resolutions** are accepted only when at least one **project_decision_records[]** entry repeats the **exact same complete resolution mapping** and supplies non-empty **confirmed_by** and **rationale**. A bare resolution map is not an approval.

The accepted resolution map is bound in the output to the caller-supplied exact Manifest SHA and Frozen DOCX SHA. This reuses the existing project-level owner-decision format without hardcoding any project-specific scientific value.

For the existing WP1 owner-decision form, **wp1_orientation_scope**, **wp1_fragment_spin_count_resolution**, and **wp1_selected_fragment_spin_candidates** are carried as owner-approved records only when the exact mapping has the matching owner decision record. The planner does not infer that **per_catalyst**, a spin count, or any candidate list is approved merely because the value appears in prose or profile data.

### Scientific DecisionRecord reuse

**planning_input.approved_decisions[]** accepts the existing Scientific Planning **DecisionRecord** shape. The package validates each record against the existing schema and requires:

- **status == "APPROVED_BY_USER"**;
- a non-null **approval_ref**;
- a non-null **selected_value**;
- **applicable_scope == "Project Run <current project_run_id>"**;
- every source EvidenceRef to match a current Manifest EvidenceRef exactly, including ID, locator and source SHA.

Only accepted records are passed to the existing ModelRecipe Planner. A stale or cross-Run approval is rejected and appears in **gate.rejected_decisions** plus a blocking review item. The existing Planner must still match the selected value to one of its current evidence-backed options; this module does not override that check.

## Decision Dossier handoff

**decision_dossier_proposal_inputs[]** is deliberately a **proposal input**, not a persisted Dossier. When a scientific choice exists, it carries:

- stable **issue_id**, source and affected fields;
- related planning objects and an explicit **GENUINE_SCIENTIFIC_DECISION** classification;
- exact supporting EvidenceRef IDs / refs for enumerated options;
- evidence-for, evidence-against, uncertainty and impact fields;
- **option_enumeration_status**, **minimum_question**, and **recommended_option_id**.

If the evidence does not enumerate options, the package reports **OPTIONS_NOT_ENUMERATED** and asks the minimum question. It does not manufacture candidate values or a recommendation. The consumer may pass these inputs to the existing Literature/Decision Dossier path. This API does not create, seal, register, or approve a Dossier.

## Gate semantics

**gate.status** is one of:

- **EVIDENCE_REVIEW_READY**
- **EVIDENCE_REVIEW_BLOCKED**

**EVIDENCE_REVIEW_READY** means this package found no blocking evidence/owner/scientific-decision/source-conflict review items. It is a review judgement only.

**gate.downstream_implementation_blockers** is separate. It can contain **IMPLEMENTATION_GAP** or **TOOL_UNAVAILABLE** while the Evidence Review gate is ready. The package preserves the exact status returned by **model_recipe_planner.status**; it never rewrites **DECISION_REQUIRED**, **BLOCKED**, **TOOL_UNAVAILABLE**, or **IMPLEMENTATION_GAP** into **READY**.

Neither gate status authorizes construction or calculation. The API does not transition **ProjectLifecycle** stages, approve a ModelRecipe, select a structure, register an Artifact, create a CalculationPlan, or start a Workflow Run. Any later execution must pass the existing lifecycle and approval gates.

## Determinism and hashes

The output has no wall-clock timestamp or random identifier.

- **package_id** is derived from canonical JSON for the complete package body before **package_id** and **evidence_review_package_sha256** are added.
- **evidence_review_package_sha256** is the canonical SHA-256 of the package including **package_id** and excluding only the digest field itself.
- **source_lineage.manifest_sha256** is the caller-supplied exact file-byte digest.
- **source_lineage.manifest_mapping_canonical_sha256** identifies the parsed Manifest mapping independently of JSON whitespace/key ordering.

To verify **evidence_review_package_sha256**, remove that one field and hash the remaining package with the same canonical JSON rule used by **pipeline_contracts.scientific_planning.bundle.canonical_sha256**.

## Validation

Synthetic-only regression suite:

~~~bash
pytest -q tests/scientific_planning/test_manifest_evidence_review.py
~~~

The tests are marked **SYNTHETIC_TEST** in their module, fixture identifiers and source excerpts. They must not be reported as a real-project scientific or Builder acceptance run.

The suite covers source/locator/SHA validation, duplicate evidence IDs, unconfirmed claims, conflicting candidate values, stale and current DecisionRecords, current WP1 owner-resolution reuse, unknown/partial Manifest fields, deterministic package identity, and Builder unavailability as a separate downstream gap.
