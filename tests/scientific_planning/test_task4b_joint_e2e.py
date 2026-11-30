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
        self.events: list[dict] = []
        self.registrations: list[dict] = []
        self.source_artifact_id = "SYNTHETIC_TEST-DOCX-ARTIFACT"

    def _assert_root(self, project_root) -> None:
        if Path(project_root).resolve() != self.root:
            raise AssertionError("Data_analysis project root changed during the synthetic handoff")

    def register_inputs(self, project_root, input_path, *, source_class, received_from):
        self._assert_root(project_root)
        if source_class != "literature_document":
            raise AssertionError(f"unexpected source class: {source_class!r}")
        source = Path(input_path).resolve(strict=True)
        stored = (
            self.root / "data" / "original_received"
            / self.source_artifact_id / source.name
        )
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_bytes(source.read_bytes())
        self.files[self.source_artifact_id] = stored
        self.events.append({
            "operation": "register_inputs",
            "artifact_id": self.source_artifact_id,
            "sha256": _sha(stored),
            "source_class": source_class,
            "received_from": received_from,
        })
        return {"batch_id": "SYNTHETIC_TEST-BATCH", "artifact_ids": [self.source_artifact_id]}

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
        },
    )
    pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED")
    pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "RUNNING", outputs={})
    review = pipeline.build_manifest_evidence_review(run_id)
    approved_fields = set()
    for _ in range(20):
        pending_owner_items = [
            item for item in (review.get("package") or {}).get("review_items", [])
            if item.get("category") == "OWNER_CONFIRMATION_REQUIRED"
            and item.get("blocks_evidence_review") is True
        ]
        if not pending_owner_items:
            break
        item = pending_owner_items[0]
        field_path = str(item.get("field_path") or "")
        if not field_path or field_path in approved_fields or item.get("raw_value") is None:
            raise AssertionError(
                "SYNTHETIC_TEST Owner confirmation item is not uniquely approvable: "
                + json.dumps(item, ensure_ascii=False, default=str)
            )
        review = pipeline.approve_evidence_review_owner(
            run_id,
            field_path=field_path,
            selected_value=item["raw_value"],
            approved_by="SYNTHETIC_TEST project owner",
            rationale=f"SYNTHETIC_TEST: explicitly approve the current {field_path} baseline.",
        )
        approved_fields.add(field_path)
    else:
        raise AssertionError("SYNTHETIC_TEST EReview fixture exceeded the bounded Owner approval loop")

    remaining_hard_blockers = [
        item for item in (review.get("gate") or {}).get("blockers", [])
        if item.get("category") != "SCIENTIFIC_DECISION_REQUIRED"
    ]
    if remaining_hard_blockers:
        raise AssertionError(
            "SYNTHETIC_TEST parent must have only genuine scientific-decision blockers after explicit Owner approvals: "
            + json.dumps(remaining_hard_blockers, ensure_ascii=False, default=str)
        )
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


