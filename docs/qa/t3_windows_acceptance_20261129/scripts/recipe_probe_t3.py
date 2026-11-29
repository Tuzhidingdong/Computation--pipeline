"""T3-only explicit execute_model_recipe() call on a SYNTHETIC finite-cluster recipe."""
import hashlib
import json
import sys
from pathlib import Path

CHECKOUT = Path(sys.argv[1])
OUTROOT = Path(sys.argv[2])
sys.path.insert(0, str(CHECKOUT))
from pipeline_contracts.scientific_planning.structure_generation_adapter import execute_model_recipe  # noqa: E402

recipe = {
    "schema_version": "1.0.0",
    "recipe_id": "synthetic-finite-cluster-recipe",
    "model_type": "FINITE_CLUSTER",
    "plugin_id": "ase_finite_metal_cluster",
    "plugin_version": "1.0.0",
    "input_artifact_refs": [],
    "source_artifact_refs": [],
    "target_definition": {
        "scientific_role": "synthetic isolated unary metal-cluster API fixture",
        "model_origin": "GENERATED",
    },
    "composition": {"Cu": 13},
    "topology": None,
    "electronic_state": {"charge": None, "multiplicity": None, "spin_label": None, "source_evidence_refs": []},
    "construction_steps": [{
        "step_id": "synthetic-metal-cluster",
        "operation_id": "build_finite_metal_cluster",
        "inputs": ["confirmed_high_level_requirements"],
        "parameters": {
            "shape": "icosahedron", "element": "Cu",
            "lattice_constant_angstrom": 3.615, "vacuum_angstrom": 5.0,
            "number_of_shells": 2,
        },
        "expected_artifacts": ["candidate_structure", "builder_provenance", "readback_validation"],
    }],
    "constraints": [],
    "validation_contract": {
        "execution_status": "NOT_EXECUTED", "geometry_status": "NOT_GENERATED",
        "data_classification": "SYNTHETIC",
        "required_capabilities": [{
            "capability_id": "structure_builder.finite_cluster",
            "model_type": "FINITE_CLUSTER",
            "entrypoint": "build_finite_metal_cluster",
        }],
    },
    "source_evidence_refs": [],
}
OUTROOT.mkdir(parents=True, exist_ok=True)
result = execute_model_recipe(recipe, output_dir=OUTROOT / "t3_recipe_execution")
report = {
    "classification": "SYNTHETIC_TEST_FIXTURE_NOT_CORR_SCIENCE",
    "checkout": str(CHECKOUT),
    "status": result.get("status"),
    "diagnostics": result.get("diagnostics"),
    "provenance_route": (result.get("provenance") or {}).get("builder_executions"),
    "candidates": [],
}
for cand in result.get("candidate_structures", []):
    p = Path(cand["path"])
    report["candidates"].append({
        "path": str(p), "exists": p.is_file(),
        "sha256": hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None,
        "declared_sha256": cand.get("sha256"),
        "atom_count": cand.get("atom_count"), "composition": cand.get("composition"),
        "builder_id": cand.get("builder_id"),
        "readback": (cand.get("validation") or {}).get("readback"),
        "data_classification": cand.get("data_classification"),
    })
out = OUTROOT / "t3_recipe_probe.json"
out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps({k: report[k] for k in ("status", "candidates")}, indent=2, ensure_ascii=False)[:5000])
