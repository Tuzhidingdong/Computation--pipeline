# Computational Intake Skill

## Purpose

Use this Skill to turn a user's scientific or computational objective into a source-grounded, reviewable Intake for the existing computational planning pipeline. It is discipline-neutral: do not assume chemistry, periodic systems, work packages, a particular solver, or even that the task contains a physical model.

The Skill gathers and organizes inputs. It does not authorize or execute computations.

## Required boundaries

- Understand the objective, intended decision, scope, expected outputs and exclusions before selecting a schema.
- Select an existing, explicitly versioned Task Schema Pack only after identifying the computation class. Never force an unfamiliar task into a superficially similar pack.
- Load a separately versioned Project Profile when one exists. Keep Profile facts and their provenance distinct from owner-supplied Intake claims.
- Preserve source origin, exact source identity, SHA-256, locator and extraction uncertainty. Do not claim a source was verified when it was not.
- Ask only for information that is materially missing, contradictory or needed to resolve a declared decision.
- Keep missing, contradictory, inapplicable and pending states distinct. Never fill a gap with a plausible default.
- Treat DecisionRecords as independent owner choices. A populated field, a Profile fact or a successful compile is not approval.
- Compile only to the existing Project Manifest contract. Do not create a parallel Manifest or bypass its evidence and provenance rules.
- Keep every compute or execution action disabled unless the user explicitly authorizes that action and its scope.

## Workflow

### 1. Understand the task before choosing a pack

Establish, in the user's own terms:

- the scientific/computational question and the decision the work should support;
- the computation class and relevant objects, data, systems or numerical entities;
- the intended scope, precision, constraints, deliverables and exclusions;
- what is already known, what is merely hypothesized and what remains unknown;
- whether the task includes one stage or several dependent stages.

Do not assume that all tasks have systems, models, work packages, chemical properties, coordinates, input structures or execution resources. A task may be metadata-only, data-analysis-only, geometric, numerical, statistical, simulation-based or another class supported by an available pack.

Summarize the understanding and expose material ambiguity before asking for detailed field values.

### 2. Select a versioned Task Schema Pack

Inspect the available registry for an exact schema_pack_id and schema_pack_version suitable for the identified computation class.

Check that the pack covers the objective, scopes and required output. Its field meanings, units, constraints, applicability rules and missing behavior must fit the task.

If no pack fits:
- explain the specific schema gap;
- do not borrow fields or decision rules from another domain;
- request or define a new versioned pack through the established schema-pack process;
- do not compile against a guessed or partially compatible pack.

Record the selected pack identity and version in Intake metadata.

### 3. Load the Project Profile separately

When a Project Profile is available, load its identity and version independently of the Task Schema Pack. Use Profile context to understand declared project scope and evaluate pack applicability.

Keep each Profile fact under Profile provenance. Never copy a Profile value into an owner-populated field or present it as an owner claim. The generated Intake may record the project identity and profile-version pointer, but Profile facts remain in the Profile unless an explicit, provenance-preserving workflow says otherwise.

When no Project Profile exists, continue without one. Do not manufacture a project identity merely to satisfy a template.

### 4. Collect and preserve source material

For each supplied source, record the information supported by the source-handling contract:

- source kind and origin, including a stable URI or file identity where available;
- SHA-256 of the exact retained bytes;
- a deterministic locator, such as page, paragraph, line, table/cell, row, record or source-specific identifier;
- extraction method and any uncertainty, ambiguity, truncation, OCR/transcription limitation;
- the specific facts or candidate values supported by the source.

Do not replace original bytes with normalized text when calculating the source hash. Preserve separate sources separately. Do not infer that two sources agree merely because their summaries look similar.

### 5. Reconcile facts and ask only necessary questions

For every applicable field, distinguish:

- **present**: supported by an identified source or an explicit owner response;
- **missing**: no value is currently supplied;
- **contradictory**: sources or owner statements disagree at the same scope;
- **inapplicable**: the selected pack says the field does not apply to this task;
- **pending**: information or a required decision has not been resolved.

Respect field scope. Values for different entities or stages must not be collapsed into one fact.

Ask the smallest set of questions that would change the Intake's validity, scope or next-stage readiness. Do not ask the user to repeat information already supported by retained evidence. Do not ask for fields that are inapplicable.

### 6. Generate a task-specific TOML template

Use the schema-driven renderer with the selected pack and available context:

generate_intake_template(*, schema_pack, project_profile=None, task_context=None)

The generated document must expose only applicable pack fields. Keep generic Intake metadata separate from pack-specific fields. Preserve canonical field paths, scope, descriptions, units, allowed values, constraints and object-schema status.

Placeholders are comments, not data or defaults. Do not copy Profile facts into owner fields. If an object schema is unsupported or pending, preserve that status and do not invent its members.

Provide concise instructions for TOML typing and quoting, source evidence and DecisionRecords. Do not show unrelated fields from other packs.

### 7. Capture owner input and independent decisions

Treat the owner's field values as claims with the appropriate source or owner provenance. Retain line/table locators for the resulting TOML.

Record a DecisionRecord only when an actual decision is made. A confirmed decision must satisfy the existing DecisionRecord contract, including its actor, rationale and resolvable evidence references. Do not infer approval from:
- a non-empty value;
- a field matching the Project Profile;
- a user merely uploading a source;
- template completion;
- parser or compiler success.

Pending or rejected decisions remain non-approved.

### 8. Compile and explain blockers

Compile through the existing Intake compiler into the existing Project Manifest. Report:
- schema and input validation errors;
- source/evidence and locator diagnostics;
- Profile reconciliation and same-scope conflicts;
- missing or pending fields and the stage each blocks;
- DecisionRecord status;
- the resulting Manifest identity and source lineage.

A valid partial compilation may still require review. Never equate successful compilation with scientific readiness, approval or permission to execute.

### 9. Hand off only the next-stage information

Pass the existing Planner only the Manifest data relevant to its next stage, together with the evidence, provenance, unresolved fields, conflicts and decisions needed to interpret it.

Do not duplicate the Manifest, silently drop blockers or forward irrelevant material. If the next stage is blocked, explain the first actionable blocker and stop the handoff at that boundary.

## Execution authorization

This Skill does not run Builder, Calculator, geometry generation, simulations, DFT, HPC, Slurm or any other computation. Such work remains disabled unless the user explicitly authorizes the specific action, target, scope and permitted side effects through the existing execution controls. A request to prepare an Intake is not execution authorization.

## Completion report

Give the user a concise report of the selected pack/version, Project Profile version (if any), generated Intake location, evidence coverage, unresolved/conflicting/inapplicable fields, DecisionRecords, Manifest status and next-stage blockers. State plainly when no suitable pack exists or when an output is only a draft for owner review.
