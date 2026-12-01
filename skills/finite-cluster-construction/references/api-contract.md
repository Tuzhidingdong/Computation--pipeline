# Finite-Cluster Construction Skill — API and ownership contract

**Skill:** `finite-cluster-construction`  
**Skill version:** `1.0.0`  
**Inspection date:** 2026-12-01  
**Integration base:** `feat/finite-cluster-modelrecipe-integration-20261130` at `a30102de4d283ffddfa1e97c139a19ba31a4a540`

## 1. Exact dependency snapshot

The upstream implementation PRs are still Draft at the time of packaging. This Skill is therefore stacked on the exact integrated #112 snapshot, not on `main`.

| Workstream | PR | Observed head SHA | Public contract consumed |
|---|---:|---|---|
| Composition parsing and ASE geometry candidates | [#117](https://github.com/Tuzhidingdong/Computation--pipeline/pull/117) for Issue #109 | `81cdfb2ab5be8dd9819dd841bd007ce2dffcd10f` | `parse_source_formula_claim`, `enumerate_ase_cluster_candidates`, `validate_finite_cluster_candidate_set`, `build_planning_handoff` |
| Provenance-backed lattice resolver | [#118](https://github.com/Tuzhidingdong/Computation--pipeline/pull/118) for Issue #110 | `49860eafad310987d250debd3b76df6a6bb5c910` | `LatticeReferenceRequest`, `resolve_lattice_reference`, `validate_lattice_reference_result` |
| Versioned operation policy | [#120](https://github.com/Tuzhidingdong/Computation--pipeline/pull/120) for Issue #111 | `0d48a16a32a8ca2540f7e35d81ec3112db0d876e` | `load_operation_descriptor`, `operation_descriptor_ref`, `materialize_operation_parameters`, `validate_operation_descriptor_provenance` |
| ModelRecipe 1.1 integration | [#124](https://github.com/Tuzhidingdong/Computation--pipeline/pull/124) for Issue #112 | `a30102de4d283ffddfa1e97c139a19ba31a4a540` | `build_finite_cluster_planning_context`, `plan_model_recipe_from_context`, `build_finite_cluster_steps`, `prepare_manifest_model_planning` |

**Important integration boundary:** the #112 branch contains an integrated/rebased snapshot, not byte-identical copies of every standalone upstream PR head. At inspection, the relevant file blobs differed:

| File | Standalone PR branch blob | #112 integration-base blob |
|---|---|---|
| `finite_cluster_candidates.py` (#109 / PR #117) | `03c1c639df97cd1ea530f5166e00fc5d876ecbaf` | `5fd8fce0a932873601d81a54960add48426161a6` |
| `structure_sources/lattice_reference.py` (#110 / PR #118) | `7d7e82edf6d2a48659f81aa2ff5cd0416b37c652` | `5aac263257b50582f575a3f2267a509f404048df` |
| `structure/operation_policy.py` (#111 / PR #120) | `271aa6dc0f13f213390bf1d6e4a95e11beb126b9` | `1c9eab5c85f9af815ff4f46c37b1c8bc37e92b6c` |
| `operation_descriptors/finite_cluster_construct_cluster.v1.0.0.json` (#111 / PR #120) | `8b4a0a99d149267b8e2dcafc8cd2571992f96657` | `8b4a0a99d149267b8e2dcafc8cd2571992f96657` |

Consequently, the Skill tests and invocation contract target the code actually present at #112 head `a30102d...`. They do not assert that the standalone PR heads have already been merged or are interchangeable. Before the dependency stack is merged, maintainers must reconcile those file revisions and rerun this Skill's conformance workflow against the resulting integration head.

## 2. API and schema pins

| Layer | API/schema/version observed at #112 base |
|---|---|
| Source composition claim | `source_composition_claim/1.0.0` |
| Candidate set | `finite_cluster_candidate_set/1.0.0` |
| Lattice resolver | `LATTICE_RESOLVER_VERSION = 1.0.0` |
| Lattice result | `LatticeReferenceResult/1.0.0` |
| Operation descriptor schema | `1.0.0` |
| FINITE_CLUSTER Builder descriptor | `pipeline.structure.finite_cluster_construction`, version `1.0.0` |
| ModelRecipe DAG | `MODEL_RECIPE_DAG_VERSION = 1.1.0` |
| ModelRecipe | `1.1.0`; preserve existing `1.0.0` compatibility |

The focused integration dependency file on the base branch is `requirements-finite-cluster-modelrecipe.txt`: ASE `3.30.0`, pymatgen `>=2024.1`, jsonschema `>=4.18`, and pytest `>=8.0`. The Skill adds no runtime dependency and no algorithm implementation.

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
    descriptor_version="1.0.0",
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
5. All four dependency PRs are Draft. Their APIs and integrated branch contents remain subject to review and reconciliation.
