# Windows Local Acceptance Runbook — Native Literature Acquisition

## 1. Safety boundary

This acceptance uses only the user's own authorized WebVPN account and normal
publisher access. It must not bypass CAPTCHA, 403/429 restrictions, account
quotas, paywalls or publisher terms. Stop a publisher test on an access-denial,
challenge or rate-limit result and retain the diagnostic.

Never copy Cookie values into PowerShell history, issue text, console output,
screenshots, logs, Git, GitHub Actions, PR attachments or Data_analysis
artifacts. Never upload the Cookie JSON file. Use the Pipeline's isolated
temporary Edge/Chromium profile; do not export or open the user's daily browser
profile.

The current PR #9 acceptance is synthetic and offline: it does not connect to
a publisher, WebVPN or Cookie account. Mock API E2E and the pinned real
Data_analysis API integration test are reported separately. The WebVPN section
below is a later, separately authorized acceptance and is not part of this
synthetic API verification.


## 2. Prepare the exact Data_analysis PR #11 checkout

PR #11 is still a Draft and is not merged into Data_analysis `main`. The
Pipeline integration factory intentionally refuses another version. From a
PowerShell window:

~~~powershell
Set-Location <WORKSPACE>
git clone https://github.com/Tuzhidingdong/Data_analysis.git Data_analysis_PR11
Set-Location Data_analysis_PR11
git fetch origin 1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11
git checkout --detach 1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11
git rev-parse HEAD
git status --porcelain
Set-Location ..\Computation--pipeline
~~~

The output of `git rev-parse HEAD` must be exactly
`1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11`, and `git status --porcelain`
must be empty. Do not use the default
Data_analysis checkout or assume the main branch includes the three PR #11
functions. Keep this checkout separate from the existing Data_analysis
project workspace. The workspace passed as `--data-analysis-project-root` must be the
existing project whose original/derived data and Artifact registry are to be reused.

## 3. Install Pipeline dependencies

From the Pipeline repository root in PowerShell:

~~~powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-literature-acquisition.txt
~~~

Edge is auto-discovered on Windows. To use a specific Edge or Chromium binary,
set browser_executable in the local config. No daily user profile path is
accepted as a browser profile setting; the implementation always creates a
new temporary --user-data-dir.

## 4. Prepare a local-only configuration

Copy the example:

~~~powershell
Copy-Item .pipeline\literature-acquisition.local.example.json .pipeline\literature-acquisition.local.json
New-Item -ItemType Directory -Force .pipeline\webvpn-cookies | Out-Null
~~~

Edit only the local file. Supply:

- your institution's actual portal_url;
- the WebVPN resource IDs for Elsevier, Wiley and IOP/ECS from your own portal;
- an optional explicit Edge executable path;
- your desired local output location and safe request delays;
- the desired local output location and safe request delays.

No Cookie or WebVPN setting is required for sections 2–5 or for the synthetic
Data_analysis integration test. These values are used only by a later
separately authorized publisher acceptance.

The example deliberately contains no UCAS URL or institution resource IDs.
A resource ID must not be copied from another organization.

Put one Cookie-Editor JSON export per authorized account in the configured
Cookie directory. The supported formats are either a top-level Cookie array
or an object containing a cookies array. Keep the files local. The Pipeline
reads values only for CDP Cookie injection.

Check that no Cookie file is tracked:

~~~powershell
git status --short
git check-ignore .pipeline\webvpn-cookies\account01.json
git check-ignore .pipeline\literature-acquisition.local.json
~~~

If either command does not report the path as ignored, stop and correct the
local ignore rule before proceeding.

## 5. Run the synthetic real-API integration test without a browser

The first command below uses synthetic PDF/SI ZIP files and a temporary
Data_analysis project workspace. It exercises the actual functions in the
pinned PR #11 checkout. It does not start Edge, access a publisher, read a
Cookie, or perform a real literature download.

