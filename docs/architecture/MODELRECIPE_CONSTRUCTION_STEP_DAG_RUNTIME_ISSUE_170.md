# ModelRecipe v1.1 construction-step DAG runtime — Issue #170

**Status:** additive runtime port stacked on the #169 validator integration. The final v1.1 adapter dispatch is owned by the downstream #171 lifecycle integration.
**Frozen starting commit:** `b06621fda3ba43f0ea53b0e09435988fb1efbab8`
**Upstream:** PR #167 (Owner Intake) → PR #174 / Issue #169 (Validator); this PR is based on `integration/structure-providers-validators-20261201`.
**Delivery branch:** `integration/modelrecipe-construction-dag-20261201`
**Source runtime:** PR #88 / Issue #82 at `6a68962d5a3745c874011f3a9b1214a3f37793a7`

## 1. Runtime responsibilities

The typed DAG executor lives in `construction_step_orchestrator.py`. It owns deterministic Kahn ordering with lexical tie-breaks, declared dependencies, explicit fan-out/fan-in, typed `STEP_OUTPUT` handoff, exact output SHA read-back, immutable per-attempt receipts, idempotency, caller-authorized bounded retries, independent-validator PASS gates, safe attempt-local output paths and resource limits.

The additive `model_recipe_dag_dispatch.py` exposes the v1.1 DAG entrypoint. It uses the existing ModelPluginRegistry provider surface and the published #115 validator callable shape. It does not add another Planner, provider registry, validator registry, Artifact store or project lifecycle.

## 2. Provider and validator contracts on the frozen baseline

### #84 / #86 providers

At the frozen `b06621f` tree, `pipeline_contracts.model_plugins.structure` exports the public callables:

