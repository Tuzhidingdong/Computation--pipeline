$ErrorActionPreference='Continue'
$root='F:\cp2k practical\outputs\cp_issue160_20261201'
$src="$root\src"
$env:TEMP='C:\t'; $env:TMP='C:\t'; $env:PYTHONDONTWRITEBYTECODE='1'
New-Item -ItemType Directory -Force C:\t,"$root\logs" | Out-Null
Set-Location $src

function Run($label,$cmdArgs){
  $t=(& python @cmdArgs 2>&1 | Out-String); $c=$LASTEXITCODE
  $t | Out-File -FilePath "$root\logs\$label.txt" -Encoding utf8
  "$label EXIT=$c"
  ($t -split "`n" | Select-Object -Last 12) -join "`n"
}

"=== focused ==="
Run 'focused_cli' @('-m','pytest','-q','tests/intake_generalization/test_intake_cli.py')
"=== legacy nodes ==="
Run 'legacy_nodes' @('-m','pytest','-q',
  'tests/intake_generalization/test_cross_domain_acceptance.py::test_python_compile_v41_intake_api_and_cli_remain_compatible',
  'tests/intake_generalization/test_cross_domain_acceptance.py::test_legacy_docx_python_compiler_and_compile_v41_docx_cli_remain_independent',
  'tests/intake_generalization/test_cross_domain_acceptance.py::test_checked_in_template_manifest_roundtrip_and_planner_inventory_selection_handoff')
"=== intake regression ==="
Run 'intake_regression' @('-m','pytest','-q','tests/intake_generalization','tests/test_v41_intake_compiler.py')
"=== compileall ==="
Run 'compileall' @('-m','compileall','-q','pipeline_contracts','tests')
