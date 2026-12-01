# Structure provider and independent validator integration — Issue #169

## Integration baseline

- Parent PR: #167 / Issue #166, branch `feat/owner-intake-finite-cluster-bridge-20261201`
- Frozen base: `b06621fda3ba43f0ea53b0e09435988fb1efbab8`
- Delivery branch: `integration/structure-providers-validators-20261201`
- Target: `feat/owner-intake-finite-cluster-bridge-20261201`
- Existing provider sources: PR #84 (`e39e746d2c4d6eabc89408fdb88e97a19c521bff`) and PR #86 (`8785b0ff0a8c18052b25c0075ea26a6f2caf5572`)
- Independent validator source: PR #115 (`b712451837929fc4ba1f88717fd5a9b140bb4540`)

## Reconciliation result

The frozen base already contains the #84 explicit `COORDINATION_COMPLEX` STK Builder, the #86 source-backed fragment assembly / rigid-body placement / constrained-search providers, their package exports, the existing single `ModelPluginRegistry` dispatch, and their real-library synthetic tests. These provider implementations were retained unchanged; no duplicate registry, recipe system, or provider implementation was copied over the newer Owner Intake / FINITE_CLUSTER baseline.

This change ports the independent validator implementation into that same line and wires these operations through `ModelPluginRegistry`:

- `validate_source_structure_provenance`
- `validate_fragment_atom_provenance`
- `validate_coordination_topology`
- `validate_candidate_geometry`
- `validate_candidate_topology`
- `validate_geometry_report_lineage`
- `validate_topology_report_lineage`

The validators reopen source bytes, independently parse source atom identities / bond graphs, reopen the Builder structure and topology sidecar, recompute hashes, compare atom maps and declared coordination edges, and emit `StructureValidationReport/1.0.0`. The Builder's own validation flags are treated as claims, not independent truth.

The fragment-first operation descriptors now mark only the five validator contracts that are actually registered and covered as `validator_status=VERIFIED`. Provider `integration_status` and `execution_status` remain `PLANNABLE_ONLY`; `evaluate_physical_energy` remains unavailable and its receipt validator remains unregistered. Validator registration does not authorize production structure generation or energy ranking.

## Cross-component acceptance

The focused acceptance test constructs a synthetic explicit coordination recipe with source atom IDs, declared donor/metal edges, and supplied placement anchors. It derives source-backed FragmentRecords from those explicit BuildingBlocks, calls the existing STK Builder through the Registry, then independently reopens the emitted extxyz and topology sidecar. It deliberately changes the Builder's self-reported validation status to `FAIL` and still requires the independent topology validator to return `PASS` based on source bytes, candidate mapping, sidecar, and recomputed output SHA-256. A geometry policy is supplied explicitly; no universal cutoffs are invented.

Other tests cover source-byte tampering, wrong source SHA, atom loss / duplication / reordering, changed bond order, missing donor / topology evidence, finite-coordinate checks, explicit periodic minimum-image geometry policy, and report-lineage tampering. The checked-in 1XP0 SDF is a parser identity regression fixture; the cross-component Builder case itself uses synthetic inputs only.

## Dependencies and limits

Acceptance pins Python 3.11, STK 2026.10.25.0 (wheel SHA-256 `a7eb6c42debb72d21e3889dc8a8a759e6ff76c6b47ff67d9504e1fa2b8ab1201`), ASE 3.30.0, and RDKit 2026.9.3. The workflow runs the validators, Builder, fragment-search, ModelRecipe planner, DAG-contract, candidate, and structure-generation adapter regressions.

No Artifact is registered or approved; no ProjectLifecycle or construction-step DAG code is changed; no real CORR structure is generated; no real Calculator, CP2K, DFT, HPC, or Slurm job is run. The Artifact reader in the validator tests remains a typed synthetic seam, not proof of live Data_analysis Artifact custody. Missing or unresolved source graph / topology remains BLOCKED or UNRESOLVED.
