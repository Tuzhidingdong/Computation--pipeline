"""Live COD formula searches via PR #72 public connector; no source edits."""
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(r"F:\cp2k practical\outputs\cp_issue75_20261130")
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from pipeline_contracts.scientific_planning.structure_sources.cod import (  # noqa: E402
    CODClient, COD_BASE_URL, search_corr_v41_motifs,
)

FORMULAS = [
    ("1_Cu20_support_motif", "C28 H20 Cu2 O20"),
    ("2_organic_ligand", "C7 H5 O5"),
    ("3_SnCu20_support_motif", "C28 H20 Cu O21 Sn"),
    ("4_SnCu20_ligand_1", "C7 H5 O5"),
    ("5_SnCu20_ligand_2", "C7 H4 O5"),
]
client = CODClient()
report = {
    "classification": "LIVE_COD_QUERY_EVIDENCE_SYNTHETIC_QUERY_FORMULAS_FROM_CORR_PROFILE",
    "cod_base_url": COD_BASE_URL,
    "connector_head": "fd93c41bd5d33c80016292b2379ff748a8c1cdd4",
    "connector_sha256": hashlib.sha256((SRC / "pipeline_contracts/scientific_planning/structure_sources/cod.py").read_bytes()).hexdigest(),
    "searches": [],
}
for label, formula in FORMULAS:
    entry = {"label": label, "formula": formula}
    try:
        url = client.build_query_url(formula=formula)
        entry["query_url"] = url
        req = Request(url, headers={"User-Agent": "opencode-local-COD-acceptance/1.0", "Accept": "application/json"})
        with urlopen(req, timeout=60) as resp:
            payload = resp.read()
            entry["utc"] = datetime.now(timezone.utc).isoformat()
            entry["http_status"] = resp.status
            entry["http_reason"] = resp.reason
            entry["response_bytes"] = len(payload)
            entry["response_sha256"] = hashlib.sha256(payload).hexdigest()
        result = client.search(formula=formula, max_results=100)
        entry["connector_total_records"] = result.total_records
        entry["connector_returned_count"] = len(result.records)
        entry["connector_truncated"] = result.truncated
        entry["cod_ids"] = [str(r.get("id") or r.get("cod_id")) for r in result.records]
        entry["metadata_rows"] = [dict(r) for r in result.records]
        entry["status"] = "TRUNCATED" if result.truncated else ("HIT" if result.records else "NO_MATCH_FOUND")
    except Exception as exc:
        entry["status"] = "NETWORK_BLOCKED"
        entry["error"] = f"{type(exc).__name__}: {exc}"
        entry["utc"] = datetime.now(timezone.utc).isoformat()
    report["searches"].append(entry)

out = ROOT / "reports" / "search_results.json"
out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
for e in report["searches"]:
    print(e["label"], e["formula"], "status=", e["status"], "http=", e.get("http_status"),
          "total=", e.get("connector_total_records"), "returned=", e.get("connector_returned_count"),
          "truncated=", e.get("connector_truncated"), "ids=", e.get("cod_ids", [])[:6], e.get("error", ""))
