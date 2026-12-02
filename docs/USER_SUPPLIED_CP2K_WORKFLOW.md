# USER_SUPPLIED structure and CP2K input workflow

## Scope and trust boundaries

This route accepts one existing structure, one or more user-authored CP2K `.inp` decks, and their referenced dependencies. It uses the existing Calculation/Workflow/CP2K-HPC executor; it does not require generated Builder/Planner/ProjectPipeline work first.

The package has three separate states:

1. **Technical provenance and validation**: original bytes, package/deck/dependency SHA-256, CP2K syntax, dependency closure, geometry consistency and exact target executable evidence. This is not scientific review.
2. **Execution authorization**: an explicit confirmation bound to the exact package, report, structure, every deck/dependency, same-Run target, backend/resource profile and runtime configuration.
3. **Scientific review**: remains `NOT_ASSESSED` / `NOT_CLAIMED`. Parser success and scheduler execution are not scientific approval.

Import copies the source bytes unchanged. To change a structure, deck or dependency, create a new package and confirm it again. Each input deck remains a separate calculation case and Workflow task.

## Windows quick start

Run these commands in PowerShell from a clean Pipeline checkout with its project Python environment activated. Every value in angle brackets is an operator-supplied placeholder; do not infer a Project ID, Run ID, target ID, CP2K version, backend or resource profile.

