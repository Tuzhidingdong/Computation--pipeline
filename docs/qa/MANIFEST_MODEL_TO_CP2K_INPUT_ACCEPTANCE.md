# Manifest to ASE Model to Local CP2K Input Acceptance

This runbook covers the two automatic handoffs added by the P0 continuation. It does not approve scientific structure choices and does not execute CP2K or submit HPC jobs.

## Fixed external API versions

- Computation--pipeline branch: agent-b/manifest-model-real-input-20261129
- Data_analysis PR #11 source: 1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11
- chem-scitoolkit reviewed runtime source: 2f5a65d62529ba1477a185dd6d13c9a233fbdf06
- Model plugin: corr_dft_v4_1.explicit_atom_graph_ase@1.0.0

The two source checkouts must be clean, detached at the exact commits, and separate from the existing Data_analysis project workspace. The Pipeline adapter imports the public `my_sci_toolkit.simulation.cp2k.CP2KInputBuilder` and `my_sci_toolkit.simulation.cp2k.validate_cp2k_input` exports; it verifies the `build_finite_system` parameter contract and the linter's `input_path` plus `base_dir` keywords. It does not fall back to a different installed checkout.

## 1. Required scientific input: a resolved, reviewed Manifest

The automatic compiler reads the active Project Run's manifest.json, its retained Project Profile and a separate approved transformation config.

Each entry in manifest.model_specifications[] must explicitly contain:

- model_id
- atoms[]: unique atom_id, element, finite Cartesian position: [x,y,z]
- bonds[]: explicit atom endpoints, kind (covalent/coordination), distance range; covalent bonds also require an explicit order
- fragments: named fragments with explicit atom ID membership
- expected: atom count, charge, multiplicity, candidate count, and the expected composition/formula required by the validator
- donor_atoms[] and build_constraints
- field_provenance entries for atoms, bonds, fragments, expected composition and donor mapping. Each entry points to existing Manifest Evidence IDs, existing Claim IDs, explicit source paragraph/table-cell locations, and must reference explicitly confirmed evidence.

No atom list, coordinates, bonds, adsorption site, donor mapping, candidate count or transformation is inferred from formulae or prose. Missing/ambiguous fields produce typed blockers and create no model candidate directory or Artifact.

## 2. Approved model-generation plugin configuration

The JSON passed to --model-generation-config is plugin/configuration input, not a pre-built model_specs bundle. Its top-level fields are:

~~~json
{
  "plugin_config": {
    "plugin_id": "corr_dft_v4_1.explicit_atom_graph_ase",
    "plugin_version": "1.0.0",
    "parent_artifact_ids": ["ART-..."],
    "format_ids": {
      "structure": "extxyz",
      "topology": "json_records",
      "metadata": "json_records",
      "validation_report": "json_records"
    },
    "pseudopotential_valence_by_model": {
      "<model_id>": {
        "<element>": 1
      }
    },
    "transformation_config": {
      "config_id": "<owner-approved-config-id>",
      "version": "<version>",
      "approved": true,
      "approved_by": "<explicit approver>",
      "candidate_transforms_by_model": {
        "<model_id>": [
          {
            "candidate_id": "<unique-candidate-id>",
            "fragment_id": "<explicit-fragment-id>",
            "origin": [0.0, 0.0, 0.0],
            "axis": [0.0, 0.0, 1.0],
            "angle_degrees": 0.0,
            "translation": [0.0, 0.0, 0.0]
          }
        ]
      },
      "random_seed_by_model": {
        "<model_id>": null
      }
    }
  }
}
~~~

Values above are structural examples only. Replace all placeholders with actual owner-reviewed inputs; the valence map must match the selected KIND pseudopotentials. Candidate transformations must be scientifically approved and versioned. The compiler checks all atom, fragment, transform, evidence and confirmation references before the ASE Builder runs.

The v4.1 Profile in the current repository does not itself contain a complete atom graph/geometry for every system. A missing ModelSpec is expected to remain BLOCKED until a researcher supplies and confirms it; that is not a reason to infer coordinates.

## 3. Prepare clean external API checkouts on Windows

From the Pipeline workspace:

~~~powershell
git clone https://github.com/Tuzhidingdong/Data_analysis.git ..\Data_analysis_PR11
git -C ..\Data_analysis_PR11 fetch origin 1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11
git -C ..\Data_analysis_PR11 checkout --detach 1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11
git -C ..\Data_analysis_PR11 rev-parse HEAD
git -C ..\Data_analysis_PR11 status --porcelain

git clone https://github.com/Tuzhidingdong/chem-scitoolkit.git ..\chem-scitoolkit_PR1
git -C ..\chem-scitoolkit_PR1 fetch origin 2f5a65d62529ba1477a185dd6d13c9a233fbdf06
git -C ..\chem-scitoolkit_PR1 checkout --detach 2f5a65d62529ba1477a185dd6d13c9a233fbdf06
git -C ..\chem-scitoolkit_PR1 rev-parse HEAD
git -C ..\chem-scitoolkit_PR1 status --porcelain
~~~

Both HEAD values must exactly match the pins above and both git status --porcelain results must be empty.