def _make_manifest_and_endpoints(root: Path):
    frozen_bytes = b"SYNTHETIC_TEST Frozen DOCX source bytes for Task 4B joint E2E\n"
    frozen_sha = hashlib.sha256(frozen_bytes).hexdigest()
    docx_name = "SYNTHETIC_TEST-source.docx"
    profile_path = root / "SYNTHETIC_TEST-profile.json"
    profile_path.write_text("{}", encoding="utf-8")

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
        "project": {"project_id": _PROJECT_ID, "source_format": "docx"},
        "systems": [],
        "models": [],
        "method": {},
        "tasks": [{
            "work_package": "WP1",
            "title": "SYNTHETIC_TEST water transition-path construction",
            "status": "CONFIRMED",
            "content_blocks": [{
                "text": evidence_text["ev-goal"],
                "evidence_id": "ev-goal",
                "source": {"part": "word/document.xml", "paragraph": 3},
                "block_kind": "paragraph",
            }],
            "evidence_ids": ["ev-goal"],
        }],
        "source_document": {
            "file_name": docx_name,
            "sha256": frozen_sha,
            "size_bytes": len(frozen_bytes),
            "parser": "SYNTHETIC_TEST",
        },
        "diagnostics": [],
        "compilation_status": "NEEDS_REVIEW",
        "unresolved_definitions": [],
        "unresolved_structured_fields": [],
        "field_provenance": {},
        "profile_field_provenance": {},
        "profile_reconciliation": [],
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
            "profile_source": str(profile_path),
            "profile_version": _sha(profile_path),
            "values": {"project_id": _PROJECT_ID, "systems": {}},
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
            evidence_matrix_by_id[evidence_id] = {
                "evidence_id": evidence_id,
                "title": f"SYNTHETIC_TEST {evidence_id}",
                "excerpt": evidence_text[evidence_id],
                "source_urls": [],
                # This proposal is derived from the same Frozen-DOCX Claim.
                # Preserve its exact EvidenceRef instead of synthesizing a
                # literature reference with the same ID but a different SHA.
                "source_evidence_ref": dict(ref),
                "locator": dict(ref["locator"]),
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
    def test_actual_proposal_approval_child_t1_t2_t3_and_projectpipeline_to_model_review(self):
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
                    self.assertEqual(
                        proposal_result["status"], "DECISION_REQUIRED",
                        msg=json.dumps({
                            "status": proposal_result.get("status"),
                            "stage": proposal_result.get("stage"),
                            "diagnostics": proposal_result.get("diagnostics"),
                            "evidence_review_gate": (proposal_result.get("evidence_review") or {}).get("gate"),
                            "evidence_review_diagnostics": (proposal_result.get("evidence_review") or {}).get("diagnostics"),
                        }, ensure_ascii=False, default=str),
                    )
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
                    self.assertEqual(
                        approval_result["planning_status"], "READY",
                        msg=json.dumps({
                            "planning_status": approval_result.get("planning_status"),
                            "planning_revision": approval_result.get("planning_revision"),
                            "child_evidence_review": (
                                approval_result.get("planning_revision", {}).get("evidence_review")
                                if isinstance(approval_result.get("planning_revision"), dict) else None
                            ),
                        }, ensure_ascii=False, default=str),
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

                self.assertEqual(final_result["status"], "AWAITING_APPROVAL")
                # The final run re-checks Task 1 after the last Task 2 pass
                # because Structure Inventory is a distinct read-only stage. The
                # complete chain still requires Task 1 and Task 2 before Task 3.
                self.assertLess(call_order.index("T1"), call_order.index("T2"))
                self.assertLess(call_order.index("T2"), call_order.index("T3"))
                self.assertGreaterEqual(call_order.count("T1"), 3)
                self.assertGreaterEqual(call_order.count("T2"), 3)

                approved_for_final_task2 = task2_approved_inputs[-1]
                self.assertEqual(len(approved_for_final_task2), 1)
                canonical_decision = approved_for_final_task2[0]
                self.assertEqual(canonical_decision["status"], "APPROVED_BY_USER")
                self.assertEqual(canonical_decision["subject"], "model_recipe.model_type")
                self.assertEqual(canonical_decision["selected_value"], "TRANSITION_STATE_PATH")
                self.assertEqual(
                    canonical_decision["approval_ref"]["object_id"],
                    attached[0]["decision_record_id"],
                )

                final_task2 = task2_results[-1]
                self.assertEqual(final_task2["status"], "READY", final_task2.get("evidence_gaps"))
                self.assertFalse(any(
                    item.get("subject") == "model_recipe.model_type"
                    for item in final_task2.get("decision_proposals", [])
                ))
                recipe = final_task2["model_recipe"]
                self.assertEqual(recipe["status"], "READY_FOR_REVIEW")
                self.assertEqual(recipe["model_type"], "TRANSITION_STATE_PATH")
                retained = [
                    item for item in recipe["decision_records"]
                    if item.get("decision_id") == canonical_decision["decision_id"]
                    and item.get("approval_ref") == canonical_decision["approval_ref"]
                ]
                self.assertEqual(len(retained), 1)

                self.assertEqual(len(task3_results), 1)
                builder_result = task3_results[0]
                self.assertEqual(builder_result["status"], "STRUCTURES_BUILT", builder_result["diagnostics"])
                self.assertEqual(len(builder_result["candidate_structures"]), 1)
                task3_candidate = builder_result["candidate_structures"][0]
                self.assertEqual(task3_candidate["validation"]["status"], "PASS")
                receipt_path = Path(builder_result["provenance"]["receipt_path"])
                self.assertEqual(_sha(receipt_path), builder_result["provenance"]["receipt_sha256"])

                candidate = final_result["pipeline_result"]["candidate_results"][0]
                self.assertEqual(candidate["validation_report"]["status"], "PASS")
                structure_path = Path(candidate["structure_path"])
                self.assertTrue(structure_path.is_file())
                self.assertEqual(_sha(structure_path), candidate["artifact_ref"]["sha256"])

                # Explicit Data_analysis boundary recording: one original parent,
                # one derived candidate, and resolver SHA/read-back verification.
                self.assertEqual(len(api.registrations), 1)
                registration = api.registrations[0]
                self.assertEqual(registration["parent_artifact_ids"], [api.source_artifact_id])
                self.assertEqual(registration["sha256"], _sha(structure_path))
                self.assertIn("register_inputs", [item["operation"] for item in api.events])
                self.assertIn("register_derived_artifact", [item["operation"] for item in api.events])
                self.assertIn("resolve_artifact_path", [item["operation"] for item in api.events])

                child_stages = {item["stage"]: item for item in pipeline.lifecycle.stages(child_run_id)}
                self.assertEqual(child_stages["MODEL_GENERATE"]["status"], "COMPLETED")
                self.assertEqual(child_stages["MODEL_VALIDATE"]["status"], "COMPLETED")
                self.assertEqual(child_stages["MODEL_REVIEW"]["status"], "COMPLETED")
                self.assertEqual(child_stages["MODEL_APPROVAL"]["status"], "AWAITING_APPROVAL")
                self.assertTrue(final_result["pipeline_result"]["explicit_user_approval_required"])
                self.assertFalse(final_result["workflow_created"])
                self.assertFalse(final_result["calculation_plan_created"])
                workflow_count = pipeline.store._db.execute(
                    "SELECT COUNT(*) AS n FROM workflow_runs"
                ).fetchone()["n"]
                self.assertEqual(workflow_count, 0)
            finally:
                pipeline.close()


    def test_production_literature_engine_projects_task2_decisions_and_approval_round_trips(self):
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
                    self.assertEqual(
                        generated["status"], "DECISION_REQUIRED",
                        msg=json.dumps({
                            "status": generated.get("status"),
                            "stage": generated.get("stage"),
                            "diagnostics": generated.get("diagnostics"),
                            "evidence_review_gate": (generated.get("evidence_review") or {}).get("gate"),
                            "evidence_review_diagnostics": (generated.get("evidence_review") or {}).get("diagnostics"),
                        }, ensure_ascii=False, default=str),
                    )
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
                    self.assertEqual(final_result["status"], "AWAITING_APPROVAL")
                    self.assertEqual(len(task3_results), 1)
                    approved_inputs = task2_approved_inputs[-1]
                    self.assertEqual(len(approved_inputs), 1)
                    approved_record = approved_inputs[0]
                    self.assertEqual(approved_record["status"], "APPROVED_BY_USER")
                    self.assertEqual(approved_record["decision_id"], model_type_proposal["decision_id"])
                    self.assertEqual(approved_record["selected_value"], "TRANSITION_STATE_PATH")
                    self.assertEqual(approved_record["approval_ref"]["object_id"],
                                     attached[0]["decision_record_id"])
                    selected_source_candidate = next(
                        item for item in model_type_proposal["decision_record"]["candidates"]
                        if item["candidate_id"] == selected["candidate_id"]
                    )
                    expected_source_refs = selected_source_candidate["evidence_refs"]
                    expected_source_ids = sorted(ref["evidence_id"] for ref in expected_source_refs)
                    self.assertEqual(attached[0]["evidence_ids"], expected_source_ids)
                    self.assertEqual(approved_record["source_evidence_refs"], expected_source_refs)
                    converted_selected = next(
                        item for item in approved_record["candidates"]
                        if item["candidate_id"] == selected["candidate_id"]
                    )
                    self.assertEqual(converted_selected["evidence_refs"], expected_source_refs)
                    self.assertEqual(approved_record["status"], "APPROVED_BY_USER")
                    final_task2 = task2_results[-1]
                    self.assertFalse(any(
                        item.get("decision_id") == model_type_proposal["decision_id"]
                        for item in final_task2.get("decision_proposals", [])
                    ))
                    retained = [
                        item for item in final_task2["model_recipe"]["decision_records"]
                        if item.get("decision_id") == model_type_proposal["decision_id"]
                        and item.get("status") == "APPROVED_BY_USER"
                    ]
                    self.assertEqual(len(retained), 1)
                    # Inventory re-reads T1 after approval before T3.
                    # Assert stage order, not adjacency of the final three calls.
                    self.assertLess(call_order.index("T1"), call_order.index("T2"))
                    self.assertLess(call_order.index("T2"), call_order.index("T3"))
                    self.assertEqual(task3_results[0]["status"], "STRUCTURES_BUILT")
                    self.assertEqual(len(api.registrations), 1)
                    self.assertFalse(final_result["workflow_created"])
                    self.assertFalse(final_result["calculation_plan_created"])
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
                    self.assertEqual(
                        proposal["status"], "DECISION_REQUIRED",
                        msg=json.dumps({
                            "status": proposal.get("status"),
                            "stage": proposal.get("stage"),
                            "diagnostics": proposal.get("diagnostics"),
                            "evidence_review_gate": (proposal.get("evidence_review") or {}).get("gate"),
                            "evidence_review_diagnostics": (proposal.get("evidence_review") or {}).get("diagnostics"),
                        }, ensure_ascii=False, default=str),
                    )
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
            profile_path = root / "SYNTHETIC_TEST-stale-profile.json"
            profile_path.write_text("{}", encoding="utf-8")
            manifest = {
                "schema_version": "1.0.0",
                "project": {"project_id": _PROJECT_ID, "source_format": "docx"},
                "systems": [], "models": [], "method": {},
                "tasks": [{
                    "work_package": "WP1",
                    "title": "SYNTHETIC_TEST stale-Dossier validation task",
                    "status": "CONFIRMED",
                    "content_blocks": [{
                        "text": "SYNTHETIC_TEST source-backed stale-Dossier fixture",
                        "evidence_id": "SYNTHETIC_TEST-stale-parent-evidence",
                        "source": {"part": "word/document.xml", "paragraph": 1},
                        "block_kind": "paragraph",
                    }],
                    "evidence_ids": ["SYNTHETIC_TEST-stale-parent-evidence"],
                }],
                "source_document": {
                    "file_name": docx_path.name, "sha256": frozen_sha,
                    "size_bytes": len(frozen_bytes), "parser": "SYNTHETIC_TEST",
                },
                "diagnostics": [], "compilation_status": "NEEDS_REVIEW",
                "claims": [{
                    "claim_id": "SYNTHETIC_TEST-stale-parent-goal",
                    "field": "aim",
                    "value": "SYNTHETIC_TEST source-backed stale-Dossier fixture",
                    "status": "CONFIRMED",
                    "evidence_ids": ["SYNTHETIC_TEST-stale-parent-evidence"],
                }],
                "evidence": [{
                    "evidence_id": "SYNTHETIC_TEST-stale-parent-evidence",
                    "source": {"paragraph": 1},
                    "block_kind": "paragraph",
                    "text": "SYNTHETIC_TEST source-backed stale-Dossier fixture",
                }],
                "confirmations": [],
                "unresolved_definitions": [],
                "unresolved_structured_fields": [],
                "field_provenance": {},
                "profile_overlay": {
                    "source_kind": "profile",
                    "profile_source": str(profile_path),
                    "profile_version": _sha(profile_path),
                    "values": {},
                },
                "profile_field_provenance": {},
                "profile_reconciliation": [],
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
                self.assertEqual(result["stage"], "EVIDENCE_REVIEW")
                # Evidence Review uses the read-only Manifest adapter (T1) to
                # construct its package, then rejects the stale cross-Run approval.
                # It must not invoke the Task 2 planner or the Builder/Artifact path.
                self.assertEqual(calls, ["T1"])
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
            manifest_path = pipeline._run_root(parent_run_id) / "manifest.json"
            task1_input = manifest_adapter.adapt_manifest_for_scientific_planning(
                manifest,
                project_id=_PROJECT_ID,
                project_run_id=parent_run_id,
                manifest_sha256=_sha(manifest_path),
            )
            exact_neb_ref = next(
                item for item in task1_input["evidence_refs"]
                if item["evidence_id"] == "ev-model-neb"
            )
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
                    "source_evidence_ref": dict(exact_neb_ref),
                    "locator": dict(exact_neb_ref["locator"]),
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
                    self.assertEqual(
                        approval["planning_status"], "BLOCKED_EVIDENCE_REVIEW",
                        msg=json.dumps({
                            "planning_status": approval.get("planning_status"),
                            "planning_revision": approval.get("planning_revision"),
                        }, ensure_ascii=False, default=str),
                    )
                    self.assertEqual(
                        approval["planning_revision"]["stage"],
                        "EVIDENCE_REVIEW",
                    )
                    approval_review = approval["planning_revision"]["evidence_review"]
                    self.assertTrue(any(
                        item.get("category") == "SOURCE_CONFLICT"
                        and item.get("field_path") == "model_recipe.model_type"
                        for item in approval_review["gate"]["blockers"]
                    ))
                    self.assertTrue(approval["planning_revision"]["no_builder_invoked"])
                    self.assertTrue(approval["planning_revision"]["no_artifact_registered"])
                    # Parent and child Evidence Review each run the read-only
                    # Manifest adapter; stale approval is rejected before Task 2.
                    self.assertEqual(calls, ["T1", "T1"])

                    calls.clear()
                    result = pipeline.generate_models(
                        child_run_id, None,
                        data_analysis_api=api,
                        preview_renderer=render_geometry_preview,
                        data_analysis_project_root=da_root,
                    )

                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["stage"], "EVIDENCE_REVIEW")
                self.assertTrue(any(
                    item.get("category") == "SOURCE_CONFLICT"
                    and item.get("field_path") == "model_recipe.model_type"
                    for item in result["evidence_review"]["gate"]["blockers"]
                ))
                # Public generation rechecks the child package and rejects
                # the stale approval before invoking the Task 2 planner.
                self.assertEqual(calls, ["T1"])
                self.assertEqual(api.events, [])
                self.assertEqual(api.registrations, [])
                self.assertEqual(pipeline.lifecycle.stage(child_run_id, "MODEL_APPROVAL")["status"], "PENDING")
                workflow_count = pipeline.store._db.execute(
                    "SELECT COUNT(*) AS n FROM workflow_runs"
                ).fetchone()["n"]
                self.assertEqual(workflow_count, 0)
            finally:
                pipeline.close()

