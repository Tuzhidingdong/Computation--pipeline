import hashlib, json, os, shutil, subprocess, sys, tomllib
from pathlib import Path

ROOT = Path(r"F:\cp2k practical\outputs\cp_issue160_20261201")
SRC = ROOT / "src"
FIXTURE = SRC / "tests" / "fixtures" / "intake_generalization" / "synthetic_scalar_grid"
WORK = ROOT / "cli_run"
REG = WORK / "schema-packs"
WORK.mkdir(parents=True, exist_ok=True)
REG.mkdir(parents=True, exist_ok=True)

# copy schema pack as discoverable filename
src_pack = FIXTURE / "schema_pack.json"
dst_pack = REG / "synthetic.schema-pack.json"
shutil.copyfile(src_pack, dst_pack)
pack = json.loads(dst_pack.read_text(encoding="utf-8"))
pack_id = pack["schema_pack_id"]
pack_ver = pack["schema_pack_version"]
profile = FIXTURE / "project_profile.json"

results = {
    "schema_pack_id": pack_id,
    "schema_pack_version": pack_ver,
    "runs": [],
}
for i in (1, 2):
    out = WORK / f"generated_{i}.toml"
    cmd = [sys.executable, "-m", "pipeline_contracts.cli", "generate-intake-template",
           "--schema-pack-dir", str(REG),
           "--schema-pack-id", pack_id,
           "--schema-pack-version", pack_ver,
           "--project-profile", str(profile),
           "--profile-version", "0.1.0",
           "--output", str(out)]
    proc = subprocess.run(cmd, cwd=str(SRC), capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    stdout = proc.stdout
    parsed = None
    err = None
    try:
        parsed = json.loads(stdout)
    except Exception as e:
        err = str(e)
    raw = out.read_bytes() if out.exists() else b""
    raw_sha = hashlib.sha256(raw).hexdigest()
    toml_ok = False
    toml_err = None
    try:
        tomllib.loads(raw.decode("utf-8"))
        toml_ok = True
    except Exception as e:
        toml_err = str(e)
    run = {
        "index": i,
        "command": cmd,
        "exit_code": proc.returncode,
        "stdout": stdout,
        "stderr": proc.stderr,
        "stdout_json_parse_error": err,
        "stdout_template_sha256": (parsed or {}).get("template_sha256"),
        "raw_bytes_sha256": raw_sha,
        "sha_match": (parsed or {}).get("template_sha256") == raw_sha,
        "output_size": len(raw),
        "crlf_count": raw.count(b"\r\n"),
        "lf_count": raw.count(b"\n"),
        "toml_parse_ok": toml_ok,
        "toml_parse_error": toml_err,
        "output_path": str(out),
    }
    results["runs"].append(run)

r1, r2 = results["runs"]
results["determinism"] = {
    "raw_bytes_identical": Path(r1["output_path"]).read_bytes() == Path(r2["output_path"]).read_bytes(),
    "reported_hashes_identical": r1["stdout_template_sha256"] == r2["stdout_template_sha256"],
    "both_sha_match": r1["sha_match"] and r2["sha_match"],
    "both_exit_0": r1["exit_code"] == 0 and r2["exit_code"] == 0,
    "both_toml_ok": r1["toml_parse_ok"] and r2["toml_parse_ok"],
}
results["overall_pass"] = all(results["determinism"].values())

out_path = ROOT / "reports" / "cli_subprocess_evidence.json"
out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps({
    "overall_pass": results["overall_pass"],
    "determinism": results["determinism"],
    "run1_sha_match": r1["sha_match"], "run2_sha_match": r2["sha_match"],
    "run1_raw_sha": r1["raw_bytes_sha256"], "run1_declared": r1["stdout_template_sha256"],
    "crlf": r1["crlf_count"], "lf": r1["lf_count"],
}, indent=2))
