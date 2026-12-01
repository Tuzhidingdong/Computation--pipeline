---
name: finite-cluster-construction
description: Plans source-backed finite-cluster composition and ASE geometry candidates, resolves eligible lattice references, and emits the existing ComponentPlan and ModelRecipe DAG handoff without selecting or approving scientific geometry.
compatibility: Python 3.11+ with the repository finite-cluster integration dependencies. Lattice resolution is offline/read-only unless a separate bounded cache-refresh operation is explicitly requested elsewhere.
metadata:
  version: "1.0.0"
  skill-author: "Tuzhidingdong"
  integration-base: "a30102de4d283ffddfa1e97c139a19ba31a4a540"
---

# Finite-Cluster Construction

## Use this Skill when

A project needs a **finite, isolated cluster component** planned from explicit source-backed composition and optional geometry/lattice context. The same workflow applies to different elements, compositions, geometry families, and downstream projects.

This Skill is a thin guide over the repository's existing planning APIs. It does not implement chemistry parsing, ASE construction, lattice lookup, operation registries, Planner rules, or ModelRecipe execution.

## Hard scope boundaries

- Keep the selected component scope explicit: `cluster`, `support`, and `complete_model` are different objects. Only a selected cluster-scoped composition enters this workflow.
- A unary finite-cluster candidate is an **isolated component/intermediate**, not a complete supported catalyst. Support/fragment assembly, anchor and coordination topology, placement, and full-model validation are separate capabilities.
- Multi-element compositions may be parsed and preserved, but the current unary ASE route returns `ALLOY_ORDERING_UNRESOLVED`. Do not infer site occupancy, ordering, segregation, or atom indices.
- A generated candidate is not a selected, approved, frozen, or calculator-ready structure. Never choose the first, most common, cheapest, or smallest candidate.
- Do not run production structure generation, Artifact registration, scientific approval, Freeze, Calculator, CP2K/DFT, HPC, or Slurm from this Skill.

## Required inputs

Use objects already produced by the repository's source/Manifest and semantic-selection flows. Do not hand-author a substitute planning input.

1. **Project/run identity:** the immutable Project ID, Project Run ID, Manifest SHA-256, and exact source-document SHA-256.
2. **Selected component scope:** a selected target identity that explicitly identifies the isolated cluster component and its relationship to the project/system/model. Do not use a support or complete-model formula as the cluster formula.
3. **Composition claim:** one explicit formula literal (or one unambiguous source-text formula token) with an EvidenceRef containing its source SHA-256 and locator.
4. **Optional geometry constraint:** a supported shape value with its own EvidenceRef. Without it, retain the unselected candidate set.
5. **Lattice context:** an explicit crystal structure/prototype or named phase whenever a lattice reference is requested. The element symbol alone is insufficient.
6. **Operation policy:** a version-pinned registered operation descriptor. Explicit source-backed parameters or approved decisions take precedence over operational defaults.

## Invocation

### Standard project workflow

Prefer the existing project entry point. It loads the immutable Manifest, verifies approval lineage, adapts source evidence, reads the selected component context, calls the existing ModelRecipe Planner, persists the typed candidate-set sidecar, and emits the existing ComponentPlan/ModelRecipe handoff.

```python
from pipeline_contracts.scientific_planning.planning_orchestrator import (
    prepare_manifest_model_planning,
)

result = prepare_manifest_model_planning(
    pipeline,
    project_run_id,
    candidate_limits=explicit_candidate_limits,  # omit to use registered bounded limits
)
```

Treat `READY`, `DECISION_REQUIRED`, `BLOCKED`, `TOOL_UNAVAILABLE`, and `IMPLEMENTATION_GAP` as distinct outcomes. A planning result is not permission to invoke the Builder. In particular, `DECISION_REQUIRED` must return to the existing DecisionRecord/approval flow; the Skill must not recommend or select an option.

### Lower-level planning adapter

Use this only when the caller already has the exact `manifest-planning-input/v1` and semantic context produced by the repository adapters:

```python
from pipeline_contracts.scientific_planning.finite_cluster_planning import (
    build_finite_cluster_planning_context,
)
from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
    validate_finite_cluster_candidate_set,
)
from pipeline_contracts.scientific_planning.structure_sources.lattice_reference import (
    validate_lattice_reference_result,
)

result = build_finite_cluster_planning_context(
    planning_input,
    semantic_context,
    limits=explicit_candidate_limits,
    lattice_project_references=source_backed_project_lattice_records,
    cod_lattice_records=verified_cached_cod_records,
    cod_cache_dir=offline_cod_cache_dir,
    include_ase_reference_state=True,
)

if result.get("candidate_set") is not None:
    validate_finite_cluster_candidate_set(result["candidate_set"])
if result.get("lattice_reference_result") is not None:
    validate_lattice_reference_result(result["lattice_reference_result"])
```

The result contains the source composition record, candidate set, blockers, lattice result, and a typed `handoff` with `component_plan_patch`, `candidate_space_sidecar_ref`, and `model_recipe_dag_input`. The standard ModelRecipe Planner/orchestrator owns applying that handoff. Do not copy it into `topology_options` or create a parallel DAG.

### Operation descriptor