~~~powershell
$env:PIPELINE_DATA_ANALYSIS_SOURCE_ROOT = (Resolve-Path ..\Data_analysis_PR11).Path
# Keep both Windows temp variables and pytest's temp root short to avoid WinError 206.
$oldTemp = $env:TEMP; $oldTmp = $env:TMP
New-Item -ItemType Directory -Force C:\t | Out-Null
$env:TEMP = 'C:\t'; $env:TMP = 'C:\t'
try {
    python -m pytest -q --basetemp C:\t\da-api tests/integration/test_data_analysis_pr11_artifact_chain.py
    if ($LASTEXITCODE -ne 0) { throw "Real Data_analysis API integration failed: exit $LASTEXITCODE" }
} finally {
    $env:TEMP = $oldTemp; $env:TMP = $oldTmp
    Remove-Item Env:PIPELINE_DATA_ANALYSIS_SOURCE_ROOT
}
~~~

Run the distinct offline Mock and preprocessing regressions:

~~~powershell
python -m pytest -q tests/test_data_analysis_factory.py
python -m pytest -q tests/test_literature_acquisition.py
python -m pytest -q tests/test_source_preprocessor.py tests/test_preprocessing_pipeline.py
~~~

The real API integration test must report PASS rather than skip to count as
real API evidence. If the pinned checkout is not configured, it is expected to
skip; that is not a successful real API verification. Mock results remain
labelled MOCK and do not count as real Data_analysis custody.

Review local config values only. No Cookie content is needed for this test.

## 6. Run the optional publisher/WebVPN acceptance

Use an existing Project Run ID, current Project Profile and existing Pipeline
state database. Example:

~~~powershell
python -m pipeline_contracts.cli project research <PROJECT_RUN_ID> --state-db .pipeline\workflow.sqlite --output-root runs --project-profile .pipeline\project_profile.json --literature-config .pipeline\literature-acquisition.local.json --full-text
~~~

This runs metadata search first, then selects up to
max_full_text_candidates supported publisher records. It does not create a
new workflow or state database.

For real Data_analysis Artifact registration, also supply the named pinned
factory, the exact source checkout, and the existing Data_analysis project
workspace. For this purpose, source checkout and project workspace are not
interchangeable:

~~~powershell
python -m pipeline_contracts.cli project research <PROJECT_RUN_ID> --state-db .pipeline\workflow.sqlite --output-root runs --project-profile .pipeline\project_profile.json --literature-config .pipeline\literature-acquisition.local.json --full-text --integration-factory pipeline_contracts.integrations.data_analysis:build_data_analysis_integration --data-analysis-source-root ..\Data_analysis_PR11 --data-analysis-project-root <EXISTING_DATA_ANALYSIS_PROJECT>
~~~

The factory confirms the exact Git commit, imported module origins and public
API signatures. For every original MAIN/SI file, Pipeline calls
`register_inputs(source_class="literature_document")`, requires exactly one
Artifact ID, calls `resolve_artifact_path`, and verifies the resolved SHA
before preprocessing. Preprocessed files are staged below Data_analysis
`data/derived`, registered with the original IDs as parents, and verified
again through the resolver. Literature Evidence Package and Dossier JSON are
separately registered as derived Artifacts and their IDs/SHA plus parent IDs
are saved in the existing WorkflowStore Dossier metadata. The Dossier
canonical SHA, Dossier file SHA and Literature Evidence Package SHA are
different fields and must not be substituted for one another.

The JSON Artifact format defaults to Data_analysis `json_records`.
Unknown text/media formats are left as Data_analysis's own detected
`unknown` rather than labelled with an invented type. If the factory cannot
validate the pinned API, the result must be `DATA_ANALYSIS_API_UNAVAILABLE`
or the affected records remain `LOCAL_UNREGISTERED`; a Fake fallback is
forbidden.

Without that existing API, expect LOCAL_UNREGISTERED. This is a valid
degraded mode, not a failed download and not a fake Artifact ID.

## 7. Inspect physical output

Inspect:

