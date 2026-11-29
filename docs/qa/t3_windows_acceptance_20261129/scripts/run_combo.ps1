$ErrorActionPreference='Continue'
$root='F:\cp2k practical\outputs\cp_pr23_20261129'
$repo="$root\checkouts\combo"
$logs="$root\logs"
$env:TEMP='C:\t'; $env:TMP='C:\t'
Set-Location $repo
"HEAD=$(git rev-parse HEAD) STATUS=[$(git status --porcelain)]"
"=== COMBO PYTEST ==="
$t=(& python -m pytest -q tests/scientific_planning/test_structure_generation_adapter.py tests/scientific_planning/test_model_recipe_planner.py 2>&1 | Out-String); $c=$LASTEXITCODE
$t | Out-File -FilePath "$logs\combo_focused_pytest.txt" -Encoding utf8
"COMBO_PYTEST_EXIT=$c"
($t -split "`n" | Select-Object -Last 30) -join "`n"
"=== COMBO ASE PATHS PROBE ==="
$t2=(& python "$root\reports\ase_paths_probe.py" $repo "$root\artifacts\combo" 2>&1 | Out-String); $c2=$LASTEXITCODE
$t2 | Out-File -FilePath "$logs\combo_ase_probe.txt" -Encoding utf8
"COMBO_PROBE_EXIT=$c2"
$t2
"=== COMBO PLANNER PROBE ==="
$t3=(& python "$root\reports\planner_probe.py" $repo "$root\artifacts\combo" 2>&1 | Out-String); $c3=$LASTEXITCODE
$t3 | Out-File -FilePath "$logs\combo_planner_probe.txt" -Encoding utf8
"COMBO_PLANNER_EXIT=$c3"
$t3
"=== POST GIT STATUS ==="
"HEAD=$(git rev-parse HEAD) STATUS=[$(git status --porcelain)]"
