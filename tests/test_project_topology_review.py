from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from pipeline_contracts.project_pipeline import ProjectPipeline, _write_json
from pipeline_contracts.scientific_planning.manifest_adapter import adapt_manifest_for_scientific_planning
from pipeline_contracts.scientific_planning.planning_orchestrator import _candidate_topology_review_contract
from projects.corr_dft_v4_1.model_plugin.review import build_review_package


def _review_ready_run(tmp_path: Path):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    project_id = "synthetic-topology-project"
    docx_bytes = b"SYNTHETIC_TEST frozen DOCX for topology review"
    docx_sha = hashlib.sha256(docx_bytes).hexdigest()
    manifest = {
        "project": {"project_id": project_id},
        "source_document": {
            "file_name": "source.docx",
            "sha256": docx_sha,
            "size_bytes": len(docx_bytes),
        },
        "evidence": [{"evidence_id": "ev-topology-scope", "source": {"paragraph": 4}}],
        "confirmations": [{
            "evidence_ids": ["ev-topology-scope"],
            "confirmed_by": "synthetic-reviewer",
            "rationale": "SYNTHETIC_TEST confirm the Frozen DOCX paragraph.",
        }],
        "claims": [],
    }
    run_id = pipeline.lifecycle.create(project_id, manifest)
    run_root = pipeline._run_root(run_id)
    source_path = run_root / "source" / "source.docx"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(docx_bytes)
    manifest_path = _write_json(run_root / "manifest.json", manifest)
    structure_path = run_root / "candidate.extxyz"
    structure_path.write_bytes(b"SYNTHETIC_TEST candidate geometry bytes")
    structure_sha = hashlib.sha256(structure_path.read_bytes()).hexdigest()
    artifact_ref = {
        "source_system": "Data_analysis",
        "verified": True,
        "uri": structure_path.resolve().as_uri(),
        "artifact_id": "synthetic-artifact-001",
        "sha256": structure_sha,
    }
    pipeline_result = {
        "planning_mode": "scientific_planning_core",
        "candidate_results": [{
            "candidate_id": "synthetic-candidate-001",
            "structure_path": str(structure_path),
            "structure_sha256": structure_sha,
            "artifact_ref": artifact_ref,
            "validation_report": {
                "status": "PASS",
                "structure_sha256": structure_sha,
                "topology_status": "NOT_ESTABLISHED",
                "topology_evidence_status": "NOT_ESTABLISHED",
                "topology_review_required_before_approval": True,
            },
        }],
    }
    result_path = _write_json(run_root / "pipeline_result.json", pipeline_result)
    pipeline.lifecycle.transition(run_id, "DOCX_INGEST", "COMPLETED", outputs={
        "source_docx": str(source_path),
        "source_sha256": docx_sha,
        "source_size_bytes": len(docx_bytes),
    })
    pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED", outputs={
        "manifest_path": str(manifest_path),
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
    })
    pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "COMPLETED", outputs={})
    pipeline.lifecycle.transition(run_id, "MODEL_GENERATE", "COMPLETED", outputs={})
    pipeline.lifecycle.transition(run_id, "MODEL_VALIDATE", "COMPLETED", outputs={})
    pipeline.lifecycle.transition(run_id, "MODEL_REVIEW", "COMPLETED", outputs={})
    pipeline.lifecycle.transition(run_id, "MODEL_APPROVAL", "AWAITING_APPROVAL", outputs={
        "pipeline_result": str(result_path),
        "candidate_id": "synthetic-candidate-001",
    })
    return pipeline, run_id, structure_path, pipeline_result


def test_geometry_pass_does_not_allow_approval_when_topology_is_unestablished(tmp_path):
    pipeline, run_id, _structure_path, _pipeline_result = _review_ready_run(tmp_path)
    try:
        with pytest.raises(RuntimeError, match="topology is NOT_ESTABLISHED"):
            pipeline.approve_model(
                run_id, candidate_id="synthetic-candidate-001",
                approver="synthetic-reviewer", approved=True,
            )
        assert pipeline.lifecycle.stage(run_id, "MODEL_APPROVAL")["status"] == "AWAITING_APPROVAL"
        assert pipeline.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE")["status"] == "PENDING"
    finally:
        pipeline.close()


def test_user_confirmed_not_applicable_requires_exact_source_evidencerefs_and_freezes_review(tmp_path):
    pipeline, run_id, _structure_path, _pipeline_result = _review_ready_run(tmp_path)
    try:
        manifest_path = pipeline._run_root(run_id) / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        task1 = adapt_manifest_for_scientific_planning(
            manifest,
            project_id="synthetic-topology-project",
            project_run_id=run_id,
            manifest_sha256=hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        )
        refs = task1["evidence_refs"]
        assert refs
        unrelated = [dict(item) for item in refs]
        unrelated[0]["source_sha256"] = "f" * 64
        with pytest.raises(ValueError, match="not an exact"):
            pipeline.approve_model(
                run_id,
                candidate_id="synthetic-candidate-001",
                approver="synthetic-reviewer",
                approved=True,
                topology_review={
                    "status": "NOT_APPLICABLE",
                    "reviewed_by": "synthetic-reviewer",
                    "rationale": "SYNTHETIC_TEST invalid source reference must be rejected.",
                    "evidence_refs": unrelated,
                },
            )
        assert pipeline.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE")["status"] == "PENDING"
        record = pipeline.approve_model(
            run_id,
            candidate_id="synthetic-candidate-001",
            approver="synthetic-reviewer",
            approved=True,
            topology_review={
                "status": "NOT_APPLICABLE",
                "reviewed_by": "synthetic-reviewer",
                "rationale": "SYNTHETIC_TEST: this candidate represents an isolated atomic reference; no bond graph is applicable.",
                "evidence_refs": refs,
            },
        )
        assert record["approval_status"] == "APPROVED"
        freeze = pipeline.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE")
        assert freeze["status"] == "COMPLETED"
        assert freeze["outputs"]["topology_review_sha256"]
        result_path = Path(pipeline.lifecycle.stage(run_id, "MODEL_APPROVAL")["outputs"]["pipeline_result"])
        approved_result = json.loads(result_path.read_text(encoding="utf-8"))
        approved_candidate = approved_result["candidate_results"][0]
        assert approved_candidate["validation_report"]["topology_status"] == "NOT_APPLICABLE"
        assert approved_candidate["topology_review"]["status"] == "NOT_APPLICABLE"
    finally:
        pipeline.close()