```powershell
$ErrorActionPreference = "Stop"

# Pipeline checkout and local-only paths
$PipelineRoot = "<PATH_TO_Computation--pipeline_CHECKOUT>"
$RuntimeConfig = "<PATH_TO_EXISTING_DATA_ANALYSIS_PROJECT>\.pipeline\runtime.local.json"
$PackageStore = "<LOCAL_USER_SUPPLIED_PACKAGE_STORE>"
$StructureCustodyRoot = "<LOCAL_IMMUTABLE_STRUCTURE_CUSTODY_ROOT>"
$WorkflowStateDb = "<LOCAL_WORKFLOW_STATE_DB>"

# Source package: all paths below are relative to this directory
$SourceRoot = "<DIRECTORY_CONTAINING_STRUCTURE_AND_DECKS>"
$StructureRelativePath = "<RELATIVE_STRUCTURE_PATH>"
$Decks = @(
    "<RELATIVE_PATH_TO_ONE_USER_AUTHORED_DECK.inp>"
    # For multiple independent calculations, add more deck paths:
    # "<RELATIVE_PATH_TO_SECOND_USER_AUTHORED_DECK.inp>"
)

# Exact identifiers from the existing Data_analysis Project Run/Manifest
$ProjectId = "<PROJECT_ID_FROM_RUN_MANIFEST>"
$ProjectRunId = "<EXACT_EXISTING_PROJECT_RUN_ID>"
$StructureTargetId = "<EXACT_STRUCTURE_TARGET_ID_IN_THE_SAME_RUN>"

# Exact runtime choices already configured in runtime.local.json
$Backend = "<ucas_OR_beilong>"
$ResourceProfile = "<EXISTING_RESOURCE_PROFILE_NAME>"
$TargetCp2kVersion = "<EXACT_CP2K_VERSION_ON_THE_SELECTED_REMOTE_MODULE>"
$DataAnalysisSourceRoot = "<CLEAN_PINNED_Data_analysis_CHECKOUT>"
$DataAnalysisProjectRoot = "<EXISTING_Data_analysis_PROJECT_WORKSPACE>"
$CurrentUser = if ($env:USERDOMAIN) { "$env:USERDOMAIN\$env:USERNAME" } else { $env:USERNAME }

Push-Location $PipelineRoot
try {
    # 0. Read-only environment check. It may use SSH to inspect the selected
    #    module/CP2K version, but it never stages inputs or submits a job.
    python -m pipeline_contracts.cli user-supplied preflight `
        --runtime-config $RuntimeConfig `
        --backend $Backend `
        --resource-profile $ResourceProfile `
        --cp2k-version $TargetCp2kVersion `
        --data-analysis-source-root $DataAnalysisSourceRoot `
        --data-analysis-project-root $DataAnalysisProjectRoot `
        --output "<LOCAL_PREFLIGHT_REPORT.json>"
    if ($LASTEXITCODE -ne 0) { throw "USER_SUPPLIED preflight is blocked; read its JSON report." }

    # 1. Import exact source bytes. Repeating --input-file creates separate cases.
    $ImportArgs = @(
        "-m", "pipeline_contracts.cli", "user-supplied", "import",
        "--source-root", $SourceRoot,
        "--structure-file", $StructureRelativePath,
        "--store-root", $PackageStore,
        "--project-id", $ProjectId,
        "--run-id", $ProjectRunId,
        "--imported-by", $CurrentUser
    )
    foreach ($Deck in $Decks) { $ImportArgs += @("--input-file", $Deck) }
    $ImportOutput = & python @ImportArgs
    if ($LASTEXITCODE -ne 0) { throw "USER_SUPPLIED import failed." }
    $Imported = ($ImportOutput -join [Environment]::NewLine) | ConvertFrom-Json
    $Package = $Imported.package_path
    if (-not $Package) { throw "Import did not return package_path." }

    # 2. Validate the complete package against the actual target runtime.
    #    This is a parser/preflight step, not a calculation submission.
    $ReportPath = "<LOCAL_VALIDATION_REPORT.json>"
    python -m pipeline_contracts.cli user-supplied validate `
        --package $Package `
        --runtime-config $RuntimeConfig `
        --backend $Backend `
        --resource-profile $ResourceProfile `
        --cp2k-version $TargetCp2kVersion `
        --structure-target-id $StructureTargetId `
        --output $ReportPath
    if ($LASTEXITCODE -ne 0) { throw "Validation is BLOCKED; inspect each case/stage/blocker before continuing." }
    $Report = Get-Content -Raw $ReportPath | ConvertFrom-Json
    if ($Report.status -ne "READY_FOR_USER_CONFIRMATION") { throw "Package is not ready for confirmation." }
    Get-Content -Raw $ReportPath | Write-Host
    $ReviewDecision = Read-Host "After reviewing every case, digest and target identity, type REVIEWED to confirm this exact package"
    if ($ReviewDecision -cne "REVIEWED") { throw "Exact-package confirmation was not requested." }

    # 3. Explicitly authorize the exact package/report/runtime after the operator
    #    has reviewed the complete validation report.
    $ConfirmOutput = & python -m pipeline_contracts.cli user-supplied confirm `
        --package $Package `
        --report $ReportPath `
        --runtime-config $RuntimeConfig `
        --backend $Backend `
        --resource-profile $ResourceProfile `
        --actor $CurrentUser `
        --confirm-exact-package
    if ($LASTEXITCODE -ne 0) { throw "Exact-package confirmation failed." }
    $Authorization = (($ConfirmOutput -join [Environment]::NewLine) | ConvertFrom-Json).authorization
    if (-not $Authorization) { throw "Confirmation did not return an authorization path." }

    Write-Host "Preparation complete. Package: $Package"
    Write-Host "Validation report: $ReportPath"
    Write-Host "Execution authorization: $Authorization"
    Write-Host "No Calculation/Workflow was submitted. Review the report before running the separate REAL SUBMISSION command below."
}
finally {
    Pop-Location
}
```

For a one-deck first run, leave exactly one entry in `$Decks`. For a multi-deck run, add every user-authored `.inp` file to the array. The CLI creates one independent Calculation/Workflow task per deck; it does not select, merge or infer a preferred deck.

## What each step proves

### 0. `user-supplied preflight`

The command emits a JSON diagnostic report with checks categorized as `LOCAL_PREREQUISITE`. It checks:

- runtime config exists, parses and has the expected schema;
- ASE and the existing chem-scitoolkit CP2K input/output validators are available;
- local `cp2klint` is on PATH;
- the pinned Data_analysis checkout and Artifact API are available, clean and at the required revision;
- the configured Data_analysis project workspace and local BASIS/POTENTIAL files exist;
- the selected backend/resource profile, SSH/SCP executables, Skill paths and local project root are usable;
- the selected remote host can load the configured CP2K module, find scheduler commands and the target CP2K executable, and report the requested exact version.

The remote check is read-only. It does not transfer a package, register Artifacts, create a Workflow or submit a scheduler job. `READY_FOR_VALIDATE` means environment prerequisites passed; it does not mean the user's scientific input is valid.

### 1. `user-supplied import`

`--input-file` is repeatable. Import preserves the exact original bytes and SHA-256 values for the structure, every deck and all files discovered in the dependency closure. Import does not submit work.

### 2. `user-supplied validate`

The validation JSON reports per-deck stages and blockers. It checks CP2K section syntax and required RUN_TYPE; recursive include, coordinate, BASIS and POTENTIAL dependencies; symlink/traversal/ambiguity and missing references; original-byte digests; explicit KIND definitions; structure/deck element order, coordinates, periodicity and cell consistency; the local chem-scitoolkit validator; the selected remote CP2K version and parser-only `CP2K --check -i` result.

A missing/ambiguous include, mismatched geometry/cell, `PREVIEW_NOT_FOR_EXECUTION`, unsupported RUN_TYPE or changed package byte is an input/package blocker. Missing modules, validators, SSH/backend setup, Data_analysis API or runtime files are environment prerequisites; resolve those from the preflight report rather than editing scientific input to work around them.

A parser PASS is technical evidence only. The historical preview decks remain blocked and must not have the preview marker removed.

### 3. `user-supplied confirm`

Confirmation is a separate affirmative action over the exact validation report and runtime configuration. Any changed structure, deck, dependency, target executable/version, Run/target, backend/resource selection or runtime config invalidates the confirmation.

### 4. Real submission — separate, deliberate command

The preparation block above stops after exact-package confirmation. Read the complete validation report and confirm that the package, every deck/dependency digest, structure comparison, target CP2K identity, Run/target and execution profile are the intended ones. Do not proceed for any `BLOCKED` case or preview-only deck.

Only after deciding to start the real CP2K/HPC jobs, run this separate command in the same PowerShell session (where `$Package`, `$ReportPath`, `$Authorization` and the runtime variables from the preparation block remain set):

```powershell
Push-Location $PipelineRoot
try {
    python -m pipeline_contracts.cli user-supplied run `
        --package $Package `
        --report $ReportPath `
        --authorization $Authorization `
        --runtime-config $RuntimeConfig `
        --backend $Backend `
        --resource-profile $ResourceProfile `
        --data-analysis-source-root $DataAnalysisSourceRoot `
        --data-analysis-project-root $DataAnalysisProjectRoot `
        --structure-custody-root $StructureCustodyRoot `
        --state-db $WorkflowStateDb `
        --authorize-submit
    if ($LASTEXITCODE -ne 0) { throw "Workflow did not reach a successful submission/recovery state; inspect its Workflow Run." }
}
finally {
    Pop-Location
}
```

This is the only command in the sequence that can create/continue the real Workflow and submit the authorized cases. It rechecks the package and authorization, uses the canonical StructureArtifact/Data_analysis bridge, creates one stable task per deck and calls the existing CP2K/HPC adapter. The preparation block alone cannot submit a calculation. CI uses synthetic fixtures and fake executors only.

### 5. Resume

Use the Workflow Run ID returned by the real run:

```powershell
python -m pipeline_contracts.cli user-supplied resume "<WORKFLOW_RUN_ID>" `
    --runtime-config $RuntimeConfig `
    --backend $Backend `
    --resource-profile $ResourceProfile `
    --data-analysis-source-root $DataAnalysisSourceRoot `
    --data-analysis-project-root $DataAnalysisProjectRoot `
    --state-db $WorkflowStateDb `
    --authorize-submit
```

Resume verifies the persisted package, authorization, target and runtime, reuses known scheduler Job IDs and refuses to blindly duplicate an unresolved submission.

## Safety and integration boundaries

- Technical validation, explicit user execution authorization and scientific approval remain separate.
- No CandidateSet, Builder, ModelRecipe, Owner DecisionRecord, Model Approval or Freeze is fabricated or required for a valid USER_SUPPLIED package.
- No automatic structure generation or unrelated Planner/ProjectPipeline work is a prerequisite for this path.
- No scientific parameters are inferred, rewritten, rescaled or translated in the user's files.
- No real DFT/CP2K/HPC job is run in GitHub Actions.
- The canonical Structure intake and Data_analysis Artifact API are reused; no parallel Artifact registry is introduced.
- If the private Data_analysis checkout is unavailable in hosted CI, its real-API acceptance remains explicitly skipped/opt-in. Synthetic contract tests do not claim the private API passed.

## Focused acceptance

The dedicated USER_SUPPLIED hot-path workflow runs the focused USER_SUPPLIED, CalculationInput, Structure intake and Workflow/HPC tests on Linux and native Windows, then compiles `pipeline_contracts` and `tests`. Unrelated repository-wide pytest failures are reported separately and do not replace this focused acceptance.
