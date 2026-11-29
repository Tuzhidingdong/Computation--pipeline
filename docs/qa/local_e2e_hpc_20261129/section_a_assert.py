"""Local Agent Section A assertions - real WP1 inputs, PR #15 head 19e86b8."""
import hashlib
import json
import sqlite3
from pathlib import Path

BASE = Path(r"F:\cp2k practical\outputs\local_e2e_hpc_20261129")
LOGS = BASE / "logs"
RUNS = BASE / "section_a" / "project_runs"

EXPECTED = {
    "resolved": "b0b0ee8da94f54eb9b1dfd9179fe5d7c34a40742a08537f66ec2f980195f183c",
    "parent": "89cc15f4e1dcebc5bb336073b509d0fb0cd1eecb91368b2089d956c472d896fa",
    "docx": "eaa40442835c533833d5328745b07517237ed1df08b7f78fb2fd137b7cff3ef6",
}
SOURCE_FILES = {
    "resolved": Path(r"F:\cp2k practical\outputs\wp1_resolution_20261128\manifest_wp1_resolved.json"),
    "parent": Path(r"F:\cp2k practical\hyy\real_docx_data_analysis_acceptance_20261128\outputs\project-1020e2056fa24f06\manifest.json"),
    "docx": Path(r"F:\cp2k practical\hyy\real_docx_data_analysis_acceptance_20261128\inputs\CORR_DFT_Computational_Plan_v4.1_Frozen.docx"),
}


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load(name):
    return json.loads((LOGS / f"section_a_{name}.txt").read_text(encoding="utf-8-sig"))


start = load("start_resolved")
status = load("status")
review = load("review")
report = load("report")
run_id = start["project_run_id"]
run = RUNS / run_id
lineage = json.loads((run / "source_lineage.json").read_text(encoding="utf-8"))
parent_manifest = json.loads(SOURCE_FILES["parent"].read_text(encoding="utf-8"))
resolved_manifest = json.loads(SOURCE_FILES["resolved"].read_text(encoding="utf-8"))

profile_copy = run / "source" / "project_profile.json"
docx_name = SOURCE_FILES["docx"].name
copies = {
    "active_manifest": sha(run / "manifest.json"),
    "parent_copy": sha(run / "source" / "parent_manifest.json"),
    "resolved_copy": sha(run / "source" / "resolved_manifest.json"),
    "docx_copy": sha(run / "source" / docx_name),
    "profile_copy": sha(profile_copy),
}

conn = sqlite3.connect(BASE / "section_a" / "workflow.sqlite")
tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
workflow_runs = conn.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0]
approval_rows = conn.execute("SELECT COUNT(*) FROM model_approval_records").fetchone()[0]

conf = {c["field"]: c["value"] for c in lineage["wp1_confirmations"]}
candidates = next(c.get("candidate_ids", []) for c in lineage["wp1_confirmations"] if c["field"] == "fragment_spin_resolution")
parent_evidence = [e.get("evidence_id") for e in parent_manifest.get("evidence", [])]
lineage_evidence = lineage.get("evidence_ids") or lineage.get("ordered_evidence_ids") or []

stages = {s["stage"]: s["status"] for s in status["stages"]}
comp_check = {
    "compilation_status_needs_review": start["compilation_status"] == "NEEDS_REVIEW" and status["compilation_status"] == "NEEDS_REVIEW",
    "evidence_review_running": stages.get("EVIDENCE_REVIEW") == "RUNNING",
    "docx_ingest_and_plan_compile_completed": stages.get("DOCX_INGEST") == "COMPLETED" and stages.get("PLAN_COMPILE") == "COMPLETED",
    "downstream_stages_pending": all(
        stages.get(s) == "PENDING"
        for s in ("MODEL_GENERATE", "MODEL_VALIDATE", "MODEL_REVIEW", "MODEL_APPROVAL", "MODEL_ARTIFACT_FREEZE", "CALCULATION_PLAN", "WORKFLOW_EXECUTION", "RESULT_DELIVERY")
    ),
    "workflow_runs_zero": workflow_runs == 0,
    "approval_records_zero": approval_rows == 0,
}

checks = {
    "1_ids_and_three_shas_exact": (
        start["project_id"] == "corr_dft_v4_1"
        and start["project_run_id"] == run_id
        and start["resolved_manifest_sha256"] == EXPECTED["resolved"]
        and start["parent_manifest_sha256"] == EXPECTED["parent"]
        and start["frozen_docx_sha256"] == EXPECTED["docx"]
        and start["project_profile_sha256"] == copies["profile_copy"]
    ),
    "2_source_lineage_commit_and_hashes": (
        lineage["pipeline_git_commit"] == "19e86b85a81da9dab0f8e065effdbb5e01a40a21"
        and lineage["created_from"]["parent_manifest"]["sha256"] == EXPECTED["parent"]
        and lineage["created_from"]["resolved_manifest"]["sha256"] == EXPECTED["resolved"]
        and lineage["created_from"]["frozen_docx"]["sha256"] == EXPECTED["docx"]
        and lineage["created_from"]["project_profile"]["sha256"] == copies["profile_copy"]
    ),
    "3_parent_relation_exact_match": lineage["manifest_parent_relation"]["verification"] == "RECONSTRUCTED_CONFIRM_V41_RESOLUTIONS_EXACT_MATCH",
    "4_wp1_decisions_and_six_candidates": (
        conf.get("orientation_scope") == "per_catalyst"
        and conf.get("fragment_spin_resolution") == "retain_all_six"
        and len(candidates) == 6
        and len(set(candidates)) == 6
    ),
    "5_evidence_ids_exact_order": (
        (lineage_evidence == parent_evidence)
        if lineage_evidence
        else ("evidence_ids" not in lineage and "ordered_evidence_ids" not in lineage)
    ),
    "6_copies_byte_identical": (
        copies["active_manifest"] == EXPECTED["resolved"]
        and copies["parent_copy"] == EXPECTED["parent"]
        and copies["resolved_copy"] == EXPECTED["resolved"]
        and copies["docx_copy"] == EXPECTED["docx"]
    ),
    "7_gate_boundaries": all(comp_check.values()),
    "8_all_three_cli_surfaces_find_run": (
        review["project_run_id"] == run_id
        and review["compilation_status"] == "NEEDS_REVIEW"
        and report["project_run_id"] == run_id
        and report["compilation_status"] == "NEEDS_REVIEW"
        and status["project_run_id"] == run_id
    ),
    "9_original_inputs_unchanged": all(sha(p) == EXPECTED[k] for k, p in SOURCE_FILES.items()),
}

results = {
    "section": "A - real WP1 input verification and project start-resolved",
    "pinned_head": "19e86b85a81da9dab0f8e065effdbb5e01a40a21",
    "project_run_id": run_id,
    "checks": checks,
    "all_pass": all(checks.values()),
    "comp_checks": comp_check,
    "copies_sha256": copies,
    "stages": stages,
    "workflow_tables": tables,
    "workflow_runs": workflow_runs,
    "approval_records": approval_rows,
    "candidate_ids": candidates,
    "evidence_ids_in_lineage": len(lineage_evidence),
    "evidence_ids_in_parent_manifest": len(parent_evidence),
    "source_lineage_sha256": start["source_lineage_sha256"],
    "blocking_diagnostics": start.get("blocking_diagnostics"),
}
out = BASE / "reports" / "section_a_results.json"
out.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps(results, indent=2, ensure_ascii=False))
