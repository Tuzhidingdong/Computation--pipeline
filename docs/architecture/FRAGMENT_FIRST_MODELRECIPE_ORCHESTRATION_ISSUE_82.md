# Fragment-first ModelRecipe construction-step orchestration — Issue #82

**Status:** additive runtime contract and synthetic acceptance; live provider execution remains blocked pending reviewed registry/provider integration.  
**Base:** PR #37 exact integration baseline 8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c.  
**Scope:** execution-time orchestration inside the existing ModelRecipe construction_steps and existing ModelPluginRegistry / Data_analysis / Review lifecycle. No second Recipe, registry, Artifact store or workflow engine is introduced.

## 1. Responsibility boundary

| Lane | Owns | Does not own |
|---|---|---|
| Manifest / evidence review | Validated EvidenceRefs, source SHA, claim status and approved DecisionRecords | Builder calls |
| #85 Planner | Evidence/capability-driven operation selection, typed ModelRecipe DAG, scientific decision gates | Running operations or registering Artifacts |
| #79 source discovery | COD/source search, raw-source custody and source-backed discovery evidence | Fragment topology or target-equivalence decisions |
| #80 coordination Builder | Explicit fragment/building-block/donor/vertex/edge input contract and unapproved assembled candidate | Search policy or scientific approval |
| #81 assembly/search | Reusable fragment assembly, bounded placements, constrained ASE search and calculator adapter investigation | Project lifecycle / Artifact registration |
| **#82 orchestrator (this lane)** | Dependency order, typed step-output handoff, receipts, idempotency/retry boundaries, independent-validator gate and lifecycle handoff | Scientific choice, provider algorithms, calculator approval, Data_analysis custody, scientific approval |

The runtime calls providers only through the existing ModelPluginRegistry facade. operation_descriptors() is an optional registry extension point. When it is absent, execution returns MODEL_RECIPE_DAG_EXECUTOR_NOT_INTEGRATED before creating an output directory. The code does not import sibling PR branches or load provider internals.

## 2. Operation DAG and dependency map

The standard fragment-first graph is a dependency graph, not an imperative script. The Planner supplies exact step IDs, declared dependencies, typed bindings, provider identities, parameter sources, output roles, validator IDs and limits.

~~~mermaid
flowchart TD
  A[Manifest EvidenceRefs and approved decisions] --> B[Discover / resolve source structures]
  B --> C[Extract source-backed fragments]
  C --> D[Assemble explicit topology]
  D --> E[Generate bounded multi-start placements]
  D --> F[Audit declared invariants]
  E --> G[Constrained global exploration]
  F --> G
  G --> H[Local geometry optimization]
  H --> I[Independent geometry validation]
  H --> J[Independent topology validation]
  I --> K[Topology-aware clustering]
  J --> K
  H --> K
  K --> L[Unapproved review candidate package]
  L --> M[Existing Review → explicit Approval → Freeze]
~~~

| Stage | Operation role | Required input/output handoff | Key invariant |
|---|---|---|---|
| 0 | Plan/readiness | Existing Manifest claims, validated EvidenceRefs, approved DecisionRecords | No guessed atom graph, protonation, charge/spin, topology or coordinates |
| 1 | Discover/resolve | Source references → SHA-pinned source structure records | Original source bytes and source SHA remain retrievable |
| 2 | Extract fragments | Source structures → FragmentRecords | Source-site IDs, atom maps, graph status, donor/anchor IDs and extraction provenance are retained |
| 3 | Assemble | FragmentRecords → unrelaxed seed + topology sidecar | Explicit BuildingBlocks, vertices/edges, donor mappings and transforms |
| 4a | Multi-start | Assembled seed → bounded placement ensemble | Only declared degrees of freedom vary; seed and transforms are recorded |
| 4b | Invariant audit | Assembled seed → invariant contract | Internal graph and intended coordination edges are explicit |
| 5 | Global search | Placements + invariant contract → explored candidates | Calculator must be in-domain, support forces and pass representative reference comparison |
| 6 | Local optimization | Explored candidates → optimized candidates | Constraints and calculator provenance survive |
| 7a/7b | Independent validation | Optimized candidates → geometry and topology reports | Builder success is not validator success |
| 8 | Cluster | Candidates + both validation branches → candidate clusters | Topology-aware identity precedes geometry/RMSD; distinct isomers remain distinct |
| 9 | Package | Clusters → review package | Candidate remains unapproved |
| 10 | Lifecycle | Existing review package → existing Review/Approval/Freeze | Only the existing human approval path may approve/freeze |

