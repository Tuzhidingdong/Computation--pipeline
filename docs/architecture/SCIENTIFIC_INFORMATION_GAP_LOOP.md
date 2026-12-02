# Scientific Information Gap Loop

Issue #257 adds a reusable, deterministic clarification service around the existing
same-Run Manifest Planning Input and ModelRecipe Planner result.

## Ownership and storage

- `InformationGapLoop` owns blocker classification, minimum-question generation,
  question/session state, answer submission orchestration and the replan callback.
- `ProjectLifecycle` already owns a `WorkflowStore`. The loop receives that same
  store and uses its existing SQLite connection (`workflow_store._db`). It does
  not choose a database path, open another connection, create another SQLite file,
  or persist an independent facts registry.
- `information_gap_sessions`, `information_gap_questions` and
  `information_gap_events` are interaction metadata only. They retain question
  lifecycle state, field/source references and dependency hashes, plus the ID/digest
  of the resulting answer record. Candidate values are rehydrated from their owning
  source records for each response; they are not copied into the question table.
  Ordinary answer values are never stored there.
- The shared #261 Scientific Context Store is the sole persistence layer for
  immutable `USER_ANSWER` Context Records. The loop accepts it by injection and
  never writes to its tables directly.
- Existing Literature Evidence, Manifest, Profile, Artifact custody and canonical
  Owner DecisionRecord stores remain independently owned.

## Public Python API

The package exports:

```python
from pipeline_contracts.scientific_planning import (
    InformationGapLoop,
    InformationGapError,
    ContextStoreUnavailable,
)

loop = InformationGapLoop(
    pipeline.lifecycle.store,       # the existing WorkflowStore
    context_store=scientific_context_store,  # #261 public service/API
)

evaluation = loop.evaluate(
    project_id=project_id,
    project_run_id=run_id,
    planning_input=manifest_planning_input,
    planner_result=model_recipe_planner_result,
    profile=project_profile,
    profile_sha256=project_profile_sha256,
    target_id=selected_target_id,
    bound_artifacts=bound_artifact_refs,
    # Only when the caller intentionally applies this exact Run's global
    # Manifest/Profile inputs to its selected target.
    allow_run_scoped_sources=True,
)

answer_receipt = loop.submit_answer(
    question_id,
    original_answer="explicit answer as supplied by the user",
    normalized_value=None,  # only supply a deterministic normalization
    unit=None,
)

replan = loop.replan(
    session_id=evaluation["session_id"],
    planning_input=manifest_planning_input,
    profile_sha256=project_profile_sha256,
    planner_result=model_recipe_planner_result,
    planner_adapter=planner_adapter,
)
```

The transport is intentionally replaceable. The public API is independent of a
chat UI, a particular LLM vendor or a web framework. No LLM is needed to determine
whether a field is missing or whether source values disagree.

## #261 adapter contract

The injected Context Store must provide the following public methods:

```python
context_store.get_records(
    project_id=...,
    project_run_id=...,
    target_id=...,
    source_kind="USER_ANSWER",
    field_paths=[...],  # or None for all fields in this exact scope
)

context_store.record_user_answer(
    project_id=...,
    project_run_id=...,
    target_id=...,
    field_path=...,
    original_answer=...,
    normalized_value=...,
    unit=...,
    parent_manifest_sha256=...,
    parent_planning_input_sha256=...,
    source_refs=[...],
    dependencies={...},
    question_id=...,
)
```

A stored answer must be an immutable Context Record with
`source_kind="USER_ANSWER"`, exact Project/Run/target scope, original answer,
optional normalized value and unit, upstream dependencies, source references,
actual trust/responder information, timestamp and `record_sha256`. The adapter
derives responder identity and trust from its authenticated execution context;
the loop never accepts a caller-supplied username as authority.

When reading records, the loop checks exact Project/Run/target, required parent
Manifest / Planning Input / Profile SHAs, record identity and digest shape. It
ignores superseded historical versions and reports invalidated or dependency-
mismatched records as stale.

When #261 is unavailable, ordinary questions are not exposed as actionable and
answer submission fails closed. The service returns
`BLOCKED_CONTEXT_STORE_UNAVAILABLE` / `SCIENTIFIC_CONTEXT_STORE_UNAVAILABLE`
instead of collecting answers that it cannot durably store.

## Deterministic blocker policy