- runs/<project-run>/literature_acquisition/acquisition_report.json
- Data_analysis project `registry/artifacts/<artifact_id>.json` records
- Data_analysis project `data/original_received/` original MAIN/SI files
- Data_analysis project `data/derived/pipeline_literature/` parsed outputs,
  Literature Evidence Packages and Dossier JSON
- runs/<project-run>/literature_acquisition/raw/
- runs/<project-run>/literature_acquisition/source_packages/<doi-key>/01_preprocessing/
- the latest scientific_research/<dossier-id>/decision_dossier.json
- the latest scientific_research/<dossier-id>/decision_dossier.md

For each acquired paper, verify:

1. The original MAIN PDF is physically present and opens in a PDF reader.
2. Its SHA-256 in the report and Source Package matches the local file.
3. The page count equals the count shown by a PDF reader.
4. SI, when discovered, is physically present; ZIP/DOCX/PDF type is correct.
5. If SI is absent, MAIN remains in the package and the status is
   FULL_TEXT_ONLY or PARTIAL, depending on the ResearchPlan dependency.
6. The package contains main_analysis.md, si_analysis.md, page_text/,
   extracted_tables/, extracted_figures/, supplementary/, source_files/,
   evidence_index.json and PREPROCESSING_QC_REPORT.md.
7. The original MAIN/SI file SHA-256 values are preserved under source_files/;
   preprocessing did not overwrite the downloads.
8. Each page/table/figure evidence item retains source SHA-256 and its page,
   table or figure locator.
9. Each MAIN/SI original Artifact ID resolves to bytes with the exact
   downloaded SHA-256; an SI ZIP stays registered as the original archive.
10. Every registered derived Artifact lives below data/derived, lists the
    correct original parent IDs, and resolver-returns the registered SHA.
11. Literature Evidence Package Artifact and Dossier Artifact records list
    their parent IDs; their resolver SHA matches the staged files.
12. WorkflowStore Dossier metadata records the Dossier Artifact ID/SHA,
    Literature Evidence Package Artifact IDs/SHA and raw source Artifact IDs.
13. Dossier canonical SHA, actual JSON file SHA and Evidence Package SHA are
    distinct and independently verified.
14. Any ArtifactRef names a real Data_analysis Artifact ID whose resolved bytes
    have the same SHA-256. If registration failed or was not configured, the
    report says LOCAL_UNREGISTERED and evidence contains no fake Artifact ID.
15. Figure/image entries say NOT_PERFORMED for visual interpretation. The
    existence of a crop is not a scientific interpretation.

Scanned pages must be listed in QC as warnings. There is no OCR in this stage.
An unavailable GROBID service must result in UNAVAILABLE_FALLBACK and
PyMuPDF fallback, not a failure to identify the source PDF as readable.

## 8. Verify isolation and cleanup

After the run:

- Confirm no Pipeline literature CDP browser process remains.
- Confirm temporary pipeline-literature-cdp-* directories have been removed.
- Confirm the user's normal Edge profile and normal Edge sessions were not
  modified or logged out.
- Confirm Cookie JSON files remain in their local Cookie directory and are
  absent from git status, Acquisition Reports, Dossiers and Artifact
  registrations.
- Confirm the report contains public publisher URLs, not tokenized WebVPN
  proxy URLs.

If a browser process/profile remains, stop further runs and preserve only
non-secret diagnostics (PID, timestamp, process image name, temporary-profile
directory name with no Cookie data) for review.

## 9. Acceptance record

Record the Project Run ID, Pipeline commit SHA, publisher, DOI, retrieval
status, MAIN/SI physical paths, MAIN/SI SHA-256, page count, Source Package ID
and SHA-256, preprocessing QC status, Artifact registration status and
Evidence IDs. Do not include Cookie account filenames or contents, proxy
tokens, session headers or unpublished paper files in the acceptance record.

This runbook does not authorize model approval, scientific decision approval,
CP2K/HPC execution or any calculation launch.
