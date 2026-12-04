"""Actual synthetic Task 1 -> Task 2 -> Task 3 -> Task 4 integration acceptance.

The sibling adapters are independently owned. This test is skipped on the isolated
Task 4 PR branch until their exact public modules are composed for joint acceptance.
On the combined acceptance branch it calls the real T1/T2/T3 functions through the
normal ProjectPipeline path. Only the external Data_analysis custody API is faked.
All documents, endpoints and structures are SYNTHETIC_TEST inputs; no chemistry
acceptance, CP2K execution or external Data_analysis acceptance is claimed.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

import pytest
from unittest.mock import patch

import numpy as np
from ase import Atoms
from ase.io import write

from pipeline_contracts.project_pipeline import ProjectPipeline
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.integrations.ase_geometry_preview import render_geometry_preview


SYNTHETIC_TEST = "SYNTHETIC_TEST"
_PROJECT_ID = "synthetic-task4b-project"
_ADAPTER_MODULES = (
    "pipeline_contracts.scientific_planning.manifest_adapter",
    "pipeline_contracts.scientific_planning.model_recipe_planner",
    "pipeline_contracts.scientific_planning.structure_generation_adapter",
)


def _adapters_available() -> bool:
    for module in _ADAPTER_MODULES:
        try:
            if importlib.util.find_spec(module) is None:
                return False
        except (ImportError, ModuleNotFoundError, ValueError):
            return False
    return True


ADAPTERS_AVAILABLE = _adapters_available()


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                    encoding="utf-8")
    return path




def _reseal_model_recipe(recipe: dict) -> None:
    """Refresh a ModelRecipe's real seal_object identity and digest after a test mutation."""
    metadata = recipe["planning_metadata"]
    records = recipe["decision_records"]
    metadata["selection_records"] = json.loads(json.dumps(records, ensure_ascii=False))
    body = {key: value for key, value in recipe.items() if key != "planning_metadata"}
    id_material = dict(body)
    id_material["recipe_id"] = ""
    recipe["recipe_id"] = "model-" + canonical_sha256(id_material)[:20]
    body = {key: value for key, value in recipe.items() if key != "planning_metadata"}
    metadata["object_sha256"] = canonical_sha256(body)


def _reseal_planning_bundle(bundle: dict) -> None:
    """Refresh bundle identity after changing an embedded hash-protected ModelRecipe."""
    metadata = bundle["planning_metadata"]
    body = {key: value for key, value in bundle.items() if key != "planning_metadata"}
    id_material = dict(body)
    id_material["bundle_id"] = ""
    bundle["bundle_id"] = "bundle-" + canonical_sha256(id_material)[:20]
    body = {key: value for key, value in bundle.items() if key != "planning_metadata"}
    metadata["object_sha256"] = canonical_sha256(body)

def _endpoint_context() -> dict:
    values = {
        "charge": 0,
        "spin_multiplicity": 1,
        "constraints": [],
        "method_fingerprint": {
            "engine": "synthetic-no-calculator",
            "xc": "PBE",
            "basis": "TEST_ONLY",
            "fingerprint_version": 1,
        },
    }
    return {"initial": dict(values), "final": dict(values)}


class RecordingFakeDataAnalysisAPI:
    """SYNTHETIC_TEST recording double for the external Data_analysis custody boundary."""

    def __init__(self, project_root: Path):
        self.root = project_root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.files: dict[str, Path] = {}
        self.records: dict[str, dict] = {}
        self.events: list[dict] = []
        self.registrations: list[dict] = []
        self.source_artifact_id = "SYNTHETIC_TEST-DOCX-ARTIFACT"

    def _assert_root(self, project_root) -> None:
        if Path(project_root).resolve() != self.root:
            raise AssertionError("Data_analysis project root changed during the synthetic handoff")

    def register_inputs(self, project_root, input_path, *, source_class, received_from):
        self._assert_root(project_root)
        if source_class not in {"literature_document", "computational_output", "other"}:
            raise AssertionError(f"unexpected source class: {source_class!r}")
        source = Path(input_path).resolve(strict=True)
        artifact_id = (
            self.source_artifact_id
            if source_class == "literature_document"
            else f"SYNTHETIC_TEST-STRUCTURE-{len(self.registrations) + 1:03d}"
        )
        stored = (
            self.root / "data" / "original_received"
            / artifact_id / source.name
        )
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_bytes(source.read_bytes())
        self.files[artifact_id] = stored
        digest = _sha(stored)
        format_id = source.suffix.lstrip(".")
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "size_bytes": stored.stat().st_size,
            "sha256": digest,
            "source_class": source_class,
            "format_id": format_id,
            "format": {"format_id": format_id},
            "stored_relative_path": stored.relative_to(self.root).as_posix(),
            "received_from": received_from,
            "custody_class": "original_as_received",
        }
        registry_dir = self.root / "registry" / "artifacts"
        registry_dir.mkdir(parents=True, exist_ok=True)
        (registry_dir / f"{artifact_id}.json").write_text(
            json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        self.records[artifact_id] = record
        if source_class != "literature_document":
            self.registrations.append(record)
        self.events.append({"operation": "register_inputs", **record})
        return {"batch_id": "SYNTHETIC_TEST-BATCH", "registered_count": 1, "failures": [], "artifact_ids": [artifact_id]}

    def read_artifact_record(self, project_root, artifact_id):
        self._assert_root(project_root)
        return dict(self.records[artifact_id])

    def register_derived_artifact(
        self, project_root, file_path, *, source_artifact_ids,
        format_id, provenance,
    ):
        self._assert_root(project_root)
        parents = list(source_artifact_ids)
        if not parents:
            raise AssertionError("derived Artifact registration has no source lineage")
        if any(parent not in self.files for parent in parents):
            raise AssertionError("derived Artifact refers to an unknown parent Artifact")
        source = Path(file_path).resolve(strict=True)
        source.relative_to(self.root / "data" / "derived")
        digest = _sha(source)
        artifact_id = f"SYNTHETIC_TEST-DERIVED-{len(self.registrations) + 1:03d}"
        record = {
            "artifact_id": artifact_id,
            "sha256": digest,
            "format_id": format_id,
            "parent_artifact_ids": parents,
            "provenance": dict(provenance),
        }
        self.files[artifact_id] = source
        self.registrations.append(record)
        self.events.append({"operation": "register_derived_artifact", **record})
        return record

    def resolve_artifact_path(self, project_root, artifact_id):
        self._assert_root(project_root)
        path = self.files[artifact_id]
        self.events.append({
            "operation": "resolve_artifact_path",
            "artifact_id": artifact_id,
            "sha256": _sha(path),
        })
        return str(path)


def _new_parent_run(pipeline: ProjectPipeline, root: Path, manifest: dict, frozen_bytes: bytes):
    run_id = pipeline.lifecycle.create(_PROJECT_ID, manifest)
    run_root = pipeline._run_root(run_id)
    run_root.mkdir(parents=True, exist_ok=True)
    frozen_path = run_root / "source" / str(manifest["source_document"]["file_name"])
    frozen_path.parent.mkdir(parents=True, exist_ok=True)
    frozen_path.write_bytes(frozen_bytes)
    _write_json(run_root / "manifest.json", manifest)
    pipeline.lifecycle.transition(
        run_id, "DOCX_INGEST", "COMPLETED",
        outputs={
            "source_docx": str(frozen_path),
            "source_sha256": _sha(frozen_path),
            "source_size_bytes": frozen_path.stat().st_size,
            "project_adapter_id": "corr_dft_v4_1",
            "project_adapter_version": "4.1.0",
            "project_adapter_api_version": "1.0.0",
        },
    )
    pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED")
    pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "COMPLETED", outputs={"reviewed": True})
    return run_id, frozen_path


def _confirm_synthetic_target_scope(pipeline: ProjectPipeline, run_id: str):
    """SYNTHETIC_TEST only: record explicit scope before the target-matched Task 3 run."""
    inventory_result = pipeline.build_structure_inventory(run_id)
    inventory = inventory_result["inventory"]
    if inventory["target_count"] != 1:
        raise AssertionError(f"SYNTHETIC_TEST expected one target, got {inventory['target_count']}")
    target = inventory["targets"][0]
    if target["status"] != "READY" or target.get("model_family") != "TRANSITION_STATE_PATH":
        raise AssertionError(f"SYNTHETIC_TEST target is not READY/TRANSITION_STATE_PATH: {target}")
    selection_result = pipeline.select_structure_targets(
        run_id, mode="ALL", selected_by="SYNTHETIC_TEST reviewer",
        rationale="SYNTHETIC_TEST explicitly selects the only target after reviewing the complete Inventory.",
        expected_inventory_sha256=inventory_result["inventory_sha256"],
    )
    if selection_result["builder_invoked"] or selection_result["artifact_registered"]:
        raise AssertionError("SYNTHETIC_TEST scope selection must not invoke a Builder or register an Artifact")
    validated = pipeline.validate_structure_selection(run_id)
    if validated["selection"]["selection_sha256"] != selection_result["selection"]["selection_sha256"]:
        raise AssertionError("SYNTHETIC_TEST Selection Record did not survive validation")
    return inventory_result, selection_result


