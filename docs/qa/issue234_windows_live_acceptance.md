# Issue #234 — Windows live acceptance

This is a local acceptance procedure for the official secondary Evidence binding API.
It deliberately uses a **new disposable Owner Intake Project Run**. Do not mutate or
reuse the historical Issue #227 Run. The real Artifact IDs and digests below are the
same public identifiers recorded in Issue #234; no document contents or local paths
are stored in this repository.

## Preconditions

- Run the acceptance on the local Windows machine where the existing Data_analysis
  Artifact Registry and its original DOCX/PDF files are already present.
- Use a clean `Tuzhidingdong/Data_analysis` checkout at commit
  `1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`.
- The new Owner Intake Run must have completed `DOCX_INGEST` and `PLAN_COMPILE`
  stages and an immutable retained TOML Manifest.
- Install the project's normal test/runtime requirements, including
  `requirements-literature-acquisition.txt` for PyMuPDF PDF text extraction.

## 1. Create and inspect a new disposable Run

Create a new Owner Intake Project Run using the same local intake/bootstrap process
that produced Issue #227, with the original TOML and the project's existing profile.
Do not edit the TOML or its retained Manifest after Run creation. Set the values below
to that new Run's actual local locations:

```powershell
$RunId = '<NEW_DISPOSABLE_PROJECT_RUN_ID>'
$StateDb = '<LOCAL_WORKFLOW_STATE_DB>'
$RunsRoot = '<LOCAL_PROJECT_RUNS_ROOT>'
$DataAnalysisSourceRoot = '<CLEAN_PINNED_DATA_ANALYSIS_CHECKOUT>'
$DataAnalysisProjectRoot = '<EXISTING_DATA_ANALYSIS_PROJECT_WITH_ARTIFACT_REGISTRY>'
```

Build the pre-binding Inventory. This is read-only and provides the exact target ID
against which a source claim will be tested:

```powershell
python -m pipeline_contracts.cli project structure-inventory $RunId --state-db $StateDb --output-root $RunsRoot
$RunRoot = Join-Path $RunsRoot $RunId
$Inventory = Get-Content -Raw (Join-Path $RunRoot 'structure_inventory.json') | ConvertFrom-Json
$Inventory.targets | Select-Object target_id, name, composition, atom_count, parameters, status | Format-List
```

Inspect the output and set `$CuTargetId` to the target representing the Cu13 finite
cluster. Do not guess or copy a target ID from another Run:

```powershell
$CuTargetId = '<EXACT_TARGET_ID_FROM_THIS_RUN_INVENTORY>'
if (-not ($Inventory.targets | Where-Object { $_.target_id -eq $CuTargetId })) { throw 'Target ID is not in this Run Inventory' }
```

## 2. Bind the existing DOCX and PDF Artifacts by claim

The two existing Artifact identities are:

| Source | Data_analysis Artifact ID | expected SHA-256 |
|---|---|---|
| DOCX plan | `ART-E438DC49CFF44C83` | `39b9573f7c4a0e7acb5310546b8422fdad2059cbe14b1b8174ce46c1c0386315` |
| PDF source | `ART-3B045D7D61BA4FBB` | `64071af2b1e46cb0705f29a53ae29768e018993b10039a119a732118e78da06e` |

The binding request supplies only Artifact IDs and the target/field relation. The
expected shape value (`icosahedron`) and target composition (`Cu13`) are read from
this Run's pre-binding Inventory; do not place claim values, excerpts, locators, or
document paths in the JSON. Both independent sources are checked for the same claim;
a non-supporting PDF page does not cancel a positive DOCX paragraph (and vice versa).

