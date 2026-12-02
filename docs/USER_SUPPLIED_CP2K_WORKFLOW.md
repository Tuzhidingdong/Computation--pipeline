# USER_SUPPLIED structure and CP2K input workflow

## Scope

This route is parallel to the Pipeline-generated CalculationPlan route. It accepts a user-authored structure, one or more original CP2K .inp files, and their referenced dependencies. It does not synthesize CandidateSets, ModelRecipes, Owner DecisionRecords, Model Approvals or Model Freezes.

The package has three distinct states of trust:

1. **Technical provenance and validation**: original bytes, source/project/run metadata, SHA-256, parsed parameters, dependency closure, structure comparison, local parser diagnostics and the exact target CP2K executable identity. This is not scientific review.
2. **User execution authorization**: an explicit confirmation over the package digest, per-case deck and dependency digests, structure digest, target CP2K version and executable path/SHA, backend and resource profile, and the runtime configuration digest. The local process principal is recorded as unverified environment identity, not a cryptographically authenticated owner.
3. **Scientific review**: remains NOT_ASSESSED / NOT_CLAIMED. A syntax check or successful scheduler execution is not scientific approval.

The bytes of every imported file are copied unchanged. Revisions must be imported as a new package and confirmed again. A package is ready only when every included deck is technically ready.

## CLI sequence

Run from the Pipeline checkout with the project's Python environment. Use your real structure and input paths; the examples below are placeholders.

### 1. Import the package

~~~powershell
python -m pipeline_contracts.cli user-supplied import --source-root "D:\work\my-calculation" --structure-file "structure.extxyz" --input-file "decks\M=2.inp" --input-file "decks\M=4.inp" --input-file "decks\M=6.inp" --store-root "D:\pipeline-data\user-supplied-packages" --project-id "my-project" --run-id "source-run-001" --imported-by "DOMAIN\user"
~~~

The import output returns the immutable package_path and package_digest. The --input-file option is repeatable; each selected deck becomes its own independent calculation case. The import does not submit work.

### 2. Validate against the actual target backend

~~~powershell
python -m pipeline_contracts.cli user-supplied validate --package "D:\pipeline-data\user-supplied-packages\usp-<digest>" --runtime-config "D:\data-analysis\project\.pipeline\runtime.local.json" --backend ucas --resource-profile "cpu-small" --cp2k-version "2025.2" --structure-target-id "target-id-from-this-project-run" --output "D:\pipeline-data\validation-report.json"
~~~

The runtime config must provide the selected backend and resource profile, a chem-scitoolkit checkout containing the existing CP2K input/output validators, the pinned Data_analysis project workspace, and the backend's existing Skill/SSH configuration. The structure target ID is the exact target in the same Project Run; it is included in the technical report and later user authorization, not guessed from a deck filename.

For each deck, validation checks:

- CP2K section syntax and required RUN_TYPE;
- include, external-coordinate, basis and potential references, with traversal/symlink/ambiguity rejection and a SHA-bound dependency closure;
- imported structure readability and a same-Run geometry comparison: element/order must match; periodic inputs require exact source coordinates and cell; non-periodic inputs may use one pure rigid translation of all coordinates and a different finite execution box only when every deck coordinate is inside that box. The translation vector and cell relation are written into the report and preserved in each Workflow handoff; internal coordinate changes, rotation, scaling, reordering, PBC changes and cell escape are blocked;
- required BASIS/POTENTIAL element and method tokens;
- local chem-scitoolkit/cp2klint input diagnostics;
- the actual selected target CP2K module and binary version, binary path/SHA-256, and the target executable's parser-only CP2K --check -i deck result.

The target parser check uploads only the immutable input package to a temporary directory under the configured remote workspace, executes CP2K's syntax-check mode (not --run, sbatch or DFT), then removes that temporary directory. It is an SSH/SCP interaction with the target machine, but it does not submit a calculation job. An input deck containing the comment marker PREVIEW_NOT_FOR_EXECUTION is explicitly blocked from execution authorization even when cp2klint and CP2K --check pass; create a separately reviewed new input package rather than deleting that marker from the old preview file.

A parser PASS means only that the target executable parsed the input. CP2K explicitly states that this does not guarantee that the input is meaningful or will run successfully. A technical blocker prevents authorization and submission; it is not silently downgraded.

### 3. Confirm the exact package

Review the complete JSON report, every case's key_parameters, dependency list and SHA-256 values, structure fingerprint, target executable identity, and blockers. If the report is READY_FOR_USER_CONFIRMATION, confirm it:

~~~powershell
python -m pipeline_contracts.cli user-supplied confirm --package "D:\pipeline-data\user-supplied-packages\usp-<digest>" --report "D:\pipeline-data\validation-report.json" --runtime-config "D:\data-analysis\project\.pipeline\runtime.local.json" --backend ucas --resource-profile "cpu-small" --actor "DOMAIN\user" --confirm-exact-package
~~~

