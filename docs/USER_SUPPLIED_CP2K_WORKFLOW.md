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



## Exact Windows handoff for Issue #225's Cu13 M=2/4/6 inputs

Issue #225's QA output supplies a reproducible input bundle, but it remains **preview-only**. This example stages those exact bytes for USER_SUPPLIED import and technical validation; its current decks are expected to stop at the explicit PREVIEW_NOT_FOR_EXECUTION blocker. It does not authorize a calculation.

Known source identity from #225:

- Source Project Run ID: project-df70061a019647ea
- Original structure relative path: outputs/cp_issue206_20261201/builder/ase_finite_metal_cluster.extxyz
- Original structure: 6,610 bytes; SHA-256 e51b5231dd4a2853d78c457c4c036f2bf4b16e86b883a61763daf5d74e4a857c
- Same-Run target ID: target-cluster-321ffd8734
- Structure: 13 Cu atoms, PBC false, idealized and unapproved
- Exact preview-deck source commit: 8ea385e14ffcfb699308eecb73ff1606dcab633a
- Preview deck SHA-256 values:
  - cu13_M2_energy.inp: 161e128bd8c72d5aacc1fe9402684cfca19d1e2bb6dea443379bf84dd9449269
  - cu13_M4_energy.inp: 78fefb93ff14a2fdeb0c6e8916ad21a006875aa5808259758d07d1c9d9a00f19
  - cu13_M6_energy.inp: ca76c4e8a0bfdd5a5d2b2f6fcb3964676edb83787b27b5dbda99420f49e2ee5b
- Exact referenced data files recorded by #225:
  - BASIS_MOLOPT: 126,074 bytes; SHA-256 d41be95f447bc9707cef1827f38aa831d95146363fbf85cac7e98c0fd5656e2d
  - GTH_POTENTIALS: 125,802 bytes; SHA-256 d9e5f7744eabc4aa05ebb7bf47e5df9d2df2abb3282064ce60b22eae69fbc249

Run this in PowerShell from the Windows checkout with its existing Pipeline Python environment. Set $ProjectRunRoot to the actual local directory for the retained Project Run; set $ProjectId to the exact project_id in that Run's retained Manifest. #225 gives the Project Run ID, not a separate Project ID, so do not substitute the Run ID for $ProjectId.

~~~powershell
$Bundle = "D:\pipeline-inputs\cu13-user-supplied"
$ProjectRunRoot = "D:\data-analysis\project\runs\project-df70061a019647ea" # set to the actual retained Run directory
$ProjectId = "<project_id from this Run's retained Manifest>"
$ProjectRunId = "project-df70061a019647ea"
$TargetId = "target-cluster-321ffd8734"
$Cp2kData = "<CP2K_DATA_ROOT>\cp2k\cp2k-7.1\data" # exact local data directory used by #225

New-Item -ItemType Directory -Force -Path $Bundle | Out-Null
Copy-Item (Join-Path $ProjectRunRoot "outputs\cp_issue206_20261201\builder\ase_finite_metal_cluster.extxyz") (Join-Path $Bundle "ase_finite_metal_cluster.extxyz")

$DeckCommit = "8ea385e14ffcfb699308eecb73ff1606dcab633a"
$DeckNames = @("cu13_M2_energy.inp", "cu13_M4_energy.inp", "cu13_M6_energy.inp")
foreach ($Deck in $DeckNames) {
  $Uri = "https://raw.githubusercontent.com/Tuzhidingdong/Computation--pipeline/$DeckCommit/$Deck"
  Invoke-WebRequest -Uri $Uri -OutFile (Join-Path $Bundle $Deck)
}

Copy-Item (Join-Path $Cp2kData "BASIS_MOLOPT") (Join-Path $Bundle "BASIS_MOLOPT")
Copy-Item (Join-Path $Cp2kData "GTH_POTENTIALS") (Join-Path $Bundle "GTH_POTENTIALS")

