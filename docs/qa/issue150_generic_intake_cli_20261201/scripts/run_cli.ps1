$ErrorActionPreference='Continue'
$root='F:\cp2k practical\outputs\cp_issue150_20261201'
$src="$root\src"
$fx="$src\tests\fixtures\intake_generalization\synthetic_scalar_grid"
$work="$root\cli_run"
$packdir="$work\schema-packs"; New-Item -ItemType Directory -Force $packdir | Out-Null
Copy-Item "$fx\schema_pack.json" "$packdir\synthetic.schema-pack.json" -Force
Set-Location $src

function RunOut($label,$cmdArgs){
  $t=(& python @cmdArgs 2>&1 | Out-String); $c=$LASTEXITCODE
  $t | Out-File -FilePath "$root\logs\$label.txt" -Encoding utf8
  "$label EXIT=$c"
  ($t -split "`n" | Select-Object -First 30) -join "`n"
}

$common=@('--schema-pack-dir',$packdir,'--schema-pack-id','synthetic.scalar-grid-metadata','--schema-pack-version','0.1.0','--project-profile',"$fx\project_profile.json",'--profile-version','0.1.0')
RunOut 'cli_generate' (@('-m','pipeline_contracts.cli','generate-intake-template') + $common + @('--output',"$work\generated.toml"))
RunOut 'cli_compile' (@('-m','pipeline_contracts.cli','compile-intake',"$fx\owner_intake.toml") + $common + @('--output',"$work\manifest.json"))
foreach($cmd in @('generate-intake-template','compile-intake','compile-v41-intake','compile-v41-docx')){
  RunOut "help_$cmd" @('-m','pipeline_contracts.cli',$cmd,'--help')
}
