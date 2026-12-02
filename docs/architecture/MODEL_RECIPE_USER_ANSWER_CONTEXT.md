# ModelRecipe Planner USER_ANSWER context contract

## Purpose

This note specifies the additive handoff between the reusable
`InformationGapLoop`, the shared `ScientificContextStore`, and the
source-neutral ModelRecipe Planner. An ordinary clarification answer remains a
separate `USER_ANSWER` source. It is not Literature Evidence, a Project Profile,
an Owner decision, an approval, or a Builder default.

## Public Planner boundary

The existing entry point remains backward compatible:

```python
plan_model_recipe_from_context(
    planning_input,
    *,
    user_answer_context=None,
    target_id=None,
    ...
)
```

Omitting `user_answer_context` preserves the existing Planner behavior.
The optional mapping uses schema `pipeline.user_answer_context`, version
`1.0.0`, with this shape:

```python
{
    "schema": "pipeline.user_answer_context",
    "schema_version": "1.0.0",
    "project_id": "...",
    "run_id": "...",
    "target_id": "...",
    "parent_manifest_sha256": "...",
    "parent_planning_input_digest": "...",
    "dependency_fingerprints": {...},
    "records": [/* complete, verified USER_ANSWER Context Records */],
}
```

The parent Planning Input digest is the canonical SHA-256 of the exact input
passed to that planning call. The target value is exact, including `None`;
there is no implicit Project- or Run-scope inheritance. Each record must be an
active #270 Context Record with the exact Project/Run/target, source kind,
field path, original answer, record ID/digest, trust metadata and matching
dependency fingerprints. The record's canonical digest is independently
verified before the Planner reads its value.

## Clarification-loop adapter

Use the #279-owned adapter to connect the #267 public replan seam to the
#270 public Store contract:

```python
from pipeline_contracts.scientific_planning import (
    create_user_answer_planner_adapter,
)

planner_adapter = create_user_answer_planner_adapter(
    context_store,
    planner=plan_model_recipe_from_context,  # optional; default is the public Planner
)
```

It returns a callable compatible with
`InformationGapLoop.replan(planner_adapter=...)`. The #267 loop sends a
compact list of answer summaries. The adapter re-reads complete records from
the same Context Store using exact Project/Run/target/field scope, compares each
summary ID/digest/value/dependency set to its stored record, builds the
versioned mapping, then calls the Planner. No answer is copied into the
Manifest Planning Input or EvidenceRefs.

The lower-level helpers `build_user_answer_context()` and
`validate_user_answer_context()` are exported for other explicit integrations,
including the #277 text-intake route.

## Field application rules

The Planner applies an answer only when the complete path exactly matches a
currently registered Builder parameter question:

`model_recipe.construction_steps.parameters.<parameter>`

There is no leaf-name matching, path aliasing, target inheritance, neighboring
field inference, or parsing of unnormalized prose. Only the stored normalized
value is supplied; if none exists, the original answer remains provenance and
the required parameter remains missing. An answer cannot supply model family,
scientific role, composition/topology evidence, method evidence, Project
Profile policy or an Owner decision.

Answers can close only the matching required Builder-parameter gap. They do not
clear implementation/plugin/file-integrity blockers or any separate evidence,
review, Owner authorization, approval or Freeze gate. Existing
source-backed/authorized values are not overwritten.

## Parameter source and conflict behavior

A consumed parameter carries `source_kind="USER_ANSWER"` plus the original
answer, normalized value, unit, responder trust level and identity, exact
Context Record ID/digest, source references and dependency fingerprints.
This source remains distinct from `MANIFEST_EVIDENCE`,
`PROJECT_PROFILE`, `ARTIFACT_METADATA` and `APPROVED_DECISION`.

When multiple same-field records carry the same value, every source record is
retained. If active answers, accepted source values or a formal decision carry
different values, the Planner reports a `CONFLICT` in the
`user_answer_context` result with every value and source record; it never
selects by timestamp, source priority or last write, and it does not fabricate
a new Owner decision proposal from ordinary answers.

## Validation and compatibility

Focused tests cover exact-scope handoff/read-back, changed Planning Input and
dependency rejection, stale/corrupt records, a missing Builder parameter
consumed as USER_ANSWER, same-field conflict with multiple answers or other
sources, non-parameter answer rejection, and preservation of plugin blockers.
The ModelRecipe parameter-source schema and operation-provenance validator
accept the new source kind only with its record ID/digest, original/normalized
value, trust metadata and dependency provenance. Special source-backed policy
requirements (for example, protected operation parameters) remain unchanged.

No question generation, persistence, Project Profile resolution, CLI or
ProjectPipeline orchestration is implemented here. Those remain owned by #267,
#270, #278 and #277 respectively.
