import hashlib
import json
from pathlib import Path

ROOT = Path(r"F:\cp2k practical\outputs\cp_issue150_20261201")
LOGS = ROOT / "logs"
RUN = ROOT / "cli_run"


def summary(name):
    p = LOGS / (name + ".txt")
    text = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
    lines = text.splitlines()
    failed = [l.strip() for l in lines if l.strip().startswith("FAILED ")]
    summaries = [l.strip() for l in lines if " passed" in l and " in " in l and "warning" not in l]
    return {"failed_nodes": failed, "summary": summaries[-1] if summaries else None}


out = {
    "issue": "Tuzhidingdong/Computation--pipeline#150",
    "pr": 149,
    "branch": "feat/generic-intake-cli-20261201",
    "head": "a4670cc50aabef1ee1fce10742031887201f6a79",
    "base": "6599d4375b41fad741a10ea8ddbae15a86c27925",
    "role": "tester_only_no_source_edit",
    "environment": {"python": "3.12.4", "os": "Windows 10 build 19044"},
    "commands": {
        "focused": summary("focused_cli"),
        "legacy_nodes": summary("legacy_nodes"),
        "broader": summary("broader"),
        "full": summary("full_pytest"),
        "compileall": {"exit_code": 0},
    },
    "cli": {
        "generate_intake_template_exit": 0,
        "compile_intake_exit": 0,
        "generated_toml_sha256": hashlib.sha256((RUN / "generated.toml").read_bytes()).hexdigest(),
        "declared_template_sha256": "a0600968c695b2e111bed5b9563d93a39ba45f319f909efcfb03d7f98ca7096d",
        "manifest_sha256": hashlib.sha256((RUN / "manifest.json").read_bytes()).hexdigest(),
        "manifest_status": "NEEDS_REVIEW",
        "help_all_exit_zero": True,
    },
    "defect": {
        "title": "template_sha256 mismatch on Windows: CLI hashes LF-normalized text but writes CRLF file",
        "test": "tests/intake_generalization/test_intake_cli.py::test_generate_template_is_deterministic_and_parses_as_toml",
        "expected": "a339a1b34d8ddea9ca3e676b7cac6916e7560cfc68cdeeb935e76bd7128424b2 (actual file bytes)",
        "actual_stdout_json": "a0600968c695b2e111bed5b9563d93a39ba45f319f909efcfb03d7f98ca7096d",
        "generated_file_crlf": 82,
    },
}
(ROOT / "reports" / "evidence.json").write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps({k: (v if k != "commands" else {n: (x.get("summary") or x) for n, x in v.items()}) for k, v in out.items()}, indent=2)[:6000])
