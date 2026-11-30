from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

# Running this file directly puts scripts/ (not the repository root) on sys.path.
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from pipeline_contracts.scientific_planning.structure_sources.cod import CODClient
from pipeline_contracts.scientific_planning.structure_sources.cod_discovery import search_corr_v41_discovery


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run bounded, evidence-preserving COD discovery for CORR v4.1."
    )
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--max-results-per-query", type=int, default=40)
    parser.add_argument("--max-cif-retrievals", type=int, default=20)
    args = parser.parse_args()

    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    report = search_corr_v41_discovery(
        CODClient(),
        max_results_per_query=args.max_results_per_query,
        max_cif_retrievals=args.max_cif_retrievals,
        output_dir=output_dir,
    )
    report_path = output_dir / "cod_discovery_report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "report_path": str(report_path),
        "overall_status": report["overall_status"],
        "query_statuses": [
            {"query_id": item["query_id"], "status": item["status"], "http_status": item["http_status"]}
            for item in report["queries"]
        ],
        "text_search": report["text_search"]["status"],
        "ligand_substructure_search": report["ligand_substructure_search"]["status"],
        "entries": len(report["entries"]),
        "candidate_classification_counts": report["candidate_classification_counts"],
        "conclusion": report["conclusion"],
    }, ensure_ascii=False, indent=2))
    # Network/HTTP statuses are preserved in the report, not converted into no-hit or fake PASS.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
