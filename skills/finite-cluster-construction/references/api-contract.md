# Finite-Cluster Construction Skill — API and ownership contract

**Skill:** `finite-cluster-construction`  
**Skill version:** `1.0.1`  
**Inspection date:** 2026-12-01  
**Integration base:** `integration/finite-cluster-construction-issue164-20261201` at `35d492d3fbdbb9b22a6ac598971993408172bdc2`

## 1. Exact dependency snapshot

The source PRs remain Draft/open and untouched. This Skill is packaged on a separate issue-164 reconciliation branch, based on the #112 integration snapshot and retaining each source PR head as a merge parent; it is not based on `main`.

| Workstream | PR | Observed head SHA | Public contract consumed |
|---|---:|---|---|
| Composition parsing and ASE geometry candidates | [#117](https://github.com/Tuzhidingdong/Computation--pipeline/pull/117) for Issue #109 | `9b860a49ea1d7e2ab9902b4c39bb6912a3f5a487` | `parse_source_formula_claim`, `enumerate_ase_cluster_candidates`, `validate_finite_cluster_candidate_set`, `build_planning_handoff` |
| Provenance-backed lattice resolver | [#118](https://github.com/Tuzhidingdong/Computation--pipeline/pull/118) for Issue #110 | `092c20cafb08dd41fcffbb453e3fc05ae10875dc` | `LatticeReferenceRequest`, `resolve_lattice_reference`, `validate_lattice_reference_result` |
| Versioned operation policy | [#120](https://github.com/Tuzhidingdong/Computation--pipeline/pull/120) for Issue #111 | `47b5f766da76fb82d1cba3ca11074139b8827378` | `load_operation_descriptor`, `operation_descriptor_ref`, `materialize_operation_parameters`, `validate_operation_descriptor_provenance` |
| ModelRecipe 1.1 integration | [#124](https://github.com/Tuzhidingdong/Computation--pipeline/pull/124) for Issue #112 | `a28e5a36abe9d449181aa6a05d0ef789248f7aad` | `build_finite_cluster_planning_context`, `plan_model_recipe_from_context`, `build_finite_cluster_steps`, `prepare_manifest_model_planning` |
| Reusable Skill packaging | [#162](https://github.com/Tuzhidingdong/Computation--pipeline/pull/162) for Issue #161 | `00e37822a03d5722f8bfed49bfed72a1eb5f672e` | Thin wrapper over the APIs above; no duplicate parser, ASE, resolver, registry, or Planner |

**Important integration boundary:** the #112 branch contains an integrated/rebased snapshot, not byte-identical copies of every standalone upstream PR head. At inspection, the relevant file blobs differed:

| File | Standalone PR branch blob | Issue-164 integration-branch blob |
|---|---|---|
| `finite_cluster_candidates.py` (#109 / PR #117) | `03c1c639df97cd1ea530f5166e00fc5d876ecbaf` | `03c1c639df97cd1ea530f5166e00fc5d876ecbaf` |
| `structure_sources/lattice_reference.py` (#110 / PR #118) | `7d7e82edf6d2a48659f81aa2ff5cd0416b37c652` | `7d7e82edf6d2a48659f81aa2ff5cd0416b37c652` |
| `structure/operation_policy.py` (#111 / PR #120) | `5afcc5841e12164ca58ad95e49a1e3cd0794e1ff` | `5afcc5841e12164ca58ad95e49a1e3cd0794e1ff` |
| `operation_descriptor.schema.json` (#111 / PR #120) | `e4f731855b466d1a734ab378df0777a855f8d61a` | `e4f731855b466d1a734ab378df0777a855f8d61a` |
| `operation_descriptors/finite_cluster_construct_cluster.v1.0.0.json` (#111 / PR #120) | `8b4a0a99d149267b8e2dcafc8cd2571992f96657` | `8b4a0a99d149267b8e2dcafc8cd2571992f96657` |
| `operation_descriptors/finite_cluster_construct_cluster.v1.0.1.json` (#111 / PR #120) | `518110d851b2dc2869c1e6ef6ae5ad4300eb6c86` | `518110d851b2dc2869c1e6ef6ae5ad4300eb6c86` |

The issue-164 integration tree now matches the current standalone heads for the composition candidate module, lattice resolver, operation-policy module, descriptor schema and 1.0.1 descriptor. It also retains #124's integration-owned Planner, DAG, capability registry and structure-generation adapter changes. Descriptor 1.0.0 remains checked in for exact historical Recipe replay; 1.0.1 is the current default. The Skill's contract and examples pin 1.0.1, and the source PR branches themselves are not modified.

## 2. API and schema pins

| Layer | API/schema/version on the reconciled Issue-164 integration branch |
|---|---|
| Source composition claim | `source_composition_claim/1.0.0` |
| Candidate set | `finite_cluster_candidate_set/1.0.0` |
| Lattice resolver | `LATTICE_RESOLVER_VERSION = 1.0.0` |
| Lattice result | `LatticeReferenceResult/1.0.0` |
| Operation descriptor schema | `1.1.0` (validates descriptor schema `1.0.0` and `1.1.0`) |
| FINITE_CLUSTER Builder descriptor | `pipeline.structure.finite_cluster_construction`, current version `1.0.1`; `1.0.0` remains loadable for pinned Recipe replay |
| ModelRecipe DAG | `MODEL_RECIPE_DAG_VERSION = 1.1.0` |
| ModelRecipe | `1.1.0`; preserve existing `1.0.0` compatibility |

The focused integration dependency file on the reconciled branch is `requirements-finite-cluster-modelrecipe.txt`: ASE `3.30.0`, pymatgen `>=2024.1`, jsonschema `>=4.18`, and pytest `>=8.0`. The Skill adds no runtime dependency and no algorithm implementation.

## 3. Capability ownership map

| Concern | Existing owner | Skill responsibility |
|---|---|---|
| EvidenceRef and Manifest planning input | Manifest adapter / lifecycle | Require valid source SHA, locator, Project ID and Run ID; do not synthesize evidence |
| Component scope/selection | Semantic component planner and selection lifecycle | Require the selected cluster target; preserve system/model scope |
| Formula parsing and element validation | `finite_cluster_candidates.py` via pymatgen | Call `parse_source_formula_claim`; do not parse formulas independently |
| Candidate geometry/count enumeration | `finite_cluster_candidates.py` via ASE | Call `enumerate_ase_cluster_candidates`; do not construct or rank candidate geometries |
| Lattice provenance and compatibility | `structure_sources.lattice_reference` | Call the resolver; preserve source class, full cell metrics, and ambiguity |
| Operation descriptor/version/default | `model_plugins.structure.operation_policy` | Pin descriptor version and preserve parameter-source classification |
| ModelRecipe/ComponentPlan/DAG | ModelRecipe Planner, finite-cluster planning adapter, DAG builder, planning orchestrator | Invoke the existing flow; do not create a second schema or Planner |
| Support assembly / atom topology / placement | Separate fragment-first capabilities (#82 and #104–#106) | Explicitly state this Skill does not produce a complete supported catalyst |
| Actual geometry build, Artifact registration, scientific approval, Freeze, Calculator and DFT | Downstream execution and approval lifecycle | Out of scope; this Skill stops at planning/handoff |

## 4. Invocation contract

The preferred project-level entry point on the pinned snapshot is:

```python
from pipeline_contracts.scientific_planning.planning_orchestrator import (
    prepare_manifest_model_planning,
)

result = prepare_manifest_model_planning(
    pipeline,
    project_run_id,
    candidate_limits=explicit_candidate_limits,
)
```

The standard entry point verifies approval lineage and source identity, obtains the repository's Manifest adapter output and selected semantic context, invokes `plan_model_recipe_from_context`, persists the candidate-set sidecar, and passes the typed handoff into the existing ComponentPlan/ModelRecipe flow. It defers model generation; it does not authorize building.

For direct integration against already adapted inputs, use `build_finite_cluster_planning_context(planning_input, semantic_context, ...)`. Its output contains:

- `composition_record`;
- `candidate_set` (or a pending/unavailable status);
- `lattice_reference_result` and `lattice_reference_input`;
- `handoff.component_plan_patch`;
- `handoff.candidate_space_sidecar_ref`, semantic role `FINITE_CLUSTER_GEOMETRY_CANDIDATES`;
- `handoff.model_recipe_dag_input`, with empty `selected_candidate_ids` and `scientific_approval=false`.

For explicit parameter-policy inspection use:

```python
materialize_operation_parameters(
    "build_finite_metal_cluster",
    parameters,
    parameter_sources,
    descriptor_version="1.0.1",
)
```

Do not duplicate the descriptor's value in Skill code. Read the registered descriptor at runtime. Its current `vacuum_padding_per_side_angstrom` entry is an operational per-side padding default only; it is not a physical lattice parameter, total-cell length, slab vacuum, CP2K cell size, MT/Poisson setting, or evidence of scientific approval.

## 5. Conformance coverage and acceptance boundary

The Skill-level test suite is deliberately synthetic and in-memory. It covers:

- two element symbols and multiple ASE geometry families;
- an EvidenceRef-backed explicit shape constraint and an unconstrained unselected candidate pool;
- exact-count/composition checks, candidate-set serialization/read-back, stable SHA-256 and validator rejection after tampering;
- multi-element composition preservation with pending alloy ordering;
- unsupported element/shape and missing/ambiguous formula inputs;
- missing lattice phase/prototype context, ambiguous source candidates, and an empty offline cache with `network_accessed=false`;
- missing operation descriptor, conflicting parameter inputs, descriptor pinning and operation-default provenance;
- competing source-backed ModelRecipe parameter claims remaining a DecisionRecord proposal rather than an automatic selection.

The tests do not create a production structure or Artifact, and do not approve, freeze, calculate, submit jobs, or run DFT. CI uploads a synthetic conformance report as a workflow artifact.

## 6. Known limits

1. The current geometry candidate route is unary. A multi-element composition is parsed and retained but stays `ALLOY_ORDERING_UNRESOLVED` until a registered provider and complete site-ordering evidence exist.
2. The direct lattice resolver preserves non-cubic `a,b,c,alpha,beta,gamma` metrics. The current finite-cluster planning adapter asks for a single cubic scalar for its registered constructor route; a non-cubic reference must remain pending/rejected for that route, never be averaged or collapsed.
3. `wulff_construction` needs explicit source-backed surface families, surface energies, lattice structure, rounding, and lattice reference. None is supplied by this Skill.
4. A unary isolated cluster candidate is not a supported catalyst. Complete support/fragment assembly, coordination topology, placement and review remain outside this Skill.
5. The four implementation PRs (#117, #118, #120, #124) and Skill PR #162 remain Draft/open. This integration PR is a separate reconciliation snapshot; it does not close or rewrite any source PR.
