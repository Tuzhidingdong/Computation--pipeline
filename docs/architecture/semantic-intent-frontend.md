# SemanticIntent frontend API (Issue #196)

## Purpose

compile_semantic_intent() converts evidence-bound scientific prose into a typed, JSON-Schema-validated, non-executable SemanticIntent. It is a frontend to the existing deterministic planning stack, not a second Planner, structure builder, or approval workflow.

## Input

When the source is a Project Manifest, call the existing adapt_manifest_for_scientific_planning() adapter first. Supply one item per source excerpt:

    evidence_sources = [
        {
            "evidence_ref": planning_input["evidence_refs"][0],
            "excerpt": bounded_excerpt_for_that_exact_evidence_id,
        }
    ]
    intent_result = compile_semantic_intent(evidence_sources)

The final object is defined in schemas/semantic_intent.schema.json and validated by validate_semantic_intent() before it is returned. Each EvidenceRef is validated against the existing Scientific Planning contract and must retain its own source type, URI, SHA-256, and explicit locator. Excerpts are caller-supplied and bound to exact EvidenceRef IDs; the frontend never fabricates source text from a locator. Every source fact must include an exact quote present in every cited excerpt.

## Output semantics

- source_facts: exact quoted source literals, with full EvidenceRefs attached. Explicit formula literals are parsed through the existing strict formula parser. Shape aliases are normalized deterministically.
- interpretations and component_roles: tentative model interpretations, always marked CANDIDATE; they are not source facts or approvals.
- constraints and declared_unknowns: source-quoted, evidence-bound semantic summaries.
- unresolved_slots: missing, ambiguous, or conflicting fields. Distinct source values are preserved and never resolved by choosing one.
- parameter_projection: only deterministic source facts, exact EvidenceRefs, and unresolved slots for handoff to existing deterministic parameter engines. It contains no generated coordinates, atom graphs, or DecisionRecords.

A phrase such as “copper cluster” may produce a FINITE_CLUSTER candidate interpretation, but it cannot produce Cu13 or an atom count. A literal such as “Cu13” may produce a parsed composition only when the exact literal is quoted by a valid EvidenceRef. Conflicting formulas remain conflicting.

## Provider and security behavior

The frontend reuses _environment_transport() and the structured-response decoder from semantic_component_plan.py. It does not add provider variables, a second client, or another credential path. Tests inject a deterministic mock transport. Such output is labeled INJECTED_TRANSPORT and live_provider_used=false. A live call is reported only when the existing environment HTTPS transport succeeds.

Original excerpts are scanned for prompt injection before sanitization, projection, or byte-budget checks. The complete bounded projection is capped at 96 KiB; oversized input fails closed without dropping source records or provenance. Atom-specific text is sanitized before transport, and output is rejected if it contains atomistic/electronic construction details or physical numeric parameters.

## Deliberate non-goals

This API does not call compile_component_plan(), enumerate candidates, generate Cartesian coordinates, build atom graphs, choose oxidation state/spin/charge, create DecisionRecords, approve a scientific choice, register an Artifact, or execute DFT/HPC. The joint ModelRecipe integration owns the call path that consumes this intent.
