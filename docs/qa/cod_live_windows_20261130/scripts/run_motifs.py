import json
import sys
from pathlib import Path

ROOT = Path(r"F:\cp2k practical\outputs\cp_issue75_20261130")
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))
from pipeline_contracts.scientific_planning.structure_sources.cod import search_corr_v41_motifs  # noqa: E402

out_dir = ROOT / "artifacts" / "motifs"
out_dir.mkdir(parents=True, exist_ok=True)
result = search_corr_v41_motifs(
    profile_path=str(SRC / "projects" / "corr_dft_v4_1" / "project_profile.json"),
    max_results_per_query=100,
    max_cif_retrievals=30,
    output_dir=out_dir,
)
p = ROOT / "reports" / "motifs_result.json"
p.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
print(json.dumps({
    "query_count": len(result.get("queries", [])),
    "queries": [{"formula": q.get("formula"), "url": q.get("query_url"),
                 "cod_result_count": q.get("cod_result_count"), "returned_count": q.get("returned_count"),
                 "truncated": q.get("truncated_at_client_limit"), "status": q.get("status")}
                for q in result.get("queries", [])],
    "unique_hit_count": len(result.get("candidates", result.get("entries", []))),
    "keys": sorted(result.keys()),
}, indent=2, ensure_ascii=False)[:8000])
