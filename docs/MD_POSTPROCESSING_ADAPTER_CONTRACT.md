# Existing-Artifact MD post-processing adapter contract

## Purpose and ownership

This is a narrow historical-data workflow. It starts from **already registered Data_analysis Artifact IDs** and runs an explicitly registered MD operation. It does not create a calculation plan for CP2K, submit HPC work, contact SSH/Slurm, or modify scheduler state.

Ownership remains:

- Computation--pipeline: Workflow Run/task/event records, dispatch, idempotency, report aggregation and input lineage handoff.
- Data_analysis: Artifact resolution and custody, format/read/operation registries, MD operation dispatch, derived Artifact registration, Analysis Run/provenance and Evidence Package.
- chem-scitoolkit or another approved maintained dependency: existing parsers and numerical algorithms.
- Pipeline does not implement trajectory readers, RDF/MSD/diffusion algorithms, plotting, or scientific interpretation.

## Data_analysis public API

The Pipeline adapter imports data_analysis.md_operations and the existing data_analysis.artifact_store module. No private registry JSON or Data_analysis implementation files are read.

Required callable surface:

~~~python
list_md_operations() -> Sequence[Mapping]
md_capabilities(format_id: str | None = None) -> Mapping
run_md_operation(operation_id: str, **parameters) -> Mapping
resolve_artifact_path(project_root: str | Path, artifact_id: str) -> Path
~~~

An operation descriptor returned by list_md_operations() includes:

~~~python
{
    "operation_id": "md.rdf",             # or another registered md.* ID
    "status": "implemented",              # never treat candidate/planned as implemented
    "operation_version": "1.0.0",
    "required_metadata": ["pbc", "cell", "units"]
}
~~~

required_metadata is operation-specific. Pipeline checks that these explicit metadata keys are present; Data_analysis remains responsible for semantic validation (for example, whether the stated cell/PBC is valid for the selected operation). A false value is explicit metadata, not a missing value. Dotted paths such as units.time are supported.

For each input format_id, md_capabilities(format_id=...) returns a mapping. The adapter recognizes explicit supported=False, available=False, status="unsupported" or status="unavailable" outcomes and stops before dispatch. A capability mapping may also declare required_metadata.

### Dispatcher call from Pipeline

The adapter resolves every source ID using the Data_analysis public resolver, verifies that the resolved file remains under the project root, and computes SHA-256 in bounded 1 MiB chunks. It then calls:

~~~python
run_md_operation(
    operation_id,
    project_root="<Data_analysis project root>",
    input_artifacts=[
        {
            "artifact_id": "<registered source ID>",
            "sha256": "<verified SHA-256>",
            "format_id": "<explicit Data_analysis format ID>",
            "role": "<caller-supplied role or 'input'>",
            "path": "<resolved in-project path>",
        },
    ],
    parameters={...},                    # caller-supplied operation parameters
    metadata={...},                      # caller-supplied units/PBC/cell/topology/etc.
    pipeline_task_id="<stable Pipeline task ID>",
    idempotency_key="<stable request SHA-256>",
    upstream_job_reference="<optional existing job reference or None>",
)
~~~

path is a verified local reference for the current call, not a substitute for Artifact identity. The operation must retain the Artifact ID and SHA and must not infer scientific metadata from filenames.

### Required dispatcher result

The dispatcher returns a JSON-serializable mapping. A successful/partial result has this minimum shape:

~~~python
{
    "status": "completed",               # completed | partial | blocked | unavailable | failed
    "operation_id": "md.rdf",
    "operation_version": "1.0.0",
    "result": {"summary": "bounded, JSON-serializable output summary"},
    "output_artifacts": [
        {"artifact_id": "<registered derived Artifact ID>",
         "sha256": "<registered output SHA-256>",
         "format_id": "<explicit output format ID>"}
    ],
    "analysis_run_id": "<persisted Analysis Run ID>",
    "analysis_run_record": {
        "analysis_run_id": "<same ID>",
        "operation_id": "md.rdf",
        "operation_version": "1.0.0",
        "input_artifact_ids": ["<source IDs in input order>"],
        "input_hashes": {"<source ID>": "<verified SHA-256>"},
        "output_artifact_ids": ["<derived IDs in output order>"],
        "output_hashes": {"<derived ID>": "<verified SHA-256>"},
        "parameters": {"...": "all caller-supplied operation parameters"},
        "software": {"<library>": "<exact version>"},
        "qc_status": "not_assessed"
    },
    "evidence_package_id": "<ID>",
    "evidence_package": {"evidence_package_id": "<same ID>"},
    "warnings": [],
    "blockers": []
}
~~~

The analysis_run_record must also retain explicit MD provenance (units, time basis/timestep where relevant, cell/PBC, topology/atom mapping/selections, parser/library versions, limitations and warnings). The actual schema may nest these under an MD-specific provenance object, but it must not discard them. The Evidence Package remains Data_analysis-owned and references the same source/output lineage.

The Pipeline adapter re-resolves every returned output Artifact ID and verifies its SHA. It rejects a success claim if the Analysis Run IDs/hash maps differ from the verified input/output Artifacts, if the operation/version or supplied parameters differ, or if the Analysis Run/Evidence Package is missing. Scientific QC is always reported as not_assessed unless a separate, explicit scientific QC result is supplied by an authorized upstream operation; successful parsing/packaging is not scientific validation.

