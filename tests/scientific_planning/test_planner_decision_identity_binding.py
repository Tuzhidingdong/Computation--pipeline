"""Owner DecisionRecord identity-binding regression for FINITE_CLUSTER planning.

The semantic ``decision_id`` and the immutable Lifecycle ``approval_ref.object_id``
are deliberately different values in the real submit-owner-decision main path.
This module covers both residual conflation sites (Planner and generation
adapter) with a generic synthetic metal-cluster fixture, plus the fail-closed
variants. No production chemistry-system hardcoding is involved.
"""
from __future__ import annotations

from copy import deepcopy
import contextlib
import hashlib
import io
import json
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

import numpy as np
import pytest

from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.contracts import validate_object
from pipeline_contracts.scientific_planning.model_recipe_planner import (
    plan_model_recipe_from_context,
)
from pipeline_contracts.scientific_planning.structure_generation_adapter import (
    execute_model_recipe,
)

_PLANNER_TESTS = runpy.run_path(str(Path(__file__).with_name("test_model_recipe_planner.py")))
_ADAPTER_TESTS = runpy.run_path(str(Path(__file__).with_name("test_structure_generation_adapter.py")))

TARGET_ID = "synthetic-finite-cluster-target"
DECISION_ID = "owner-decision-1111111111111111"
RECORD_ID = "decision-record-2222222222222222"
COMPOSITION = {"Al": 13}


def _construction_decision(
    planning_input: dict,
    *,
    decision_id: str = DECISION_ID,
    object_id: str = RECORD_ID,
    decision_record_id: str | None = None,
    sha256: str | None = None,
    object_type: str = "LifecycleOwnerDecisionRecord",
) -> dict:
    """Real-shaped Owner construction-mode record with separate semantic/object IDs."""
    subject = "model_recipe.construction_mode"
    digest = sha256 if sha256 is not None else hashlib.sha256(
        f"{subject}|{DECISION_ID}|{RECORD_ID}".encode("utf-8")
    ).hexdigest()
    record = {
        "decision_id": decision_id,
        "subject": subject,
        "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
        "status": "APPROVED_BY_USER",
        "selected_value": "OWNER_APPROVED_BUILDER_GENERATION",
        "source_evidence_refs": [],
        "policy_ref": None,
        "applicable_scope": (
            f"Project {planning_input['project']['project_id']} / "
            f"Run {planning_input['project']['project_run_id']} / target {TARGET_ID}"
        ),
        "target_id": TARGET_ID,
        "project_id": planning_input["project"]["project_id"],
        "project_run_id": planning_input["project"]["project_run_id"],
        "owner_identity": "SYNTHETIC_TEST owner",
        "owner_authority": "PROJECT_OWNER",
        "candidates": [],
        "excluded_candidates": [],
        "assumptions": [],
        "uncertainties": [],
        "requires_user_approval": False,
        "approval_ref": {
            "object_type": object_type,
            "object_id": object_id,
            "schema_version": "1.0.0",
            "sha256": digest,
        },
        "missing_information": [],
        "minimum_questions": [],
    }
    # The canonical Task 2 DecisionRecord schema has no decision_record_id
    # property. Include it only for the explicit fail-closed variant.
    if decision_record_id is not None:
        record["decision_record_id"] = decision_record_id
    return record


def _planning_input() -> dict:
    planning_input = deepcopy(_PLANNER_TESTS["_finite_cluster_input"](COMPOSITION))
    planning_input["model_requirements"].extend(
        _PLANNER_TESTS["_finite_cluster_registry_geometry_claims"]()
    )
    return planning_input


def _plan(decision: dict) -> dict:
    return plan_model_recipe_from_context(
        _planning_input(),
        capability_routes=_PLANNER_TESTS["_supported_finite_cluster_route"](),
        approved_decisions=[decision],
        target_id=TARGET_ID,
        structure_plugin_registry=STRUCTURE_PLUGIN_REGISTRY,
    )


def _construction_gap(result: dict) -> bool:
    return any(
        item.get("code") == "OWNER_FINITE_CLUSTER_CONSTRUCTION_DECISION_REQUIRED"
        for item in (result.get("evidence_gaps") or [])
    )


