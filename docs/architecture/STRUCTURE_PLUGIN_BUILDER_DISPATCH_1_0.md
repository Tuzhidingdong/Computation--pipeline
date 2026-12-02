# Structure Plugin Builder Dispatch 1.0

## Purpose and dependency order

This interface connects the source-neutral ModelRecipe Planner/executor to the versioned
`StructurePluginRegistry`. It consumes the public registry from Issue #250 and the
Planner/executor contracts from Issue #247; it does not create another plugin catalogue
or another Artifact custody implementation.

This branch is stacked on the common Issue #243 integration base
`fix/issue243-windows-lifecycle-platform-20261202`. Its integration commit has two parents:
the exact Issue #253 Planner/executor commit
`e1a92c297075c28f1dd98e88108decdcc913910b` and the exact Issue #250 Structure registry
commit `bada050070377aeeb9120ae3a546089bf3cfc69e`. Neither source branch is modified.
Merge order is therefore: Issue #243 base → #253 Planner/executor + #250 registry
(declared as the two parents) → this #255 integration.

## Planning API

A caller may explicitly inject the trusted registry for tests or alternate installed
catalogues. Production calls may use the packaged `STRUCTURE_PLUGIN_REGISTRY` default.

```python
from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
from pipeline_contracts.scientific_planning.model_recipe_planner import (
    plan_model_recipe_from_context,
)

planned = plan_model_recipe_from_context(
    planning_input,                 # Manifest-derived claims + same-Run EvidenceRefs
    target_id="target-synthetic-01",
    structure_plugin_registry=STRUCTURE_PLUGIN_REGISTRY,
)
if planned["status"] != "READY":
    # Inspect evidence_gaps / implementation_gaps; do not invent defaults.
    raise RuntimeError(planned["status"])

recipe = planned["model_recipe"]
step = recipe["construction_steps"][0]
assert step["builder_capability_ref"]["schema_version"] == (
    "structure_builder_capability_ref/1.0.0"
)
```

The Planner first checks model type, exact element-count composition, geometry, platform,
and each candidate Builder's own JSON Schema. It selects exactly one compatible descriptor.
Required and conditional parameters come from that schema; the Planner does not fill absent
scientific values with global Cu/Sn, atom-count, shape, or distance defaults. No compatible
scope is an implementation/capability blocker. Missing source-backed values are evidence
gaps. Multiple compatible descriptors are an ambiguity blocker.

The ModelRecipe step pins the plugin ID, capability ID/version, implementation version,
implementation file SHA-256, and canonical parameter-schema SHA-256. A stale or modified pin
is rejected before a Builder is imported or invoked.

## Execution API and #256 boundary

```python
from pipeline_contracts.scientific_planning.structure_generation_adapter import (
    execute_model_recipe,
)
from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY

def register_with_issue_256(immutable_structure, validation_report, run_binding):
    # Call the public #256 DataAnalysisArtifact registration contract here.
    # It must atomically preserve the exact bytes, project_run_id and target_id,
    # and return the canonical DataAnalysisArtifact ObjectRef.
    return issue_256_register_structure(
        immutable_structure,
        validation_report,
        run_binding,
    )

result = execute_model_recipe(
    recipe,
    output_dir="run-output/structure",
    structure_plugin_registry=STRUCTURE_PLUGIN_REGISTRY,
    structure_artifact_registrar=register_with_issue_256,
)
```

The callback receives an immutable Structure handoff, the independent validation report,
and the exact `project_id` / `project_run_id` / `target_id` binding. #255 checks that the
callback returns a canonical DataAnalysisArtifact ObjectRef for the exact output SHA and,
when the returned reference carries Run/target fields, that they match the supplied binding.
#255 does not write custody files, register Artifacts, or manufacture ObjectRefs. With no
callback, the receipt explicitly says registration is deferred to #256.

## Trusted invocation and validation

Only entrypoints inside
`pipeline_contracts.model_plugins.structure.*` are eligible. A Manifest cannot provide
a Python module, import path, function name, or fallback. The runtime re-resolves the
descriptor and compares every pinned identity/digest immediately before dispatch.