- `build_explicit_coordination_complex` (#84)
- `assemble_source_backed_fragments` (#86)
- `generate_rigid_body_placement_seeds` (#86)
- `run_constrained_minima_hopping` (#86)

The existing `ModelPluginRegistry` exposes `operation_descriptors(model_type)` and `invoke(operation_id, arguments, output_dir=...)`. This lane consumes those public surfaces and does not edit `model_plugins/structure/**` or the registry.

Provider descriptors on this baseline still mark the fragment-first assembly/search, optimization and independent validation steps as `PLANNABLE_ONLY`. The runtime does not promote these declarations or treat a callable export as proof of verified scientific applicability.

### #115 validators

The immutable historical starting tree `b06621f` did not contain `pipeline_contracts/scientific_planning/structure_validators.py`. This delivery is now stacked on PR #174 / Issue #169, which supplies the seven public validator callables and their existing ModelPluginRegistry registrations:

- `validate_source_structure_provenance`
- `validate_fragment_atom_provenance`
- `validate_coordination_topology`
- `validate_candidate_geometry`
- `validate_candidate_topology`
- `validate_geometry_report_lineage`
- `validate_topology_report_lineage`

On the stacked PR #174 base, production dispatch resolves those existing callables. If a later checkout is missing any part of the public contract, it returns `IMPLEMENTATION_GAP / PUBLIC_VALIDATOR_CONTRACT_UNAVAILABLE` before creating the output directory or invoking a provider. The regression simulates that missing contract explicitly; it no longer assumes the current target branch lacks #169. It does not cherry-pick or duplicate validator code.

Provider execution also requires an explicit `outputs: {output_name: output_record}` mapping that matches the Recipe's declared output contract. The dispatcher does not infer typed outputs from arbitrary artifact lists or guessed filenames.

## 3. Calculator gate

For every descriptor requiring Calculator forces, both an explicit verified Recipe assessment and a separate caller-owned Calculator binding are mandatory. The binding contains the actual Calculator object plus:

```python
{
    "calculator": ase_calculator_instance,
    "calculator_id": "...",
    "method_fingerprint_sha256": "<canonical SHA-256 of assessment.method_fingerprint>",
    "scope_fingerprint_sha256": "<assessment.scope_evidence_sha256>",
    "reference_fingerprint_sha256": "<assessment.reference_comparison_sha256>",
}
```

The object must expose ASE force support and a callable calculation contract. Its identity, method fingerprint, scope evidence and reference comparison fingerprints must exactly match the Recipe assessment. The gate runs during preflight, before output-root creation or provider invocation. The Python object is never serialized; only the pinned identity and fingerprints enter idempotency keys and immutable receipts.

## 4. Project Run ownership and evidence lineage

Resolved Data_analysis Artifact inputs must include an Artifact ID, valid raw-byte SHA and the same `project_run_id` as the ModelRecipe. Cross-Run inputs are blocked. DAG outputs inherit the Recipe's `project_run_id`, and subsequent `STEP_OUTPUT` consumption checks that ownership again. Existing Manifest EvidenceRefs and external input SHA/type/format/schema checks remain fail-closed.

## 5. Downstream candidate validation receipt contract (#171)

For each candidate structure output, the DAG summary exposes the original #169 `validate_candidate_geometry` and `validate_candidate_topology` results unchanged in `candidate_structures[].independent_validation_reports`. Each array entry retains the persisted report object, including `validator_id`, `status`, `report_path`, `report_file_sha256`, `report_id`, `output_report_sha256`, `candidate_id`, `input_ids.source_artifact_ids`, and `output_sha256s.builder_structure` (the exact structure SHA). No Project Run ID is injected into or used to rewrite the immutable #169 report.

The adapter verifies both report digests against the persisted JSON: raw report bytes against `report_file_sha256`, and canonical report content (excluding the content-digest field itself) against `output_report_sha256`. It also requires the report's `output_sha256s.builder_structure` to match the exact structure SHA of a declared DAG dependency, then attaches reports only to a candidate output with the same `candidate_id` and structure SHA. Missing, changed, cross-candidate, or unattached reports fail closed rather than being silently dropped.

The immutable step receipt stores the original report object alongside the typed report output, so a valid cached DAG re-entry restores the same report references. The outer `validation_report_collection` output is a typed wrapper; the underlying #169 report file and its immutable digests remain untouched. The #171 ProjectLifecycle consumer may independently reopen/hash those report files and enforce the Geometry + Topology PASS pair for the exact registered candidate Artifact.

## 6. Final adapter dispatch — owned by downstream Issue #171

The existing `structure_generation_adapter.execute_model_recipe()` already detects ModelRecipe v1.1 before the v1.0 sequential preflight. The #171 lifecycle integration redirects that early branch to the public `model_recipe_dag_dispatch.execute_model_recipe_v11_dag()` entrypoint, passing caller-owned external inputs and Calculator bindings separately from the JSON ModelRecipe. This reuses the adapter's established public boundary while ensuring that the #169 Geometry/Topology report objects are preserved unchanged in `candidate_structures[].independent_validation_reports`.

The adapter hook is intentionally completed in the downstream #171 PR rather than modifying it in this DAG-only PR. There must be no silent fall-through to the v1.0 sequential Builder loop.

## 7. Acceptance and scientific boundary

Focused synthetic tests cover deterministic fan-out/fan-in, SHA-bound handoff and corrupt output, immutable receipts and idempotent re-entry, bounded explicit retry, dependency/cycle errors, provider resource limits, cross-Run Artifact rejection, missing/mismatched/force-incapable Calculator preflight, public provider exports and the public DAG entrypoint through the private test seam.

The dedicated Issue #170 workflow runs the focused suite and compile checks. The repository's existing `contract-tests.yml` pull-request workflow also covers ModelRecipe Planner/Project Model Flow regressions and the full pytest suite on the PR head.

No real energy ranking, CP2K/DFT, HPC/Slurm, Artifact registration, scientific Approval or Freeze is performed. Callable/provider presence and synthetic receipts are not scientific validation.