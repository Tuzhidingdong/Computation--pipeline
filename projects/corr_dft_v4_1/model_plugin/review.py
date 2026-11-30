"""Human-review package builder for validated model candidates."""
from __future__ import annotations
from pathlib import Path
from typing import Any, Mapping, Sequence
import json


def build_review_package(candidates: Sequence[Mapping[str, Any]], output_dir: str | Path, *,
                         preview_renderer=None) -> Path:
    """Create a review index; it is not review-ready until every preview exists."""
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    entries = []
    unresolved_topologies = []
    for item in candidates:
        candidate_id = str(item["candidate_id"])
        validation = dict(item.get("validation_report") or {})
        if validation.get("status") != "PASS":
            raise ValueError(f"{candidate_id}: review package requires a passing validation report")
        preview = None
        if preview_renderer is not None:
            preview_path = root / f"{candidate_id}.png"
            preview_renderer(item, preview_path)
            if not preview_path.is_file() or preview_path.stat().st_size == 0:
                raise RuntimeError(f"{candidate_id}: preview renderer produced no image")
            preview = preview_path.name
        topology_status = str(validation.get("topology_status") or "NOT_ESTABLISHED").upper()
        if topology_status not in {"ESTABLISHED", "NOT_APPLICABLE"}:
            unresolved_topologies.append({
                "candidate_id": candidate_id,
                "definition": "chemical connectivity / coordination topology",
                "status": topology_status,
                "reason": "No trusted source-backed topology is available; no bonds were inferred from coordinates.",
                "required_resolution": "Supply source-backed topology or explicitly confirm NOT_APPLICABLE with evidence during candidate approval.",
            })
        entries.append({
            "candidate_id": candidate_id, "artifact": dict(item.get("artifact") or {}),
            "structure_sha256": validation.get("structure_sha256"),
            "composition": validation.get("composition"), "formula": validation.get("formula"),
            "atom_count": validation.get("atom_count"), "charge": validation.get("charge"),
            "pseudopotential_electron_count": validation.get("pseudopotential_electron_count"),
            "multiplicity": validation.get("multiplicity"), "coordination": item.get("coordination", []),
            "topology_status": topology_status,
            "topology_review": item.get("topology_review"),
            "differences": item.get("differences", []), "validation_report": validation,
            "preview": preview,
        })
    previews_complete = bool(entries) and all(entry["preview"] for entry in entries)
    package = {
        "schema_version": "1.0.0",
        "review_status": "AWAITING_USER_REVIEW" if previews_complete else "BLOCKED_PREVIEW_UNAVAILABLE",
        "preview_status": "COMPLETE" if previews_complete else "MISSING_FOR_ONE_OR_MORE_CANDIDATES",
        "candidate_count": len(entries), "candidates": entries,
        "unresolved_scientific_definitions": unresolved_topologies,
    }
    target = root / "model_review_package.json"
    target.write_text(json.dumps(package, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target
