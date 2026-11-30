# Manifest → ModelRecipe joint interface audit

**Audit ID:** `MODELRECIPE_JOINT_INTERFACE_AUDIT_20261130`  
**Mode:** read-only source audit  
**Repository:** `Tuzhidingdong/Computation--pipeline`  
**Date:** 2026-11-30  
**Common baseline:** PR #37 head `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c`  
**Delivery branch:** `audit/modelrecipe-joint-interface-20261130`  
**Reviewed scope:** PRs #83, #84, #86, #87 and #88 at the exact heads listed below.

## 1. Executive finding

**The Manifest → planning-input → ModelRecipe 1.1.0 planning path is callable. The full production structure-generation workflow is not executable yet.**

The baseline exposes `adapt_manifest_for_scientific_planning(...)` and the #87 branch exposes `plan_model_recipe_from_context(...)`. The Planner can validate EvidenceRefs and approved DecisionRecords and produce a typed construction-step DAG.

That does not mean it can produce a production model. The #87 catalogue declares 12 core fragment-first operations, all `PLANNABLE_ONLY`; the optional energy operation is `NOT_REGISTERED / UNAVAILABLE`. The #88 executor has strong preflight and custody checks, but its branch-local Registry lacks the `operation_descriptors()` method required by the executor. Even when the #87 registry method is considered, its `invoke()` dispatch does not route the 12 declared operation IDs or their validators. Thus the plan can be emitted, but real production providers cannot be called end-to-end through this joint interface.

This audit is **not** a provider implementation, a scientific validation, or evidence that a structure was generated. No provider branch was edited; no synthetic test result is represented as production evidence.

## 2. Exact reviewed heads and ancestry

All five PRs were re-fetched before finalizing. Each is open/unmerged and has the required common baseline as its base SHA.

