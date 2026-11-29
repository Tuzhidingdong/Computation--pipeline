$ErrorActionPreference='Continue'
$root='F:\cp2k practical\outputs\cp_pr23_20261129'
$repo="$root\checkouts\t3"
$logs="$root\logs"
$env:TEMP='C:\t'; $env:TMP='C:\t'
New-Item -ItemType Directory -Force C:\t,$logs | Out-Null
Set-Location $repo
"=== ENVIRONMENT ===" | Tee-Object -FilePath "$logs\environment.txt" -Append
"WINDOWS=$((Get-CimInstance Win32_OperatingSystem).Caption) build=$((Get-CimInstance Win32_OperatingSystem).BuildNumber)" | Tee-Object -FilePath "$logs\environment.txt" -Append
"PYTHON=$(python --version 2>&1)" | Tee-Object -FilePath "$logs\environment.txt" -Append
"PYTEST=$(python -c 'import pytest; print(pytest.__version__)')" | Tee-Object -FilePath "$logs\environment.txt" -Append
"ASE=$(python -c 'import ase; print(ase.__version__)')" | Tee-Object -FilePath "$logs\environment.txt" -Append
"PYTEST_PATH=$(python -c 'import pytest; print(pytest.__file__)')" | Tee-Object -FilePath "$logs\environment.txt" -Append
"ASE_PATH=$(python -c 'import ase; print(ase.__file__)')" | Tee-Object -FilePath "$logs\environment.txt" -Append
foreach($n in @('t3','t2','combo')){ "$n HEAD=$(git -C "$root\checkouts\$n" rev-parse HEAD) STATUS=[$(git -C "$root\checkouts\$n" status --porcelain)]" | Tee-Object -FilePath "$logs\environment.txt" -Append }
"=== T3 PYTEST ==="
$t=(& python -m pytest -q tests/scientific_planning/test_structure_generation_adapter.py 2>&1 | Out-String); $c=$LASTEXITCODE
$t | Out-File -FilePath "$logs\t3_focused_pytest.txt" -Encoding utf8
"T3_PYTEST_EXIT=$c"
($t -split "`n" | Select-Object -Last 25) -join "`n"
"=== T3 ASE PATHS PROBE ==="
$t2=(& python "$root\reports\ase_paths_probe.py" $repo "$root\artifacts\t3" 2>&1 | Out-String); $c2=$LASTEXITCODE
$t2 | Out-File -FilePath "$logs\t3_ase_probe.txt" -Encoding utf8
"T3_PROBE_EXIT=$c2"
$t2
