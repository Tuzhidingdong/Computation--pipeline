# Issue #183 — finite-cluster partial ComponentPlan without semantic LLM

## Purpose

A missing semantic LLM must not erase deterministic, selected-target source facts for a finite-cluster component. The Planner may preserve those facts in a **partial, blocked ComponentPlan** while explicitly leaving semantic interpretation unresolved.

## Admission boundary

A finite-cluster formula, shape, or construction parameter is projected only when all of the following hold:

1. The current Project Run has a valid Manifest identity, Profile SHA, validated Structure Inventory, and explicit same-Run Selection.
2. Exactly one selected target is a finite-cluster family, and its target EvidenceRef IDs exactly match its attached EvidenceRef objects.
3. Every claim EvidenceRef is present in both the current planning input and that selected target's EvidenceRef set, is schema-valid, and has its own source SHA, source URI, and explicit locator.
4. Owner Intake evidence is bound to the retained Owner Intake source SHA. A secondary Frozen DOCX is eligible only when its own EvidenceRef (including its own SHA and locator) is present in the same Run and selected target. No evidence is borrowed from another Run or from an unreferenced document.

The existing strict formula parser is reused with explicit `cluster` scope. A literal such as `Cu13` may yield the source fact `{"Cu": 13}`; the unary element may be projected as `Cu`. An Inventory composition is not used as a substitute when the selected target has no qualifying formula claim or when its strict formula parse conflicts with the Inventory value. A secondary Frozen Plan DOCX may independently ground an explicit phrase such as `icosahedral Cu13` only through that DOCX's own EvidenceRef, SHA, locator, and same-Run selected-target membership.

Explicit source literals with a pending confirmation status may be retained as **source facts only**, accompanied by a `PENDING` source-confirmation uncertainty slot. They are not converted into approved DecisionRecords or scientific approvals. Competing formula/shape values remain conflicting uncertainty slots.

## Missing semantic provider behavior

For a selected finite-cluster target only:

- The ComponentPlan is returned with exact source facts, hash-bound EvidenceRefs, parameter-source SHA records, and unresolved semantic slots.
- The result remains `BLOCKED`; the provider is `UNAVAILABLE` and `SEMANTIC_PROVIDER_UNAVAILABLE` remains visible.
- The ModelRecipe may retain the strictly parsed source-backed composition, but remains blocked by the semantic-provider implementation gap.
- Geometry candidate enumeration, Builder DAG creation, Builder execution, candidate selection, calculations, Artifact registration, Freeze, and approval are not run or implied.

For model families other than finite clusters, the existing fail-closed missing-provider behavior is unchanged.

## Geometry and defaults

No shape, lattice constant, shape-specific parameter, or scientific vacuum value is inferred. A directly source-backed shape literal may be retained as a source fact; unresolved parameters stay in ComponentPlan uncertainty slots. The finite-cluster operation descriptor's per-side vacuum padding default (15 Å in descriptor 1.0.1) remains an `OPERATION_DEFAULT` applied only by the existing later materialization path; it is not a user scientific vacuum input and must not be conflated with a periodic/CP2K box dimension.

## Non-goals

This path does not create a structure, run ASE/pymatgen candidate enumeration, infer SnCu site ordering, select a geometry, approve a candidate, register an Artifact, or change the Manifest adapter, operation registry, scientific lifecycle, CP2K, or calculator paths.