This records an execution authorization scoped to the report and runtime. It is not an Owner DecisionRecord, Model Approval or scientific Freeze. Editing the structure, a deck, an include/basis/potential dependency, the target CP2K executable, backend/resource selection or runtime configuration invalidates the authorization.

### 4. Explicitly submit the authorized cases

Submission is a separate command and requires the affirmative --authorize-submit flag:

~~~powershell
python -m pipeline_contracts.cli user-supplied run --package "D:\pipeline-data\user-supplied-packages\usp-<digest>" --report "D:\pipeline-data\validation-report.json" --authorization "D:\pipeline-data\user-supplied-packages\usp-<digest>\authorizations\<authorization-id>.json" --runtime-config "D:\data-analysis\project\.pipeline\runtime.local.json" --backend ucas --resource-profile "cpu-small" --data-analysis-source-root "D:\src\Data_analysis" --data-analysis-project-root "D:\data-analysis\project" --structure-custody-root "D:\pipeline-data\structure-custody" --authorize-submit
~~~

The command passes the package structure through PR #250's StructureInput → immutable StructureArtifact → validation report → exact Run/target binding path, then calls PR #258's StructureDataAnalysisArtifactRegistrar. That canonical bridge registers the original structure bytes through the existing Data_analysis API, verifies the independent read-back, and returns the four-field DataAnalysisArtifact ObjectRef. The #245 package code does not create a second structure Artifact or bridge. CP2K decks and their dependencies are separately registered as original Data_analysis inputs with explicit package/case relationships. The Workflow tasks carry the canonical ObjectRef plus the source StructureArtifact ID and bridge provenance, and use the existing real CP2K/HPC adapter. Repeating the same package and authorization reuses the same Workflow Run; it does not create a second batch of submissions. A newly confirmed authorization has a different digest and can create a new run.

For each deck, the workflow preserves the source marker, package/case/deck/dependency digests, Artifact IDs, target CP2K version, backend and resource profile. Existing Workflow locking, durable submission intent, Job ID recovery, selective output retrieval, SHA checks, output validation and infrastructure failure states remain active.

### 5. Resume an existing Workflow Run

~~~powershell
python -m pipeline_contracts.cli user-supplied resume WORKFLOW_RUN_ID --runtime-config "D:\data-analysis\project\.pipeline\runtime.local.json" --backend ucas --resource-profile "cpu-small" --data-analysis-source-root "D:\src\Data_analysis" --data-analysis-project-root "D:\data-analysis\project" --state-db "D:\data-analysis\project\.pipeline\workflow.sqlite" --authorize-submit
~~~

Resume revalidates the persisted package, authorization, report, exact Artifact bytes, runtime configuration and target CP2K executable identity. It queries/reuses a known Job ID and does not blindly resubmit an unresolved submission intent.


## Required Structure integration dependencies

This #245 branch deliberately consumes, but does not copy, the following public interfaces:

- PR #250: `pipeline_contracts.model_plugins.structure.user_supplied_structure.intake_validate_and_bind_structure`.
- PR #258 (Issue #256): `pipeline_contracts.model_plugins.structure.data_analysis_artifact_bridge.make_structure_artifact_registrar`.

Both are Draft/unmerged dependencies as of this branch's current integration point. The CLI fails with a specific blocker when either module is absent; there is no fallback that registers the structure independently. The current PR remains based on #244 as requested. The integrated real-run path becomes available once the #250 → #258 stack is included in the deployment checkout. Resume revalidates the canonical StructureArtifact custody/report/binding and Data_analysis ObjectRef rather than inventing a new structure identity.

## Supported execution operations and deliberate blockers

The first adapter mapping is intentionally explicit: RUN_TYPE GEO_OPT maps to the existing cp2k.geo_opt executor and RUN_TYPE ENERGY maps to cp2k.energy. Other CP2K run types are parsed and reported but remain blocked until an existing execution adapter is deliberately registered. The package importer does not rewrite unsupported input to a different operation.

All decks in one package must share the same exact dependency closure for this initial adapter contract. Decks with different basis/potential/include closure are reported but cannot be batched into one adapter run yet. No deck is ranked, selected or discarded automatically.

## Tests and limitations

The CI suite uses synthetic files and an injected sandbox executor; it does not invoke CP2K, Data_analysis's private workspace or a real HPC job. The live validate command is target-specific and performs a read-only CP2K parser check. The live run command is the only stage that submits a calculation, and its explicit --authorize-submit flag is required.

A successful CP2K parser check is not a guarantee of SCF convergence, geometry convergence, physical meaningfulness, reproducibility or scientific approval.