The Pipeline environment needs its existing test/runtime dependencies plus ASE, Pillow and jsonschema. The existing Data_analysis project workspace is not either source checkout; it must be the already-owned workspace containing the original source Artifacts and registry rows referenced by the Manifest.

## 4. Generate model candidates from the confirmed Manifest

Use the actual Project Run ID, existing WorkflowStore and existing Data_analysis workspace:

~~~powershell
python -m pipeline_contracts.cli project generate-models <PROJECT_RUN_ID> --state-db .pipeline\workflow.sqlite --output-root runs --project-profile runs\<PROJECT_RUN_ID>\source\project_profile.json --model-generation-config .pipeline\model-generation-plugin.local.json --integration-factory pipeline_contracts.integrations.data_analysis:build_data_analysis_integration --data-analysis-source-root ..\Data_analysis_PR11 --data-analysis-project-root <EXISTING_DATA_ANALYSIS_PROJECT>
~~~

Expected success state is AWAITING_APPROVAL, with:

- new extxyz structure files retaining the unique atom IDs;
- topology and candidate metadata containing field-level source evidence/config provenance;
- candidate structure/topology/metadata/validation Artifacts staged below Data_analysis data/derived/pipeline_model_candidates/<run>/<candidate>/;
- each derived Artifact listing its original registered source Artifact parents;
- a complete PNG geometry review package generated from the saved extxyz/topology (geometry thumbnail only; not scientific interpretation).

Inspect the generated structure and review package yourself. Approval remains a separate explicit action:

~~~powershell
python -m pipeline_contracts.cli project approve <PROJECT_RUN_ID> --state-db .pipeline\workflow.sqlite --output-root runs --candidate-id <REVIEWED_CANDIDATE_ID> --approver <APPROVER_ID> --approve
~~~

Do not approve from a passing structural test alone.

## 5. Freeze the approved CalculationPlan

Prepare a complete, owner-approved CalculationPlan JSON using the existing schema and project values. It must include:

- the approved structure reference (the Pipeline binds the approved Artifact ID/SHA at freeze time);
- all six cell parameters;
- XC, basis and pseudopotential file names;
- explicit KIND-to-element/basis/potential entries;
- charge, multiplicity, UKS, cutoff, relative cutoff, Poisson solver and cell/Poisson periodicity;
- SCF method, epsilon and iteration limit;
- one initial cp2k.geo_opt calculation with CP2K version and declared output names;
- execution/resource references and required quality gate.

Freeze the Plan before preparing the input:

~~~powershell
python -m pipeline_contracts.cli project freeze-plan <PROJECT_RUN_ID> .pipeline\calculation_plan.local.json --state-db .pipeline\workflow.sqlite --output-root runs
~~~

The CLI validates/binds the Plan to the explicit approved structure and persists its canonical Plan ID/SHA plus the exact on-disk file SHA. It creates no Workflow Run.

## 6. Prepare and register the local CP2K input deck

~~~powershell
python -m pipeline_contracts.cli project prepare-inputs <PROJECT_RUN_ID> --state-db .pipeline\workflow.sqlite --output-root runs --integration-factory pipeline_contracts.integrations.data_analysis:build_data_analysis_integration --data-analysis-source-root ..\Data_analysis_PR11 --chem-scitoolkit-source-root ..\chem-scitoolkit_PR1
~~~

The candidate approval record already binds the Data_analysis project root. The command:

1. re-verifies the approval record, candidate structure bytes, Artifact ID and SHA;
2. resolves that Artifact through Data_analysis resolve_artifact_path;
3. reads the extxyz and its atom_id array with ASE;
4. maps each atom ID to the exact CP2K KIND definition (ambiguous multi-KIND-per-element mapping requires explicit kind_labels_by_atom_id);
5. calls the pinned CST PR #1 CP2KInputBuilder.build_finite_system() with the frozen CalculationPlan values;
6. invokes CST's validate_cp2k_input(input_path=..., base_dir=...) parser/linter;
7. stages and registers the .inp below Data_analysis data/derived/pipeline_cp2k_inputs/<run>/, with the approved structure Artifact ID as its sole parent;
8. resolves the new input Artifact and verifies exact SHA-256 equality.

Inspect:

- runs/<PROJECT_RUN_ID>/derived/cp2k_inputs/relax.inp
- runs/<PROJECT_RUN_ID>/cp2k_input_preparation.json
- Data_analysis registry/artifacts/<input-artifact-id>.json
- Data_analysis data/derived/pipeline_cp2k_inputs/<run>/relax.inp

The report must show PREPARED_AND_REGISTERED, exact structure and input IDs/hashes, CST commit/version, complete builder parameters, parser/linter result, execution_status=NOT_STARTED, and workflow_run_created=false.

## 7. Explicit exclusions

This command only creates and registers the local CP2K input. It does not run a CP2K executable, create a Workflow Run, connect to HPC, create SSH/SCP sessions, or submit/monitor Slurm. Remote CP2K 2025 module and exact basis/potential-file availability checks, scheduler-script preparation and submission remain owned by the existing UCAS_HPC / BeiLong_HPC Skills.

A successful synthetic test using fake Data_analysis or CST objects is fixture-only and is not a real external API acceptance. Keep those results distinct from this Windows runbook's real pinned-checkout acceptance.
