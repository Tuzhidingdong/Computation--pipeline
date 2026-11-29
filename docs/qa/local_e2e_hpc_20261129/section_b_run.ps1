# Local Agent acceptance - Section B: PR #19 real generate-models call on the production run
# Pinned heads: pipeline b0b6d6d..., Data_analysis 1edf2d2..., chem-scitoolkit fcdb040...
$ErrorActionPreference = 'Continue'
$root = 'F:\cp2k practical\outputs\local_e2e_hpc_20261129'
$pr19 = "$root\checkouts\pipeline_pr19"
$daSrc = "$root\checkouts\da"
$cstSrc = "$root\checkouts\chem"
$runId = 'project-3b1b9d79f0a24618'
$state = "$root\section_a\workflow.sqlite"
$out = "$root\section_a\project_runs"
$runDir = "$out\$runId"
$daProject = "$root\section_b\da_project"
$logs = "$root\logs"
New-Item -ItemType Directory -Force $daProject, $logs | Out-Null
Set-Location $pr19
"=== pinned checkout identity ==="
"PR19_HEAD=$(git rev-parse HEAD)"
"PR19_STATUS=[$(git status --porcelain)]"
"DA_HEAD=$(git -C $daSrc rev-parse HEAD)"
"DA_STATUS=[$(git -C $daSrc status --porcelain)]"
"CST_HEAD=$(git -C $cstSrc rev-parse HEAD)"
"CST_STATUS=[$(git -C $cstSrc status --porcelain)]"

function Snapshot($dir) {
  if (-not (Test-Path $dir)) { return @{} }
  $map = @{}
  Get-ChildItem -LiteralPath $dir -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
    $map[$_.FullName] = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLower()
  }
  return $map
}
$before = Snapshot $runDir
$beforeDa = Snapshot $daProject

$config = "$root\reports\model_generation_config.diagnostic.json"
$args19 = @('-m','pipeline_contracts.cli','project','generate-models',$runId,
  '--state-db',$state,'--output-root',$out,
  '--model-generation-config',$config,
  '--integration-factory','pipeline_contracts.integrations.data_analysis:build_data_analysis_integration',
  '--data-analysis-source-root',$daSrc,
  '--data-analysis-project-root',$daProject)
"=== command ==="
"python $([string]::Join(' ', $args19))"
$text = (& python @args19 2>&1 | Out-String)
$code = $LASTEXITCODE
$text | Out-File -FilePath "$logs\section_b_generate_models.txt" -Encoding utf8
"GENERATE_MODELS_EXIT=$code"
"GENERATE_MODELS_STDOUT_STDERR:"
$text

$after = Snapshot $runDir
$afterDa = Snapshot $daProject
$newRun = @($after.Keys | Where-Object { -not $before.ContainsKey($_) })
$newDa = @($afterDa.Keys | Where-Object { -not $beforeDa.ContainsKey($_) })
$changed = @($after.Keys | Where-Object { $before.ContainsKey($_) -and $before[$_] -ne $after[$_] })
"NEW_RUN_FILES=$($newRun.Count)"
$newRun | ForEach-Object { "  NEW: $_" }
"CHANGED_RUN_FILES=$($changed.Count)"
$changed | ForEach-Object { "  CHANGED: $_" }
"NEW_DA_PROJECT_FILES=$($newDa.Count)"
$newDa | ForEach-Object { "  NEW_DA: $_" }
$summary = @{
  generate_models_exit = $code
  stdout_stderr = $text
  new_run_files = $newRun
  changed_run_files = $changed
  new_da_project_files = $newDa
  pr19_head = (git rev-parse HEAD)
  da_head = (git -C $daSrc rev-parse HEAD)
  cst_head = (git -C $cstSrc rev-parse HEAD)
} | ConvertTo-Json -Depth 8
$summary | Out-File -FilePath "$root\reports\section_b_results.json" -Encoding utf8