def test_planner_accepts_distinct_decision_id_and_object_id():
    decision = _construction_decision(_planning_input())
    assert decision["decision_id"] != decision["approval_ref"]["object_id"]

    result = _plan(decision)
    assert result["status"] == "READY", {
        "gaps": [(g.get("code"), g.get("field_path")) for g in result.get("evidence_gaps") or []],
        "implementation": result.get("implementation_gaps"),
    }
    validate_object(result["model_recipe"], "ModelRecipe")
    owner = next(
        row for row in result["model_recipe"]["decision_records"]
        if row["subject"] == "model_recipe.construction_mode"
    )
    assert owner["decision_id"] == DECISION_ID
    assert owner["approval_ref"]["object_id"] == RECORD_ID
    assert result["model_recipe"]["construction_steps"]


@pytest.mark.parametrize(
    "override",
    [
        {"object_id": ""},
        {"sha256": "z" * 64},
        {"sha256": "abc"},
        {"object_type": "UserApproval"},
    ],
)
def test_planner_rejects_invalid_immutable_approval_ref(override):
    decision = _construction_decision(_planning_input())
    if "object_id" in override:
        decision["approval_ref"]["object_id"] = override.pop("object_id")
    if "sha256" in override:
        decision["approval_ref"]["sha256"] = override.pop("sha256")
    if "object_type" in override:
        decision["approval_ref"]["object_type"] = override.pop("object_type")
    decision.update(override)

    result = _plan(decision)
    assert result["status"] != "READY"
    assert _construction_gap(result)


def _adapter_recipe(decision: dict) -> dict:
    params = {
        "shape": "icosahedron",
        "composition": dict(COMPOSITION),
        "lattice_constant_angstrom": 3.615,
        "vacuum_padding_per_side_angstrom": 5.0,
        "number_of_shells": 2,
    }
    recipe = _ADAPTER_TESTS["_finite_cluster_recipe"](params, COMPOSITION)
    records = [
        _construction_decision(
            {"project": {"project_id": recipe["project_id"],
                          "project_run_id": recipe["project_run_id"]}},
            **{
                "decision_id": decision["decision_id"],
                "object_id": decision["approval_ref"]["object_id"],
                "decision_record_id": decision.get("decision_record_id"),
                "sha256": decision["approval_ref"]["sha256"],
            },
        )
        if row["subject"] == "model_recipe.construction_mode" else row
        for row in recipe["decision_records"]
    ]
    for row in records:
        if row["subject"] == "model_recipe.construction_mode":
            row["project_id"] = recipe["project_id"]
            row["project_run_id"] = recipe["project_run_id"]
            row["target_id"] = recipe["target_id"]
    recipe["decision_records"] = records
    return recipe


def test_generation_adapter_accepts_distinct_decision_id_and_object_id(tmp_path):
    recipe = _adapter_recipe(_construction_decision(_planning_input()))
    result = execute_model_recipe(recipe, output_dir=tmp_path / "execution")
    assert result["status"] == "STRUCTURES_BUILT", result.get("diagnostics")
    assert result["candidate_structures"]
    assert all(
        report["status"] == "PASS"
        for candidate in result["candidate_structures"]
        for report in candidate.get("independent_validation_reports") or []
    )


@pytest.mark.parametrize(
    "override",
    [
        {"decision_record_id": "decision-record-3333333333333333"},
        {"object_id": ""},
        {"sha256": "z" * 64},
    ],
)
def test_generation_adapter_rejects_invalid_immutable_approval_ref(tmp_path, override):
    decision = _construction_decision(_planning_input())
    if "object_id" in override:
        decision["approval_ref"]["object_id"] = override.pop("object_id")
    if "sha256" in override:
        decision["approval_ref"]["sha256"] = override.pop("sha256")
    decision.update(override)
    recipe = _adapter_recipe(decision)

    result = execute_model_recipe(recipe, output_dir=tmp_path / "execution")
    assert result["status"] != "STRUCTURES_BUILT"
    diagnostics = result.get("diagnostics") or []
    assert any(
        "construction" in str(item.get("message") or "").lower()
        or "approval" in str(item.get("message") or "").lower()
        for item in diagnostics
    ), diagnostics