| PR | Issue lane | Reviewed branch | Exact reviewed HEAD | Base SHA |
|---|---|---|---|---|
| [#83](https://github.com/Tuzhidingdong/Computation--pipeline/pull/83) | #79 COD discovery | `feat/cod-discovery-query-modes-issue79-20261130` | `137aec3df32a89b969efaf91f4b8b6c49226ff53` | `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c` |
| [#84](https://github.com/Tuzhidingdong/Computation--pipeline/pull/84) | #80 coordination Builder | `feat/explicit-coordination-complex-provider-20261130` | `e39e746d2c4d6eabc89408fdb88e97a19c521bff` | `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c` |
| [#86](https://github.com/Tuzhidingdong/Computation--pipeline/pull/86) | #81 fragment assembly/search | `feat/reusable-fragment-assembly-global-search-20261130` | `8785b0ff0a8c18052b25c0075ea26a6f2caf5572` | `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c` |
| [#87](https://github.com/Tuzhidingdong/Computation--pipeline/pull/87) | #85 DAG Planner | `feat/model-recipe-operation-dag-planner-20261130` | `b374928a69961936a0bca7fa2a8eb460bbb00c4f` | `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c` |
| [#88](https://github.com/Tuzhidingdong/Computation--pipeline/pull/88) | #82 DAG executor | `feat/model-recipe-step-orchestration-issue82-20261130` | `6a68962d5a3745c874011f3a9b1214a3f37793a7` | `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c` |

The audit branch was created independently from `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c`; it does not branch from any provider PR.

## 3. Manifest → Planner interface

### 3.1 Manifest adapter

Source: [`manifest_adapter.py` at baseline](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c/pipeline_contracts/scientific_planning/manifest_adapter.py#L286-L430)

Callable public symbol:

```python
adapt_manifest_for_scientific_planning(
    manifest,
    *,
    project_id,
    project_run_id,
    manifest_sha256,
) -> dict
```

Output schema token: `manifest-planning-input/v1`.

Important behavior verified in source:

- Requires non-empty project and Project Run IDs and a 64-character Manifest SHA-256; checks the Manifest project ID when present.
- Uses the frozen source document SHA-256 and only emits an EvidenceRef when the Evidence ID, hash and explicit locator are verifiable. The emitted reference carries `evidence_id`, `source_type=document`, `source_sha256` and `locator`, with optional source URI/scope/notes.
- Conflicting duplicate evidence IDs, missing locators/hashes and missing referenced evidence are retained as unresolved records rather than converted into references.
- Routes claims using explicit field labels. Claim status/value/context are copied; a Claim is not silently upgraded to a scientific approval.
- Preserves unmapped Manifest dependencies/input-output/resources, unknown fields, unresolved parser records and profile overlay/reconciliation as unresolved data. Section headings are source context, not inferred scientific goals.

The adapter output includes the project identity, Manifest/Frozen DOCX provenance, categorized records, `evidence_refs`, `source_context` and `unresolved_or_unmapped`.

The function is a module-level callable. `pipeline_contracts.scientific_planning.__init__` exports contract helpers, not this adapter; direct module import is the verified entrypoint.

### 3.2 Planner input and DecisionRecord gate

Source: [`model_recipe_planner.py` at PR #87 HEAD](https://github.com/Tuzhidingdong/Computation--pipeline/blob/b374928a69961936a0bca7fa2a8eb460bbb00c4f/pipeline_contracts/scientific_planning/model_recipe_planner.py#L528-L600)

Callable public symbol:

```python
plan_model_recipe_from_context(
    planning_input,
    *,
    capability_routes=None,
    approved_decisions=(),
) -> dict
```

The Planner requires the exact `manifest-planning-input/v1` schema token and the project/run identity plus Manifest and frozen DOCX SHA-256 values. It validates each EvidenceRef against the shared Scientific Planning schema.

An approved selection is accepted only when its DecisionRecord validates the existing schema, has `status=APPROVED_BY_USER`, an `approval_ref` and a non-null `selected_value`; the selected value must match one of the currently supplied source-backed choices. The Manifest adapter does not issue this approval. It is passed separately to the Planner.

For `COORDINATION_COMPLEX`, the Planner queries the existing Registry operation catalogue and calls the fragment-first DAG planning helper. It returns a ModelRecipe with schema version `1.1.0`, typed `capability_ref`, dependencies, input/output bindings and parameter provenance. It also records the explicit implementation gap `MODEL_RECIPE_DAG_EXECUTOR_NOT_INTEGRATED` and keeps the route `PLANNABLE_ONLY`.

**Finding:** The two functions have compatible module-level input/output contracts for planning. They do not constitute a production Builder call path.

## 4. Operation descriptor contract

Source: [`adapters.py` at PR #87 HEAD](https://github.com/Tuzhidingdong/Computation--pipeline/blob/b374928a69961936a0bca7fa2a8eb460bbb00c4f/pipeline_contracts/model_plugins/structure/adapters.py#L20-L390)

The existing structure layer exposes `structure_operation_descriptors(model_type=None)`. For the coordination-complex route it returns 12 fragment-first operation declarations and one optional energy declaration.

The 12 core declarations share schema/capability/operation version `1.0.0`, but are explicitly marked:

- `integration_status=PLANNABLE_ONLY`
- `execution_status=PLANNABLE_ONLY`
- dependency status `NOT_VERIFIED`
- output validator status `NOT_REGISTERED`
- source evidence `NOT_PINNED`
- license `NOT_VERIFIED`
- applicability/geometry/platform `NOT_ASSESSED`
- limits `NOT_DECLARED`

The descriptors carry input names/data types, output names/data types/format IDs/schema-version tokens, validator IDs, provenance requirement names and required limit field names. **They do not carry complete input/output/provenance JSON Schemas or a complete operation-specific parameter schema.** `required_limit_fields` only lists required budget keys; it is not a full parameter schema.

The extra `evaluate_physical_energy` descriptor has provider ID `unresolved_physical_calculator`, integration status `NOT_REGISTERED`, execution status `UNAVAILABLE`, and an unregistered `validate_energy_evaluation_receipt` Validator.

### 4.1 Core operation matrix

All entries below are source declarations from PR #87, not proof of registered production providers.

| Operation ID | Provider ID | Input → output | Validator | Current state |
|---|---|---|---|---|
| `discover_standard_structure_sources` | `cod_source_discovery` | `source_evidence_ref` → `artifact_reference_collection` | `validate_source_evidence` | PLANNABLE_ONLY |
| `resolve_source_artifacts` | `data_analysis_ase_source_resolver` | `registered_artifact_reference` → `structure_collection` | `validate_source_structure_provenance` | PLANNABLE_ONLY |
| `extract_source_fragments` | `molsimplify_fragment_adapter` | `structure_collection` → `fragment_collection` | `validate_fragment_atom_provenance` | PLANNABLE_ONLY |
| `assemble_fragment_topology` | `stk_fragment_topology_adapter` | `fragment_collection` → `structure_collection` | `validate_coordination_topology` | PLANNABLE_ONLY |
| `generate_multi_start_configurations` | `deterministic_multi_start_adapter` | `structure_collection` → `placement_ensemble` | `validate_initial_placement_constraints` | PLANNABLE_ONLY |
| `audit_declared_invariants` | `structure_invariant_auditor` | `structure_collection` → `invariant_contract` | `validate_invariant_contract` | PLANNABLE_ONLY |
| `run_constrained_global_exploration` | `ase_constrained_global_search` | `placement_ensemble` + `invariant_contract` → `structure_collection` | `validate_global_search_receipt` | PLANNABLE_ONLY |
| `optimize_local_geometry` | `ase_calculator_geometry_optimizer` | `structure_collection` → `structure_collection` | `validate_optimization_receipt` | PLANNABLE_ONLY |
| `validate_candidate_geometry` | `independent_geometry_validator` | `structure_collection` → `validation_report_collection` | `validate_geometry_report_lineage` | PLANNABLE_ONLY |
| `validate_candidate_topology` | `independent_topology_validator` | `structure_collection` → `validation_report_collection` | `validate_topology_report_lineage` | PLANNABLE_ONLY |
| `cluster_topology_consistent_candidates` | `topology_aware_candidate_clusterer` | validation reports → `candidate_cluster_collection` | `validate_cluster_provenance` | PLANNABLE_ONLY |
| `package_review_candidates` | `existing_review_candidate_adapter` | `candidate_cluster_collection` → `review_candidate_package_collection` | `validate_review_candidate_package` | PLANNABLE_ONLY |

The machine-readable matrix contains the exact input contract, output contract, `format_id`, `schema_version`, required provenance names, required limit fields, dependencies and reason for each operation. It also records the optional energy operation.

## 5. Callable providers found in the reviewed lanes

### PR #83 — COD discovery

Sources: [`cod_discovery.py`](https://github.com/Tuzhidingdong/Computation--pipeline/blob/137aec3df32a89b969efaf91f4b8b6c49226ff53/pipeline_contracts/scientific_planning/structure_sources/cod_discovery.py), [`cod.py`](https://github.com/Tuzhidingdong/Computation--pipeline/blob/137aec3df32a89b969efaf91f4b8b6c49226ff53/pipeline_contracts/scientific_planning/structure_sources/cod.py)

Callable symbols include `CODDiscoveryClient.search`, `search_corr_v41_discovery`, `CODClient.fetch_cif_with_receipt`, `CODClient.fetch_entry` and `fetch_cod_source_record`. The source adapter retains query/retrieval receipts, raw CIF bytes and SHA-256.

**Bridge missing:** no Registry route under `discover_standard_structure_sources`; no adapter returns the declared `outputs.source_artifact_refs` envelope; no Data_analysis Artifact registration and resolution handoff is completed.

### PR #84 — explicit STK coordination-complex Builder

Source: [`coordination_complex.py`](https://github.com/Tuzhidingdong/Computation--pipeline/blob/e39e746d2c4d6eabc89408fdb88e97a19c521bff/pipeline_contracts/model_plugins/structure/coordination_complex.py)

Callable symbols: `validate_coordination_complex_recipe`, `build_explicit_coordination_complex`. Builder/plugin output schema token is `1.0.0`; it pins STK `2026.10.25.0`. The builder requires an explicit `coordination_recipe`, source EvidenceRefs, DecisionRecords and electronic-state context. It writes an extxyz structure and topology sidecar with checksums/provenance, and explicitly does not scientifically approve or register an Artifact.

**Bridge missing:** the Planner does not automatically map its composition/topology fields into the Builder's detailed `coordination_recipe`; the output is not wrapped as the generic `assembled_seeds` output contract. The #84 branch's Registry has `route()` and `invoke()`, but no `operation_descriptors()`; the Builder is not an implementation of the descriptor operation ID by itself.

### PR #86 — fragment assembly and search algorithms

Source: [`fragment_search.py`](https://github.com/Tuzhidingdong/Computation--pipeline/blob/8785b0ff0a8c18052b25c0075ea26a6f2caf5572/pipeline_contracts/model_plugins/structure/fragment_search.py)

Callable symbols exported by the package include:

- `assemble_source_backed_fragments(recipe, output_dir)`
- `generate_rigid_body_placement_seeds(structure_source, topology, output_dir, ...)`
- `run_constrained_minima_hopping(structure_source, topology, config, output_dir, *, calculator, calculator_provenance)`

These are concrete algorithm entrypoints. The assembly recipe requires already-extracted source-backed MOL/SDF fragments with explicit atom IDs, donor/anchor identities, graph edges, positions and EvidenceRefs. Multi-start is a bounded rigid-body placement operation. MinimaHopping requires an injected calculator and calculator provenance.

**Bridge missing:** the lane does not implement the prior Artifact resolver or source-structure-to-MOL/SDF extraction stage; none of these functions is mapped into the #87 operation IDs, descriptor output envelope or separate independent Validator calls. MinimaHopping also combines search/minimization behavior rather than providing the two generic stages as separately registered contracts.

## 6. Executor consumption and integrity gates

Sources: [#88 `structure_generation_adapter.py`](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a68962d5a3745c874011f3a9b1214a3f37793a7/pipeline_contracts/scientific_planning/structure_generation_adapter.py), [#88 `construction_step_orchestrator.py`](https://github.com/Tuzhidingdong/Computation--pipeline/blob/6a68962d5a3745c874011f3a9b1214a3f37793a7/pipeline_contracts/scientific_planning/construction_step_orchestrator.py)

### 6.1 Registry handshake

The adapter's `_execute_model_recipe_dag` looks up `MODEL_PLUGIN_REGISTRY.operation_descriptors()`. If unavailable, it returns `IMPLEMENTATION_GAP` with `MODEL_RECIPE_DAG_EXECUTOR_NOT_INTEGRATED` before provider execution.

On PR #88's own branch, `plugin_registry.py` exposes only `route()` and `invoke()`; it does not define `operation_descriptors()`. PR #87 adds the descriptor query method on its own branch, but that version's `invoke()` does not dispatch the 12 fragment-first operation IDs or their Validator IDs. These are two sides of the integration mismatch; neither branch alone supplies the required combined interface.

### 6.2 Descriptor preflight

The executor resolves each step to one exact descriptor using `operation_id`, `capability_id`, `operation_version` and `provider_id`. Before invoking any provider it requires the operation integration/execution state, applicability, license, source evidence, platform, geometry, supported elements, dependencies, output validator and operational limits to be verified.

This is fail-closed behavior. Because current descriptors are PLANNABLE_ONLY and dependencies/validators/scope are unverified, the executor must block before any production provider call.

### 6.3 Typed inputs and STEP_OUTPUT

Supported source kinds are `STEP_OUTPUT`, `DATA_ANALYSIS_ARTIFACT` and `MANIFEST_EVIDENCE`.

A STEP_OUTPUT binding must reference a declared dependency and an output declared by that producer. The executor checks file containment and SHA-256 read-back. External inputs must be supplied in `external_inputs` with `verified=true`, a valid SHA-256 and (where a local path is supplied) a readable file whose bytes hash to that SHA. Data_analysis Artifact resolution / materialization is not performed by this executor; that bridge must supply the verified inputs.

The planned DAG fans out from fragment assembly to multi-start and invariant audit; those feed global search. Geometry and topology validation fan out from local optimization; clustering waits for the optimization and both validation branches. The executor currently processes topological order serially; it does not run independent branches concurrently.

### 6.4 Provider output, independent Validator, receipts and retry

Each provider must return a Mapping with an `outputs` object keyed exactly by declared output names. Every output must match data type, format ID and schema version, resolve to a file within the attempt directory, and pass SHA-256 read-back. Required provenance fields must be present; runtime-owned recipe/step/provider/input hashes cannot be overridden.

The executor then calls the named independent Validator through Registry.invoke. Only a Mapping with `status=PASS` and the exact matching `operation_id` passes. It hashes and stores the validation report with the output record.

Step receipts are immutable and include recipe SHA, step, operation/capability/provider identity, input refs, parameter hash and source refs, output hashes, validations, errors, attempt number and timestamps. Retry requires an explicit `retry_failed_steps` entry, a matching retryable error code and a declared `max_attempts`. Cached successful outputs are re-read and their SHA-256 rechecked.

The executor does **not** register output files as Data_analysis Artifacts; the summary marks `artifact_registration=NOT_PERFORMED`. The output handoff remains a separate required integration step. For JSON files the executor decodes JSON and checks an embedded schema-version token, but it does not validate against a full per-operation JSON Schema because those schemas are not present in the descriptors.

## 7. Dependency graph

```mermaid
flowchart TD
  A[Frozen DOCX + Manifest] --> B[Manifest adapter]
  B --> C[EvidenceRefs + unresolved records]
  D[Separately approved DecisionRecords] --> E[ModelRecipe Planner]
  C --> E
  E --> F[ModelRecipe 1.1.0 DAG]
  F --> G[Registry descriptor lookup]
  G --> H[Executor preflight]
  H --> I[Registry operation dispatch]
  I --> J[Provider output + SHA read-back]
  J --> K[Independent Validator]
  K --> L[Immutable step receipts]
  L --> M[Data_analysis Artifact handoff]
  M --> N[Review / Approval lifecycle]
```

The actual construction DAG is:

```mermaid
flowchart TD
  A[discover sources - optional] --> B[resolve artifacts]
  B --> C[extract fragments]
  C --> D[assemble topology]
  D --> E[multi-start]
  D --> F[audit invariants]
  E --> G[constrained global search]
  F --> G
  G --> H[local optimization]
  H --> I[geometry validation]
  H --> J[topology validation]
  I --> K[cluster candidates]
  J --> K
  H --> K
  K --> L[package review candidates]
  H -. optional, only if fully verified .-> X[physical energy]
  X -.-> K
```

If source artifacts are already supplied, source discovery is omitted and the source Artifact handoff must still resolve to SHA-verified inputs. The optional energy node is not planned under the reviewed descriptor state.

## 8. Prioritized incompatibility list

### P0 — blocks any production operation call

1. **Registry branch mismatch.** PR #88 executor requires `operation_descriptors()`; the #88 branch's Registry does not provide it. PR #87 adds that method but its `invoke()` does not dispatch fragment-first operations or Validators.
2. **Every core operation fails status preflight.** All 12 are PLANNABLE_ONLY; dependencies, applicability, license, platform, source evidence, limits and Validators are not verified. The executor should refuse them.
3. **No operation dispatch.** Descriptor IDs and Validator IDs have no corresponding Registry dispatch path. A descriptor does not make a Provider callable.
4. **Source Artifact custody bridge is absent.** COD discovery is callable but not registered as the typed discovery operation; no verified Data_analysis Artifact resolution/read-back path provides the next stage's typed input.

### P1 — blocks complete structure generation or trustworthy validation

5. **Fragment extraction provider absent.** #87 expects molSimplify source-structure extraction; #86 expects pre-extracted MOL/SDF inputs.
6. **Assembly contract mismatch.** #84 explicit Builder and #86 fragment assembler have different inputs/outputs from generic `assemble_fragment_topology`; a mapping layer is missing.
7. **Search/optimization boundary mismatch.** #86 MinimaHopping requires a separately injected calculator and combines work that the DAG models as distinct operations; adapters and receipts are missing.
8. **Independent Validators are declarations only.** Internal Builder checks are not substitutes for Registry-dispatched independent source/fragment/topology/geometry/search/optimization Validators.
9. **No calculator/energy implementation.** The energy operation is explicitly unregistered and unavailable.
10. **Incomplete parameter and data schemas.** Required limit field names and format tokens are not complete JSON schemas for inputs, outputs, provenance or parameters.
11. **No output Artifact materialization/custody bridge.** The executor verifies local files but deliberately does not register them with Data_analysis.

### P2 — stable public API polish

12. **Package-level exports.** Adapter/Planner/Executor functions remain module-level; `pipeline_contracts.scientific_planning.__init__` exports schema/contract helpers only. Direct imports work, but a single stable package-level facade is not defined.

## 9. Recommended ownership and next integration order

| Order | Owner lane | Required work |
|---|---|---|
| 1 | Integration owner for #87 + #88 | Reconcile one Registry that provides both exact descriptor catalogue and exact operation/Validator dispatch. Keep preflight fail-closed. |
| 2 | #83 + Data_analysis Artifact owner | Bind COD source discovery to the typed output, Artifact registration and verified local resolver/read-back. |
| 3 | #86 + extraction adapter owner | Implement source-structure fragment extraction with stable atom, anchor and donor maps before assembly. |
| 4 | #84 + #86 integration owner | Map approved fragment/coordination recipes to one assembly contract without inventing topology, donor IDs or positions. |
| 5 | #86 + calculator owner | Separate multi-start, global search and local optimization adapters; inject only a scope-verified calculator. |
| 6 | Validation/QA owner | Register independent Validators for each operation output and receipt. |
| 7 | Contract/schema owner | Add versioned input/output/provenance schemas, complete parameter constraints, units and compatibility policy. |
| 8 | Data_analysis Artifact owner | Materialize validated operation outputs into Artifact custody with ID/SHA and independent read-back. |

## 10. Audit boundary and final status

- No changes were made to provider implementation files or PR #83/#84/#86/#87/#88 branches.
- This delivery contains source-verified interface findings only; no production provider run, candidate structure or scientific approval is claimed.
- The exact reviewed heads are recorded in both this report and the JSON matrix.
- The delivery is a Draft PR targeting `integration/manifest-prepared-input-handoff-20261130`; do not merge as part of this audit.

**Final status:** `PLANNING_INTERFACE_CONFIRMED; PRODUCTION_EXECUTION_BLOCKED`.
