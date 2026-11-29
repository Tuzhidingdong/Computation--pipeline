# Local Agent acceptance - Section A: real input SHA verification + project start-resolved
# Pinned Pipeline PR #15 head: 19e86b85a81da9dab0f8e065effdbb5e01a40a21
$ErrorActionPreference = 'Continue'
$root = 'F:\cp2k practical\outputs\local_e2e_hpc_20261129'
$repo = "$root\checkouts\pipeline_pr15"
$resolved = 'F:\cp2k practical\outputs\wp1_resolution_20261128\manifest_wp1_resolved.json'
$parent   = 'F:\cp2k practical\hyy\real_docx_data_analysis_acceptance_20261128\outputs\project-1020e2056fa24f06\manifest.json'
$docx     = 'F:\cp2k practical\hyy\real_docx_data_analysis_acceptance_20261128\inputs\CORR_DFT_Computational_Plan_v4.1_Frozen.docx'
$state = "$root\section_a\workflow.sqlite"
$out   = "$root\section_a\project_runs"
$logs  = "$root\logs"
New-Item -ItemType Directory -Force (Split-Path $state), $out, $logs | Out-Null
Set-Location $repo
"=== checkout identity ==="
"HEAD: $(git rev-parse HEAD)"
"STATUS_PORCELAIN: [$(git status --porcelain)]"
"=== input SHA-256 (before) ==="
Get-FileHash -Algorithm SHA256 -LiteralPath $resolved, $parent, $docx | ForEach-Object { "$($_.Hash.ToLower())  $($_.Path)" }
$base = @('-m','pipeline_contracts.cli','project','start-resolved',$resolved,
  '--parent-manifest-file',$parent,
  '--docx-file',$docx,
  '--project-id','corr_dft_v4_1',
  '--project-profile','.\projects\corr_dft_v4_1\project_profile.json',
  '--expected-resolved-manifest-sha256','b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c',
  '--expected-parent-manifest-sha256','89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa',
  '--expected-frozen-docx-sha256','eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6',
  '--state-db',$state,'--output-root',$out)
"=== command ==="
"python $([string]::Join(' ', $base))"
$startText = (& python @base 2>&1 | Out-String)
$startCode = $LASTEXITCODE
$startText | Out-File -FilePath "$logs\section_a_start_resolved.txt" -Encoding utf8
"START_EXIT=$startCode"
$startObj = $startText | ConvertFrom-Json
$runId = $startObj.project_run_id
"PROJECT_RUN_ID=$runId"
foreach ($action in @('status','review','report')) {
  $sub = @('-m','pipeline_contracts.cli','project',$action,$runId,'--state-db',$state,'--output-root',$out)
  "python $([string]::Join(' ', $sub))"
  $t = (& python @sub 2>&1 | Out-String)
  $c = $LASTEXITCODE
  $t | Out-File -FilePath "$logs\section_a_$action.txt" -Encoding utf8
  "${action}_EXIT=$c"
}
"=== input SHA-256 (after) ==="
Get-FileHash -Algorithm SHA256 -LiteralPath $resolved, $parent, $docx | ForEach-Object { "$($_.Hash.ToLower())  $($_.Path)" }
"=== run tree ==="
Get-ChildItem -LiteralPath $out -Recurse -File | ForEach-Object { "$($_.FullName)" }