# ---------------------------------------------------------------------------
# Full main-path integration: start-resolved -> confirm -> structure-inventory
# -> select-structures -> submit-owner-decision (built-in factory) ->
# generate-models, with a source-less FINITE_CLUSTER target and an out-of-scope
# mention_only item.
# ---------------------------------------------------------------------------

_E2E_PROJECT = "synthetic-identity-binding-project"
_E2E_TARGET = "synthetic-source-less-cluster"
_E2E_ADAPTER_ID = "synthetic-identity-binding-adapter"
_FACTORY = (
    "pipeline_contracts.scientific_planning.owner_authorizer:"
    "build_local_owner_authorizer_integration"
)
_DOCX_BYTES = b"SYNTHETIC_TEST frozen source bytes for decision identity binding\n"
_DOCX_SHA = hashlib.sha256(_DOCX_BYTES).hexdigest()
_E2E_PROFILE = {
    "schema_version": "1.0.0", "project_id": _E2E_PROJECT,
    "project_adapter": {"id": _E2E_ADAPTER_ID, "version": "1.0.0",
                        "api_version": "1.0.0"},
}


class _ResolvedProfileAdapter:
    adapter_id = _E2E_ADAPTER_ID
    version = "1.0.0"
    api_version = "1.0.0"
    capabilities = {
        "resolved_profile_validation": "1.0.0",
        "review_package_builder": "1.0.0",
    }

    def validate_resolved_profile(self, parent, resolved, profile):
        return {
            "compilation_status": "NEEDS_REVIEW",
            "verification": "SYNTHETIC_TEST_RESOLVED_PROFILE_VALIDATED",
            "lineage": {},
        }

    def build_review_package(self, candidates, review_dir, *, preview_renderer):
        path = Path(review_dir) / "review_package.json"
        return _write_json(path, {
            "schema_version": "1.0.0",
            "review_status": "AWAITING_USER_REVIEW",
            "candidates": list(candidates),
            "data_classification": "SYNTHETIC_TEST",
        })