Execution order is deterministic: Kahn topological sorting with lexical step_id tie-breaking. Fan-out and fan-in are explicit through depends_on and STEP_OUTPUT bindings; no implicit sequential adjacency is used.

## 3. Typed step handoff contract

Each step is addressed by a unique stable step_id and carries:

- operation_id plus exact capability_ref (capability_id/version, operation_id/version, provider_id);
- depends_on and named input_bindings;
- output_bindings with artifact_role, data_type, format_id, schema_version, independent validator_operation_id, candidate state and required provenance;
- parameters plus parameter_sources;
- explicit bounded limits and an execution_policy controlling allowed retries.

An input binding has one of three source kinds:

| Source kind | Resolution rule |
|---|---|
| MANIFEST_EVIDENCE | Existing Manifest/evidence layer must supply a verified record and SHA-256 |
| DATA_ANALYSIS_ARTIFACT | Existing Data_analysis custody layer must resolve Artifact ID and verify immutable bytes/SHA |
| STEP_OUTPUT | Must refer to a declared dependency's declared output (step_id.output_name); the output file is read back and its SHA rechecked before consumption |

The orchestrator does not resolve or register Data_analysis Artifacts itself. The caller passes only already-resolved/verified external inputs. Each output must match its declared type/format/schema, remain within the attempt directory, be a readable file, carry required provenance and pass the independent validator declared by the output contract.

For fragment outputs, provenance checks reject missing/duplicate source IDs, missing/duplicate fragment IDs, incomplete source-to-fragment maps, atom loss/duplication and missing donor IDs. The provider cannot overwrite runtime-owned lineage fields: recipe SHA, operation/provider identity, input SHAs, parameter SHA and source EvidenceRefs.

## 4. Receipts, retries and idempotency

Every successful, blocked or failed operation attempt receives an immutable JSON receipt at:

~~~text
<output_dir>/receipts/<step_id>/<idempotency_key>/attempt-NNN.json
~~~

The idempotency key is the SHA-256 of the sealed recipe digest, step contract, upstream output/artifact/evidence identities and SHAs, and parameter digest. Each receipt records stable receipt ID, recipe/step/operation/provider identity and versions, input refs/SHAs, parameter SHA and sources, output IDs/SHAs, independent validation reports, attempt count, terminal state, error code and explicit scientific_approval=false / artifact_registration=NOT_PERFORMED boundaries.

A successful re-entry reuses a prior receipt only after every referenced output is re-read and its SHA-256 matches. A missing or changed output is STALE_STEP_OUTPUT_SHA; it is never silently regenerated from stale cache. Failed work is not retried merely because the caller re-enters. The caller must explicitly name the step in retry_failed_steps, the previous error must be declared retryable by that step, and the next attempt must be within max_attempts. Every retry uses a new immutable attempt directory and receipt.

## 5. State and failure model

| Failure code | Meaning | Downstream behavior |
|---|---|---|
| SOURCE_NOT_FOUND | No verified source reference / no source match | Block affected route; never fabricate a source |
| SOURCE_TRUNCATED | Source bytes or response are incomplete / SHA does not match | Block affected route; preserve diagnostic |
| NETWORK_BLOCKED | Source service cannot be reached after bounded retry | Block affected route; do not relabel as no match |
| FRAGMENT_GRAPH_UNRESOLVED | Atom map, graph, donor or anchor identity is missing/ambiguous | Stop before assembly |
| ASSEMBLY_INPUT_INCOMPLETE | Explicit assembly BuildingBlocks/mappings/placement inputs are incomplete | Stop before provider invocation |
| TOPOLOGY_UNSUPPORTED | No registered provider supports the declared topology | Stop; report tool/capability blocker |
| PLACEMENT_COLLISION | Declared placement violates collision/overlap constraints | Reject placement; do not remove topology constraints |
| CALCULATOR_UNAVAILABLE | No verified applicable calculator is registered | Stop before search/optimization |
| CALCULATOR_OUT_OF_DOMAIN | Calculator lacks force support, scope evidence or reference comparison | Stop before search/optimization |
| SEARCH_BUDGET_EXHAUSTED | Explicit candidate/iteration budget is exhausted | Preserve diagnostics; no hidden budget expansion |
| CANDIDATE_VALIDATION_FAILED | Independent geometry/topology/read-back validator failed | Do not cluster/package that candidate |
| DECISION_REQUIRED | Scientific alternatives remain unresolved | Stop affected route pending an approved DecisionRecord |
| OPERATION_NOT_VERIFIED | Capability/provider/license/platform/dependency/limit/validator contract is not verified | Stop before any provider call |
| STALE_STEP_OUTPUT_SHA | Step output differs from its immutable receipt/planned SHA | Stop; never accept stale output |