def test_review_package_keeps_unestablished_topology_visible_without_inventing_bonds(tmp_path):
    candidate = {
        "candidate_id": "candidate-topology-unresolved",
        "artifact": {"artifact_id": "synthetic-artifact"},
        "validation_report": {
            "status": "PASS",
            "structure_sha256": "a" * 64,
            "topology_status": "NOT_ESTABLISHED",
            "topology_review_required_before_approval": True,
        },
    }
    package_path = build_review_package([candidate], tmp_path / "review")
    package = json.loads(package_path.read_text(encoding="utf-8"))
    assert package["review_status"] == "BLOCKED_PREVIEW_UNAVAILABLE"
    assert package["candidates"][0]["topology_status"] == "NOT_ESTABLISHED"
    assert package["unresolved_scientific_definitions"][0]["candidate_id"] == candidate["candidate_id"]
    assert "no bonds were inferred from coordinates" in package["unresolved_scientific_definitions"][0]["reason"]


def test_multi_target_parent_requires_independent_child_run_approvals(tmp_path):
    pipeline, run_id, _structure_path, pipeline_result = _review_ready_run(tmp_path)
    try:
        pipeline_result["planning_mode"] = "target_scoped_children"
        pipeline_result["candidate_results"] = [
            {
                "candidate_id": "aggregate-cu",
                "target_id": "target-cu",
                "target_project_run_id": "child-run-cu",
                "child_candidate_id": "candidate-cu",
            },
            {
                "candidate_id": "aggregate-sn",
                "target_id": "target-sn",
                "target_project_run_id": "child-run-sn",
                "child_candidate_id": "candidate-sn",
            },
        ]
        stage = pipeline.lifecycle.stage(run_id, "MODEL_APPROVAL")
        result_path = Path(stage["outputs"]["pipeline_result"])
        result_path.write_text(json.dumps(pipeline_result, ensure_ascii=False, indent=2), encoding="utf-8")
        with pytest.raises(RuntimeError, match="Approve each candidate on its child Project Run"):
            pipeline.approve_model(
                run_id, candidate_id="aggregate-cu",
                approver="synthetic-reviewer", approved=True,
            )
        assert pipeline.lifecycle.stage(run_id, "MODEL_APPROVAL")["status"] == "AWAITING_APPROVAL"
        assert pipeline.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE")["status"] == "PENDING"
    finally:
        pipeline.close()

def test_topology_contract_requires_confirmed_exact_evidence_and_exact_atom_identity(tmp_path):
    pipeline, run_id, _structure_path, _pipeline_result = _review_ready_run(tmp_path)
    try:
        manifest_path = pipeline._run_root(run_id) / "manifest.json"
        manifest = pipeline.lifecycle.manifest(run_id)
        task1 = adapt_manifest_for_scientific_planning(
            manifest,
            project_id="synthetic-topology-project",
            project_run_id=run_id,
            manifest_sha256=hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        )
        refs = task1["evidence_refs"]
        assert refs

        recipe = {
            "topology": {
                "representation": "explicit_bond_graph",
                "atoms": [
                    {"atom_id": "Cu1", "element": "Cu"},
                    {"atom_id": "O1", "element": "O"},
                ],
                "bonds": [{"atom1": "Cu1", "atom2": "O1", "kind": "coordination"}],
            },
            "validation_contract": {
                "topology_evidence_status": "CONFIRMED",
                "topology_source_evidence_refs": refs,
            },
        }
        structure_mapping = {
            "arrays": {"atom_id": ["Cu1", "O1"]},
            "species": ["Cu", "O"],
        }
        accepted = _candidate_topology_review_contract(recipe, structure_mapping, refs)
        assert accepted["topology_status"] == "ESTABLISHED"
        assert accepted["topology_source_evidence_refs"] == refs

        unconfirmed = _candidate_topology_review_contract(recipe, structure_mapping, [])
        assert unconfirmed["topology_status"] == "NOT_ESTABLISHED"
        assert unconfirmed["topology_source_evidence_refs"] == []

        mismatched_atoms = _candidate_topology_review_contract(
            recipe,
            {"arrays": {"atom_id": ["Cu1", "O2"]}, "species": ["Cu", "O"]},
            refs,
        )
        assert mismatched_atoms["topology_status"] == "NOT_ESTABLISHED"
        assert any(
            "do not exactly match" in item
            for item in mismatched_atoms["topology_review_diagnostics"]
        )
    finally:
        pipeline.close()
