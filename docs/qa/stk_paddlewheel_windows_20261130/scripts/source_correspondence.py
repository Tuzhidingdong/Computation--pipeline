import hashlib
import io
import json
import tarfile
from pathlib import Path

ROOT = Path(r"F:\cp2k practical\outputs\cp_issue71_20261130")
SP = ROOT / "venv311" / "Lib" / "site-packages"
SD = ROOT / "artifacts" / "sdist" / "stk-2026.10.25.0.tar.gz"
EX = ROOT / "artifacts" / "sdist_extract"
INSTALLED = SP / "stk"
EX.mkdir(parents=True, exist_ok=True)

with tarfile.open(SD, "r:gz") as tf:
    for m in tf.getmembers():
        parts = m.name.split("/")
        if len(parts) < 4 or parts[1] != "src" or parts[2] != "stk":
            continue
        m.name = "/".join(parts[2:])
        target = EX / m.name
        if m.isdir():
            target.mkdir(parents=True, exist_ok=True)
        elif m.isfile():
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(m)
            if src:
                target.write_bytes(src.read())

match = mismatch = missing = 0
examples = []
for p in INSTALLED.rglob("*.py"):
    rel = p.relative_to(INSTALLED)
    src = EX / "stk" / rel
    if not src.is_file():
        missing += 1
        continue
    a = hashlib.sha256(p.read_bytes()).hexdigest()
    b = hashlib.sha256(src.read_bytes()).hexdigest()
    if a == b:
        match += 1
    else:
        mismatch += 1
        if len(examples) < 5:
            examples.append({"file": str(rel), "installed": a, "sdist": b})

license_path = SP / "stk-2026.10.25.0.dist-info" / "licenses" / "LICENSE"
result = {
    "sdist_sha256": hashlib.sha256(SD.read_bytes()).hexdigest(),
    "installed_python_files": match + mismatch + missing,
    "exact_match": match,
    "content_mismatch": mismatch,
    "not_in_sdist": missing,
    "mismatch_examples": examples,
    "license_path": str(license_path),
    "license_sha256": hashlib.sha256(license_path.read_bytes()).hexdigest(),
    "license_first_lines": license_path.read_text(encoding="utf-8").splitlines()[:8],
    "pypi_attestation_field_present": False,
}
(ROOT / "reports" / "source_correspondence.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
print(json.dumps(result, indent=2)[:4000])
