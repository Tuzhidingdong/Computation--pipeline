# Computational Intake workflow

## Architecture boundaries

The workflow keeps five independently versioned or identifiable concerns separate:

| Concern | Responsibility | Must not become |
|---|---|---|
| Computational Intake Skill | Understand the task, gather sources, ask focused questions, guide compilation and handoff | A domain-specific field catalog or an execution engine |
| Task Schema Pack | Define fields, types, units, scope, applicability, missing behavior, constraints and object schemas for a computation class | A Project Profile or a source of project facts |
| Project Profile | Supply separately versioned project context with retained provenance | Owner claims or implicit approval |
| Project/domain adapter | Apply explicitly registered project-specific behavior at a narrow integration boundary | Arbitrary code selected or executed by a schema pack |
| Concrete Intake | Record one task's metadata, owner-provided values, evidence references and independent decisions | A reusable schema or a substitute for the Project Profile |

The existing Project Manifest remains the compilation output and the handoff contract. This workflow does not introduce a second Manifest or Planner.

## End-to-end flow

1. **Understand objective and scope.** Identify the problem, decision, computation class, target entities, outputs, constraints and exclusions. Do not assume systems, models, work packages, chemistry fields or execution resources exist.
2. **Select the schema pack.** Find an exact registered pack ID/version that fits. When none fits, request a new pack; do not force unrelated fields into the task.
3. **Load Project Profile context.** Load the Profile independently and retain its version and provenance. It may inform applicability and reconciliation, but its scientific values do not become owner claims.
4. **Collect sources.** Retain source origin, exact-byte SHA-256, deterministic locators and extraction uncertainty.
5. **Reconcile and clarify.** Distinguish missing, contradictory, inapplicable and pending fields. Ask only material questions and keep conflicts scope-aware.
6. **Render the Intake.** Generate task-specific TOML from the pack and task context. Include only applicable fields, canonical paths, descriptions, units, constraints and supported object-schema definitions. Keep placeholders commented.
7. **Record independent decisions.** A field value never means approval. Confirmed DecisionRecords require the existing actor, rationale and evidence requirements.
8. **Compile and hand off.** Compile to the existing Manifest, expose diagnostics and staged blockers, then pass only the next Planner stage's relevant material.

## Scope and status discipline

Applicability is decided by the selected pack and explicit task context. A field that is not applicable must not be presented as an owner question. An unknown applicability predicate fails closed in the renderer rather than silently exposing a possibly irrelevant field.

Keep the following states distinct:

- **missing** — no value is supplied;
- **contradictory** — same-scope sources disagree;
- **inapplicable** — the pack rules say the field does not apply;
- **pending** — a value, source, extraction or decision remains unresolved.

A valid TOML parse or Manifest compilation does not establish scientific readiness. The Manifest's diagnostics and stage gates remain authoritative.

## Evidence and Profile separation

Hash the exact source bytes, not a normalized or re-serialized representation. Retain the original source identity and deterministic locator for each extracted fact. Record uncertainty instead of silently smoothing ambiguous extraction.

Project Profile data retains Profile provenance. The generated Intake may include the project identity and Profile-version pointer as metadata, but it must not pre-fill owner data fields with Profile values. Reconciliation must preserve both sources independently.

## Execution boundary

Intake preparation does not authorize model building, calculators, simulations, DFT, HPC, Slurm or other compute actions. Execution remains disabled until the user explicitly authorizes the particular operation under the existing controls.
