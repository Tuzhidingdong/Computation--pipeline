import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(r"F:\cp2k practical\outputs\cp_issue75_20261130")
sys.path.insert(0, str(ROOT / "src"))
from pipeline_contracts.scientific_planning.structure_sources.cod import CODClient  # noqa: E402

client = CODClient()
url = client.build_query_url(formula="C7 H5 O5")
attempts = []
for i in range(6):
    item = {"attempt": i + 1, "utc": datetime.now(timezone.utc).isoformat(), "url": url}
    try:
        req = Request(url, headers={"User-Agent": "opencode-local-COD-acceptance/1.0", "Accept": "application/json"})
        with urlopen(req, timeout=90) as resp:
            payload = resp.read()
        item.update({"status": "OK", "http_status": resp.status, "response_bytes": len(payload),
                     "json_parse": None})
        try:
            rows = json.loads(payload.decode("utf-8-sig"))
            item["json_parse"] = "OK"
            item["record_count"] = len(rows) if isinstance(rows, list) else None
        except Exception as exc:
            item["json_parse"] = f"FAIL {type(exc).__name__}: {exc}"
        attempts.append(item)
        break
    except (URLError, HTTPError, OSError) as exc:
        item["status"] = "NETWORK_BLOCKED"
        item["error"] = f"{type(exc).__name__}: {exc}"
        attempts.append(item)
        time.sleep(3 + 2 * i)

p = ROOT / "reports" / "retry_query2.json"
p.write_text(json.dumps({"url": url, "attempts": attempts}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps(attempts, indent=2, ensure_ascii=False)[:6000])