def _assert_synthetic_legacy_docx_review_inherited(
    pipeline: ProjectPipeline, parent_run_id: str, child_run_id: str,
):
    """Assert only the exact, hash-pinned legacy DOCX review was inherited."""
    child_stage = pipeline.lifecycle.stage(child_run_id, "EVIDENCE_REVIEW")
    outputs = child_stage.get("outputs") or {}
    manifest_path = pipeline._run_root(child_run_id) / "manifest.json"
    source_stage = pipeline.lifecycle.stage(parent_run_id, "DOCX_INGEST")
    source_path = Path(source_stage.get("outputs", {}).get("source_docx", ""))
    if child_stage.get("status") != "COMPLETED":
        raise AssertionError(f"SYNTHETIC_TEST child Evidence Review is not complete: {child_stage}")
    if outputs.get("legacy_docx_review_inherited") is not True:
        raise AssertionError(f"SYNTHETIC_TEST child did not record the legacy review inheritance: {outputs}")
    if outputs.get("source_project_run_id") != parent_run_id:
        raise AssertionError(f"SYNTHETIC_TEST review inheritance is not bound to the parent Run: {outputs}")
    if not source_path.is_file() or outputs.get("reviewed_source_sha256") != _sha(source_path):
        raise AssertionError(f"SYNTHETIC_TEST inherited DOCX SHA does not match retained bytes: {outputs}")
    if not manifest_path.is_file() or outputs.get("manifest_sha256") != _sha(manifest_path):
        raise AssertionError(f"SYNTHETIC_TEST inherited review is not bound to the child Manifest: {outputs}")


def _make_manifest_and_endpoints(root: Path):
    frozen_bytes = b"SYNTHETIC_TEST Frozen DOCX source bytes for Task 4B joint E2E\n"
    frozen_sha = hashlib.sha256(frozen_bytes).hexdigest()
    docx_name = "SYNTHETIC_TEST-source.docx"

    initial = Atoms(
        "OH2",
        positions=[[0.0, 0.0, 0.0], [0.9572, 0.0, 0.0], [-0.239987, 0.927297, 0.0]],
        cell=[12.0, 12.0, 12.0],
        pbc=False,
    )
    angle = np.deg2rad(38.0)
    rotation = np.array([
        [np.cos(angle), -np.sin(angle), 0.0],
        [np.sin(angle), np.cos(angle), 0.0],
        [0.0, 0.0, 1.0],
    ])
    final = initial.copy()
    final.positions = initial.positions @ rotation.T + np.array([0.15, 0.0, 0.0])

    initial_path = root / "SYNTHETIC_TEST-initial.extxyz"
    final_path = root / "SYNTHETIC_TEST-final.extxyz"
    write(str(initial_path), initial, format="extxyz")
    write(str(final_path), final, format="extxyz")
    initial_ref = {"path": str(initial_path), "sha256": _sha(initial_path)}
    final_ref = {"path": str(final_path), "sha256": _sha(final_path)}

    candidate_id = "construct-model-001-candidate-001"
    atom_ids = [f"{candidate_id}:atom:{index:06d}" for index in range(1, 4)]
    topology = {
        "atoms": [
            {"atom_id": atom_ids[0], "element": "O"},
            {"atom_id": atom_ids[1], "element": "H"},
            {"atom_id": atom_ids[2], "element": "H"},
        ],
        "bonds": [
            {"atom1": atom_ids[0], "atom2": atom_ids[1], "kind": "covalent"},
            {"atom1": atom_ids[0], "atom2": atom_ids[2], "kind": "covalent"},
        ],
        "fragments": {"water": {"atom_ids": atom_ids}},
    }

    evidence_text = {
        "ev-model-molecule": "SYNTHETIC_TEST evidence for the molecule model family.",
        "ev-model-neb": "SYNTHETIC_TEST evidence for a transition-state initial path.",
        "ev-goal": "SYNTHETIC_TEST goal: construct a reviewable water initial path.",
        "ev-initial": "SYNTHETIC_TEST hash-pinned initial endpoint.",
        "ev-final": "SYNTHETIC_TEST hash-pinned final endpoint.",
        "ev-atom-map": "SYNTHETIC_TEST atom index correspondence for the endpoints.",
        "ev-image-count": "SYNTHETIC_TEST requested total number of path images.",
        "ev-context": "SYNTHETIC_TEST matching endpoint electronic/method context.",
        "ev-idpp": "SYNTHETIC_TEST explicit IDPP interpolation settings.",
        "ev-validation": "SYNTHETIC_TEST minimum pair-distance validation setting.",
        "ev-topology": "SYNTHETIC_TEST explicit water topology for review.",
    }
    evidence = []
    claims = []

    def add_claim(field: str, value, evidence_id: str):
        claims.append({
            "claim_id": f"claim-{len(claims) + 1:03d}",
            "field": field,
            "value": value,
            "status": "CONFIRMED",
            "evidence_ids": [evidence_id],
        })

    for index, (evidence_id, excerpt) in enumerate(evidence_text.items(), start=1):
        evidence.append({
            "evidence_id": evidence_id,
            "source": {"paragraph": index},
            "block_kind": "paragraph",
            "text": excerpt,
            "excerpt": excerpt,
        })

    # Two source-backed model families deliberately require a scientific decision.
    add_claim("model_type", "MOLECULE", "ev-model-molecule")
    add_claim("model_type", "TRANSITION_STATE_PATH", "ev-model-neb")
    add_claim("aim", "Construct a reviewable synthetic water initial reaction path.", "ev-goal")
    add_claim("initial_artifact_ref", initial_ref, "ev-initial")
    add_claim("final_artifact_ref", final_ref, "ev-final")
    add_claim("atom_mapping_initial_to_final", [0, 1, 2], "ev-atom-map")
    add_claim("number_of_images", 5, "ev-image-count")
    add_claim("endpoint_context", _endpoint_context(), "ev-context")
    add_claim("idpp", {
        "steps": 60,
        "fmax_angstrom_per_step": 0.05,
        "mic": False,
    }, "ev-idpp")
    add_claim("validation", {
        "minimum_pair_distance_angstrom": 0.55,
    }, "ev-validation")
    add_claim("topology", topology, "ev-topology")

    manifest = {
        "schema_version": "1.0.0",
        "project": {
            "project_id": _PROJECT_ID,
            "source_format": "docx",
            "project_adapter_id": "corr_dft_v4_1",
            "project_adapter": {"id": "corr_dft_v4_1", "version": "4.1.0", "api_version": "1.0.0"},
        },
        "source_document": {
            "file_name": docx_name,
            "sha256": frozen_sha,
            "size_bytes": len(frozen_bytes),
            "parser": "SYNTHETIC_TEST",
        },
        "systems": [],
        "models": [],
        "method": {},
        "tasks": [],
        "diagnostics": [],
        "compilation_status": "NEEDS_REVIEW",
        "field_provenance": {},
        "profile_field_provenance": {},
        "profile_reconciliation": [],
        "unresolved_definitions": [],
        "unresolved_structured_fields": [],
        "claims": claims,
        "evidence": evidence,
        "model_targets": [{
            "target_id": "SYNTHETIC_TEST-water-transition-path",
            "name": "SYNTHETIC_TEST water transition path",
            "role": "transition_state_path",
            "model_type": "TRANSITION_STATE_PATH",
            "elements": ["O", "H", "H"],
            "atom_count": 3,
            "charge": 0,
            "multiplicities": [1],
            "initial_artifact_ref": initial_ref,
            "final_artifact_ref": final_ref,
            "atom_mapping_initial_to_final": [0, 1, 2],
            "number_of_images": 5,
            "evidence_ids": [
                "ev-model-neb", "ev-initial", "ev-final", "ev-atom-map",
                "ev-image-count", "ev-context", "ev-idpp", "ev-validation", "ev-topology",
            ],
        }],
        "profile_overlay": {
            "source_kind": "profile",
            "profile_source": "SYNTHETIC_TEST",
            "profile_version": "SYNTHETIC_TEST",
            # This synthetic fixture has no profile-sourced baseline values.
            # Keep the overlay valid but empty instead of inventing owner approvals.
            "values": {},
        },
        "confirmations": [],
    }
    return manifest, frozen_bytes, evidence_text


def _persist_dossier_from_task2_proposal(
    pipeline: ProjectPipeline, parent_run_id: str, root: Path,
    proposal: dict, evidence_text: dict,
) -> str:
    options = []
    evidence_matrix_by_id = {}
    for item in proposal.get("options", []):
        refs = item.get("evidence_refs") or []
        supporting_ids = []
        for ref in refs:
            evidence_id = str(ref["evidence_id"])
            supporting_ids.append(evidence_id)
            # The Task 1 EvidenceRef is already bound to the Frozen DOCX.
            # Preserve that exact identity; do not mint a second "literature"
            # EvidenceRef under the same evidence_id.
            evidence_matrix_by_id[evidence_id] = {
                "evidence_id": evidence_id,
                "title": f"SYNTHETIC_TEST {evidence_id}",
                "excerpt": evidence_text[evidence_id],
                "source_urls": [],
                "locator": dict(ref["locator"]),
                "source_evidence_ref": dict(ref),
                "full_text_sha256": str(ref["source_sha256"]),
                "polarity": "SUPPORTS",
            }
        options.append({
            "option_id": str(item["candidate_id"]),
            "label": str(item.get("value")),
            "value": item["value"],
            "supporting_evidence_ids": supporting_ids,
            "challenging_evidence_ids": [],
        })
    decision_id = str(proposal["decision_id"])
    dossier = {
        "schema_version": "1.0.0",
        "project_run_id": parent_run_id,
        "created_at": "2026-11-29T10:00:00+00:00",
        "status": "PROPOSED",
        "dossier_id": "SYNTHETIC_TEST-decision-dossier",
        "evidence_matrix": list(evidence_matrix_by_id.values()),
        "decisions": [{
            "decision_id": decision_id,
            "issue_id": "SYNTHETIC_TEST-model-family-issue",
            "subject": str(proposal["subject"]),
            "question": str(proposal["question"]),
            "status": "PROPOSED",
            "approval_status": "PENDING",
            "options": options,
            "assessment": {"evidence_ids": [], "status": "NOT_ASSESSED"},
        }],
    }
    dossier["dossier_sha256"] = canonical_sha256(dossier)
    dossier_dir = pipeline._run_root(parent_run_id) / "scientific_research" / dossier["dossier_id"]
    dossier_path = _write_json(dossier_dir / "decision_dossier.json", dossier)
    markdown_path = dossier_path.with_suffix(".md")
    markdown_path.write_text("# SYNTHETIC_TEST decision dossier\n", encoding="utf-8")
    pipeline.lifecycle.persist_research_dossier(
        parent_run_id, dossier["dossier_id"], dossier["dossier_sha256"],
        str(dossier_path), str(markdown_path),
        {"data_classification": SYNTHETIC_TEST, "decision_count": 1},
    )
    selected = next(item for item in options if item["value"] == "TRANSITION_STATE_PATH")
    return str(selected["option_id"])