A failed/blocked dependency prevents every descendant from running. An executor cannot turn an upstream BLOCKED or FAILED state into success by substituting synthetic data, an old file or a default parameter.

## 6. Provider readiness and current integration boundary

A descriptor must prove, for the exact requested model family/elements/geometry/platform:

1. registered capability, operation and provider identity/version;
2. implementation and execution status VERIFIED;
3. model/element/geometry/platform applicability VERIFIED;
4. pinned API/source evidence and verified license;
5. installed/version-pinned runtime dependencies;
6. positive explicit bounded limits for every required limit field;
7. declared input/output schemas and a registered independent validator;
8. for calculator-backed search/optimization: exact requested element coverage, declared model-family domain, explicit recipe charge and multiplicity supported by the calculator, pinned calculator scope evidence, force support, a method fingerprint and a passed representative reference comparison with its own evidence SHA.

Every descriptor limit marked required must be a positive verified value. The step must also provide a positive runtime budget for that same field, and it may not exceed the verified provider limit. A provider limit is not a hidden default and cannot silently expand the Planner's requested budget.

PLANNABLE_ONLY, unknown applicability, unverified license/dependency, or a validator that is merely named is not executable.

At the inspected PR #37 baseline, ModelPluginRegistry does not yet expose the operation-descriptor catalogue required by v1.1 step execution. This branch deliberately makes the adapter return MODEL_RECIPE_DAG_EXECUTOR_NOT_INTEGRATED rather than routing a v1.1 recipe through the legacy sequential Builder executor. The injected-runtime synthetic tests exercise typed handoff without asserting an unreviewed provider is production-ready.

At the latest inspection during this implementation, the sibling provider work remained Draft:
- #79 source discovery: PR #83 head 137aec3df32a89b969efaf91f4b8b6c49226ff53;
- #80 explicit coordination Builder: PR #84 head e39e746d2c4d6eabc89408fdb88e97a19c521bff;
- #81 fragment assembly/search: PR #86 head 8785b0ff0a8c18052b25c0075ea26a6f2caf5572;
- #85 Planner DAG proposal: PR #87 head b374928a69961936a0bca7fa2a8eb460bbb00c4f.

These branches are not imported, cherry-picked or modified here. Provider integration must use exact reviewed heads and public adapters after review; until then their operations remain blocked.

## 7. Test and acceptance boundaries

tests/scientific_planning/test_construction_step_orchestrator.py uses only synthetic fixtures and injected test runners. It covers source-backed extraction → assembly → multi-start/invariant fan-out → constrained search → local optimization → independent geometry/topology validation → clustering → unapproved package, plus missing evidence, formula-only topology, unresolved decisions, PLANNABLE_ONLY providers, donor/map loss, validator failure, calculator domain/force failures, convergence failure, stale output SHA and successful idempotent re-entry.

A separate adapter regression proves ModelRecipe v1.1 is never passed to the v1.0 sequential Builder loop when the typed registry extension is unavailable.

The following remain outside this online synthetic acceptance:
- exact PR #79–#81 reviewed-head integration and real provider execution;
- Windows/local Agent acceptance against the user's environment;
- real project Artifact resolution/registration and ProjectLifecycle acceptance;
- scientific review of fragments, topology, calculator domain and candidate quality.

No scientific model is generated or approved by this test lane. No DFT/CP2K/HPC/Slurm job is submitted.