Explicit unavailable/blocker statuses are preserved:
- tool_unavailable / unavailable → MD_TOOL_UNAVAILABLE;
- candidate / planned / implementation_gap → MD_IMPLEMENTATION_GAP;
- unsupported format/operation and ambiguous inputs remain explicit blockers;
- missing units, PBC, cell, topology or any operation-declared metadata → MD_METADATA_BLOCKED;
- missing/unregistered Artifact IDs or SHA mismatch fail before the MD dispatcher runs.

## Pipeline interface

The new command is read-only with respect to calculation/HPC execution:

~~~powershell
python -m pipeline_contracts.cli md-analyze --project-root "E:\Data_analysis\projects\<project>" --operation md.rdf --artifact "<registered-trajectory-artifact-id>=<format-id-from-md_capabilities>" --parameters-json ".\md-rdf-parameters.json" --metadata-json ".\md-source-metadata.json" --roles-json ".\md-artifact-roles.json" --upstream-job-reference "UCAS-C1:172158" --output ".\md-rdf-workflow-report.json"
~~~

Repeat --artifact for additional registered sources (for example, an explicit topology Artifact). Format IDs must be taken from the installed Data_analysis MD capability registry; Pipeline does not guess them from .xyz, .ener, or other filename suffixes. Metadata JSON must contain only known values from the existing source/approved records. Do not manufacture PBC, cell, topology, units, atom mapping, timestep or selections.

The existing WorkflowStore records the request, task attempt, state transition, Analysis Run ID, output Artifact IDs/hashes, Evidence Package ID, warnings and blockers. An identical request reuses its prior Workflow Run. Data_analysis receives the same deterministic idempotency key.

## Windows local acceptance runbook — UCAS-C1 / Job 172158

This is a runbook for a separate Local Agent acceptance pass. It does not execute HPC work itself.

### Pinned source baselines

| Component | Exact ref | Meaning |
|---|---|---|
| Computation--pipeline | base 5e6e26fdf94efbac54182f819f4879c1aafb1d4d | PR #1 head on which this child branch is stacked |
| Data_analysis PR #11 | 1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11 | MD adapter child-branch starting point; this SHA does not contain the MD dispatcher yet |
| Data_analysis MD child branch | feat/md-postprocessing-reuse-20261129 | Must be pinned to its exact published HEAD SHA before acceptance; it currently points at the PR #11 starting SHA above |
| chem-scitoolkit | main at 87a061b309bbb9fdf4461d2d1d2873dbfd8681fb | Verified source baseline for reuse inventory |
| chem-scitoolkit MD helper | my_sci_toolkit/md/analysis.py at f53778191cf5bdb28a831bf09576731c75b614d1 | Exports calculate_diffusion_coefficient(time_ps, msd_angstrom2, dim=3, fit_range_fraction=(0.2, 0.8)); it fits a supplied MSD curve and is not an MSD trajectory calculator |
| chem-scitoolkit CP2K reader | my_sci_toolkit/simulation/cp2k/parser.py at f73e0924b747ccc79fac79f3856af7a18f7cf10a | Exposes read_cp2k_energy_trajectory() and read_cp2k_colvar() |

Do not run acceptance while the Data_analysis MD child branch still resolves to the parent SHA. Before execution, record the exact Data_analysis MD implementation HEAD and exact local chem-scitoolkit checkout SHA in the report. If the Data_analysis adapter pins a different chem-scitoolkit revision, use and report that exact revision instead of silently substituting main.

### Acceptance sequence

1. Confirm the Data_analysis MD adapter branch is published and contains data_analysis.md_operations with the callable surface and result contract above. Record git rev-parse HEAD for both Data_analysis and chem-scitoolkit; fail closed on a mismatch.
2. In the existing Data_analysis project, identify the Artifact IDs that are already registered for UCAS-C1 / Job 172158. Use the existing .ener and multi-frame .xyz sources where available. Do not find inputs by filename and do not register duplicate copies just for this acceptance.
3. Query list_md_operations() and md_capabilities(format_id=...) from that exact Data_analysis checkout. Record the returned operation IDs, implementation state, exact format IDs, reader/library versions and operation-specific required metadata.
4. Build the metadata JSON from existing job/project records: units, timestep/time basis, PBC, cell, topology/atom order and any required selections. Every value must have source evidence. Missing values remain missing and should produce a blocker rather than a guessed default.
5. Run one operation at a time using md-analyze, supplying Artifact ID/format pairs and --upstream-job-reference UCAS-C1:172158. Begin only with an operation the installed registry marks implemented.
6. Inspect the resulting Workflow Run report and Data_analysis records. Confirm source Artifact IDs/SHA, registered output Artifact IDs/SHA, Analysis Run ID, operation/library versions, input parameters, units/MD metadata, warnings/blockers and Evidence Package ID agree across the report and upstream records.
7. Repeat the identical command once and verify that the same Workflow Run is reused and the dispatcher is not called twice.
8. A Local Agent may publish the acceptance report and sanitized metadata/diagnostic summaries to the dedicated GitHub delivery branch. Do not upload raw HPC .out, .xyz, .ener, trajectory arrays, credentials, private cluster paths or private host settings.

### Validation boundary

The GitHub tests in this repository use synthetic files and an injected fake Data_analysis dispatcher. They verify custody, SHA gates, metadata blockers, dispatch, lineage packaging and idempotency only. They do not parse Job 172158, validate any real trajectory, establish numerical correctness, or perform scientific interpretation. No HPC/SSH/SCP/Slurm/CP2K action is part of md-analyze.