@unittest.skipUnless(
    ADAPTERS_AVAILABLE,
    "T1/T2/T3 are independently owned sibling adapters; the exact modules are composed only in the joint acceptance branch.",
)
class TestTask4BActualJointE2E(unittest.TestCase):
    def test_actual_proposal_child_t1_t2_t3_blocks_without_independent_validator_receipts(self):
        from pipeline_contracts.scientific_planning import (
            manifest_adapter,
            model_recipe_planner,
            structure_generation_adapter,
        )

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            da_root = root / "data-analysis"
            api = RecordingFakeDataAnalysisAPI(da_root)
            manifest, frozen_bytes, evidence_text = _make_manifest_and_endpoints(root)
            parent_run_id, _ = _new_parent_run(pipeline, root, manifest, frozen_bytes)

            call_order = []
            task2_results = []
            task2_approved_inputs = []
            task3_results = []
            real_t1 = manifest_adapter.adapt_manifest_for_scientific_planning
            real_t2 = model_recipe_planner.plan_model_recipe_from_context
            real_t3 = structure_generation_adapter.execute_model_recipe

            def task1_recording(*args, **kwargs):
                call_order.append("T1")
                return real_t1(*args, **kwargs)

            def task2_recording(planning_input, **kwargs):
                call_order.append("T2")
                task2_approved_inputs.append(list(kwargs.get("approved_decisions") or []))
                result = real_t2(planning_input, **kwargs)
                task2_results.append(result)
                return result

            def task3_recording(model_recipe, **kwargs):
                call_order.append("T3")
                result = real_t3(model_recipe, **kwargs)
                task3_results.append(result)
                return result

            try:
                with (
                    patch.object(manifest_adapter, "adapt_manifest_for_scientific_planning",
                                 side_effect=task1_recording),
                    patch.object(model_recipe_planner, "plan_model_recipe_from_context",
                                 side_effect=task2_recording),
                    patch.object(structure_generation_adapter, "execute_model_recipe",
                                 side_effect=task3_recording),
                ):
                    # Normal ProjectPipeline call first asks T1/T2 to expose the actual
                    # evidence-backed alternatives. No Builder or Artifact registration
                    # is allowed while the model-family decision is pending.
                    proposal_result = pipeline.generate_models(
                        parent_run_id, None,
                        data_analysis_api=api,
                        preview_renderer=render_geometry_preview,
                        data_analysis_project_root=da_root,
                    )
                    self.assertEqual(proposal_result["status"], "DECISION_REQUIRED")
                    proposals = proposal_result["decision_proposals"]
                    self.assertEqual(len(proposals), 1)
                    self.assertEqual(proposals[0]["subject"], "model_recipe.model_type")
                    self.assertEqual(task3_results, [])
                    self.assertEqual(api.events, [])
                    self.assertFalse(proposal_result.get("workflow_created", False))

                    selected_option_id = _persist_dossier_from_task2_proposal(
                        pipeline, parent_run_id, root, proposals[0], evidence_text,
                    )
                    # This public approval API creates the immutable child revision,
                    # persists the approval, attaches it, and only then runs actual T1/T2.
                    approval_result = pipeline.approve_scientific_decision(
                        parent_run_id,
                        decision_id=proposals[0]["decision_id"],
                        option_id=selected_option_id,
                        approved_by="SYNTHETIC_TEST reviewer",
                        rationale="SYNTHETIC_TEST explicit choice after reviewing the declared alternatives.",
                        data_analysis_api=api,
                        data_analysis_project_root=da_root,
                    )
                    child_run_id = approval_result["new_project_run_id"]
                    attached = pipeline.lifecycle.approved_scientific_decisions_for_revision(child_run_id)
                    self.assertEqual(len(attached), 1)
                    self.assertEqual(attached[0]["project_run_id"], parent_run_id)
                    self.assertEqual(attached[0]["new_project_run_id"], child_run_id)
                    self.assertEqual(approval_result["planning_status"], "READY")

                    # The child inherits only the exact, hash-pinned legacy DOCX
                    # review; the scientific Decision remains a distinct same-Run act.
                    _assert_synthetic_legacy_docx_review_inherited(
                        pipeline, parent_run_id, child_run_id,
                    )

                    # A scientific Decision approval is not a structure-scope approval.
                    # Record the one exact SYNTHETIC_TEST target selection before Task 3.
                    self.assertEqual(task3_results, [])
                    inventory_result, selection_result = _confirm_synthetic_target_scope(
                        pipeline, child_run_id,
                    )
                    self.assertEqual(inventory_result["inventory"]["targets"][0]["name"],
                                     "SYNTHETIC_TEST water transition path")
                    self.assertEqual(selection_result["selection"]["mode"], "ALL")
                    self.assertEqual(task3_results, [])

                    # The normal Task 4 entry re-runs the actual adapters and actual ASE
                    # IDPP Builder only after the explicit scope Selection Record exists.
                    final_result = pipeline.generate_models(
                        child_run_id, None,
                        data_analysis_api=api,
                        preview_renderer=render_geometry_preview,
                        data_analysis_project_root=da_root,
                    )

                # The legacy T3 adapter returns Builder read-back PASS only.
                # It does not emit #169 independent Geometry + Topology reports.
                # Candidate custody completes, but ProjectLifecycle must stop before
                # Review/Approval until those immutable external reports are attached.
                self.assertEqual(final_result["status"], "INDEPENDENT_VALIDATION_BLOCKED")
                self.assertTrue(final_result["no_approval_created"])
                self.assertFalse(final_result["workflow_created"])
                self.assertFalse(final_result["calculation_plan_created"])
                self.assertEqual(call_order[-3:], ["T1", "T2", "T3"])
                self.assertGreaterEqual(call_order.count("T1"), 3)
                self.assertGreaterEqual(call_order.count("T2"), 3)

                self.assertEqual(len(task3_results), 1)
                builder_result = task3_results[0]
                self.assertEqual(builder_result["status"], "STRUCTURES_BUILT", builder_result["diagnostics"])
                self.assertEqual(len(builder_result["candidate_structures"]), 1)
                task3_candidate = builder_result["candidate_structures"][0]
                self.assertEqual(task3_candidate["validation"]["status"], "PASS")
                builder_receipt_path = Path(builder_result["provenance"]["receipt_path"])
                self.assertEqual(_sha(builder_receipt_path), builder_result["provenance"]["receipt_sha256"])

                self.assertEqual(len(final_result["candidate_results"]), 1)
                candidate = final_result["candidate_results"][0]
                self.assertEqual(candidate["validation_report"]["status"], "PASS")
                self.assertEqual(candidate["independent_validation_reports"], [])
                self.assertNotIn("independent_validation_receipt", candidate)
                structure_path = Path(candidate["structure_path"])
                self.assertTrue(structure_path.is_file())
                self.assertEqual(_sha(structure_path), candidate["artifact_ref"]["sha256"])

                # Data_analysis registration is complete, but no model approval
                # or downstream workflow is created from Builder-only validation.
                self.assertEqual(len(api.registrations), 1)
                registration = api.registrations[0]
                self.assertEqual(registration["source_class"], "computational_output")
                self.assertEqual(registration["sha256"], _sha(structure_path))
                self.assertIn("register_inputs", [item["operation"] for item in api.events])
                self.assertIn("resolve_artifact_path", [item["operation"] for item in api.events])

                child_stages = {item["stage"]: item for item in pipeline.lifecycle.stages(child_run_id)}
                self.assertEqual(child_stages["MODEL_GENERATE"]["status"], "COMPLETED")
                self.assertEqual(child_stages["MODEL_VALIDATE"]["status"], "BLOCKED")
                self.assertEqual(child_stages["MODEL_REVIEW"]["status"], "PENDING")
                self.assertEqual(child_stages["MODEL_APPROVAL"]["status"], "PENDING")
                self.assertEqual(child_stages["MODEL_ARTIFACT_FREEZE"]["status"], "PENDING")
                pending_path = Path(final_result["pipeline_result_path"])
                self.assertTrue(pending_path.is_file())
                pending = json.loads(pending_path.read_text(encoding="utf-8"))
                self.assertEqual(pending["status"], "AWAITING_INDEPENDENT_VALIDATION")
                self.assertTrue(pending["validation_diagnostics"])
                approval_count = pipeline.store._db.execute(
                    "SELECT COUNT(*) AS n FROM model_approval_records"
                ).fetchone()["n"]
                self.assertEqual(approval_count, 0)
                workflow_count = pipeline.store._db.execute(
                    "SELECT COUNT(*) AS n FROM workflow_runs"
                ).fetchone()["n"]
                self.assertEqual(workflow_count, 0)
            finally:
                pipeline.close()


    def test_production_literature_engine_decision_round_trip_stops_without_independent_receipts(self):
        from pipeline_contracts.scientific_planning import (
            manifest_adapter,
            model_recipe_planner,
            structure_generation_adapter,
        )
        import pipeline_contracts.scientific_planning.literature_engine as literature_engine

        provider_calls = []

        def synthetic_literature_search(query, databases, *, max_records, max_calls):
            provider_calls.append((query, list(databases)))
            return [], [{"provider": SYNTHETIC_TEST, "status": "NO_RESULTS", "query": query}]

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            da_root = root / "data-analysis"
            api = RecordingFakeDataAnalysisAPI(da_root)
            manifest, frozen_bytes, _ = _make_manifest_and_endpoints(root)
            parent_run_id, _ = _new_parent_run(pipeline, root, manifest, frozen_bytes)
            call_order = []
            task2_results = []
            task2_approved_inputs = []
            task3_results = []
            real_t1 = manifest_adapter.adapt_manifest_for_scientific_planning
            real_t2 = model_recipe_planner.plan_model_recipe_from_context
            real_t3 = structure_generation_adapter.execute_model_recipe

            def task1_recording(*args, **kwargs):
                call_order.append("T1")
                return real_t1(*args, **kwargs)

            def task2_recording(planning_input, **kwargs):
                call_order.append("T2")
                task2_approved_inputs.append(list(kwargs.get("approved_decisions") or []))
                result = real_t2(planning_input, **kwargs)
                task2_results.append(result)
                return result

            def task3_recording(model_recipe, **kwargs):
                call_order.append("T3")
                result = real_t3(model_recipe, **kwargs)
                task3_results.append(result)
                return result

            try:
                with (
                    patch.object(manifest_adapter, "adapt_manifest_for_scientific_planning",
                                 side_effect=task1_recording),
                    patch.object(model_recipe_planner, "plan_model_recipe_from_context",
                                 side_effect=task2_recording),
                    patch.object(structure_generation_adapter, "execute_model_recipe",
                                 side_effect=task3_recording),
                    patch.object(literature_engine, "_search_with_lookup",
                                 side_effect=synthetic_literature_search),
                ):
                    generated = pipeline.generate_models(
                        parent_run_id, None,
                        data_analysis_api=api,
                        preview_renderer=render_geometry_preview,
                        data_analysis_project_root=da_root,
                    )
                    self.assertEqual(generated["status"], "DECISION_REQUIRED")
                    self.assertEqual(len(task2_results), 1)
                    task2_result = task2_results[0]
                    task2_proposals = task2_result["decision_proposals"]
                    self.assertTrue(task2_proposals)
                    self.assertEqual(task3_results, [])
                    self.assertEqual(api.events, [])

                    model_stage = pipeline.lifecycle.stage(parent_run_id, "MODEL_GENERATE")
                    outputs = model_stage.get("outputs") or {}
                    self.assertEqual(model_stage["status"], "PENDING")
                    self.assertNotIn("planner_context_path", outputs)
                    flow_status = json.loads(
                        (pipeline._run_root(parent_run_id) / "manifest_model_flow_status.json").read_text(encoding="utf-8")
                    )
                    planning_files = flow_status["planning"]["files"]
                    context = json.loads(Path(planning_files["planner_context.json"]).read_text(encoding="utf-8"))
                    result_path = Path(context["model_recipe_planner_result_path"])
                    persisted_task2 = json.loads(result_path.read_text(encoding="utf-8"))
                    self.assertEqual(persisted_task2["decision_proposals"], task2_proposals)
                    bundle = json.loads(Path(planning_files["planning_bundle.json"]).read_text(encoding="utf-8"))
                    bundle_sha = bundle["planning_metadata"]["object_sha256"]
                    self.assertEqual(
                        canonical_sha256({key: value for key, value in bundle.items()
                                          if key != "planning_metadata"}),
                        bundle_sha,
                    )

                    # Exercise the real public research path; no test helper writes a Dossier.
                    research_result = pipeline.research_scientific(
                        parent_run_id,
                        skill_executor=None,
                        allow_external_ai=False,
                        full_text_enabled=False,
                        max_records=2,
                        max_calls=1,
                    )
                    dossier = pipeline.scientific_decisions(parent_run_id)
                    self.assertEqual(research_result["dossier_id"], dossier["dossier_id"])
                    self.assertEqual(dossier["project_run_id"], parent_run_id)
                    self.assertEqual(
                        dossier["dossier_sha256"],
                        canonical_sha256({key: value for key, value in dossier.items()
                                          if key != "dossier_sha256"}),
                    )
                    lineage = dossier["model_recipe_planning_provenance"]
                    self.assertEqual(lineage["planning_bundle_sha256"], bundle_sha)
                    self.assertEqual(lineage["planning_bundle_sha256_status"], "VERIFIED")
                    self.assertEqual(
                        lineage["task2_result_file_sha256"],
                        hashlib.sha256(result_path.read_bytes()).hexdigest(),
                    )
                    # The Task 4 PlanningBundle owns the final SHA-protected
                    # ModelRecipe, including when Task 2 has unresolved model-family
                    # alternatives and therefore cannot yet return an executable recipe.
                    recipe = bundle["model_recipes"][0]
                    canonical_records = recipe["decision_records"]
                    self.assertEqual(
                        persisted_task2["decision_records"],
                        canonical_records,
                    )
                    self.assertEqual(lineage["model_recipe_sha256"],
                                     recipe["planning_metadata"]["object_sha256"])
                    self.assertEqual(lineage["model_recipe_sha256_status"], "VERIFIED")

                    decisions = {item["decision_id"]: item for item in dossier["decisions"]}
                    evidence_by_id = {item["evidence_id"]: item for item in dossier["evidence_matrix"]}
                    projected_task2_ids = {
                        str(item.get("decision_id"))
                        for item in dossier["decisions"]
                        if isinstance(item.get("task2_decision_record"), dict)
                    }
                    self.assertEqual(
                        projected_task2_ids,
                        {str(item["decision_id"]) for item in task2_proposals},
                    )
                    for proposal in task2_proposals:
                        decision = decisions[proposal["decision_id"]]
                        record = next(
                            item for item in canonical_records
                            if item["decision_id"] == proposal["decision_id"]
                        )
                        self.assertEqual(proposal["decision_record"], record)
                        self.assertEqual(decision["subject"], proposal["subject"])
                        self.assertEqual(decision["question"], proposal["question"])
                        self.assertEqual(decision["task2_decision_record"], record)
                        self.assertEqual(decision["status"], "PROPOSED")
                        self.assertEqual(decision["approval_status"], "PENDING")
                        self.assertIsNone(decision["selected_option_id"])
                        self.assertIsNone(decision["assessment"]["option_id"])
                        self.assertEqual(decision["assessment"]["status"],
                                         "NO_RECOMMENDATION_INSUFFICIENT_EVIDENCE")
                        candidates = record["candidates"]
                        self.assertEqual(
                            [item["option_id"] for item in decision["options"]],
                            [item["candidate_id"] for item in candidates],
                        )
                        for option, candidate in zip(decision["options"], candidates):
                            self.assertEqual(option["value"], candidate["value"])
                            self.assertEqual(option["source_evidence_refs"], candidate["evidence_refs"])
                            self.assertEqual(option["source_evidence_ids"],
                                             sorted(ref["evidence_id"] for ref in candidate["evidence_refs"]))
                            self.assertEqual(option["supporting_evidence_ids"], [])
                            self.assertEqual(option["challenging_evidence_ids"], [])
                            self.assertEqual(option["polarity"], "UNASSESSED")
                            self.assertEqual(option["assessment_status"], "NOT_ASSESSED")
                            self.assertEqual(option["evidence_relation"], "CANDIDATE_SOURCE_PROVENANCE_ONLY")
                            for evidence_ref in candidate["evidence_refs"]:
                                row = evidence_by_id[evidence_ref["evidence_id"]]
                                self.assertEqual(row["source_evidence_ref"], evidence_ref)
                                self.assertEqual(row["polarity"], "UNASSESSED")
                                self.assertEqual(row["publication_reliability"], "NOT_ASSESSED")

                    # A stale/unknown option is rejected before a child Run or approvals exist.
                    model_type_proposal = next(
                        item for item in task2_proposals if item["subject"] == "model_recipe.model_type"
                    )
                    def table_counts():
                        names = ("project_lifecycle_runs", "scientific_decision_records",
                                 "model_approval_records", "workflow_runs")
                        return {
                            name: pipeline.store._db.execute(
                                f"SELECT COUNT(*) AS n FROM {name}"
                            ).fetchone()["n"]
                            for name in names
                        }
                    before = table_counts()
                    with self.assertRaises(ValueError):
                        pipeline.approve_scientific_decision(
                            parent_run_id,
                            decision_id=model_type_proposal["decision_id"],
                            option_id="SYNTHETIC_TEST_stale_option",
                            approved_by="SYNTHETIC_TEST reviewer",
                            rationale="SYNTHETIC_TEST stale option must be rejected.",
                            data_analysis_api=api,
                            data_analysis_project_root=da_root,
                        )
                    self.assertEqual(table_counts(), before)
                    self.assertEqual(task3_results, [])
                    self.assertEqual(api.events, [])

                    selected = next(
                        item for item in model_type_proposal["decision_record"]["candidates"]
                        if item["value"] == "TRANSITION_STATE_PATH"
                    )
                    approval = pipeline.approve_scientific_decision(
                        parent_run_id,
                        decision_id=model_type_proposal["decision_id"],
                        option_id=selected["candidate_id"],
                        approved_by="SYNTHETIC_TEST reviewer",
                        rationale="SYNTHETIC_TEST explicit choice from the persisted production Dossier.",
                        data_analysis_api=api,
                        data_analysis_project_root=da_root,
                    )
                    child_run_id = approval["new_project_run_id"]
                    self.assertEqual(approval["planning_status"], "READY")
                    self.assertEqual(task3_results, [])
                    attached = pipeline.lifecycle.approved_scientific_decisions_for_revision(child_run_id)
                    self.assertEqual(len(attached), 1)
                    self.assertEqual(attached[0]["option_id"], selected["candidate_id"])

                    # The child's legacy source review must remain bound to the
                    # same retained DOCX bytes and its own exact Manifest SHA.
                    _assert_synthetic_legacy_docx_review_inherited(
                        pipeline, parent_run_id, child_run_id,
                    )

                    # A scientific Decision approval is not a structure-scope approval.
                    # Create and explicitly select the single SYNTHETIC_TEST target first.
                    self.assertEqual(task3_results, [])
                    inventory_result, selection_result = _confirm_synthetic_target_scope(
                        pipeline, child_run_id,
                    )
                    self.assertEqual(inventory_result["inventory"]["target_count"], 1)
                    self.assertEqual(selection_result["selection"]["scientific_approval"],
                                     "NOT_GRANTED_BY_SCOPE_SELECTION")
                    self.assertEqual(task3_results, [])

                    final_result = pipeline.generate_models(
                        child_run_id, None,
                        data_analysis_api=api,
                        preview_renderer=render_geometry_preview,
                        data_analysis_project_root=da_root,
                    )
                    # The real literature/DecisionRecord round trip resolves Task 2,
                    # but this legacy T3 route still supplies no independent #169 reports.
                    self.assertEqual(final_result["status"], "INDEPENDENT_VALIDATION_BLOCKED")
                    self.assertTrue(final_result["no_approval_created"])
                    self.assertEqual(call_order[-3:], ["T1", "T2", "T3"])
                    self.assertEqual(len(task3_results), 1)
                    self.assertEqual(task3_results[0]["status"], "STRUCTURES_BUILT")
                    self.assertEqual(len(final_result["candidate_results"]), 1)
                    candidate = final_result["candidate_results"][0]
                    self.assertEqual(candidate["independent_validation_reports"], [])
                    self.assertNotIn("independent_validation_receipt", candidate)
                    self.assertEqual(len(api.registrations), 1)
                    self.assertFalse(final_result["workflow_created"])
                    self.assertFalse(final_result["calculation_plan_created"])
                    stages = {item["stage"]: item for item in pipeline.lifecycle.stages(child_run_id)}
                    self.assertEqual(stages["MODEL_VALIDATE"]["status"], "BLOCKED")
                    self.assertEqual(stages["MODEL_REVIEW"]["status"], "PENDING")
                    self.assertEqual(stages["MODEL_APPROVAL"]["status"], "PENDING")
                    approval_count = pipeline.store._db.execute(
                        "SELECT COUNT(*) AS n FROM model_approval_records"
                    ).fetchone()["n"]
                    self.assertEqual(approval_count, 0)
            finally:
                pipeline.close()

    def test_production_task2_missing_evidence_refs_blocks_dossier_before_side_effects(self):
        from pipeline_contracts.scientific_planning import (
            manifest_adapter,
            model_recipe_planner,
            structure_generation_adapter,
        )
        import pipeline_contracts.scientific_planning.literature_engine as literature_engine

        def synthetic_literature_search(query, databases, *, max_records, max_calls):
            return [], [{"provider": SYNTHETIC_TEST, "status": "NO_RESULTS", "query": query}]

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            da_root = root / "data-analysis"
            api = RecordingFakeDataAnalysisAPI(da_root)
            manifest, frozen_bytes, _ = _make_manifest_and_endpoints(root)
            run_id, _ = _new_parent_run(pipeline, root, manifest, frozen_bytes)
            task3_calls = []
            real_t3 = structure_generation_adapter.execute_model_recipe

            def task3_recording(*args, **kwargs):
                task3_calls.append(True)
                return real_t3(*args, **kwargs)

            try:
                with (
                    patch.object(structure_generation_adapter, "execute_model_recipe",
                                 side_effect=task3_recording),
                    patch.object(literature_engine, "_search_with_lookup",
                                 side_effect=synthetic_literature_search),
                ):
                    proposal = pipeline.generate_models(
                        run_id, None,
                        data_analysis_api=api,
                        preview_renderer=render_geometry_preview,
                        data_analysis_project_root=da_root,
                    )
                    self.assertEqual(proposal["status"], "DECISION_REQUIRED")
                    flow_status = json.loads(
                        (pipeline._run_root(run_id) / "manifest_model_flow_status.json").read_text(encoding="utf-8")
                    )
                    context_path = flow_status["planning"]["files"]["planner_context.json"]
                    context = json.loads(Path(context_path).read_text(encoding="utf-8"))
                    result_path = Path(context["model_recipe_planner_result_path"])
                    task2_result = json.loads(result_path.read_text(encoding="utf-8"))
                    self.assertTrue(task2_result["decision_proposals"])
                    for proposal_item in task2_result["decision_proposals"]:
                        for option in proposal_item["options"]:
                            option["evidence_refs"] = []
                    _write_json(result_path, task2_result)
                    # Task 4 keeps a second immutable-flow copy of the planner result;
                    # update that synthetic fixture too so the test reaches the
                    # candidate EvidenceRef validator rather than the duplicate-copy guard.
                    flow_path = pipeline._run_root(run_id) / "manifest_model_flow_status.json"
                    flow = json.loads(flow_path.read_text(encoding="utf-8"))
                    flow["model_recipe_planner_result"] = task2_result
                    context["model_recipe_decision_proposals"] = task2_result["decision_proposals"]
                    _write_json(Path(context_path), context)
                    _write_json(flow_path, flow)

                    with self.assertRaises(ValueError):
                        pipeline.research_scientific(
                            run_id,
                            skill_executor=None,
                            allow_external_ai=False,
                            full_text_enabled=False,
                            max_records=1,
                            max_calls=1,
                        )
                    self.assertFalse((pipeline._run_root(run_id) / "scientific_research").exists())
                    self.assertEqual(task3_calls, [])
                    self.assertEqual(api.events, [])
                    self.assertEqual(api.registrations, [])
            finally:
                pipeline.close()

    def test_production_task2_proposals_are_bound_to_hash_protected_canonical_decision_records(self):
        from pipeline_contracts.scientific_planning import (
            structure_generation_adapter,
        )
        import pipeline_contracts.scientific_planning.literature_engine as literature_engine

        def synthetic_literature_search(query, databases, *, max_records, max_calls):
            return [], [{"provider": SYNTHETIC_TEST, "status": "NO_RESULTS", "query": query}]

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            da_root = root / "data-analysis"
            api = RecordingFakeDataAnalysisAPI(da_root)
            manifest, frozen_bytes, _ = _make_manifest_and_endpoints(root)
            run_id, _ = _new_parent_run(pipeline, root, manifest, frozen_bytes)
            task3_calls = []
            real_t3 = structure_generation_adapter.execute_model_recipe

            def task3_recording(*args, **kwargs):
                task3_calls.append(True)
                return real_t3(*args, **kwargs)

            def counts():
                names = (
                    "project_lifecycle_runs", "scientific_decision_records",
                    "model_approval_records", "workflow_runs",
                )
                return {
                    name: pipeline.store._db.execute(
                        f"SELECT COUNT(*) AS n FROM {name}"
                    ).fetchone()["n"]
                    for name in names
                }

            def refresh_task4_copies(task2_result, bundle, flow_template, context_template,
                                     flow_path, context_path, result_path, bundle_path):
                flow = json.loads(json.dumps(flow_template, ensure_ascii=False))
                context = json.loads(json.dumps(context_template, ensure_ascii=False))
                flow["model_recipe_planner_result"] = task2_result
                context["model_recipe_decision_proposals"] = task2_result["decision_proposals"]
                _write_json(result_path, task2_result)
                _write_json(bundle_path, bundle)
                flow["planning"]["bundle_sha256"] = bundle["planning_metadata"]["object_sha256"]
                flow["planning"]["bundle_id"] = bundle["bundle_id"]
                _write_json(Path(context_path), context)
                _write_json(flow_path, flow)

            def mutate_record_value(result, bundle):
                result["decision_proposals"][0]["decision_record"]["candidates"][0]["value"] = (
                    "SYNTHETIC_TEST tampered raw value"
                )

            def mutate_record_evidence_ref(result, bundle):
                result["decision_proposals"][0]["decision_record"]["candidates"][0]["evidence_refs"][0]["source_sha256"] = "0" * 64

            def mutate_question(result, bundle):
                result["decision_proposals"][0]["question"] += " (SYNTHETIC_TEST tampered)"

            def remove_option(result, bundle):
                result["decision_proposals"][0]["options"].pop()

            def add_extra_option(result, bundle):
                options = result["decision_proposals"][0]["options"]
                extra = json.loads(json.dumps(options[0], ensure_ascii=False))
                extra["candidate_id"] = "SYNTHETIC_TEST-extra-candidate"
                options.append(extra)

            def duplicate_option_id(result, bundle):
                options = result["decision_proposals"][0]["options"]
                options[1]["candidate_id"] = options[0]["candidate_id"]

            def mutate_option_value(result, bundle):
                result["decision_proposals"][0]["options"][0]["value"] = "SYNTHETIC_TEST changed option value"

            def mutate_option_evidence_ref(result, bundle):
                result["decision_proposals"][0]["options"][0]["evidence_refs"][0]["source_sha256"] = "0" * 64

            def mutate_proposal_source_refs(result, bundle):
                result["decision_proposals"][0]["source_evidence_refs"][0]["source_sha256"] = "0" * 64

            def duplicate_canonical_decision_id(result, bundle):
                duplicate = json.loads(json.dumps(bundle["model_recipes"][0]["decision_records"][0],
                                                  ensure_ascii=False))
                bundle["model_recipes"][0]["decision_records"].append(duplicate)
                result["decision_records"].append(json.loads(json.dumps(duplicate, ensure_ascii=False)))
                _reseal_model_recipe(bundle["model_recipes"][0])
                _reseal_planning_bundle(bundle)

            def remove_canonical_decision_record(result, bundle):
                proposal_id = result["decision_proposals"][0]["decision_id"]
                result["decision_records"] = [
                    item for item in result["decision_records"] if item["decision_id"] != proposal_id
                ]
                canonical_recipe = bundle["model_recipes"][0]
                canonical_recipe["decision_records"] = [
                    item for item in canonical_recipe["decision_records"]
                    if item["decision_id"] != proposal_id
                ]
                _reseal_model_recipe(canonical_recipe)
                _reseal_planning_bundle(bundle)

            cases = (
                ("proposal DecisionRecord raw value copy tampered", mutate_record_value,
                 "proposal DecisionRecord copy differs"),
                ("proposal DecisionRecord EvidenceRef copy tampered", mutate_record_evidence_ref,
                 "proposal DecisionRecord copy differs"),
                ("proposal question tampered", mutate_question,
                 "proposal question differs from canonical minimum_questions"),
                ("candidate ID omitted", remove_option, "missing or extra candidate IDs"),
                ("candidate ID extra", add_extra_option, "missing or extra candidate IDs"),
                ("candidate ID duplicated", duplicate_option_id, "duplicate option candidate_id"),
                ("option raw value tampered", mutate_option_value,
                 "candidate identity/value mismatch"),
                ("option EvidenceRef tampered", mutate_option_evidence_ref,
                 "Task 2 EvidenceRefs missing/changed"),
                ("proposal source EvidenceRefs tampered", mutate_proposal_source_refs,
                 "proposal source EvidenceRefs differ"),
                ("canonical decision_id duplicated", duplicate_canonical_decision_id,
                 "duplicate DecisionRecord decision_id"),
                ("proposal has no canonical DecisionRecord", remove_canonical_decision_record,
                 "no unique hash-protected canonical DecisionRecord"),
            )

            try:
                with (
                    patch.object(structure_generation_adapter, "execute_model_recipe",
                                 side_effect=task3_recording),
                    patch.object(literature_engine, "_search_with_lookup",
                                 side_effect=synthetic_literature_search),
                ):
                    generated = pipeline.generate_models(
                        run_id, None,
                        data_analysis_api=api,
                        preview_renderer=render_geometry_preview,
                        data_analysis_project_root=da_root,
                    )
                    self.assertEqual(generated["status"], "DECISION_REQUIRED")
                    self.assertEqual(task3_calls, [])
                    self.assertEqual(api.events, [])
                    self.assertEqual(api.registrations, [])

                    flow_path = pipeline._run_root(run_id) / "manifest_model_flow_status.json"
                    flow_template = json.loads(flow_path.read_text(encoding="utf-8"))
                    context_path = flow_template["planning"]["files"]["planner_context.json"]
                    context_template = json.loads(Path(context_path).read_text(encoding="utf-8"))
                    result_path = Path(context_template["model_recipe_planner_result_path"])
                    bundle_path = Path(flow_template["planning"]["files"]["planning_bundle.json"])
                    pristine_result = json.loads(result_path.read_text(encoding="utf-8"))
                    pristine_bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
                    self.assertTrue(pristine_result["decision_proposals"])
                    self.assertTrue(pristine_result["decision_records"])
                    self.assertTrue(pristine_bundle["model_recipes"][0]["decision_records"])
                    self.assertEqual(
                        pristine_result["decision_records"],
                        pristine_bundle["model_recipes"][0]["decision_records"],
                    )
                    initial_counts = counts()

                    for label, mutate, expected_error in cases:
                        with self.subTest(case=label):
                            task2_result = json.loads(json.dumps(pristine_result, ensure_ascii=False))
                            bundle = json.loads(json.dumps(pristine_bundle, ensure_ascii=False))
                            mutate(task2_result, bundle)
                            refresh_task4_copies(
                                task2_result, bundle, flow_template, context_template,
                                flow_path, context_path, result_path, bundle_path,
                            )
                            with self.assertRaisesRegex(ValueError, expected_error):
                                pipeline.research_scientific(
                                    run_id,
                                    skill_executor=None,
                                    allow_external_ai=False,
                                    full_text_enabled=False,
                                    max_records=1,
                                    max_calls=1,
                                )
                            self.assertFalse(
                                (pipeline._run_root(run_id) / "scientific_research").exists(),
                                "a rejected proposal must not write or persist a Dossier",
                            )
                            self.assertEqual(task3_calls, [], "Task 3 Builder must not run")
                            self.assertEqual(api.events, [], "no Data_analysis side effects are allowed")
                            self.assertEqual(api.registrations, [], "no Artifact registration is allowed")
                            self.assertEqual(counts(), initial_counts, "no child Run/approval rows may be created")
            finally:
                pipeline.close()

    def test_stale_attached_dossier_stops_before_task2_builder_or_artifact_side_effects(self):
        from pipeline_contracts.scientific_planning import (
            manifest_adapter,
            model_recipe_planner,
            structure_generation_adapter,
        )

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            da_root = root / "data-analysis"
            api = RecordingFakeDataAnalysisAPI(da_root)
            frozen_bytes = b"SYNTHETIC_TEST stale Dossier gate source bytes\n"
            frozen_sha = hashlib.sha256(frozen_bytes).hexdigest()
            docx_path = root / "SYNTHETIC_TEST-stale.docx"
            docx_path.write_bytes(frozen_bytes)
            manifest = {
                "schema_version": "1.0.0",
                "project": {
            "project_id": _PROJECT_ID,
            "source_format": "docx",
            "project_adapter_id": "corr_dft_v4_1",
            "project_adapter": {"id": "corr_dft_v4_1", "version": "4.1.0", "api_version": "1.0.0"},
        },
                "source_document": {
                    "file_name": docx_path.name, "sha256": frozen_sha,
                    "size_bytes": len(frozen_bytes), "parser": "SYNTHETIC_TEST",
                },
                "diagnostics": [], "claims": [], "evidence": [], "confirmations": [],
            }
            parent_id, _ = _new_parent_run(pipeline, root, manifest, frozen_bytes)
            child_id = pipeline.lifecycle.create(_PROJECT_ID, manifest)
            child_root = pipeline._run_root(child_id)
            child_root.mkdir(parents=True)
            child_docx = child_root / "source" / docx_path.name
            child_docx.parent.mkdir(parents=True)
            child_docx.write_bytes(frozen_bytes)
            _write_json(child_root / "manifest.json", manifest)
            pipeline.lifecycle.transition(
                child_id, "DOCX_INGEST", "COMPLETED",
                outputs={
                    "source_docx": str(child_docx),
                    "source_sha256": frozen_sha,
                    "parent_project_run_id": parent_id,
                    "project_adapter_id": "corr_dft_v4_1",
                    "project_adapter_version": "4.1.0",
                    "project_adapter_api_version": "1.0.0",
                },
            )
            pipeline.lifecycle.transition(child_id, "PLAN_COMPILE", "COMPLETED")
            pipeline.lifecycle.transition(child_id, "EVIDENCE_REVIEW", "COMPLETED")

            dossier = {
                "dossier_id": "SYNTHETIC_TEST-stale-dossier",
                "project_run_id": parent_id,
                "created_at": "2026-11-29T10:00:00+00:00",
                "evidence_matrix": [],
                "decisions": [{
                    "decision_id": "SYNTHETIC_TEST-stale-decision",
                    "issue_id": "SYNTHETIC_TEST-stale-issue",
                    "subject": "model_recipe.model_type",
                    "options": [{
                        "option_id": "SYNTHETIC_TEST-stale-option",
                        "value": "TRANSITION_STATE_PATH",
                        "supporting_evidence_ids": ["SYNTHETIC_TEST-stale-evidence"],
                        "challenging_evidence_ids": [],
                    }],
                    "assessment": {"evidence_ids": []},
                }],
                "dossier_sha256": "a" * 64,
            }
            dossier_path = _write_json(root / "stale-dossier.json", dossier)
            pipeline.lifecycle.persist_research_dossier(
                parent_id, dossier["dossier_id"], "a" * 64,
                str(dossier_path), str(root / "stale-dossier.md"), {},
            )
            record_id = "SYNTHETIC_TEST-stale-approval"
            pipeline.lifecycle.create_scientific_decision_record(
                project_run_id=parent_id,
                decision_id="SYNTHETIC_TEST-stale-decision",
                issue_id="SYNTHETIC_TEST-stale-issue",
                field_path="model_recipe.model_type",
                option_id="SYNTHETIC_TEST-stale-option",
                selected_value="TRANSITION_STATE_PATH",
                approved_by="SYNTHETIC_TEST reviewer",
                rationale="SYNTHETIC_TEST approval fixture",
                dossier_id=dossier["dossier_id"],
                dossier_sha256="a" * 64,
                evidence_ids=["SYNTHETIC_TEST-stale-evidence"],
                decision_record_id=record_id,
            )
            _write_json(child_root / "revision.json", {
                "project_run_id": child_id,
                "parent_project_run_id": parent_id,
                "decision_record_id": record_id,
                "dossier_id": dossier["dossier_id"],
                "dossier_sha256": "a" * 64,
                "frozen_source_sha256": frozen_sha,
            })
            pipeline.lifecycle.attach_decision_revision(record_id, child_id)

            calls = []
            real_task1 = manifest_adapter.adapt_manifest_for_scientific_planning
            real_task2 = model_recipe_planner.plan_model_recipe_from_context
            real_task3 = structure_generation_adapter.execute_model_recipe

            def task1_recording(*args, **kwargs):
                calls.append("T1")
                return real_task1(*args, **kwargs)

            def task2_recording(*args, **kwargs):
                calls.append("T2")
                return real_task2(*args, **kwargs)

            def task3_recording(*args, **kwargs):
                calls.append("T3")
                return real_task3(*args, **kwargs)

            try:
                with (
                    patch.object(manifest_adapter, "adapt_manifest_for_scientific_planning",
                                 side_effect=task1_recording),
                    patch.object(model_recipe_planner, "plan_model_recipe_from_context",
                                 side_effect=task2_recording),
                    patch.object(structure_generation_adapter, "execute_model_recipe",
                                 side_effect=task3_recording),
                ):
                    result = pipeline.generate_models(
                        child_id, None,
                        data_analysis_api=api,
                        preview_renderer=render_geometry_preview,
                        data_analysis_project_root=da_root,
                    )
                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["stage"], "APPROVED_DECISION_VALIDATION")
                # Approval lineage is rejected before Task 1 as well as before
                # Task 2/Builder/Artifact side effects.
                self.assertEqual(calls, [])
                self.assertEqual(api.events, [])
                workflow_count = pipeline.store._db.execute(
                    "SELECT COUNT(*) AS n FROM workflow_runs"
                ).fetchone()["n"]
                self.assertEqual(workflow_count, 0)
                self.assertEqual(
                    pipeline.lifecycle.stage(child_id, "MODEL_APPROVAL")["status"],
                    "PENDING",
                )
            finally:
                pipeline.close()

    def test_approved_value_absent_from_current_task1_alternatives_blocks_before_task3_or_artifacts(self):
        from pipeline_contracts.scientific_planning import (
            manifest_adapter,
            model_recipe_planner,
            structure_generation_adapter,
        )

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            da_root = root / "data-analysis"
            api = RecordingFakeDataAnalysisAPI(da_root)
            manifest, frozen_bytes, evidence_text = _make_manifest_and_endpoints(root)
            # Keep the evidence in the immutable Manifest but remove its confirmed
            # TRANSITION_STATE_PATH claim from this revision's current alternatives.
            manifest["claims"] = [
                claim for claim in manifest["claims"]
                if not (
                    claim.get("field") == "model_type"
                    and claim.get("value") == "TRANSITION_STATE_PATH"
                )
            ]
            parent_run_id, _ = _new_parent_run(pipeline, root, manifest, frozen_bytes)
            dossier = {
                "schema_version": "1.0.0",
                "project_run_id": parent_run_id,
                "created_at": "2026-11-29T10:00:00+00:00",
                "status": "PROPOSED",
                "dossier_id": "SYNTHETIC_TEST-stale-alternatives-dossier",
                "evidence_matrix": [{
                    "evidence_id": "ev-model-neb",
                    "title": "SYNTHETIC_TEST transition-state model evidence",
                    "excerpt": evidence_text["ev-model-neb"],
                    "source_urls": [],
                    "locator": {"kind": "paragraph", "value": "2"},
                    "polarity": "SUPPORTS",
                }],
                "decisions": [{
                    "decision_id": "SYNTHETIC_TEST-stale-alternatives-decision",
                    "issue_id": "SYNTHETIC_TEST-model-family-issue",
                    "subject": "model_recipe.model_type",
                    "question": "Which model family is supported?",
                    "status": "PROPOSED",
                    "approval_status": "PENDING",
                    "options": [{
                        "option_id": "SYNTHETIC_TEST-removed-option",
                        "label": "TRANSITION_STATE_PATH",
                        "value": "TRANSITION_STATE_PATH",
                        "supporting_evidence_ids": ["ev-model-neb"],
                        "challenging_evidence_ids": [],
                    }],
                    "assessment": {"evidence_ids": ["ev-model-neb"], "status": "NOT_ASSESSED"},
                }],
            }
            dossier["dossier_sha256"] = canonical_sha256(dossier)
            dossier_dir = pipeline._run_root(parent_run_id) / "scientific_research" / dossier["dossier_id"]
            dossier_path = _write_json(dossier_dir / "decision_dossier.json", dossier)
            markdown_path = dossier_path.with_suffix(".md")
            markdown_path.write_text("# SYNTHETIC_TEST stale alternatives dossier\n", encoding="utf-8")
            pipeline.lifecycle.persist_research_dossier(
                parent_run_id, dossier["dossier_id"], dossier["dossier_sha256"],
                str(dossier_path), str(markdown_path), {"data_classification": SYNTHETIC_TEST},
            )

            calls = []
            real_t1 = manifest_adapter.adapt_manifest_for_scientific_planning
            real_t2 = model_recipe_planner.plan_model_recipe_from_context
            real_t3 = structure_generation_adapter.execute_model_recipe

            def task1_recording(*args, **kwargs):
                calls.append("T1")
                return real_t1(*args, **kwargs)

            def task2_recording(*args, **kwargs):
                calls.append("T2")
                result = real_t2(*args, **kwargs)
                self.assertEqual(
                    len(kwargs.get("approved_decisions") or []), 1,
                    "the exact attached approval must be delivered to Task 2",
                )
                return result

            def task3_recording(*args, **kwargs):
                calls.append("T3")
                return real_t3(*args, **kwargs)

            try:
                with (
                    patch.object(manifest_adapter, "adapt_manifest_for_scientific_planning",
                                 side_effect=task1_recording),
                    patch.object(model_recipe_planner, "plan_model_recipe_from_context",
                                 side_effect=task2_recording),
                    patch.object(structure_generation_adapter, "execute_model_recipe",
                                 side_effect=task3_recording),
                ):
                    approval = pipeline.approve_scientific_decision(
                        parent_run_id,
                        decision_id="SYNTHETIC_TEST-stale-alternatives-decision",
                        option_id="SYNTHETIC_TEST-removed-option",
                        approved_by="SYNTHETIC_TEST reviewer",
                        rationale="SYNTHETIC_TEST negative approval regression.",
                        data_analysis_api=api,
                        data_analysis_project_root=da_root,
                    )
                    child_run_id = approval["new_project_run_id"]
                    self.assertEqual(approval["planning_status"], "BLOCKED")
                    self.assertEqual(
                        approval["planning_revision"]["stage"],
                        "APPROVED_DECISION_APPLICATION",
                    )
                    self.assertEqual(calls, ["T1", "T2"])

                    calls.clear()
                    result = pipeline.generate_models(
                        child_run_id, None,
                        data_analysis_api=api,
                        preview_renderer=render_geometry_preview,
                        data_analysis_project_root=da_root,
                    )

                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["stage"], "APPROVED_DECISION_APPLICATION")
                self.assertEqual(calls, ["T1", "T2"])
                self.assertEqual(api.events, [])
                self.assertEqual(api.registrations, [])
                self.assertEqual(pipeline.lifecycle.stage(child_run_id, "MODEL_APPROVAL")["status"], "PENDING")
                workflow_count = pipeline.store._db.execute(
                    "SELECT COUNT(*) AS n FROM workflow_runs"
                ).fetchone()["n"]
                self.assertEqual(workflow_count, 0)
            finally:
                pipeline.close()