The evaluator inspects the complete current Planning Input groups, the supplied
Project Profile, explicit bound Artifact references, and valid same-Run USER_ANSWER
records before deciding whether to ask.

| Blocker class | Behavior |
| --- | --- |
| Missing required scientific field (currently including the registered Planner's `MODEL_CONSTRUCTION_INPUT_MISSING`) | Ask only for the affected field, with the Planner reason/action, target, existing sources and any declared shape/unit contract |
| Conflicting/ambiguous source values | Show every current candidate and its source reference; ask for explicit resolution; do not choose by order or timestamp |
| Missing Builder/parser/plugin/dependency | Return `blocking_software_gaps`; emit no user questions |
| SHA, source custody, schema, Manifest/Profile or file-integrity failure | Return a technical blocker; emit no scientific question |
| Formal Owner requirement/proposal | Mark `TRUSTED_OWNER_AUTHORIZATION`; ordinary chat answer submission is rejected and existing authorization / DecisionRecord / Dossier path remains mandatory |
| Unclassified/unknown blocker | Fail closed as a technical blocker; never guess that it is user-answerable |

Only Manifest claims that pass the Planner's own source-backed confirmation gate
(status plus registered EvidenceRefs with valid SHA and locator) may suppress a
question. Unlinked, malformed or unconfirmed claims do not count as supplied data.
Run-/Project-scoped Manifest and Profile values are not implicitly inherited by a
target: the API defaults `allow_run_scoped_sources=False`; the orchestrator opts in
only for the exact current Project Run and selected target. Persisted USER_ANSWER
records always require exact target scope.

Already-confirmed Manifest claims and Project Profile values suppress questions for
the same field. A valid current USER_ANSWER suppresses the duplicate question.
A supplied structure is recognized only when the recipe explicitly identifies
`model_origin="SUPPLIED"` or a bound Artifact explicitly identifies a supplied
structure role; irrelevant Builder geometry fields are then bypassed.

Automatic conflict detection compares identical explicit field paths. When a
Planner blocker identifies a field, the evaluator also compares matching field
leaves across that Run's Manifest, Profile and valid answer records; every option
retains its original field path and provenance. The user-facing prompt includes
the reason the field is required and accepts only the value contract carried by
the Planner/source. No scientific default is inserted.

## Provenance and invalidation

A question session is addressed by Project, Project Run, target, parent Manifest
SHA, canonical Planning Input SHA, Profile SHA and Planner-result SHA. Question IDs
also bind the affected field, blocker kind, source references and upstream SHAs.
A changed parent SHA or Planner result creates a new session and invalidates old
pending questions. Persisted USER_ANSWER records whose dependency SHAs no longer
match are returned in `stale_answer_records` and are not applied.

Answers are written as append-only #261 records. The question table records only
the returned Context Record ID and digest; it does not rewrite the Manifest,
Evidence, Profile, source files or previous answers.

## Replanning contract and present integration boundary

`build_replan_request()` verifies that the current Planning Input, Profile and
Planner result still match the session, then returns the original Planning Input
unchanged alongside a separate `user_answer_context` array. That array preserves
each USER_ANSWER record ID, digest, field path, original answer, normalized value,
unit, target and dependencies. It also returns the answered field paths and
question IDs to suppress.

`replan()` only calls an adapter that explicitly accepts both
`planning_input` and `user_answer_context` as separate inputs. It will not
convert a user answer into a Manifest claim, Literature Evidence, an approved
DecisionRecord or a Builder default.

The exact #253 Planner baseline does not yet expose this separate
`user_answer_context` input. Until a compatible downstream Planner adapter is
available, `replan()` returns the explicit software blocker
`PLANNER_ADAPTER_DOES_NOT_ACCEPT_USER_ANSWER_CONTEXT`; it does not pretend the
answer was applied. This preserves the trust boundary and identifies the remaining
cross-task integration seam for #253 / subsequent Planner integration work.

## Validation

The dedicated synthetic test module is
`tests/scientific_planning/test_information_gap_loop.py`. It covers minimal
questions, supplied-structure bypass, two-source conflict provenance, software
blocker suppression, missing Context Store behavior, USER_ANSWER-only persistence,
duplicate suppression, stale Manifest invalidation, Owner authorization, one-file
WorkflowStore storage and the explicit Planner replan capability gate.

These tests use only synthetic values and do not launch Builders, DFT, CP2K, HPC,
Owner approvals, Freeze or any real scientific calculation.
