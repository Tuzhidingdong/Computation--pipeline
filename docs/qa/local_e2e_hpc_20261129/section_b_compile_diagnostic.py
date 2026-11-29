"""Read-only diagnostic: run PR #19's real ModelSpec compiler against the production Manifest.

No lifecycle mutation, no file/artifact creation. Records exact blockers and field inventory.
"""
import hashlib
import json
import sys
from pathlib import Path

BASE = Path(r"F:\cp2k practical\outputs\local_e2e_hpc_20261129")
PR19 = BASE / "checkouts" / "pipeline_pr19"
sys.path.insert(0, str(PR19))
from pipeline_contracts.model_spec_compiler import compile_project_model_specs  # noqa: E402

RUN = BASE / "section_a" / "project_runs" / "project-3b1b9d79f0a24618"
manifest_path = RUN / "manifest.json"
profile_path = RUN / "source" / "project_profile.json"
config_path = BASE / "reports" / "model_generation_config.diagnostic.json"
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
profile = json.loads(profile_path.read_text(encoding="utf-8"))
config = json.loads(config_path.read_text(encoding="utf-8"))
plugin_config = config.get("plugin_config") or {}


def sha(p: Path):
    return hashlib.sha256(p.read_bytes()).hexdigest()


compiled = compile_project_model_specs(
    manifest, profile, plugin_config,
    manifest_sha256=sha(manifest_path),
    profile_origin=str(profile_path),
    profile_sha256=sha(profile_path),
)

# Field-level inventory of the authoritative scientific input.
fp = manifest.get("field_provenance") or {}
required_roots = [
    "manifest.model_specifications",
    "field_provenance.atoms",
    "field_provenance.bonds",
    "field_provenance.fragments",
    "field_provenance.expected_composition",
    "field_provenance.donor_atoms",
    "field_provenance.build_constraints",
    "plugin_config.transformation_config.approved",
]
graph_keywords = ("atom", "coord", "bond", "fragment", "donor", "constraint", "topolog", "transform", "valence_electron")
graph_evidence_fields = {
    k: {"status": v.get("status"), "evidence_ids": v.get("evidence_ids"), "raw_values": v.get("raw_values")}
    for k, v in fp.items()
    if any(word in k.lower() for word in graph_keywords)
}
nearest_composition_fields = {
    k: {"status": v.get("status"), "evidence_ids": v.get("evidence_ids"), "raw_values": v.get("raw_values")}
    for k, v in fp.items()
    if k.startswith("models.")
}

result = {
    "classification": "PR19_REAL_MANIFEST_COMPILER_DIAGNOSTIC_READ_ONLY",
    "pinned_head": "b0b6d6ddecc9b55f90b1fb6304af57704bd55373",
    "manifest_sha256": sha(manifest_path),
    "project_profile_sha256": sha(profile_path),
    "compiler_status": compiled.status,
    "model_spec_count": len(compiled.model_specs),
    "parent_artifact_ids": list(compiled.parent_artifact_ids),
    "blockers": [dict(b) for b in compiled.blockers],
    "blocker_codes": sorted({b.get("code") for b in compiled.blockers}),
    "required_field_inventory": {
        "model_specifications_present": isinstance(manifest.get("model_specifications"), list) and bool(manifest.get("model_specifications")),
        "field_provenance_total_keys": len(fp),
        "graph_related_field_provenance_keys": graph_evidence_fields,
        "nearest_available_model_fields": nearest_composition_fields,
        "missing_required_roots": required_roots,
    },
    "transformation_config_approved": plugin_config.get("transformation_config", {}).get("approved"),
}
out = BASE / "reports" / "section_b_compiler_blockers.json"
out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps({k: result[k] for k in ("compiler_status", "model_spec_count", "blocker_codes", "blockers")}, indent=2, ensure_ascii=False)[:12000])