A Builder is given a Pipeline-assigned output path and may not overwrite existing files
or write outside its step directory. The runtime independently hashes the exact written
bytes, checks the Builder-declared SHA, checks the declared output format, reads the file
back through ASE, requires exactly one structure frame, finite coordinates/cell, and
the exact element-count composition. This read-back report is created by the Pipeline;
a Builder's self-reported validation status is not treated as an independent PASS.
When a typed v1.1 DAG is used, the existing DAG output contract and public independent
Validator must also PASS before the #256 registrar callback is invoked.

The existing user-supplied structure branch remains an importer/read-back path. It does
not create a Builder capability reference and has zero Builder invocations; an existing
SHA-pinned Artifact is never regenerated or overwritten.

## Synthetic end-to-end record

The regression fixture `synthetic_mixed_pair.v1.json` declares a second, non-CORR Builder
for model type `SYNTHETIC_MIXED_CLUSTER`, composition `{"Ni": 1, "Co": 1}`, and geometry
`synthetic_pair`. Its parameter schema requires an explicit bond distance. The test passes
Manifest-derived source claims into the Planner and executes the resulting Recipe through
the same public `execute_model_recipe` entrypoint used by other ModelRecipes.

The Recipe contains (omitting only its unrelated common envelope):

```json
{
  "plugin_id": "synthetic_mixed_pair_builder",
  "plugin_version": "1.0.0",
  "model_type": "SYNTHETIC_MIXED_CLUSTER",
  "composition": {"Ni": 1, "Co": 1},
  "construction_steps": [{
    "step_id": "construct-model-001",
    "operation_id": "invoke_registered_structure_builder",
    "parameters": {
      "geometry_type": "synthetic_pair",
      "bond_distance_angstrom": 2.1
    },
    "builder_capability_ref": {
      "schema_version": "structure_builder_capability_ref/1.0.0",
      "plugin_id": "synthetic_mixed_pair_builder",
      "capability_id": "structure.builder.synthetic_mixed_pair",
      "capability_version": "1.0.0",
      "implementation_version": "sha256:<implementation digest>",
      "implementation_sha256": "<64-hex implementation digest>",
      "parameter_schema_sha256": "<64-hex schema digest>"
    }
  }]
}
```

The execution receipt/candidate record contains the exact runtime-computed file SHA and
size, `format_id="extxyz"`, `atom_count=2`, composition `{"Co": 1, "Ni": 1}`,
`builder_id="synthetic_mixed_pair_builder"`, capability/version/implementation digest,
and an independent read-back report with
`validator_id="structure_builder_runtime.ase_readback"`, `status="PASS"`,
`coordinates_finite=true`, and `cell_finite=true`. When the #256 test registrar is
supplied, the returned `data_analysis_artifact_ref` is attached to that same candidate;
without it, registration remains explicitly deferred.

The automated tests also cover the real Cu13 descriptor's exact supported scope:
Cu13 + icosahedron resolves to the existing Cu13 plugin; Cu12Ni1 or another geometry
does not. This does not broaden or replace that plugin's dedicated Cu13 workflow.

## State and execution boundary

Successful generation yields an unapproved structure candidate for review. A read-back
PASS is technical validation only; it is not scientific approval, Owner authorization,
Freeze, or permission to launch a calculator. This task does not submit DFT, CP2K, HPC,
molecular dynamics, or other electronic-structure jobs.


## Finite-cluster specialization boundary

The production Cu13 capability is invoked in a dedicated runtime regression with its complete
strict contract: a validated Cu13/icosahedron CandidateSet, one explicit candidate ID,
same-Run Manifest/Inventory/Selection binding, and evidence-backed distance parameters.
This demonstrates that the real registry entrypoint can execute through the shared pinned
runtime without broadening its scope.

The Planner's pre-existing FINITE_CLUSTER workflow still owns candidate enumeration,
Resolver selection, proposed decisions, and the parameter-candidate sidecar. #255 does not
replace that multi-stage workflow with the generic one-step route. In particular, it must not
invent the Project Inventory/Selection identifiers or collapse a pending decision into an
approved candidate merely to call the Cu13 plugin. Once the existing workflow supplies the
exact validated Cu13 Builder contract, it can be dispatched through this shared runtime;
until then the established finite-cluster path remains unchanged.
