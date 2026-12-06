"""Generic COORDINATION_COMPLEX end-to-end execution regression.

The fixture is a synthetic two-metal / generic-donor model. No project system
name, ligand formula or atom count is embedded in production code or here.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
import runpy
import sys

import pytest

from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.scientific_planning.model_recipe_planner import (
    plan_model_recipe_from_context,
)
from pipeline_contracts.scientific_planning.planning_orchestrator import (
    _merge_source_resolutions_into_planning_input,
)
from pipeline_contracts.scientific_planning.structure_generation_adapter import (
    execute_model_recipe,
)
from pipeline_contracts.project_pipeline import _adapt_model_recipe_dag_candidate_outputs

try:
    import stk  # noqa: F401
    from rdkit import Chem
    from rdkit.Chem import AllChem
except ImportError:
    stk = None
    Chem = None
    AllChem = None

pytestmark = pytest.mark.skipif(
    stk is None or Chem is None,
    reason="real STK/RDKit coordination acceptance dependencies are not installed",
)

_BUILDER_FIXTURES = runpy.run_path(str(
    Path(__file__).resolve().parents[1]
    / "model_plugins" / "structure" / "test_coordination_complex_builder.py"
))
_coordination_recipe = _BUILDER_FIXTURES["_coordination_recipe"]
MANIFEST_SHA = "1" * 64
FROZEN_DOCX_SHA = "2" * 64
SOURCE_SHA = "3" * 64


def _evidence(evidence_id: str) -> dict:
    return {
        "evidence_id": evidence_id,
        "source_type": "document",
        "source_uri": f"synthetic://coordination-complex/{evidence_id}",
        "source_sha256": SOURCE_SHA,
        "locator": {"kind": "paragraph", "value": f"synthetic-only#{evidence_id}"},
        "scope": "SYNTHETIC TEST FIXTURE ONLY",
        "notes": "Synthetic API acceptance evidence; not a scientific source.",
    }


def _planning_input(evidence_refs: list[dict]) -> dict:
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {
            "project_id": "synthetic-project",
            "project_run_id": "synthetic-run-001",
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": FROZEN_DOCX_SHA,
            "target_id": "target-001",
        },
        "provenance": {"manifest_sha256": MANIFEST_SHA, "frozen_docx_sha256": FROZEN_DOCX_SHA},
        "scientific_goals": [], "systems": [], "task_intents": [],
        "model_requirements": [], "method_requirements": [],
        "scientific_constraints": [], "evidence_refs": evidence_refs,
        "input_artifact_refs": [], "source_artifact_refs": [],
        "target_scope": {
            "target_id": "target-001",
            "source_evidence_ids": [item["evidence_id"] for item in evidence_refs],
            "evidence_owners": {},
        },
        "unresolved_or_unmapped": [], "data_classification": "SYNTHETIC_TEST_ONLY",
        "execution_platform": sys.platform, "platform": sys.platform,
    }


def _fragments(recipe: dict, root: Path) -> tuple[list[dict], dict[str, dict]]:
    root.mkdir(parents=True, exist_ok=True)
    fragments: list[dict] = []
    external: dict[str, dict] = {}
    seen: set[str] = set()
    for placement in list(recipe["metals"]) + list(recipe["ligands"]):
        block = placement["building_block"]
        block_id = str(block["building_block_id"])
        if block_id in seen:
            continue
        seen.add(block_id)
        molecule = Chem.MolFromSmiles(block["smiles"])
        if molecule.GetNumAtoms() < len(block["atoms"]):
            molecule = Chem.AddHs(molecule)
        AllChem.Compute2DCoords(molecule)
        assert molecule.GetNumAtoms() == len(block["atoms"])
        generated_ids = [f"source-atom-{index}" for index in range(molecule.GetNumAtoms())]
        building_block_ids = [
            str(item["source_atom_id"])
            for item in sorted(block["atoms"], key=lambda item: item["local_atom_id"])
        ]
        source_id_map = dict(zip(generated_ids, building_block_ids))
        path = root / f"{block_id}.sdf"
        path.write_text(Chem.MolToMolBlock(molecule) + "\n$$$$\n", encoding="utf-8")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        artifact_id = f"artifact-{block_id}"
        external[artifact_id] = {
            "path": str(path), "sha256": digest,
            "verified": True, "artifact_id": artifact_id, "project_run_id": "synthetic-run-001",
            "object_type": "DataAnalysisArtifact", "data_type": "registered_artifact_reference",
            "format_id": "application/vnd.pipeline.data-analysis-artifact-ref+json",
            "schema_version": "1.0.0",
        }
        atom_ids = building_block_ids
        bonds = [{
            "atom1_source_atom_id": source_id_map[generated_ids[bond.GetBeginAtomIdx()]],
            "atom2_source_atom_id": source_id_map[generated_ids[bond.GetEndAtomIdx()]],
            "bond_order": float(bond.GetBondTypeAsDouble()),
            "provenance": {"evidence_ref_ids": ["evidence-fragment"], "decision_record_ids": []},
        } for bond in molecule.GetBonds()]
        evidence = _evidence("evidence-fragment")
        fragments.append({
            "schema_version": "fragment_record/1.0.0",
            "fragment_id": block_id,
            "role": "metal" if "metal" in placement else "ligand",
            "source": {"artifact_id": artifact_id, "path": path.name,
                       "sha256": digest, "format_id": "sdf"},
            "evidence_ref": evidence,
            "parser": {"name": "SYNTHETIC_TEST", "version": "1.0.0"},
            "extraction": {"method": "SYNTHETIC_TEST", "version": "1.0.0"},
            "atoms": [{
                "source_atom_id": str(row["source_atom_id"]), "element": str(row["element"]),
                "source_atom_index": index,
                "formal_charge": int(row["formal_charge"]),
            } for index, row in enumerate(sorted(block["atoms"], key=lambda item: item["local_atom_id"]))],
            "atom_ids": atom_ids,
            "connectivity_status": "EXPLICIT", "bonds": bonds,
            "donor_atom_ids": [
                atom_ids[int(local_id)] for local_id in placement.get("donor_atom_local_ids", [])
            ],
            "metal_anchor_atom_id": atom_ids[0] if "metal" in placement else None,
        })
    return fragments, external


def _resolution(field_path: str, value, evidence_id: str, *, target: bool = False) -> dict:
    row = {
        "issue_id": "issue-" + field_path.replace(".", "-"),
        "field_path": field_path, "value": deepcopy(value),
        "source_evidence_refs": [_evidence(evidence_id)],
    }
    if target:
        row["target_id"] = "target-001"
    return row


def _rewrite_bindings(value, evidence_id: str):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key == "evidence_ref_ids" and isinstance(item, list):
                result[key] = [evidence_id]
            else:
                result[key] = _rewrite_bindings(item, evidence_id)
        return result
    if isinstance(value, list):
        return [_rewrite_bindings(item, evidence_id) for item in value]
    return value


def _fixture(tmp_path: Path):
    recipe = _rewrite_bindings(_coordination_recipe(), "evidence-recipe")
    # The source FragmentRecord identity is the Builder placement identity.
    for placement in list(recipe["metals"]) + list(recipe["ligands"]):
        placement["building_block"]["building_block_id"] = placement["placement_id"]
    fragments, external = _fragments(recipe, tmp_path / "fragments")
    evidence_refs = [
        _evidence("evidence-composition"), _evidence("evidence-topology"),
        _evidence("evidence-recipe"), _evidence("evidence-fragment"),
        _evidence("evidence-task-family"), _evidence("evidence-engine"),
        _evidence("evidence-task-type"),
    ]
    topology = {
        "vertices": [
            {"vertex_id": item["vertex_id"], "placement_id": item["placement_id"]}
            for item in list(recipe["metals"]) + list(recipe["ligands"])
        ],
        "edges": deepcopy(recipe["topology"]["edges"]),
        "bonds": [],
    }
    resolutions = [
        _resolution("model_recipe.composition", recipe["atom_inventory"]["element_counts"],
                    "evidence-composition", target=True),
        _resolution("model_recipe.topology", topology, "evidence-topology", target=True),
        _resolution("model_recipe.coordination_complex_recipe", recipe, "evidence-recipe", target=True),
        _resolution("model_recipe.fragment_records", fragments, "evidence-fragment", target=True),
        _resolution("scientific_intent.requested_task_families", ["STRUCTURE"], "evidence-task-family"),
        _resolution("method_plan.engine", "cp2k", "evidence-engine"),
        _resolution("method_plan.task_type", "cp2k.energy", "evidence-task-type"),
    ]
    merged, projection = _merge_source_resolutions_into_planning_input(
        _planning_input(evidence_refs), resolutions, selected_target_id="target-001",
    )
    merged["scientific_goals"] = [{
        "field_path": "scientific_goals.scientific_role",
        "value": "Synthetic generic source-backed coordination-complex execution fixture.",
        "claim_id": "claim-scientific-role",
        "claim_status": "CONFIRMED", "evidence_ids": ["evidence-recipe"],
    }]
    merged["task_intents"] = [{
        "field_path": "task_intents.task_family", "value": "STRUCTURE",
        "claim_id": "claim-task-family",
        "claim_status": "CONFIRMED", "evidence_ids": ["evidence-task-family"],
    }]
    merged["systems"] = [{
        "field_path": "systems.model_type", "value": "COORDINATION_COMPLEX",
        "claim_id": "claim-model-type",
        "claim_status": "CONFIRMED", "evidence_ids": ["evidence-recipe"],
    }]
    merged["model_requirements"].append({
        "field_path": "model_recipe.geometry_type",
        "value": "explicit_coordination_complex_recipe",
        "claim_id": "claim-geometry-type",
        "claim_status": "CONFIRMED", "evidence_ids": ["evidence-recipe"],
    })
    return merged, projection, external, recipe


def test_source_resolutions_produce_executable_coordination_recipe(tmp_path):
    merged, projection, _, _ = _fixture(tmp_path)
    assert "coordination_complex_recipe" in projection
    assert "fragment_records" in projection
    result = plan_model_recipe_from_context(merged, target_id="target-001")
    assert result["status"] == "READY", {
        "gaps": [g.get("why_decisive") for g in result.get("evidence_gaps") or []],
        "implementation": [(g.get("code"), g.get("message")) for g in result.get("implementation_gaps") or []],
    }
    recipe = result["model_recipe"]
    validate_object(recipe, "ModelRecipe")
    assert recipe["status"] == "READY_FOR_REVIEW"
    assert recipe["schema_version"] == "1.1.0"
    assert {step["operation_id"] for step in recipe["construction_steps"]} == {
        "build_explicit_coordination_complex",
    } or "build_explicit_coordination_complex" in {
        step["operation_id"] for step in recipe["construction_steps"]
    }
    assert all(step["execution_status"] == "EXECUTABLE" for step in recipe["construction_steps"])


def test_missing_source_resolution_is_fail_closed(tmp_path):
    merged, _, _, _ = _fixture(tmp_path)
    # Drop the source-backed FragmentRecord claim: the Builder placements must
    # then have no exact source atom provenance, so no executable DAG is allowed.
    merged["model_requirements"] = [
        row for row in merged["model_requirements"]
        if row.get("field_path") != "model_recipe.fragment_records"
    ]
    result = plan_model_recipe_from_context(merged, target_id="target-001")
    assert result["status"] != "READY"
    assert result["model_recipe"] is None or result["model_recipe"]["status"] != "READY_FOR_REVIEW"


def test_end_to_end_builder_and_independent_validation(tmp_path):
    merged, _, external, _ = _fixture(tmp_path)
    result = plan_model_recipe_from_context(merged, target_id="target-001")
    assert result["status"] == "READY", result.get("evidence_gaps")
    recipe = result["model_recipe"]
    executed = execute_model_recipe(recipe, output_dir=tmp_path / "execution", external_inputs=external)
    assert executed["status"] == "CANDIDATES_READY_FOR_REVIEW", executed.get("diagnostics")
    candidates = executed["candidate_structures"]
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate["data_type"] == "structure_candidate"
    assert hashlib.sha256(Path(candidate["path"]).read_bytes()).hexdigest() == candidate["sha256"]
    assert candidate["independent_validation_reports"], "independent MODEL_VALIDATE receipts are required"
    assert all(
        report["status"] == "PASS" for report in candidate["independent_validation_reports"]
    )
    assert executed["provenance"]["scientific_approval"] is False
    assert executed["provenance"]["artifact_registration"].startswith("NOT_PERFORMED")


def test_candidate_handoff_meets_generate_models_contract(tmp_path):
    merged, _, external, _ = _fixture(tmp_path)
    recipe = plan_model_recipe_from_context(merged, target_id="target-001")["model_recipe"]
    executed = execute_model_recipe(recipe, output_dir=tmp_path / "handoff", external_inputs=external)
    assert executed["status"] == "CANDIDATES_READY_FOR_REVIEW", executed.get("diagnostics")
    adapted = _adapt_model_recipe_dag_candidate_outputs(
        executed, recipe=recipe, output_dir=tmp_path / "handoff",
    )
    assert adapted["status"] == "STRUCTURES_BUILT"
    assert len(adapted["candidate_structures"]) == 1
    row = adapted["candidate_structures"][0]
    assert row["atom_count"] == sum(recipe["composition"].values())
    assert row["candidate_sha256"] and row["builder_request_id"]


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="legacy Windows MAX_PATH limits nested generate-models DAG attempt directories",
)
def test_gm_coord_e2e(tmp_path):
    """Full generate-models flow reaches MODEL_VALIDATE and approval."""
    from unittest.mock import patch
    flow = runpy.run_path(str(Path(__file__).with_name("test_project_model_flow.py")))
    pipeline, run_id, _ = flow["ProjectPipelineManifestModelFlowTests"]()._make_run(tmp_path)
    pipeline.lifecycle.transition(
        run_id, "EVIDENCE_REVIEW", "COMPLETED",
        outputs={"reviewed": True, "evidence_review_source_type": "document",
                 "evidence_review_source_sha256": flow["DOCX_SHA"]},
    )
    try:
        from unittest.mock import patch as _patch
        scope = flow["_confirm_synthetic_scope_selection"](pipeline, run_id)
        inventory_result, _ = scope
        target_id = inventory_result["inventory"]["targets"][0]["target_id"]
        manifest = pipeline.lifecycle.manifest(run_id)
        for row in manifest.get("model_targets") or []:
            row["model_type"] = "COORDINATION_COMPLEX"
            row.pop("smiles", None)
        pipeline.lifecycle.update_manifest(run_id, manifest)
        flow["_write_json"](pipeline._run_root(run_id) / "manifest.json", manifest)
        coordination_route = {
            "coordination complex / fragment workflow": {
                "status": "SUPPORTED", "provider": "SYNTHETIC_TEST",
                "entrypoint": "synthetic_test_coordination_builder",
            }
        }
        with _patch("pipeline_contracts.model_plugins.structure.plugin_routes",
                    return_value=coordination_route), _patch(
                    "pipeline_contracts.model_plugins.structure.adapters.plugin_routes",
                    return_value=coordination_route):
            inventory_result = pipeline.build_structure_inventory(run_id)
            pipeline.select_structure_targets(
                run_id, mode="ALL", selected_by="SYNTHETIC_TEST reviewer",
                rationale="SYNTHETIC_TEST selects the coordination target.",
                expected_inventory_sha256=inventory_result["inventory_sha256"],
            )
            pipeline.validate_structure_selection(run_id)

        merged, _, external, _ = _fixture(tmp_path / "run-fixture")
        recipe = plan_model_recipe_from_context(merged, target_id="target-001")["model_recipe"]
        # Rebind the recipe and planning input to the real Project Run identity.
        recipe = deepcopy(recipe)
        recipe["project_run_id"] = run_id
        recipe["target_id"] = target_id
        merged = deepcopy(merged)
        merged["project"]["project_run_id"] = run_id
        merged["project"]["target_id"] = target_id
        merged["target_scope"] = {
            "target_id": target_id,
            "source_evidence_ids": list(merged["target_scope"]["source_evidence_ids"]),
            "evidence_owners": {},
        }
        api = flow["_FakeDataAnalysis"](tmp_path / "data-analysis")
        # Register the source FragmentRecord SDFs into the fake Data_analysis
        # workspace so artifact custody sees them as same-workspace parents.
        for artifact_id, row in external.items():
            source = Path(row["path"])
            stored = api.root / "data" / "original_received" / artifact_id / source.name
            stored.parent.mkdir(parents=True, exist_ok=True)
            stored.write_bytes(source.read_bytes())
            record = {
                "schema_version": "1.0.0", "artifact_id": artifact_id,
                "size_bytes": stored.stat().st_size, "sha256": row["sha256"],
                "source_class": "other", "format_id": "sdf",
                "format": {"format_id": "sdf"},
                "stored_relative_path": stored.relative_to(api.root).as_posix(),
                "custody_class": "original_as_received",
            }
            api.files[artifact_id] = stored
            api.records[artifact_id] = record
            api.intake_ids.append(artifact_id)
            registry_dir = api.root / "registry" / "artifacts"
            registry_dir.mkdir(parents=True, exist_ok=True)
            flow["_write_json"](
                registry_dir / f"{artifact_id}.json", record,
            )
            row["path"] = str(stored)
        original_resolve = api.resolve_artifact_path

        def _resolve(root, artifact_id):
            if str(artifact_id) in external:
                return external[str(artifact_id)]["path"]
            return original_resolve(root, artifact_id)

        api.resolve_artifact_path = _resolve
        with patch(
            "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning",
            return_value={"status": "READY", "planning_input": merged,
                          "planning_input_sha256": canonical_sha256(merged),
                          "model_recipe": recipe,
                          "model_recipe_sha256": recipe["planning_metadata"]["object_sha256"]},
        ), patch(
            "pipeline_contracts.scientific_planning.planning_orchestrator._load_required_model_flow_function",
            return_value=execute_model_recipe,
        ):
            result = pipeline.generate_models(
                run_id, {"model_type": "COORDINATION_COMPLEX"},
                data_analysis_api=api, preview_renderer=None,
                data_analysis_project_root=api.root,
            )
        assert result["status"] == "AWAITING_APPROVAL", result
        assert pipeline.lifecycle.stage(run_id, "MODEL_VALIDATE")["status"] == "COMPLETED"
    finally:
        pipeline.close()