def test_same_run_independent_validation_review_approval_and_freeze_round_trip():
    """SYNTHETIC_TEST: exercise the complete post-Builder lifecycle without a real approval."""
    from pipeline_contracts.project_pipeline import _write_json

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
        manifest, frozen_bytes, _ = _make_manifest_and_endpoints(root)
        run_id, frozen_path = _new_parent_run(pipeline, root, manifest, frozen_bytes)
        run_root = pipeline._run_root(run_id)
        da_root = root / "data-analysis"
        api = RecordingFakeDataAnalysisAPI(da_root)
        api.register_inputs(
            da_root, frozen_path,
            source_class="literature_document",
            received_from="SYNTHETIC_TEST lifecycle approval fixture",
        )
        source_artifact_id = api.source_artifact_id

        inventory_result, selection_result = _confirm_synthetic_target_scope(pipeline, run_id)
        inventory_sha = inventory_result["inventory_sha256"]
        selection_sha = selection_result["selection"]["selection_sha256"]

        # The old DOCX review marker is retained, but approval still pins the exact
        # source type/SHA and one EvidenceRef from this Run.
        source_sha = _sha(frozen_path)
        pipeline.lifecycle.transition(
            run_id, "EVIDENCE_REVIEW", "COMPLETED",
            outputs={
                "reviewed": True,
                "evidence_review_source_type": "document",
                "evidence_review_source_sha256": source_sha,
            },
        )

        recipe_id = "SYNTHETIC_TEST-RECIPE"
        recipe_path = _write_json(run_root / "model_recipe.json", {
            "schema_version": "1.1.0",
            "recipe_id": recipe_id,
            "model_type": "TRANSITION_STATE_PATH",
        })
        recipe_sha = _sha(recipe_path)

        planning_input_path = _write_json(run_root / "manifest_planning_input.json", {
            "schema_version": "manifest-planning-input/v1",
            "project": {
                "project_id": _PROJECT_ID,
                "project_run_id": run_id,
                "target_id": selection_result["selection"]["selected_target_ids"][0],
            },
            "project_run_id": run_id,
            "provenance": {
                "manifest_sha256": _sha(run_root / "manifest.json"),
                "structure_inventory_sha256": inventory_sha,
                "structure_selection_sha256": selection_sha,
            },
            "evidence_refs": [{
                "evidence_id": "ev-model-neb",
                "source_type": "document",
                "source_uri": frozen_path.name,
                "source_sha256": source_sha,
                "locator": {"kind": "paragraph", "value": "2"},
            }],
        })

        structure = Atoms(
            "OH2",
            positions=[[0.0, 0.0, 0.0], [0.9572, 0.0, 0.0], [-0.239987, 0.927297, 0.0]],
            cell=[12.0, 12.0, 12.0],
            pbc=False,
        )
        candidate_id = "SYNTHETIC_TEST-lifecycle-candidate"
        structure.new_array(
            "atom_id",
            np.asarray([f"{candidate_id}:atom:{index:06d}" for index in range(1, 4)], dtype=str),
        )
        stored_structure = da_root / "data" / "derived" / "synthetic_candidate.extxyz"
        stored_structure.parent.mkdir(parents=True, exist_ok=True)
        write(str(stored_structure), structure, format="extxyz")
        registered = api.register_derived_artifact(
            da_root,
            stored_structure,
            source_artifact_ids=[source_artifact_id],
            format_id="extxyz",
            provenance={
                "project_run_id": run_id,
                "model_recipe_id": recipe_id,
                "model_recipe_sha256": recipe_sha,
                "candidate_id": candidate_id,
            },
        )
        structure_sha = registered["sha256"]
        candidate_sha = canonical_sha256({
            "candidate_id": candidate_id,
            "recipe_id": recipe_id,
            "structure_sha256": structure_sha,
        })
        builder_request_id = "SYNTHETIC_TEST-BUILDER-REQUEST"

        topology_path = _write_json(run_root / "candidate_topology.json", {
            "atoms": [
                {"atom_id": f"{candidate_id}:atom:000001", "element": "O"},
                {"atom_id": f"{candidate_id}:atom:000002", "element": "H"},
                {"atom_id": f"{candidate_id}:atom:000003", "element": "H"},
            ],
            "bonds": [
                {"atom1": f"{candidate_id}:atom:000001", "atom2": f"{candidate_id}:atom:000002", "kind": "covalent"},
                {"atom1": f"{candidate_id}:atom:000001", "atom2": f"{candidate_id}:atom:000003", "kind": "covalent"},
            ],
        })
        validation_report = {
            "status": "PASS",
            "structure_sha256": structure_sha,
            "formula": "H2O",
            "composition": {"H": 2, "O": 1},
            "atom_count": 3,
            "charge": 0,
            "multiplicity": 1,
        }
        candidate = {
            "candidate_id": candidate_id,
            "candidate_sha256": candidate_sha,
            "builder_request_id": builder_request_id,
            "source_artifact_ids": [source_artifact_id],
            "artifact_id": registered["artifact_id"],
            "artifact_ref": {
                "artifact_id": registered["artifact_id"],
                "sha256": structure_sha,
                "source_system": "Data_analysis",
                "verified": True,
                "uri": stored_structure.resolve().as_uri(),
            },
            "structure_path": str(stored_structure),
            "structure_sha256": structure_sha,
            "topology_path": str(topology_path),
            "composition": {"H": 2, "O": 1},
            "atom_count": 3,
            "coordination": [],
            "validation_report": validation_report,
            "independent_validation_reports": [],
        }
        builder_result_path = _write_json(run_root / "structure_generation_result.json", {
            "status": "STRUCTURES_BUILT",
            "candidate_structures": [{
                "candidate_id": candidate_id,
                "independent_validation_reports": [],
            }],
        })
        manifest_sha = _sha(run_root / "manifest.json")
        pipeline_result_path = _write_json(run_root / "model_pipeline_result.json", {
            "status": "AWAITING_INDEPENDENT_VALIDATION",
            "project_run_id": run_id,
            "planning_mode": "scientific_planning_core",
            "model_type": "TRANSITION_STATE_PATH",
            "manifest_sha256": manifest_sha,
            "structure_inventory_sha256": inventory_sha,
            "structure_selection_sha256": selection_sha,
            "model_recipe_id": recipe_id,
            "model_recipe_sha256": recipe_sha,
            "manifest_planning_input_path": str(planning_input_path),
            "manifest_planning_input_sha256": _sha(planning_input_path),
            "structure_generation_result_path": str(builder_result_path),
            "data_analysis_project_root": str(da_root),
            "candidate_results": [candidate],
        })
        pipeline.lifecycle.transition(
            run_id, "MODEL_GENERATE", "COMPLETED",
            outputs={
                "model_recipe_path": str(recipe_path),
                "structure_generation_result_path": str(builder_result_path),
            },
        )
        pipeline.lifecycle.transition(
            run_id, "MODEL_VALIDATE", "BLOCKED",
            outputs={"pipeline_result": str(pipeline_result_path), "reason": "awaiting independent reports"},
        )

        def make_report(validator_id: str) -> dict:
            body = {
                "schema_version": "StructureValidationReport/1.0.0",
                "validator_id": validator_id,
                "validator_version": "SYNTHETIC_TEST-1.0",
                "operation_id": validator_id,
                "status": "PASS",
                "candidate_id": candidate_id,
                "builder_request_id": builder_request_id,
                "input_ids": {
                    "source_artifact_ids": [source_artifact_id],
                    "candidate_id": candidate_id,
                    "builder_request_id": builder_request_id,
                },
                "input_sha256s": {"candidate": candidate_sha},
                "output_sha256s": {"builder_structure": structure_sha},
                "provenance": {
                    "source_artifact_ids": [source_artifact_id],
                    "candidate_id": candidate_id,
                    "builder_request_id": builder_request_id,
                },
                "checks": [{"check_id": "SYNTHETIC_TEST", "status": "PASS"}],
                "violations": [],
                "blockers": [],
                "warnings": [],
            }
            report = dict(body)
            report["report_id"] = "validation-report-" + canonical_sha256(body)[:24]
            report["output_report_sha256"] = canonical_sha256(report)
            path = run_root / "validator_reports" / f"{validator_id}.json"
            _write_json(path, report)
            return {
                "validator_id": validator_id,
                "status": "PASS",
                "candidate_id": candidate_id,
                "report_path": str(path),
                "report_file_sha256": _sha(path),
                "report_id": report["report_id"],
                "output_report_sha256": report["output_report_sha256"],
            }

        reports = [
            make_report("validate_candidate_geometry"),
            make_report("validate_candidate_topology"),
        ]
        try:
            selection_path = Path(selection_result["selection_path"])
            original_selection_bytes = selection_path.read_bytes()
            stale_selection = json.loads(original_selection_bytes.decode("utf-8"))
            stale_selection["selected_target_ids"] = []
            _write_json(selection_path, stale_selection)
            try:
                with pytest.raises(RuntimeError, match="current target selection is no longer ready"):
                    pipeline.attach_independent_validation_reports(
                        run_id,
                        candidate_id=candidate_id,
                        independent_validation_reports=reports,
                    )
            finally:
                selection_path.write_bytes(original_selection_bytes)

            attached = pipeline.attach_independent_validation_reports(
                run_id,
                candidate_id=candidate_id,
                independent_validation_reports=reports,
            )
            assert attached["status"] == "AWAITING_APPROVAL"
            assert pipeline.lifecycle.stage(run_id, "MODEL_VALIDATE")["status"] == "COMPLETED"
            assert pipeline.lifecycle.stage(run_id, "MODEL_REVIEW")["status"] == "COMPLETED"
            assert pipeline.lifecycle.stage(run_id, "MODEL_APPROVAL")["status"] == "AWAITING_APPROVAL"

            # Missing rationale/EvidenceRefs cannot create an approval or freeze.
            with pytest.raises(ValueError, match="approver and rationale"):
                pipeline.approve_model(
                    run_id, candidate_id=candidate_id, approver="SYNTHETIC_TEST owner",
                    approved=True,
                )
            with pytest.raises(ValueError, match="not present in this Run"):
                pipeline.approve_model(
                    run_id, candidate_id=candidate_id, approver="SYNTHETIC_TEST owner",
                    approved=True, rationale="SYNTHETIC_TEST approval attempt",
                    evidence_ids=["SYNTHETIC_TEST-foreign-evidence"],
                )
            assert pipeline.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE")["status"] == "PENDING"

            record = pipeline.approve_model(
                run_id,
                candidate_id=candidate_id,
                approver="SYNTHETIC_TEST owner",
                approved=True,
                rationale="SYNTHETIC_TEST explicit same-Run approval after inspecting the validated candidate.",
                evidence_ids=["ev-model-neb"],
            )
            assert record["approval_status"] == "APPROVED"
            freeze = pipeline.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE")
            assert freeze["status"] == "COMPLETED"
            assert freeze["outputs"]["validation_receipt_sha256"]
            assert freeze["outputs"]["approval_context_sha256"]
            assert freeze["outputs"]["approval_record_sha256"]

            approval, approved_candidate, resolved, artifact_root = pipeline._approved_model_inputs(
                run_id, api, da_root,
            )
            assert approval["artifact_id"] == registered["artifact_id"]
            assert resolved.read_bytes() == stored_structure.read_bytes()
            assert approved_candidate["candidate_id"] == candidate_id
            assert artifact_root == da_root.resolve()

            stored_structure.write_bytes(stored_structure.read_bytes() + b"SYNTHETIC_TEST post-freeze mutation")
            with pytest.raises(ValueError, match="candidate structure Artifact bytes changed before model approval"):
                pipeline._approved_model_inputs(run_id, api, da_root)
        finally:
            pipeline.close()
