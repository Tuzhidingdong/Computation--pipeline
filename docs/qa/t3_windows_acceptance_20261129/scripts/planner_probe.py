"""Combo PR #29 probe: Planner -> standard ModelRecipe -> registered ASE Builder.

All inputs are SYNTHETIC test fixtures. No CORR scientific values are invented or implied.
"""
import hashlib
import json
import sys
from pathlib import Path

CHECKOUT = Path(sys.argv[1])
OUTROOT = Path(sys.argv[2])
sys.path.insert(0, str(CHECKOUT))

from pipeline_contracts.scientific_planning.model_recipe_planner import plan_model_recipe_from_context  # noqa: E402
from pipeline_contracts.scientific_planning.structure_generation_adapter import execute_model_recipe  # noqa: E402

EVIDENCE_ID = "synthetic-planner-evidence"
EVIDENCE = {
    "evidence_id": EVIDENCE_ID,
    "source_type": "document",
    "source_uri": "synthetic://frozen-manifest.docx",
    "source_sha256": "3" * 64,
    "locator": {"kind": "paragraph", "value": "word/document.xml#paragraph=12"},
    "scope": "SYNTHETIC TEST FIXTURE ONLY",
    "notes": "Synthetic test evidence; not a scientific source.",
}


def claim(field_path, value, *, status="CONFIRMED"):
    return {
        "field_path": field_path,
        "value": value,
        "claim_id": "claim-" + field_path.replace(".", "-"),
        "claim_status": status,
        "evidence_ids": [EVIDENCE_ID],
    }


def base_input(composition, params):
    reqs = [claim("model_requirements.composition", composition)]
    for key, value in params.items():
        reqs.append(claim(f"model_requirements.{key}", value))
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "synthetic-project",
            "project_run_id": "synthetic-run-t2-t3-combined",
            "manifest_sha256": "1" * 64,
            "frozen_docx_sha256": "2" * 64,
        },
        "scientific_goals": [claim("scientific_goals.scientific_role", "Generate a SYNTHETIC finite cluster for adapter testing.")],
        "systems": [claim("systems.model_type", "FINITE_CLUSTER")],
        "task_intents": [claim("task_intents.task_family", "STRUCTURE")],
        "model_requirements": reqs,
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": [EVIDENCE],
        "unresolved_or_unmapped": [],
    }


FULL = {
    "shape": "icosahedron", "element": "Cu",
    "lattice_constant_angstrom": 3.615, "vacuum_angstrom": 5.0,
    "number_of_shells": 2,
}
OUTROOT.mkdir(parents=True, exist_ok=True)
report = {"classification": "SYNTHETIC_TEST_FIXTURE_NOT_CORR_SCIENCE", "checkout": str(CHECKOUT),
          "cases": {}}

# 1. complete Cu13 recipe -> recipe -> registered builder
planning = base_input({"Cu": 13}, FULL)
planned = plan_model_recipe_from_context(planning)
case = {"status": planned["status"], "recipe_status": (planned.get("model_recipe") or {}).get("status")}
recipe = planned.get("model_recipe")
if recipe and recipe.get("construction_steps"):
    step = recipe["construction_steps"][0]
    case["operation_id"] = step.get("operation_id")
    case["parameters"] = step.get("parameters")
    out = OUTROOT / "cu13_planner_execution"
    executed = execute_model_recipe(recipe, output_dir=out)
    case["execution_status"] = executed.get("status")
    if executed.get("candidate_structures"):
        cand = executed["candidate_structures"][0]
        p = Path(cand["path"])
        case["candidate"] = {
            "path": str(p), "exists": p.is_file(),
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None,
            "atom_count": cand.get("atom_count"), "composition": cand.get("composition"),
            "builder_id": cand.get("builder_id"), "readback": (cand.get("validation") or {}).get("readback"),
        }
report["cases"]["cu13_complete_chain"] = case

# 2. Cu13 with missing morphology/lattice parameters -> BLOCKED, empty steps
missing = plan_model_recipe_from_context(base_input({"Cu": 13}, {"element": "Cu"}))
report["cases"]["cu13_missing_parameters"] = {
    "status": missing["status"],
    "recipe_status": (missing.get("model_recipe") or {}).get("status"),
    "construction_steps": (missing.get("model_recipe") or {}).get("construction_steps"),
    "evidence_gaps": missing.get("evidence_gaps"),
    "implementation_gaps": missing.get("implementation_gaps"),
    "decision_proposals": missing.get("decision_proposals"),
}

# 3. Cu12Sn1 multi-element -> TOOL_UNAVAILABLE (alloy ordering), no candidate files
sncu_plan = plan_model_recipe_from_context(base_input({"Cu": 12, "Sn": 1}, FULL))
sncu_case = {
    "status": sncu_plan["status"],
    "recipe_status": (sncu_plan.get("model_recipe") or {}).get("status"),
    "implementation_gaps": sncu_plan.get("implementation_gaps"),
    "construction_steps": (sncu_plan.get("model_recipe") or {}).get("construction_steps"),
}
sncu_out = OUTROOT / "sncu_blocked_execution"
sncu_exec = execute_model_recipe(sncu_plan.get("model_recipe") or {}, output_dir=sncu_out)
sncu_case["execution_status"] = sncu_exec.get("status")
sncu_case["execution_diagnostics"] = sncu_exec.get("diagnostics")
sncu_case["output_dir_exists"] = sncu_out.exists()
sncu_case["candidate_files"] = [str(p) for p in sncu_out.rglob("*") if p.is_file()] if sncu_out.exists() else []
report["cases"]["cu12sn1_multielement"] = sncu_case

# 4. conflicting scientific claims -> DECISION_REQUIRED, empty construction_steps
conflicting = base_input({"Cu": 13}, FULL)
conflicting["model_requirements"].append(claim("model_requirements.shape", "decahedron"))
conflicting["model_requirements"].append(claim("model_requirements.p", 2))
conflicting["model_requirements"].append(claim("model_requirements.q", 1))
conflicting["model_requirements"].append(claim("model_requirements.r", 0))
decision = plan_model_recipe_from_context(conflicting)
report["cases"]["conflicting_shape_claims"] = {
    "status": decision["status"],
    "recipe_status": (decision.get("model_recipe") or {}).get("status"),
    "construction_steps": (decision.get("model_recipe") or {}).get("construction_steps"),
    "decision_proposals": decision.get("decision_proposals"),
}

outpath = OUTROOT / "planner_probe.json"
outpath.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps({k: {"status": v.get("status"), "recipe_status": v.get("recipe_status"),
                      "execution_status": v.get("execution_status"),
                      "candidate": (v.get("candidate") or {}).get("sha256"),
                      "output_dir_exists": v.get("output_dir_exists"),
                      "candidate_files": v.get("candidate_files")}
                  for k, v in report["cases"].items()}, indent=2))
