# ModelRecipe Operation DAG Planner 1.1.0

## Purpose and compatibility

This change upgrades the existing `ModelRecipe` contract and the existing `ModelPluginRegistry` route. It does not add a second recipe, registry, workflow engine, or artifact store.

- Existing `ModelRecipe` `schema_version=1.0.0` remains readable and keeps its original single-step semantics.
- Coordination-complex recipes use `schema_version=1.1.0` and the existing `construction_steps` field.
- `pipeline_contracts.scientific_planning.model_recipe_dag` adds deterministic topological ordering, cross-step type/format/schema checks, Artifact SHA binding, EvidenceRef/DecisionRecord/parameter provenance checks, and execution-state invariants.
- `ModelPluginRegistry.operation_descriptors()` exposes declarations from the existing structure plugin route. The Planner resolves each step to exactly one registered capability/operation identity and version.

## Planned fragment-first workflow

The Planner composes one DAG from the registered operation descriptors. It uses a source Artifact when the Manifest already supplies one; only when no Artifact is supplied does it include the source-discovery stage.

1. Discover standard-structure candidates from source evidence and source-backed element filters (when no source Artifact is supplied).
2. Resolve/read back source Artifacts, pinning object ID and SHA-256.
3. Extract fragments while declaring source atom IDs, fragment atom IDs, source-to-fragment atom maps, anchor/donor IDs, and fragment connectivity provenance.
4. Assemble fragment topology while declaring preserved internal edges, approved coordination edges, atom maps, and transform IDs.
5. Fan out to deterministic multi-start placements and independent invariant auditing.
6. Join those branches at constrained global exploration, then run local geometry optimization.
7. Validate geometry and topology independently.
8. Cluster topology-consistent candidates and package candidates for the existing Review/Approval lifecycle.

The graph uses typed input and output bindings. Every step carries a capability/operation/provider reference, input contract, output role and format, validator reference, parameter source, limits, execution policy, execution status, and output provenance requirements. The graph validator rejects cycles, dangling or ambiguous references, non-topological order, mismatched types/formats/schema versions, wrong Artifact SHA-256, unapproved decisions, and parameter values whose hashes do not match their declared source.

## Scientific decisions and fail-closed behavior

The Planner gathers evidence-backed values for the metal-site/core assignment, ligand identity, protonation, denticity, donor atoms, bridging/terminal mode, oxidation state, geometry, method fingerprint, charge, and multiplicity. Conflicting source-backed values create DecisionRecords. A pending DecisionRecord blocks all affected stages; it is not resolved by selecting the first option.

A composition is accepted as an element-to-positive-integer atom inventory. A topology is accepted only when source evidence provides explicit graph vertices/atoms and edges. Formula prose is not silently converted into atom counts, and Cartesian coordinates are not used as a substitute for a missing coordination graph.

The repository policy `pipeline.structure_workflow_invariants/1.0.0` names the lineage and safety invariants for fragments, placements, search, optimization, validation, clustering, and approval. It is a workflow policy, not a scientific decision or a calculator-validation certificate.

## Current capability status on the requested integration baseline

The baseline does not contain integrated, scope-verified providers for the generic coordination-complex operations. The existing route therefore declares the discovery, Artifact resolution, fragment extraction/assembly, multi-start, invariant audit, global search, local optimization, independent validators, clustering, and review-packaging operations as `PLANNABLE_ONLY`. Validator contracts are declared but explicitly marked `NOT_REGISTERED`; dependencies, license, source evidence, limits, and scope applicability remain unverified.

Physical energy evaluation is not scheduled. It can enter the DAG only when the calculator descriptor and every upstream operation are verified for the exact elements, geometry, platform, license, runtime dependencies, bounded limits, output validator, method fingerprint, charge, and multiplicity. No construction score is relabeled as physical energy.

The current structure-generation adapter does not materialize typed `STEP_OUTPUT` fan-out/fan-in bindings or per-step DAG receipts. It rejects every v1.1.0 recipe before creating an output directory or invoking a provider. Accordingly, the Planner returns a blocked recipe and an explicit `MODEL_RECIPE_DAG_EXECUTOR_NOT_INTEGRATED` implementation gap.

This change does **not** include or assume the separate work in Issues #79, #80, or #81, and does not consume the Draft Builder in PR #84 as an integrated adapter. No external source discovery, geometry generation, optimization, DFT, Artifact registration, or Review/Approval action is executed by the Planner.

## Validation coverage

The added synthetic tests cover v1.0.0 compatibility; deterministic DAG ordering; fan-out/fan-in; cycles and dangling dependencies; ambiguous/missing outputs; type/format mismatch; Manifest Evidence and DataAnalysis Artifact SHA binding; parameter source hashes; pending DecisionRecords; prohibited approval; operation descriptor statuses; fragment-first Planner composition; source discovery fallback; missing scientific topology; and executor refusal before provider or filesystem side effects.

All fixtures are explicitly labeled synthetic and are not scientific structures or performance results.