def _write_json(path: Path, value: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return path


def _e2e_manifest() -> dict:
    evidence = {
        "evidence_id": "ev-mention-only",
        "source": {"paragraph": 1},
        "block_kind": "paragraph",
        "text": "SYNTHETIC_TEST mention-only statement; not a confirmed target fact.",
        "source_type": "document",
        "source_sha256": _DOCX_SHA,
        "mention_only": True,
    }
    return {
        "schema_version": "1.0.0",
        "project": {"project_id": _E2E_PROJECT, "source_format": "docx",
                    "project_adapter_id": _E2E_ADAPTER_ID},
        "source_document": {"file_name": "synthetic-source.docx",
                            "sha256": _DOCX_SHA, "size_bytes": len(_DOCX_BYTES),
                            "parser": "SYNTHETIC_TEST"},
        "systems": [], "models": [], "method": {}, "tasks": [],
        "diagnostics": [], "compilation_status": "NEEDS_REVIEW",
        "field_provenance": {},
        "profile_overlay": {
            "source_kind": "profile", "profile_source": "SYNTHETIC_TEST",
            "profile_version": "SYNTHETIC_TEST", "values": deepcopy(_E2E_PROFILE),
        },
        "profile_field_provenance": {}, "profile_reconciliation": [],
        "unresolved_structured_fields": [], "unresolved_definitions": [],
        "claims": [
            {
                "claim_id": "claim-confirmation",
                "field_path": "systems.model_type",
                "value": "FINITE_CLUSTER",
                "claim_id": "claim-model-family",
                "status": "requires_confirmation",
                "evidence_ids": ["ev-mention-only"],
            },
            {
                "claim_id": "claim-model-family-confirmed",
                "field_path": "systems.model_type",
                "value": "FINITE_CLUSTER",
                "claim_status": "CONFIRMED",
                "evidence_ids": ["ev-mention-only"],
            },
            {
                "claim_id": "claim-mention-only",
                "field_path": "scientific_goals.synthetic_mention",
                "value": "SYNTHETIC_TEST unconfirmed mention",
                "claim_status": "MENTION_ONLY",
                "evidence_ids": ["ev-mention-only"],
                "mention_only": True,
            },
        ],
        "evidence": [evidence],
        "model_targets": [{
            "target_id": _E2E_TARGET,
            "name": "SYNTHETIC_TEST source-less metal cluster",
            "role": "model_target",
            "model_type": "FINITE_CLUSTER",
            "composition": dict(COMPOSITION),
            "elements": list(COMPOSITION),
            "atom_count": sum(COMPOSITION.values()),
            "shape": "icosahedron",
            "lattice_constant_angstrom": 3.615,
            "vacuum_padding_per_side_angstrom": 5.0,
            "number_of_shells": 2,
            "evidence_ids": [],
        }],
    }


def _cli(argv: list[str]) -> dict:
    from pipeline_contracts.cli import main as cli_main
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli_main(argv)
    payload = json.loads(out.getvalue())
    assert code == 0, (code, payload)
    return payload


def _submit_owner_decision(run_id: str, state_db: Path, output_root: Path,
                           target_id: str, key: str, value, *, evidence_id: str | None = None) -> dict:
    extra = ["--evidence-id", evidence_id] if evidence_id else []
    return _cli([
        "project", "submit-owner-decision", run_id,
        "--state-db", str(state_db), "--output-root", str(output_root),
        "--target-id", target_id,
        "--decision-key", key,
        "--decision-value-json", json.dumps(value),
        "--owner-identity", "SYNTHETIC_TEST owner",
        "--owner-authority", "PROJECT_OWNER",
        "--authorization-ref", "SYNTHETIC_TEST decision-identity-binding request",
        "--rationale", "SYNTHETIC_TEST explicit owner decision for the source-less cluster",
        "--integration-factory", _FACTORY,
        "--confirm-owner-decision", *extra,
    ])


def _read_with_stable_atom_ids(*args, **kwargs):
    """Test-only shim: emulate the outer adapter's builder-local atom identities."""
    import ase.io

    result = ORIGINAL_ASE_READ(*args, **kwargs)
    frames = result if isinstance(result, list) else [result]
    for atoms in frames:
        if atoms.arrays.get("atom_id") is None:
            atoms.new_array("atom_id", np.asarray(
                [f"atom-{index + 1:06d}" for index in range(len(atoms))],
                dtype="U64",
            ))
    return result


import ase.io as _ase_io

ORIGINAL_ASE_READ = _ase_io.read


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="legacy Windows MAX_PATH limits nested generate-models DAG attempt directories",
)
def test_finite_cluster_main_path_owner_identity_binding(tmp_path):
    from pipeline_contracts.project_adapters import (
        DEFAULT_PROJECT_ADAPTER_REGISTRY,
    )
    from pipeline_contracts.project_pipeline import ProjectPipeline

    state_db = tmp_path / "state.sqlite"
    output_root = tmp_path / "runs"
    output_root.mkdir()
    source_dir = tmp_path / "source"
    source_dir.mkdir()

    docx = source_dir / "synthetic-source.docx"
    docx.write_bytes(_DOCX_BYTES)
    manifest = _e2e_manifest()
    parent_path = _write_json(source_dir / "parent_manifest.json", manifest)
    resolved_path = _write_json(source_dir / "resolved_manifest.json", manifest)
    profile_path = _write_json(source_dir / "project_profile.json", _E2E_PROFILE)

    adapter = _ResolvedProfileAdapter()
    DEFAULT_PROJECT_ADAPTER_REGISTRY.register(adapter, replace=True)
    pipeline = None
    try:
        created = _cli([
            "project", "start-resolved", str(resolved_path),
            "--parent-manifest-file", str(parent_path),
            "--docx-file", str(docx),
            "--project-id", _E2E_PROJECT,
            "--project-profile", str(profile_path),
            "--state-db", str(state_db), "--output-root", str(output_root),
        ])
        run_id = created["project_run_id"]
        pipeline = ProjectPipeline(state_db, output_root)

        # Explicit source-evidence confirmation (the real CLI confirm stage).
        _cli([
            "project", "confirm", run_id,
            "--state-db", str(state_db), "--output-root", str(output_root),
            "--evidence-id", "ev-mention-only",
            "--confirmed-by", "SYNTHETIC_TEST owner",
            "--rationale", "SYNTHETIC_TEST confirms the retained mention_only row",
            "--changes", json.dumps({"reviewed": "SYNTHETIC_TEST"}),
        ])

        inventory = _cli([
            "project", "structure-inventory", run_id,
            "--state-db", str(state_db), "--output-root", str(output_root),
        ])
        targets = inventory["inventory"]["targets"]
        target = next(row for row in targets if row.get("model_family") == "FINITE_CLUSTER")
        assert target["source_evidence_ids"] == []
        selected_target_id = target["target_id"]

        _cli([
            "project", "select-structures", run_id,
            "--state-db", str(state_db), "--output-root", str(output_root),
            "--mode", "all", "--selected-by", "SYNTHETIC_TEST owner",
            "--rationale", "SYNTHETIC_TEST selects the only source-less cluster target",
            "--expected-inventory-sha256", inventory["inventory_sha256"],
            "--confirm-selection",
        ])

        # Real CLI owner decisions through the built-in local authorizer factory.
        model_type_decision = _submit_owner_decision(
            run_id, state_db, output_root, selected_target_id,
            "model_recipe.model_type", "FINITE_CLUSTER",
            evidence_id="ev-mention-only",
        )
        mode_decision = _submit_owner_decision(
            run_id, state_db, output_root, selected_target_id,
            "model_recipe.construction_mode", "OWNER_APPROVED_BUILDER_GENERATION",
            evidence_id="ev-mention-only",
        )
        for decision in (model_type_decision, mode_decision):
            assert decision["status"] == "OWNER_DECISION_RECORDED"
            record = decision["planner_decision_record"]
            assert record["decision_id"] != record["approval_ref"]["object_id"]
            assert decision["decision_id"] != decision["decision_record_id"]

        # The mention_only item is not an anchor for the selected source-less
        # target: inventory/selection must keep the target scope empty.
        selection = pipeline.validate_structure_selection(run_id)
        assert selection["selection"]["selected_target_ids"] == [selected_target_id]
        mention_rows = [
            row for row in pipeline.lifecycle.manifest(run_id).get("claims") or []
            if row.get("mention_only")
        ]
        assert mention_rows
        assert all(
            "ev-mention-only" not in (target.get("evidence_ids") or [])
            for target in targets
        )

        # Build a real executed plan from the real Planner fed by the real
        # CLI-submitted Owner DecisionRecords. Inject only the upstream planning
        # bridge; the Planner, DAG, Builder and MODEL_VALIDATE all run for real.
        owner_rows = pipeline.lifecycle.owner_scientific_decision_records_for_run(run_id)
        decisions = [dict(row["decision_record"]) for row in owner_rows]
        from pipeline_contracts.scientific_planning.manifest_adapter import (
            adapt_manifest_for_scientific_planning,
        )
        real_planning_input = adapt_manifest_for_scientific_planning(
            pipeline.lifecycle.manifest(run_id), project_id=_E2E_PROJECT,
            project_run_id=run_id,
            manifest_sha256=hashlib.sha256(
                (pipeline._run_root(run_id) / "manifest.json").read_bytes()
            ).hexdigest(),
        )
        real_refs = deepcopy(real_planning_input["evidence_refs"])
        assert real_refs
        real_evidence_id = real_refs[0]["evidence_id"]

        planning_input = _planning_input()
        planning_input["project"]["project_id"] = _E2E_PROJECT
        planning_input["project"]["project_run_id"] = run_id
        planning_input["project"]["target_id"] = selected_target_id
        planning_input["evidence_refs"] = real_refs
        for group in (
            "scientific_goals", "systems", "task_intents",
            "model_requirements", "scientific_constraints", "method_requirements",
        ):
            for row in planning_input.get(group) or []:
                if isinstance(row, dict) and "evidence_ids" in row:
                    row["evidence_ids"] = [real_evidence_id]
        plan_result = plan_model_recipe_from_context(
            planning_input,
            capability_routes=_PLANNER_TESTS["_supported_finite_cluster_route"](),
            approved_decisions=decisions,
            target_id=selected_target_id,
            structure_plugin_registry=STRUCTURE_PLUGIN_REGISTRY,
        )
        assert plan_result["status"] == "READY", {
            "gaps": [(g.get("code"), g.get("field_path"))
                     for g in plan_result.get("evidence_gaps") or []],
            "implementation": plan_result.get("implementation_gaps"),
        }
        recipe = deepcopy(plan_result["model_recipe"])
        recipe["project_id"] = _E2E_PROJECT
        recipe["project_run_id"] = run_id
        recipe["target_id"] = selected_target_id
        candidate_id = "construct-model-001-candidate-001"
        recipe["topology"] = {
            "atoms": [
                {"atom_id": f"{candidate_id}:atom:{index + 1:06d}", "element": symbol}
                for index, symbol in enumerate(
                    element for element, count in COMPOSITION.items() for _ in range(count)
                )
            ],
            "bonds": [],
        }
        recipe["planning_metadata"]["object_sha256"] = canonical_sha256({
            key: value for key, value in recipe.items() if key != "planning_metadata"
        })

        # Mark the source-evidence review complete; the synthetic source row is
        # already owner-confirmed by the CLI `confirm` stage above.
        pipeline.lifecycle.transition(
            run_id, "EVIDENCE_REVIEW", "COMPLETED",
            outputs={"reviewed": True, "evidence_review_source_type": "document",
                     "evidence_review_source_sha256": _DOCX_SHA},
        )

        flow = runpy.run_path(str(Path(__file__).with_name("test_project_model_flow.py")))
        api = flow["_FakeDataAnalysis"](tmp_path / "data-analysis")
        with patch(
            "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning",
            return_value={
                "status": "READY", "planning_input": planning_input,
                "planning_input_sha256": canonical_sha256(planning_input),
                "model_recipe": recipe,
                "model_recipe_sha256": recipe["planning_metadata"]["object_sha256"],
            },
        ), patch(
            "pipeline_contracts.scientific_planning.planning_orchestrator._load_required_model_flow_function",
            return_value=execute_model_recipe,
        ), patch.object(
            __import__("ase.io", fromlist=["read"]), "read",
            _read_with_stable_atom_ids,
        ):
            result = pipeline.generate_models(
                run_id, {"model_type": "FINITE_CLUSTER"},
                data_analysis_api=api, preview_renderer=None,
                data_analysis_project_root=api.root,
            )
        # The real Planner accepted the distinct-ID Owner receipts, and the
        # real registered Builder produced independently validated candidates.
        # The synthetic ASE constructor emits no Geometry/Topology validator
        # receipts, so this fixture stops at a downstream validation gate; it
        # must never stop at construction_mode/decision-identity again.
        diagnostics_text = json.dumps(
            result.get("diagnostics") or [], ensure_ascii=False, default=str
        )
        assert result["status"] != "BLOCKED", result
        assert result.get("stage") != "APPROVED_DECISION_APPLICATION", result
        assert "construction_mode" not in diagnostics_text, diagnostics_text
        assert "OWNER_FINITE_CLUSTER_CONSTRUCTION_DECISION_REQUIRED" not in diagnostics_text
        built = result.get("candidate_results") or []
        assert built, result
        assert all(
            Path(candidate["structure_path"]).is_file()
            and candidate.get("artifact_ref")
            for candidate in built
        ), built
        assert result.get("no_builder_invoked") is not True
    finally:
        if pipeline is not None:
            pipeline.close()
        DEFAULT_PROJECT_ADAPTER_REGISTRY.unregister(_E2E_ADAPTER_ID)