```powershell
$BindingPath = Join-Path $RunRoot 'secondary-evidence-issue234.json'
$Binding = @{
  sources = @(
    @{
      source_id = 'issue234-plan-docx'
      source_type = 'document'
      artifact_id = 'ART-E438DC49CFF44C83'
      claim_bindings = @(@{ target_id = $CuTargetId; field_path = 'systems.Cu-20.cluster.shape' })
    },
    @{
      source_id = 'issue234-literature-pdf'
      source_type = 'document'
      artifact_id = 'ART-3B045D7D61BA4FBB'
      claim_bindings = @(@{ target_id = $CuTargetId; field_path = 'systems.Cu-20.cluster.shape' })
    }
  )
}
$Json = ConvertTo-Json -InputObject $Binding -Depth 10
[System.IO.File]::WriteAllText($BindingPath, $Json, (New-Object System.Text.UTF8Encoding($false)))
$ManifestSha = (Get-FileHash (Join-Path $RunRoot 'manifest.json') -Algorithm SHA256).Hash.ToLowerInvariant()
python -m pipeline_contracts.cli project bind-secondary-evidence $RunId --state-db $StateDb --output-root $RunsRoot --binding-json $BindingPath --expected-manifest-sha256 $ManifestSha --data-analysis-source-root $DataAnalysisSourceRoot --data-analysis-project-root $DataAnalysisProjectRoot
```

The command must report `SECONDARY_EVIDENCE_BOUND`, revision `1`, the expected
number of generated rows and per-claim support counts. It re-reads the pinned
Data_analysis Artifact records and resolver paths and rechecks the real file bytes,
basename, size and SHA-256 before parsing.

## 3. Rebuild Evidence Review and Inventory from that same Run

```powershell
python -m pipeline_contracts.cli project evidence-review $RunId --state-db $StateDb --output-root $RunsRoot
python -m pipeline_contracts.cli project structure-inventory $RunId --state-db $StateDb --output-root $RunsRoot
$Inventory = Get-Content -Raw (Join-Path $RunRoot 'structure_inventory.json') | ConvertFrom-Json
$CuTarget = $Inventory.targets | Where-Object { $_.target_id -eq $CuTargetId }
$CuTarget | Select-Object target_id, status, evidence_status, source_evidence_ids, source_evidence_refs, blocking_reasons | Format-List
```

Acceptance checks:

1. The retained `manifest.json` bytes and SHA-256 are unchanged from before binding;
   `evidence_sources` and generated rows exist only in the separate immutable
   `secondary_evidence_bindings/binding_revision_0001.json` record and its in-memory
   overlay.
2. The generated DOCX Evidence row uses the actual parser paragraph/table locator;
   the PDF row, when supported, uses a real page locator. A page/paragraph with no
   matching content creates no EvidenceRef.
3. A row for shape must contain the exact Inventory shape value and composition in
   the same parser block/page. The Issue #227 historical paragraph-17 identifier
   `docx-art-e438dc49cff44c83-paragraph-17` must not be synthesized or aliased.
4. Only refs for the explicit `$CuTargetId` claim appear on that Inventory target;
   unrelated pages/paragraphs are not attached globally.
5. If at least one bound source supports the exact claim, the target can proceed to
   a freshly generated CandidateSet using all of that target's exact
   `source_evidence_refs`. The CandidateSet-bound Selection must pass the unchanged
   exact EvidenceRef equality gate.
6. If neither source supports the claim, the target must remain
   `MISSING_SOURCE_EVIDENCE` with `SOURCE_EVIDENCE_MISSING`; do not create a
   CandidateSet or record a Selection. That is a correct fail-closed result, not a
   test failure to be worked around.

## 4. Append-only and tamper checks

On a separate synthetic Run, bind one source, retain the exact bytes of
`binding_revision_0001.json`, then append a second distinct Artifact source using a
new `source_id`. Confirm revision `2` references revision 1's `binding_sha256` and
that revision 1 remains byte-for-byte unchanged. Modify a copy of a binding row or
its custody SHA and confirm subsequent Evidence Review/Inventory reconstruction
fails closed on the binding-chain digest. Also confirm a cross-Run target ID, a
wrong Artifact SHA, an outside/symlink resolver path, or a duplicate Artifact/source
identity is rejected before a new revision is written.

## Safety boundary

This acceptance does not submit Owner DecisionRecords, call a Builder, approve or
freeze a scientific model, register new Artifacts, create a CalculationPlan, or
launch DFT/HPC work. Keep all real documents, TOML, Manifest data, Evidence excerpts,
coordinates and local filesystem paths on the user's machine. Publish only
redacted status/diagnostic summaries and synthetic test evidence to GitHub.
