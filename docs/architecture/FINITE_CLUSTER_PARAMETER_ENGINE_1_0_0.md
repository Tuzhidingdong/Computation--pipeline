# Finite-cluster deterministic parameter engine — contract 1.0.0

This document publishes the stable adapter and output boundary for downstream
Resolver and orchestration tasks. It is intentionally independent of the
unpublished internal schema of any parallel SemanticIntent / ComponentPlan task.

## Public API

Module:
`pipeline_contracts.scientific_planning.finite_cluster_parameter_engine`

Entry point:
`build_finite_cluster_parameter_candidates(intent, *, size_enumeration_policy=None, limits=None, ase_limits=None, operation_descriptor_version="1.0.1", project_lattice_references=(), cod_lattice_records=())`

The input type is `FiniteClusterIntentAdapter`. A producer maps its own
SemanticIntent and ComponentPlan into these stable, explicit objects:

- `ParentArtifactRef(role, artifact_id, sha256)`: exact ComponentPlan identity
  is required; SemanticIntent identity is optional while the upstream task is
  publishing it.
- `SourceBoundValue(value, evidence_ref, source_field, unit=None)`: every
  source-backed scalar/object carries the original EvidenceRef.
- `FiniteClusterIntentAdapter`: carries source formula or element, optional
  atom count, optional shape, zero or more geometry-specific scale claims,
  optional explicit crystal-structure/phase context and optional alloy site
  ordering.

Only roles `COMPONENT_PLAN` and `SEMANTIC_INTENT` are accepted. Parent hashes
must be lowercase SHA-256. An adapter schema version mismatch is rejected.
No guessed fields from another PR are imported.

## Input example

```python
from pipeline_contracts.scientific_planning.finite_cluster_parameter_engine import (
    FiniteClusterIntentAdapter,
    ParentArtifactRef,
    SourceBoundValue,
    MAGIC_NUMBER_SIZE_POLICY_V1,
    build_finite_cluster_parameter_candidates,
)

formula_ref = {
    "evidence_id": "SYNTHETIC_TEST-formula",
    "source_sha256": "a" * 64,
    "locator": {"kind": "paragraph", "value": "paragraph=12"},
}
intent = FiniteClusterIntentAdapter(
    component_plan_ref=ParentArtifactRef(
        "COMPONENT_PLAN", "component-plan-001", "b" * 64
    ),
    formula=SourceBoundValue(
        "Cu", formula_ref, source_field="cluster_formula"
    ),
)
candidate_set = build_finite_cluster_parameter_candidates(
    intent,
    size_enumeration_policy=MAGIC_NUMBER_SIZE_POLICY_V1,
)
```

The built-in `MAGIC_NUMBER_SIZE_POLICY_V1` explicitly proposes 13, 38 and 55
as bounded hypotheses. This policy is never selected implicitly. Every proposed
count has `source_kind=ENUMERATION_POLICY`, the policy ID/version/SHA and
`evidence_ref=null`. A complete source formula such as `Cu13` instead supplies
a source-backed count and must not be combined with a size-enumeration policy.

## Geometry and scale behavior

The engine delegates formula parsing and exact-count ASE probes to
`finite_cluster_candidates.py`. Each permitted atom count is checked against
the bounded ASE Icosahedron, Decahedron and Octahedron constructors, with
constructor parameters, ASE version, actual count and rejected probes retained.
All count-matching candidates are retained; the engine never selects a shape.

The ASE 1.0 Å unit scale is recorded only as
`NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY`. It is omitted from
`constructor_parameters`, marked non-physical, and cannot be promoted to a
coordinate scale or used as a Builder argument.

Non-crystalline geometry scale claims use explicit source-backed quantities:
`pair_distance`, `nearest_neighbor_distance` or `core_shell_distance`.
The claim must include a supported length unit and EvidenceRef. Values are
normalized to Å while preserving original units, source field and EvidenceRef.
Conflicting source-backed values for the same quantity remain unresolved.

An Octahedron candidate is the crystalline branch in this adapter. The
existing offline lattice resolver is called for that branch only; phase or
crystal-structure context must be explicit. A missing context returns the
resolver's `PENDING` result rather than assuming FCC. Icosahedron candidates
do not trigger a lattice lookup. Geometry-specific lengths and bulk lattice
references remain separate fields.

Alloy compositions are preserved as source facts. The unary ASE constructor
path does not infer alloy occupancy/order. Missing ordering remains
`ALLOY_ORDERING_UNRESOLVED`; even when an ordering EvidenceRef is supplied,
alloy structure enumeration remains explicitly unsupported by this unary route.

## Vacuum operation default

The engine calls the existing versioned
`materialize_operation_parameters("build_finite_metal_cluster", ...)` API.
The default is pinned to descriptor 1.0.1 and retains
`OPERATION_DEFAULT` provenance and the descriptor SHA. The canonical parameter
is `vacuum_padding_per_side_angstrom`; its value is 15.0 Å **per side** (the
resulting cell extent adds 30.0 Å). This is not a lattice constant, periodic
cell, slab vacuum, or CP2K boundary setting.

## Output contract

The returned object conforms to
`docs/architecture/schemas/finite-cluster-parameter-candidate-set.schema.json`
and carries a stable set ID/SHA plus stable per-candidate IDs/SHAs. It records:

- exact parent IDs/SHAs and source EvidenceRefs;
- source formula/element/count facts separately from policy-generated counts;
- constructor/library versions, exact constructor parameters and actual count
  probes, rejected candidates and explicit limits;
- geometry-scale sources separately from crystal lattice-reference results;
- versioned vacuum default and per-field provenance;
- unresolved slots, candidate selection state and execution/approval boundary.

Every geometry candidate has `builder_handoff_allowed=false`. The engine does
not generate coordinates, invoke a Builder, register an Artifact, create an
approval, or call an LLM. Downstream Resolver may only reason over these
immutable candidate IDs/descriptions; it may not invent parameters or promote
a unit-scale count probe.

## Validation

Run:

```bash
python -m pytest -q tests/scientific_planning/test_finite_cluster_parameter_engine.py
python -m compileall -q pipeline_contracts/scientific_planning/finite_cluster_parameter_engine.py
```

Tests use synthetic EvidenceRefs only. No private project inputs, scientific
approval, geometry generation, Builder, DFT or HPC are part of this contract.