$Expected = @{
  "ase_finite_metal_cluster.extxyz" = "e51b5231dd4a2853d78c457c4c036f2bf4b16e86b883a61763daf5d74e4a857c"
  "cu13_M2_energy.inp" = "161e128bd8c72d5aacc1fe9402684cfca19d1e2bb6dea443379bf84dd9449269"
  "cu13_M4_energy.inp" = "78fefb93ff14a2fdeb0c6e8916ad21a006875aa5808259758d07d1c9d9a00f19"
  "cu13_M6_energy.inp" = "ca76c4e8a0bfdd5a5d2b2f6fcb3964676edb83787b27b5dbda99420f49e2ee5b"
  "BASIS_MOLOPT" = "d41be95f447bc9707cef1827f38aa831d95146363fbf85cac7e98c0fd5656e2d"
  "GTH_POTENTIALS" = "d9e5f7744eabc4aa05ebb7bf47e5df9d2df2abb3282064ce60b22eae69fbc249"
}
foreach ($Name in $Expected.Keys) {
  $Actual = (Get-FileHash (Join-Path $Bundle $Name) -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($Actual -ne $Expected[$Name]) { throw "SHA256 mismatch: $Name ($Actual)" }
}
Get-ChildItem $Bundle | Select-Object Name,Length
~~~

Import all three decks as three independent cases:

~~~powershell
$ImportArgs = @(
  "-m", "pipeline_contracts.cli", "user-supplied", "import",
  "--source-root", $Bundle,
  "--structure-file", "ase_finite_metal_cluster.extxyz",
  "--input-file", "cu13_M2_energy.inp",
  "--input-file", "cu13_M4_energy.inp",
  "--input-file", "cu13_M6_energy.inp",
  "--store-root", "D:\pipeline-data\user-supplied-packages",
  "--project-id", $ProjectId, "--run-id", $ProjectRunId,
  "--imported-by", "$env:USERDOMAIN\$env:USERNAME"
)
python @ImportArgs
~~~

Then validate against the actual selected backend. Set $TargetCp2kVersion from the selected target CP2K executable/version; it is not inferred from the local CP2K 7.1 basis-data directory.

~~~powershell
$TargetCp2kVersion = "<exact CP2K version on the selected target backend>"
$ValidateArgs = @(
  "-m", "pipeline_contracts.cli", "user-supplied", "validate",
  "--package", "D:\pipeline-data\user-supplied-packages\<package-id-from-import>",
  "--runtime-config", "D:\data-analysis\project\.pipeline\runtime.local.json",
  "--backend", "ucas", "--resource-profile", "<existing resource profile>",
  "--cp2k-version", $TargetCp2kVersion,
  "--structure-target-id", $TargetId,
  "--output", "D:\pipeline-data\cu13-user-supplied-validation.json"
)
python @ValidateArgs
~~~

For this exact #225 bundle, validation must report all three cases BLOCKED because every original deck contains PREVIEW_NOT_FOR_EXECUTION. The linter PASS in #225 only establishes input syntax, not permission to submit. The deck also carries provisional CHARGE 0 and IDEALIZED_UNRELAXED_NOT_APPROVED; these remain scientific-review matters. Do not delete preview comments or relabel the old bytes. A separately reviewed, newly authored input deck must be imported as a new package, validated against the exact same Run/target and target CP2K binary, then explicitly confirmed. The imported source StructureArtifact still binds to the original 13-Cu bytes; the validator records the deck's pure translation and its distinct non-periodic execution box without treating that as a geometry change.

## Required Structure integration dependencies

This #245 branch deliberately consumes, but does not copy, the following public interfaces:

- PR #250: `pipeline_contracts.model_plugins.structure.user_supplied_structure.intake_validate_and_bind_structure`.
- PR #258 (Issue #256): `pipeline_contracts.model_plugins.structure.data_analysis_artifact_bridge.make_structure_artifact_registrar`.

Both are Draft/unmerged dependencies as of this branch's current integration point. The CLI fails with a specific blocker when either module is absent; there is no fallback that registers the structure independently. The current PR remains based on #244 as requested. The integrated real-run path becomes available once the #250 → #258 stack is included in the deployment checkout. Resume revalidates the canonical StructureArtifact custody/report/binding and Data_analysis ObjectRef rather than inventing a new structure identity.

## Windows acceptance handoff: Issue #225 Cu13 M=2/4/6 sample

This is a tester handoff for the existing #225 files, not a product fixture. These SHA values and file names are intentionally documented here only; they are not embedded in package code, schemas or CI.

### Exact source files

- Original structure: Project Run project-df70061a019647ea, relative path outputs/cp_issue206_20261201/builder/ase_finite_metal_cluster.extxyz, 6610 bytes, SHA-256 e51b5231dd4a2853d78c457c4c036f2bf4b16e86b883a61763daf5d74e4a857c.
- Input deck previews, downloaded unchanged from QA evidence commit 2b95cd8c939ff30b0b57c6266f447f3094db3cc9:
  - cu13_M2_energy.inp: 2299 bytes, SHA-256 161e128bd8c72d5aacc1fe9402684cfca19d1e2bb6dea443379bf84dd9449269
  - cu13_M4_energy.inp: 2299 bytes, SHA-256 78fefb93ff14a2fdeb0c6e8916ad21a006875aa5808259758d07d1c9d9a00f19
  - cu13_M6_energy.inp: 2299 bytes, SHA-256 ca76c4e8a0bfdd5a5d2b2f6fcb3964676edb83787b27b5dbda99420f49e2ee5b
- BASIS: BASIS_MOLOPT, 126074 bytes, SHA-256 d41be95f447bc9707cef1827f38aa831d95146363fbf85cac7e98c0fd5656e2d.
- POTENTIAL: GTH_POTENTIALS, 125802 bytes, SHA-256 d9e5f7744eabc4aa05ebb7bf47e5df9d2df2abb3282064ce60b22eae69fbc249.

The BASIS/POTENTIAL files must come from the exact local CP2K 7.1 data directory used by the #225 tester; do not substitute another CP2K installation's files.

### Prepare a byte-verifiable package folder

Open PowerShell on the Windows tester machine. Set the four local paths to the existing checkouts/run directories; the Project Run root is the folder whose outputs directory contains the relative path above.

~~~powershell
$PipelineCheckout = "D:\src\Computation--pipeline"
$DataAnalysisProjectRoot = "D:\data-analysis\project"
$DataAnalysisCheckout = "D:\src\Data_analysis"
$ProjectRunRoot = "D:\data-analysis\project-run-project-df70061a019647ea"
$Cp2k71Data = "D:\replace-with-the-original-cp2k-7.1\data"

$SourceRoot = Join-Path $env:TEMP "issue245-cu13-user-supplied"
$StoreRoot = Join-Path $env:LOCALAPPDATA "Computation-pipeline\user-supplied-packages"
New-Item -ItemType Directory -Force -Path (Join-Path $SourceRoot "decks") | Out-Null

$StructureSource = Join-Path $ProjectRunRoot "outputs\cp_issue206_20261201\builder\ase_finite_metal_cluster.extxyz"
Copy-Item -LiteralPath $StructureSource -Destination (Join-Path $SourceRoot "structure.extxyz") -Force
Copy-Item -LiteralPath (Join-Path $Cp2k71Data "BASIS_MOLOPT") -Destination (Join-Path $SourceRoot "BASIS_MOLOPT") -Force
Copy-Item -LiteralPath (Join-Path $Cp2k71Data "GTH_POTENTIALS") -Destination (Join-Path $SourceRoot "GTH_POTENTIALS") -Force

$PreviewRef = "2b95cd8c939ff30b0b57c6266f447f3094db3cc9"
foreach ($multiplicity in @(2, 4, 6)) {
    $name = "cu13_M$($multiplicity)_energy.inp"
    $url = "https://raw.githubusercontent.com/Tuzhidingdong/Computation--pipeline/$PreviewRef/$name"
    Invoke-WebRequest -Uri $url -OutFile (Join-Path (Join-Path $SourceRoot "decks") $name)
}

$Expected = @{
    "structure.extxyz" = "e51b5231dd4a2853d78c457c4c036f2bf4b16e86b883a61763daf5d74e4a857c"
    "BASIS_MOLOPT" = "d41be95f447bc9707cef1827f38aa831d95146363fbf85cac7e98c0fd5656e2d"
    "GTH_POTENTIALS" = "d9e5f7744eabc4aa05ebb7bf47e5df9d2df2abb3282064ce60b22eae69fbc249"
    "decks\cu13_M2_energy.inp" = "161e128bd8c72d5aacc1fe9402684cfca19d1e2bb6dea443379bf84dd9449269"
    "decks\cu13_M4_energy.inp" = "78fefb93ff14a2fdeb0c6e8916ad21a006875aa5808259758d07d1c9d9a00f19"
    "decks\cu13_M6_energy.inp" = "ca76c4e8a0bfdd5a5d2b2f6fcb3964676edb83787b27b5dbda99420f49e2ee5b"
}
foreach ($relative in $Expected.Keys) {
    $path = Join-Path $SourceRoot $relative
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing source file: $path" }
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
    if ($actual -ne $Expected[$relative]) { throw "SHA-256 mismatch for $relative : $actual" }
}
"All six source-file SHA-256 values match the #225 evidence."
~~~

### Import and perform a read-only technical validation

Set ProjectId to the actual Data_analysis Project ID and TargetId to the exact target ID in this Project Run. Do not use the Project Run ID as the target ID. TargetCp2kVersion, Backend and ResourceProfile must describe the actual selected HPC runtime.

~~~powershell
$ProjectId = "replace-with-the-existing-project-id"
$TargetId = "replace-with-the-exact-target-id-in-this-project-run"
$TargetCp2kVersion = "replace-with-the-actual-target-cp2k-version"
$Backend = "ucas"                 # or beilong, matching runtime.local.json
$ResourceProfile = "replace-with-the-existing-resource-profile"
$RuntimeConfig = Join-Path $DataAnalysisProjectRoot ".pipeline\runtime.local.json"
$ReportPath = Join-Path $env:TEMP "issue245-cu13-validation-report.json"

Push-Location $PipelineCheckout
python -m pipeline_contracts.cli user-supplied import --source-root $SourceRoot --structure-file "structure.extxyz" --input-file "decks\cu13_M2_energy.inp" --input-file "decks\cu13_M4_energy.inp" --input-file "decks\cu13_M6_energy.inp" --store-root $StoreRoot --project-id $ProjectId --run-id "project-df70061a019647ea" --imported-by "$env:USERDOMAIN\$env:USERNAME"
$PackagePath = Join-Path $StoreRoot "usp-<package-digest-from-import-output>"
python -m pipeline_contracts.cli user-supplied validate --package $PackagePath --runtime-config $RuntimeConfig --backend $Backend --resource-profile $ResourceProfile --cp2k-version $TargetCp2kVersion --structure-target-id $TargetId --output $ReportPath
Pop-Location
~~~

Import preserves the exact deck and dependency bytes. The validation command performs local parser checks and a target-side CP2K parser-only --check; it does not call sbatch or run DFT. Expect the three #225 cases to be BLOCKED, not READY:

1. Every deck explicitly begins with PREVIEW_NOT_FOR_EXECUTION. This marker is a generic execution blocker, not a warning that a user confirmation may override.
2. The #225 evidence reports the original extxyz cell as approximately 33.950422 Å on each axis, while these preview decks declare a 30 × 30 × 30 Å cell. The original structure and generated preview decks are therefore not an exact structure/deck match. The validator must report that discrepancy; it must not translate coordinates, replace the cell or silently create a revised structure.
3. The original extxyz is marked IDEALIZED_UNRELAXED_NOT_APPROVED; that is provenance, not scientific approval.

Inspect cases[].stages, cases[].blockers, structure, each dependency SHA and the target parser evidence in the report. A BLOCKED result is the correct fail-closed outcome for these preview inputs. Do not run confirm or run on this package.

### Later explicit execution path

To submit any future revision, the user must first provide a new, explicitly execution-ready structure/deck package whose structure, coordinates, cell/PBC, dependency closure and target CP2K parser all validate. Do not edit these preview files in place; import the new bytes as a new package, rerun validation, inspect every SHA/blocker, then create a new execution authorization with user-supplied confirm --confirm-exact-package. Only after that confirmation may a separate user-supplied run --authorize-submit be deliberately invoked using the canonical StructureArtifact custody root and Data_analysis workspace. Any revised structure/deck/dependency requires a new package and new confirmation.

## Supported execution operations and deliberate blockers

The first adapter mapping is intentionally explicit: RUN_TYPE GEO_OPT maps to the existing cp2k.geo_opt executor and RUN_TYPE ENERGY maps to cp2k.energy. Other CP2K run types are parsed and reported but remain blocked until an existing execution adapter is deliberately registered. The package importer does not rewrite unsupported input to a different operation.

Each deck retains its own exact dependency closure, including its own include, coordinate, BASIS and POTENTIAL files. Different cases may use different dependency paths and file hashes; each Workflow task stages and verifies only that case's confirmed dependency closure while sharing the canonical structure ObjectRef. No deck is ranked, selected or discarded automatically.

## Tests and limitations

The CI suite uses synthetic files and an injected sandbox executor; it does not invoke CP2K, Data_analysis's private workspace or a real HPC job. The live validate command is target-specific and performs a read-only CP2K parser check. The live run command is the only stage that submits a calculation, and its explicit --authorize-submit flag is required.

A successful CP2K parser check is not a guarantee of SCF convergence, geometry convergence, physical meaningfulness, reproducibility or scientific approval.
