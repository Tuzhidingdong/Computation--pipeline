# ComponentPlan v1.0.0: bounded semantic compiler

## Purpose and placement

`ComponentPlan` is the typed, evidence-grounded semantic handoff between the existing Manifest-first planning path and the deterministic component/candidate workflow.

The runtime entry point remains `prepare_manifest_model_planning()` in `pipeline_contracts/scientific_planning/planning_orchestrator.py`. The sequence is:

1. Validate the frozen Manifest and its source EvidenceRefs with the existing Manifest adapter.
2. Build or read the same Project Run's immutable Structure Inventory.
3. Load the exact retained Project Profile (file SHA or embedded Manifest overlay SHA).
4. Read and validate the explicit Structure Selection Record. During the pre-selection model-family decision phase, the existing Task 1/Task 2 flow remains unchanged and ComponentPlan reports `WAITING_FOR_STRUCTURE_SELECTION`; the orchestrator does not rebuild Task 1/Inventory or silently choose `ALL` / the first target.
5. After a Selection Record has been explicitly persisted, pass the full retained Profile, validated Inventory, Selection, approved DecisionRecords and current operation descriptors to the existing ModelRecipe Planner.
6. Persist the typed plan at `component_plans/<plan_id>-<plan_sha256>.json` and its complete status/blocker/provider result at `component_plans/result-<result_sha256>.json`. The original `model_recipe_planning_result.json` remains the immutable core Task 2 result and is not overwritten by a post-selection semantic compile.

A missing or stale Profile, Inventory, Selection, EvidenceRef or provider does not cause a legacy ModelRecipe placeholder to be promoted. Direct semantic compilation without a valid Selection is `BLOCKED`. In the established pre-selection Task 2 phase, compilation is deferred (not failed) so existing model-family `DECISION_REQUIRED` and its approval lifecycle are preserved. After explicit selection, semantic-input/provider failures remain visible in the separate immutable ComponentPlan result sidecar. They do not retroactively mutate the already sealed ModelRecipe v1.1.0 or PlanningBundle; the ComponentPlan sidecar itself remains `BLOCKED` with its precise diagnostics. The existing coordination-family ModelRecipe v1.1.0 status and executor gaps remain authoritative.

## Public contract and imports

- JSON Schema: `schemas/component_plan.schema.json`
- Stable Python API: `pipeline_contracts.scientific_planning.ComponentPlan`
- Compiler: `pipeline_contracts.scientific_planning.compile_component_plan`
- Validator: `pipeline_contracts.scientific_planning.validate_component_plan`

Every plan carries a stable target identity, high-level model family and scientific role, source-derived composition, semantic component roles and topology intent, a constrained operation-intent list, candidate requests, source facts, approved policy choices, constraints, parameter-source references, unresolved uncertainty slots, approved DecisionRecord references, exact source EvidenceRefs / Artifact hashes, and same-Run provenance.

`plan_id` is derived from Project Run, selected target, Manifest, Inventory, Selection and schema version. `plan_sha256` hashes the canonical serialized plan body (excluding the hash field). Re-reading the serialized JSON and validating it must preserve both values.

## LLM boundary

The model is a semantic interpreter, not a structure generator or scientific approver.

It may return only the bounded structured fields in the compiler's strict output schema: component-role descriptions, high-level topology intent, operation intents, candidate requests, constraints, parameter-source references, uncertainty slots and DecisionRecord IDs. The following are attached or validated by deterministic code instead of being accepted from model output:

- `source_facts` are projected from exact, confirmed Manifest claims whose field-level EvidenceRefs exist in the selected target scope.
- `policy_choices` are copied only from explicitly supplied, SHA-bound approved policy choices.
- target identity, model family, composition, source EvidenceRefs / Artifacts, identity hashes and provenance are taken from validated local inputs.

The model input is recursively projected to remove atomistic/electronic construction fields, including atom IDs/maps, atom lists, bonds and bond orders, graph edges/vertices/nodes, coordination edges, donor-atom identifiers, Cartesian coordinates, geometry payloads, protonation, oxidation state, formal charge, spin and multiplicity. The structured output is also rejected when it contains those fields. The compiler does not accept executable code, arbitrary builder names, unregistered operations or invented EvidenceRef / Artifact / DecisionRecord / policy IDs.

Unknown or conflicting chemistry remains an `uncertainty_slot`; there is no default charge, spin, oxidation state, protonation state, donor mapping or atom connectivity. ComponentPlan has `PLANNED_UNAPPROVED` / `BLOCKED` states and does not authorize any builder, calculator, artifact registration or scientific approval.

## Provider configuration

The default transport is an OpenAI-compatible Chat Completions endpoint configured only through runtime environment variables:

- `PIPELINE_SEMANTIC_LLM_ENDPOINT`: full HTTPS Chat Completions endpoint URL.
- `PIPELINE_SEMANTIC_LLM_MODEL`: configured provider model name.
- `PIPELINE_SEMANTIC_LLM_API_KEY`: runtime secret.

The transport requests temperature 0 and strict JSON Schema output, uses the system TLS certificate store, a 30-second timeout and a bounded response size. No API key is written to Project Run artifacts or logs. Tests and adapters may inject a callable transport through `semantic_transport`; the callable receives a system prompt, JSON user payload and output schema.

When endpoint, model or key is not configured, the result includes `SEMANTIC_PROVIDER_UNAVAILABLE`. Provider timeout/network failures are also reported as unavailable; malformed, out-of-schema or provenance-invalid output is separately rejected. No rule-based output is labelled as LLM semantic reasoning.

## Downstream handoff

The plan is deliberately non-executable. The deterministic candidate engine in the follow-on workflow consumes the semantic intent and verified evidence references, then generates atom-level structures and validates them using its own contracts. The candidate resolver receives the resulting candidate set and ComponentPlan, but can only rank candidate IDs and use the existing explicit DecisionRecord approval bridge.

## Regression tests

Run:

```bash
pytest -q tests/scientific_planning/test_semantic_component_plan.py
pytest -q tests/scientific_planning/test_model_recipe_planner_dag.py tests/scientific_planning/test_structure_inventory.py
```

The semantic compiler tests use synthetic evidence and an injected fake provider. They cover stable schema/hash serialization, same-Run context handoff, no-selection behavior, missing provider / timeout, prompt injection, target-scoped evidence, unknown evidence IDs, unregistered operations and rejected atomistic fields. No real API credentials or structure calculations are needed.