When a caller needs to inspect or materialize operation parameters, use the existing versioned policy API and pin the version explicitly:

```python
from pipeline_contracts.model_plugins.structure import (
    materialize_operation_parameters,
)

policy = materialize_operation_parameters(
    "build_finite_metal_cluster",
    parameters=source_backed_parameters,
    parameter_sources=source_parameter_records,
    descriptor_version="1.0.0",
)
```

A returned `OPERATION_DEFAULT` is an operational fallback with its descriptor ID, version, descriptor SHA-256, default ID, and value SHA-256. It is not Manifest Evidence, scientific evidence, or user approval. A missing descriptor or missing parameter provenance remains pending; do not insert a local fallback.

## Required execution sequence

1. Confirm Project/Run identity, the explicitly selected cluster target, and the exact evidence references. Reject missing, ambiguous, stale, or hash-mismatched evidence.
2. Parse exactly one cluster-scoped composition claim with `parse_source_formula_claim`. Preserve the literal, normalized composition, EvidenceRef, source SHA, locator, parser version, and scope.
3. For unary compositions, call `enumerate_ase_cluster_candidates` (normally through `build_finite_cluster_planning_context`). Retain only exact-count, exact-composition ASE outputs. Keep all valid candidates within declared bounds.
4. Apply a shape constraint only when its EvidenceRef is valid. A shape constraint filters candidates; it does not select a candidate.
5. Resolve lattice references only from eligible provenance-backed sources through `resolve_lattice_reference`. The resolver performs no network I/O. Missing phase/prototype stays pending; ties remain ambiguous. Keep COD experimental references, ASE reference-state values, computed project structures, and approved project decisions as distinct source types.
6. Apply the registered operation descriptor through `materialize_operation_parameters`. Pin its exact version and preserve the parameter source classification and hashes.
7. Emit the typed candidate-set sidecar and existing ComponentPlan/ModelRecipe DAG handoff. Leave `selected_candidate_ids` empty until a separate evidence-backed DecisionRecord/approval step resolves the choice.

## Physical semantics that must remain separate

- Preserve all six lattice metrics: `a,b,c` and `alpha,beta,gamma`. Never collapse a non-cubic cell to one scalar or average its lengths.
- The current finite-cluster adapter requests a cubic scalar for the existing ASE constructor path. A non-cubic reference may remain visible in the lattice result but cannot be silently converted for that path; leave the build parameter pending or route to a separately registered constructor that accepts the full cell.
- Per-side isolated-cluster padding, explicit target simulation-cell dimensions, periodic cell parameters, slab vacuum, and CP2K MT/Poisson boundary settings are different quantities. Do not alias them or transfer values between them.
- A descriptor default is policy metadata, not scientific evidence. A conflicting source-backed parameter requires the existing DecisionRecord flow.

## Capability and error handling

| Condition/status | Required behavior |
|---|---|
| `PENDING_SELECTED_TARGET` | Stop; select/identify the intended component through the existing selection flow. |
| `FORMULA_NOT_EXPLICIT`, `FORMULA_TEXT_AMBIGUOUS`, `EVIDENCE_REF_INVALID` | Ask for one explicit, source-located cluster formula; do not infer it from a complete-system formula. |
| `ALLOY_ORDERING_UNRESOLVED` | Preserve the multi-element composition and pending site-ordering slot; do not call the unary Builder. |
| `INVALID_SHAPE_CONSTRAINT` | Reject unsupported or unproven shapes. |
| `EXPLICIT_CRYSTAL_STRUCTURE_OR_PHASE_CONTEXT_REQUIRED` | Keep lattice reference unresolved; do not assume a common phase. |
| `AMBIGUOUS` lattice result | Retain all source candidates and require an owner decision where a single value is needed. |
| Offline cache empty / resolver has no eligible source | Return pending with `network_accessed=false`; do not fabricate or fetch a value implicitly. |
| `PENDING_DESCRIPTOR`, `PENDING_PARAMETER_PROVENANCE` | Stop the construction handoff; do not manufacture an operation default or source record. |
| `NO_EXACT_COUNT_CANDIDATES` / truncated enumeration | Report the bounded search result and limits; do not claim the full parameter space was exhausted. |
| Hash or schema validation failure | Reject the object and preserve diagnostics; never repair or overwrite source provenance in place. |

## Output contract

The planning handoff must preserve:

- `finite_cluster_candidate_set/1.0.0` identity, candidate IDs/fingerprints, exact atom counts, element composition, bounded enumeration record, and read-back validation;
- EvidenceRefs, source SHA-256s, locators, candidate-set SHA-256, resolver snapshot/result hashes, software versions, and descriptor pins;
- separate source facts, source/database references, ASE reference-state values, operation defaults, generated candidates, and owner decisions;
- `candidate_space_sidecar_ref.semantic_role = FINITE_CLUSTER_GEOMETRY_CANDIDATES`;
- `model_recipe_dag_input.selected_candidate_ids = []` and `scientific_approval = false` until an external approval workflow changes the state.

See [the pinned API and ownership contract](references/api-contract.md), [the explicit-shape input fixture](examples/explicit-shape-input.json), and [the unresolved-alloy output example](examples/unresolved-alloy-output.json).
