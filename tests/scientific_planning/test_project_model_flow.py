"""Synthetic contract/integration tests for the ProjectPipeline Manifest model flow.

All structures, Manifest inputs and Artifact API records are SYNTHETIC_TEST fixtures.
Real registered builders are exercised only to verify target isolation and byte custody;
their idealized outputs do not establish scientific validity.
"""
from __future__ import annotations

from collections.abc import Mapping

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from ase import Atoms
from ase.io import write

from pipeline_contracts.cli import main as cli_main
from pipeline_contracts.project_pipeline import ProjectPipeline
from pipeline_contracts.scientific_planning import planning_orchestrator
from pipeline_contracts.scientific_planning.bundle import canonical_sha256


SYNTHETIC_TEST = "SYNTHETIC_TEST"
DOCX_BYTES = b"SYNTHETIC_TEST Frozen DOCX source bytes\n"
DOCX_SHA = hashlib.sha256(DOCX_BYTES).hexdigest()
MANIFEST_PLANNING_INPUT_SCHEMA = "manifest-planning-input/v1"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, value: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return path



def _confirm_synthetic_scope_selection(pipeline: ProjectPipeline, run_id: str):
    """Create a fully synthetic, source-pinned one-target Inventory and explicit Selection."""
    manifest = pipeline.lifecycle.manifest(run_id)
    evidence_id = "SYNTHETIC_TEST-scope-target-evidence"
    manifest["evidence"] = [{
        "evidence_id": evidence_id,
        "source": {"paragraph": 1},
        "block_kind": "paragraph",
    }]
    manifest["model_targets"] = [{
        "target_id": "SYNTHETIC_TEST-scope-target",
        "name": "SYNTHETIC_TEST CuO model",
        "role": "model_target",
        "model_type": "MOLECULE",
        "composition": {"Cu": 1, "O": 1},
        "atom_count": 2,
        "smiles": "[Cu+2].[O-2]",
        "random_seed": 7,
        "evidence_ids": [evidence_id],
    }]
    pipeline.lifecycle.update_manifest(run_id, manifest)
    run_root = pipeline._run_root(run_id)
    _write_json(run_root / "manifest.json", manifest)

    plugin_routes = {
        "molecule/conformer": {
            "status": "SUPPORTED",
            "provider": "SYNTHETIC_TEST",
            "entrypoint": "synthetic_test_builder",
        },
    }
    with patch("pipeline_contracts.model_plugins.structure.plugin_routes",
               return_value=plugin_routes):
        inventory_result = pipeline.build_structure_inventory(run_id)
        inventory = inventory_result["inventory"]
        if inventory["target_count"] != 1 or inventory["targets"][0]["status"] != "READY":
            raise AssertionError(f"SYNTHETIC_TEST target Inventory is not READY: {inventory['targets']}")
        selection_result = pipeline.select_structure_targets(
            run_id, mode="ALL", selected_by="SYNTHETIC_TEST reviewer",
            rationale="SYNTHETIC_TEST explicitly selects the only listed target.",
            expected_inventory_sha256=inventory_result["inventory_sha256"],
        )
        pipeline.validate_structure_selection(run_id)
    if selection_result["builder_invoked"] or selection_result["artifact_registered"]:
        raise AssertionError("SYNTHETIC_TEST scope selection must have no Builder/Artifact side effects")
    return inventory_result, selection_result


def _planning_input(project_id: str, run_id: str, manifest_sha: str) -> dict:
    return {
        "schema_version": MANIFEST_PLANNING_INPUT_SCHEMA,
        "project": {
            "project_id": project_id,
            "project_run_id": run_id,
            "manifest_project_id": project_id,
        },
        "provenance": {
            "manifest_sha256": manifest_sha,
            "frozen_docx_sha256": DOCX_SHA,
        },
        "scientific_goals": [],
        "systems": [],
        "task_intents": [],
        "model_requirements": [],
        "scientific_constraints": [],
        "method_requirements": [],
        "evidence_refs": [],
        "unresolved_or_unmapped": [{"source_manifest_path": "SYNTHETIC_TEST", "raw_value": None}],
    }


class _PlanningLifecycle:
    def __init__(self, project_id: str, run_id: str, manifest: dict, approved=None):
        self._info = {"project_id": project_id}
        self._manifest = manifest
        self._run_id = run_id
        self._approved = list(approved or [])

    def run_info(self, run_id):
        assert run_id == self._run_id
        return dict(self._info)

    def manifest(self, run_id):
        assert run_id == self._run_id
        return dict(self._manifest)

    def approved_scientific_decisions(self, run_id):
        assert run_id == self._run_id
        return list(self._approved)

    def approved_scientific_decisions_for_revision(self, run_id):
        assert run_id == self._run_id
        return list(self._approved)


class _PlanningPipeline:
    def __init__(self, root: Path, project_id="synthetic-project", run_id="synthetic-run"):
        self.root = root
        self.project_id = project_id
        self.run_id = run_id
        self.manifest = {
            "schema_version": "1.0.0",
            "project": {"project_id": project_id, "source_format": "docx"},
            "source_document": {"file_name": "SYNTHETIC_TEST.docx", "sha256": DOCX_SHA},
            "diagnostics": [],
            "claims": [],
            "evidence": [],
        }
        self.lifecycle = _PlanningLifecycle(project_id, run_id, self.manifest, approved=[])
        run_root = self._run_root(run_id)
        run_root.mkdir(parents=True, exist_ok=True)
        (run_root / "manifest.json").write_text(
            json.dumps(self.manifest, ensure_ascii=False, sort_keys=True), encoding="utf-8"
        )

    def _run_root(self, run_id):
        assert run_id == self.run_id
        return self.root / run_id


class DecisionRecordBridgeTests(unittest.TestCase):
    def test_attached_lifecycle_row_becomes_schema_valid_dossier_backed_task2_record(self):
        from pipeline_contracts.scientific_planning.bundle import canonical_sha256
        from pipeline_contracts.scientific_planning.contracts import validate_object
        from pipeline_contracts.scientific_planning.planning_orchestrator import (
            _lifecycle_decision_to_task2_record,
        )

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            docx = root / "source.docx"
            docx.write_bytes(DOCX_BYTES)
            manifest = {
                "schema_version": "1.0.0",
                "project": {"project_id": "SYNTHETIC_TEST"},
                "source_document": {"file_name": docx.name, "sha256": DOCX_SHA},
            }
            parent = pipeline.lifecycle.create("SYNTHETIC_TEST", manifest)
            parent_root = pipeline._run_root(parent)
            parent_root.mkdir(parents=True)
            (parent_root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            child = pipeline.lifecycle.create("SYNTHETIC_TEST", manifest)
            child_root = pipeline._run_root(child)
            child_root.mkdir(parents=True)
            child_docx = child_root / "source" / docx.name
            child_docx.parent.mkdir(parents=True)
            child_docx.write_bytes(docx.read_bytes())
            pipeline.lifecycle.transition(
                child, "DOCX_INGEST", "COMPLETED",
                outputs={"source_docx": str(child_docx), "parent_project_run_id": parent},
            )
            decision = {
                "decision_id": "SYNTHETIC_TEST-decision",
                "issue_id": "SYNTHETIC_TEST-issue",
                "subject": "model_recipe.model_type",
                "options": [{
                    "option_id": "SYNTHETIC_TEST-option",
                    "value": "MOLECULE",
                    "supporting_evidence_ids": ["SYNTHETIC_TEST-literature-evidence"],
                    "challenging_evidence_ids": [],
                }],
                "assessment": {"evidence_ids": []},
            }
            dossier = {
                "schema_version": "1.0.0",
                "dossier_id": "SYNTHETIC_TEST-dossier",
                "project_run_id": parent,
                "created_at": "2026-11-29T10:00:00+00:00",
                "evidence_matrix": [{
                    "evidence_id": "SYNTHETIC_TEST-literature-evidence",
                    "excerpt": "SYNTHETIC_TEST source excerpt",
                    "locator": {"kind": "abstract", "value": "1"},
                    "source_urls": ["https://example.invalid/source"],
                    "polarity": "SUPPORTS",
                }],
                "decisions": [decision],
            }
            dossier["dossier_sha256"] = canonical_sha256(dossier)
            dossier_path = root / "dossier.json"
            dossier_path.write_text(json.dumps(dossier, ensure_ascii=False), encoding="utf-8")
            pipeline.lifecycle.persist_research_dossier(
                parent, dossier["dossier_id"], dossier["dossier_sha256"],
                str(dossier_path), str(root / "dossier.md"), {"data_classification": SYNTHETIC_TEST},
            )
            revision = {
                "project_run_id": child, "parent_project_run_id": parent,
                "decision_record_id": "SYNTHETIC_TEST-record",
                "dossier_id": dossier["dossier_id"], "dossier_sha256": dossier["dossier_sha256"],
                "frozen_source_sha256": DOCX_SHA,
            }
            (child_root / "revision.json").write_text(json.dumps(revision), encoding="utf-8")
            pipeline.lifecycle.create_scientific_decision_record(
                project_run_id=parent,
                decision_id=decision["decision_id"],
                issue_id=decision["issue_id"],
                field_path=decision["subject"],
                option_id="SYNTHETIC_TEST-option",
                selected_value="MOLECULE",
                approved_by="SYNTHETIC_TEST-reviewer",
                rationale="SYNTHETIC_TEST explicit approval",
                dossier_id=dossier["dossier_id"],
                dossier_sha256=dossier["dossier_sha256"],
                evidence_ids=["SYNTHETIC_TEST-literature-evidence"],
                decision_record_id=revision["decision_record_id"],
            )
            pipeline.lifecycle.attach_decision_revision(revision["decision_record_id"], child)
            row = pipeline.lifecycle.approved_scientific_decisions_for_revision(child)[0]
            record = _lifecycle_decision_to_task2_record(pipeline, child, row)
            validate_object(record, "DecisionRecord")
            self.assertEqual(record["status"], "APPROVED_BY_USER")
            self.assertEqual(record["subject"], "model_recipe.model_type")
            self.assertEqual(record["selected_value"], "MOLECULE")
            self.assertEqual(record["approval_ref"]["object_id"], revision["decision_record_id"])
            self.assertEqual(
                record["source_evidence_refs"][0]["evidence_id"],
                "SYNTHETIC_TEST-literature-evidence",
            )
            # Decision Dossier's source-native "abstract" locator is mapped to
            # the existing EvidenceRef "record" kind without changing its value.
            self.assertEqual(
                record["source_evidence_refs"][0]["locator"],
                {"kind": "record", "value": "1"},
            )
            self.assertIn(
                "Original Dossier locator kind: abstract",
                record["source_evidence_refs"][0]["notes"],
            )
            self.assertEqual(record["candidates"][0]["candidate_id"], "SYNTHETIC_TEST-option")

            with self.assertRaisesRegex(ValueError, "does not match the Dossier decision subject"):
                _lifecycle_decision_to_task2_record(
                    pipeline, child, {**row, "field_path": "model_recipe.composition"}
                )
            with self.assertRaisesRegex(ValueError, "selected_value differs"):
                _lifecycle_decision_to_task2_record(
                    pipeline, child, {**row, "selected_value": "CRYSTAL"}
                )
            with self.assertRaisesRegex(ValueError, "Evidence IDs differ"):
                _lifecycle_decision_to_task2_record(
                    pipeline, child, {**row, "evidence_ids": []}
                )
            with self.assertRaisesRegex(ValueError, "revision.json"):
                _lifecycle_decision_to_task2_record(
                    pipeline, child, {**row, "decision_record_id": ""}
                )
            pipeline.close()

    def test_missing_or_unverifiable_dossier_evidence_ref_fails_closed(self):
        from pipeline_contracts.scientific_planning.planning_orchestrator import (
            _decision_evidence_refs,
        )

        with self.assertRaisesRegex(ValueError, "is missing"):
            _decision_evidence_refs(
                {"evidence_matrix": []},
                ["SYNTHETIC_TEST-missing-evidence"],
                subject="model_recipe.model_type",
            )
        with self.assertRaisesRegex(ValueError, "no verifiable source SHA-256"):
            _decision_evidence_refs(
                {"evidence_matrix": [{
                    "evidence_id": "SYNTHETIC_TEST-empty-evidence",
                    "excerpt": "",
                    "locator": {"kind": "page", "value": "1"},
                }]},
                ["SYNTHETIC_TEST-empty-evidence"],
                subject="model_recipe.model_type",
            )

    def test_stale_dossier_digest_blocks_conversion(self):
        from pipeline_contracts.scientific_planning.planning_orchestrator import (
            _lifecycle_decision_to_task2_record,
        )

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            docx = root / "source.docx"
            docx.write_bytes(DOCX_BYTES)
            manifest = {
                "schema_version": "1.0.0",
                "project": {"project_id": "SYNTHETIC_TEST"},
                "source_document": {"file_name": docx.name, "sha256": DOCX_SHA},
            }
            parent = pipeline.lifecycle.create("SYNTHETIC_TEST", manifest)
            child = pipeline.lifecycle.create("SYNTHETIC_TEST", manifest)
            child_root = pipeline._run_root(child)
            child_root.mkdir(parents=True)
            child_docx = child_root / "source" / docx.name
            child_docx.parent.mkdir(parents=True)
            child_docx.write_bytes(DOCX_BYTES)
            pipeline.lifecycle.transition(
                child, "DOCX_INGEST", "COMPLETED",
                outputs={"source_docx": str(child_docx), "parent_project_run_id": parent},
            )
            dossier = {
                "dossier_id": "SYNTHETIC_TEST-dossier",
                "project_run_id": parent,
                "evidence_matrix": [],
                "decisions": [{
                    "decision_id": "SYNTHETIC_TEST-decision",
                    "issue_id": "SYNTHETIC_TEST-issue",
                    "subject": "model_recipe.model_type",
                    "options": [{
                        "option_id": "SYNTHETIC_TEST-option",
                        "value": "MOLECULE",
                        "supporting_evidence_ids": ["SYNTHETIC_TEST-evidence"],
                    }],
                    "assessment": {"evidence_ids": []},
                }],
            }
            dossier_path = root / "dossier.json"
            dossier_path.write_text(json.dumps(dossier), encoding="utf-8")
            pipeline.lifecycle.persist_research_dossier(
                parent, dossier["dossier_id"], "a" * 64, str(dossier_path),
                str(root / "dossier.md"), {},
            )
            pipeline.lifecycle.create_scientific_decision_record(
                project_run_id=parent, decision_id="SYNTHETIC_TEST-decision",
                issue_id="SYNTHETIC_TEST-issue", field_path="model_recipe.model_type",
                option_id="SYNTHETIC_TEST-option", selected_value="MOLECULE",
                approved_by="SYNTHETIC_TEST-reviewer", rationale="SYNTHETIC_TEST",
                dossier_id="SYNTHETIC_TEST-dossier", dossier_sha256="a" * 64,
                evidence_ids=["SYNTHETIC_TEST-evidence"],
                decision_record_id="SYNTHETIC_TEST-record",
            )
            revision = {
                "project_run_id": child, "parent_project_run_id": parent,
                "decision_record_id": "SYNTHETIC_TEST-record",
                "dossier_id": "SYNTHETIC_TEST-dossier", "dossier_sha256": "a" * 64,
                "frozen_source_sha256": DOCX_SHA,
            }
            (child_root / "revision.json").write_text(json.dumps(revision), encoding="utf-8")
            pipeline.lifecycle.attach_decision_revision("SYNTHETIC_TEST-record", child)
            row = pipeline.lifecycle.approved_scientific_decisions_for_revision(child)[0]
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                _lifecycle_decision_to_task2_record(pipeline, child, row)
            pipeline.close()


class DossierRunOwnershipTests(unittest.TestCase):
    def _create_run(self, pipeline, manifest):
        run_id = pipeline.lifecycle.create("SYNTHETIC_TEST_PROJECT", manifest)
        run_root = pipeline._run_root(run_id)
        run_root.mkdir(parents=True)
        _write_json(run_root / "manifest.json", manifest)
        return run_id

    def _persist_dossier(self, pipeline, root, ledger_run_id, dossier):
        from pipeline_contracts.scientific_planning.bundle import canonical_sha256

        payload = dict(dossier)
        payload["dossier_sha256"] = canonical_sha256(payload)
        dossier_path = _write_json(root / f"{payload['dossier_id']}.json", payload)
        pipeline.lifecycle.persist_research_dossier(
            ledger_run_id, payload["dossier_id"], payload["dossier_sha256"],
            str(dossier_path), str(dossier_path.with_suffix(".md")), {},
        )
        return payload

    def _run_tree_snapshot(self, root):
        return {
            str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }

    def _count(self, pipeline, table):
        return int(pipeline.store._db.execute(
            f"SELECT COUNT(*) AS n FROM {table}"
        ).fetchone()["n"])

    def test_run_a_cannot_read_or_approve_run_b_dossier(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            manifest = {
                "schema_version": "1.0.0",
                "project": {"project_id": "SYNTHETIC_TEST_PROJECT"},
                "source_document": {"file_name": "source.docx", "sha256": DOCX_SHA},
            }
            run_a = self._create_run(pipeline, manifest)
            run_b = self._create_run(pipeline, manifest)
            self._persist_dossier(pipeline, root, run_a, {
                "schema_version": "1.0.0",
                "dossier_id": "SYNTHETIC_TEST-cross-run-dossier",
                "project_run_id": run_b,
                "evidence_matrix": [],
                "decisions": [],
            })

            before_files = self._run_tree_snapshot(pipeline.output_root)
            before_runs = self._count(pipeline, "project_lifecycle_runs")
            before_approvals = self._count(pipeline, "scientific_decision_records")
            before_workflows = self._count(pipeline, "workflow_runs")
            try:
                with self.assertRaisesRegex(ValueError, "does not match requesting Project Run"):
                    pipeline.approve_scientific_decision(
                        run_a,
                        decision_id="SYNTHETIC_TEST-decision",
                        option_id="SYNTHETIC_TEST-option",
                        approved_by="SYNTHETIC_TEST-reviewer",
                        rationale="SYNTHETIC_TEST cross-Run rejection",
                    )

                self.assertEqual(self._run_tree_snapshot(pipeline.output_root), before_files)
                self.assertEqual(self._count(pipeline, "project_lifecycle_runs"), before_runs)
                self.assertEqual(self._count(pipeline, "scientific_decision_records"), before_approvals)
                self.assertEqual(self._count(pipeline, "workflow_runs"), before_workflows)
            finally:
                pipeline.close()

    def test_dossier_without_project_run_id_is_rejected_without_side_effects(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            manifest = {
                "schema_version": "1.0.0",
                "project": {"project_id": "SYNTHETIC_TEST_PROJECT"},
                "source_document": {"file_name": "source.docx", "sha256": DOCX_SHA},
            }
            run_a = self._create_run(pipeline, manifest)
            self._persist_dossier(pipeline, root, run_a, {
                "schema_version": "1.0.0",
                "dossier_id": "SYNTHETIC_TEST-missing-run-id",
                "evidence_matrix": [],
                "decisions": [],
            })

            before_files = self._run_tree_snapshot(pipeline.output_root)
            before_runs = self._count(pipeline, "project_lifecycle_runs")
            before_approvals = self._count(pipeline, "scientific_decision_records")
            before_workflows = self._count(pipeline, "workflow_runs")
            try:
                with self.assertRaisesRegex(ValueError, "does not match requesting Project Run"):
                    pipeline.scientific_decisions(run_a)

                self.assertEqual(self._run_tree_snapshot(pipeline.output_root), before_files)
                self.assertEqual(self._count(pipeline, "project_lifecycle_runs"), before_runs)
                self.assertEqual(self._count(pipeline, "scientific_decision_records"), before_approvals)
                self.assertEqual(self._count(pipeline, "workflow_runs"), before_workflows)
            finally:
                pipeline.close()

    def test_empty_project_run_id_is_rejected_without_side_effects(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            manifest = {
                "schema_version": "1.0.0",
                "project": {"project_id": "SYNTHETIC_TEST_PROJECT"},
                "source_document": {"file_name": "source.docx", "sha256": DOCX_SHA},
            }
            run_a = self._create_run(pipeline, manifest)
            self._persist_dossier(pipeline, root, run_a, {
                "schema_version": "1.0.0",
                "dossier_id": "SYNTHETIC_TEST-empty-run-id",
                "project_run_id": "",
                "evidence_matrix": [],
                "decisions": [],
            })

            before_files = self._run_tree_snapshot(pipeline.output_root)
            before_runs = self._count(pipeline, "project_lifecycle_runs")
            before_approvals = self._count(pipeline, "scientific_decision_records")
            before_workflows = self._count(pipeline, "workflow_runs")
            try:
                with self.assertRaisesRegex(ValueError, "does not match requesting Project Run"):
                    pipeline.scientific_decisions(run_a)

                self.assertEqual(self._run_tree_snapshot(pipeline.output_root), before_files)
                self.assertEqual(self._count(pipeline, "project_lifecycle_runs"), before_runs)
                self.assertEqual(self._count(pipeline, "scientific_decision_records"), before_approvals)
                self.assertEqual(self._count(pipeline, "workflow_runs"), before_workflows)
            finally:
                pipeline.close()

    def test_lifecycle_approval_with_foreign_dossier_blocks_before_task1_or_any_writes(self):
        from pipeline_contracts.scientific_planning.bundle import canonical_sha256

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            source_docx = root / "source.docx"
            source_docx.write_bytes(DOCX_BYTES)
            manifest = {
                "schema_version": "1.0.0",
                "project": {"project_id": "SYNTHETIC_TEST_PROJECT"},
                "source_document": {"file_name": source_docx.name, "sha256": DOCX_SHA},
            }
            parent_run = self._create_run(pipeline, manifest)
            foreign_run = self._create_run(pipeline, manifest)
            child_run = self._create_run(pipeline, manifest)

            child_root = pipeline._run_root(child_run)
            child_docx = child_root / "source" / source_docx.name
            child_docx.parent.mkdir(parents=True)
            child_docx.write_bytes(DOCX_BYTES)
            pipeline.lifecycle.transition(
                child_run, "DOCX_INGEST", "COMPLETED",
                outputs={"source_docx": str(child_docx), "parent_project_run_id": parent_run},
            )

            decision = {
                "decision_id": "SYNTHETIC_TEST-cross-run-approval",
                "issue_id": "SYNTHETIC_TEST-issue",
                "subject": "model_recipe.model_type",
                "options": [{
                    "option_id": "SYNTHETIC_TEST-option",
                    "value": "MOLECULE",
                    "supporting_evidence_ids": ["SYNTHETIC_TEST-evidence"],
                    "challenging_evidence_ids": [],
                }],
                "assessment": {"evidence_ids": []},
            }
            dossier = {
                "schema_version": "1.0.0",
                "dossier_id": "SYNTHETIC_TEST-foreign-dossier",
                # The Lifecycle record below belongs to parent_run, but the JSON
                # claims to belong to a different Project Run.
                "project_run_id": foreign_run,
                "created_at": "2026-11-29T10:00:00+00:00",
                "evidence_matrix": [{
                    "evidence_id": "SYNTHETIC_TEST-evidence",
                    "excerpt": "SYNTHETIC_TEST evidence excerpt",
                    "locator": {"kind": "paragraph", "value": "1"},
                    "source_urls": ["https://example.invalid/source"],
                }],
                "decisions": [decision],
            }
            dossier["dossier_sha256"] = canonical_sha256(dossier)
            dossier_path = _write_json(root / "foreign-dossier.json", dossier)
            pipeline.lifecycle.persist_research_dossier(
                parent_run, dossier["dossier_id"], dossier["dossier_sha256"],
                str(dossier_path), str(root / "foreign-dossier.md"), {},
            )
            approval = pipeline.lifecycle.create_scientific_decision_record(
                project_run_id=parent_run,
                decision_id=decision["decision_id"],
                issue_id=decision["issue_id"],
                field_path=decision["subject"],
                option_id="SYNTHETIC_TEST-option",
                selected_value="MOLECULE",
                approved_by="SYNTHETIC_TEST-reviewer",
                rationale="SYNTHETIC_TEST cross-Run approval rejection",
                dossier_id=dossier["dossier_id"],
                dossier_sha256=dossier["dossier_sha256"],
                evidence_ids=["SYNTHETIC_TEST-evidence"],
            )
            decision_record_id = approval["decision_record_id"]
            _write_json(child_root / "revision.json", {
                "project_run_id": child_run,
                "parent_project_run_id": parent_run,
                "decision_record_id": decision_record_id,
                "dossier_id": dossier["dossier_id"],
                "dossier_sha256": dossier["dossier_sha256"],
                "frozen_source_sha256": DOCX_SHA,
            })
            pipeline.lifecycle.attach_decision_revision(decision_record_id, child_run)

            # Exercise both ownership gates directly. The Dossier is registered to
            # parent_run, but its raw JSON ownership must be an exact non-blank
            # string; normalization must never make a malformed value acceptable.
            from pipeline_contracts.scientific_planning.planning_orchestrator import (
                _lifecycle_decision_to_task2_record,
            )
            row = pipeline.lifecycle.approved_scientific_decisions_for_revision(child_run)[0]
            malformed_owners = [
                ("missing", None, False),
                ("non-string", 17, True),
                ("empty", "", True),
                ("whitespace-only", " \t ", True),
                ("leading-space", f" {parent_run}", True),
                ("trailing-space", f"{parent_run} ", True),
                ("foreign-run", foreign_run, True),
            ]
            for label, owner, present in malformed_owners:
                malformed = dict(dossier)
                if present:
                    malformed["project_run_id"] = owner
                else:
                    malformed.pop("project_run_id", None)
                _write_json(dossier_path, malformed)
                with self.subTest(boundary="scientific_decisions", owner=label):
                    with self.assertRaisesRegex(
                        ValueError, "does not match requesting Project Run"
                    ):
                        pipeline.scientific_decisions(parent_run)
                with self.subTest(boundary="lifecycle_to_task2", owner=label):
                    with self.assertRaisesRegex(
                        ValueError, "does not match Lifecycle approval parent Project Run"
                    ):
                        _lifecycle_decision_to_task2_record(pipeline, child_run, row)
            _write_json(dossier_path, dossier)

            before_files = self._run_tree_snapshot(pipeline.output_root)
            before_approvals = self._count(pipeline, "scientific_decision_records")
            before_workflows = self._count(pipeline, "workflow_runs")
            resolver_calls = []

            def unexpected_adapter_lookup(module_name, function_name):
                resolver_calls.append((module_name, function_name))
                self.fail("Task 1 / Task 2 must not be resolved for an invalid Lifecycle approval")

            try:
                with patch.object(
                    planning_orchestrator,
                    "_load_required_model_flow_function",
                    side_effect=unexpected_adapter_lookup,
                ):
                    result = planning_orchestrator.prepare_manifest_model_planning(
                        pipeline, child_run,
                    )

                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["stage"], "APPROVED_DECISION_VALIDATION")
                self.assertIn("does not match Lifecycle approval parent Project Run",
                              result["diagnostics"][0]["message"])
                self.assertTrue(result["no_builder_invoked"])
                self.assertTrue(result["no_artifact_registered"])
                self.assertFalse(result["workflow_created"])
                self.assertEqual(resolver_calls, [])
                self.assertEqual(
                    self._run_tree_snapshot(pipeline.output_root),
                    before_files,
                    "invalid approval must not write manifest_planning_input.json or other Run files",
                )
                self.assertFalse((child_root / "manifest_planning_input.json").exists())
                self.assertEqual(self._count(pipeline, "scientific_decision_records"), before_approvals)
                self.assertEqual(self._count(pipeline, "workflow_runs"), before_workflows)
            finally:
                pipeline.close()


class DecisionRevisionLineageTests(unittest.TestCase):
    def test_only_explicitly_attached_approval_is_visible_to_exact_child_revision(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            manifest = {"schema_version": "1.0.0", "project": {"project_id": "SYNTHETIC_TEST"}}
            parent = pipeline.lifecycle.create("SYNTHETIC_TEST", manifest)
            child_a = pipeline.lifecycle.create("SYNTHETIC_TEST", manifest)
            child_b = pipeline.lifecycle.create("SYNTHETIC_TEST", manifest)
            for child, parent_id in ((child_a, parent), (child_b, parent)):
                pipeline.lifecycle.transition(
                    child, "DOCX_INGEST", "COMPLETED",
                    outputs={"parent_project_run_id": parent_id},
                )
            approval = pipeline.lifecycle.create_scientific_decision_record(
                project_run_id=parent,
                decision_id="SYNTHETIC_TEST-decision",
                issue_id="SYNTHETIC_TEST-issue",
                field_path="model_recipe.model_type",
                option_id="SYNTHETIC_TEST-option",
                selected_value="MOLECULE",
                approved_by="SYNTHETIC_TEST-reviewer",
                rationale="SYNTHETIC_TEST rationale",
                dossier_id="SYNTHETIC_TEST-dossier",
                dossier_sha256="a" * 64,
                evidence_ids=["SYNTHETIC_TEST-evidence"],
            )
            record_id = approval["decision_record_id"]
            self.assertEqual(pipeline.lifecycle.approved_scientific_decisions_for_revision(child_a), [])
            pipeline.lifecycle.attach_decision_revision(record_id, child_a)
            attached = pipeline.lifecycle.approved_scientific_decisions_for_revision(child_a)
            self.assertEqual([item["decision_record_id"] for item in attached], [record_id])
            self.assertEqual(pipeline.lifecycle.approved_scientific_decisions_for_revision(child_b), [])
            with self.assertRaisesRegex(RuntimeError, "different child revision"):
                pipeline.lifecycle.attach_decision_revision(record_id, child_b)
            pipeline.close()


class ManifestPlanningAdapterTests(unittest.TestCase):
    def test_task1_then_task2_decision_required_uses_existing_planner_without_inventing_model(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = _PlanningPipeline(root)
            manifest_path = pipeline._run_root(pipeline.run_id) / "manifest.json"
            manifest_sha = _sha(manifest_path)
            task1_input = _planning_input(pipeline.project_id, pipeline.run_id, manifest_sha)
            calls = {}

            def task1(manifest, *, project_id, project_run_id, manifest_sha256):
                calls["task1"] = {
                    "project_id": project_id, "project_run_id": project_run_id,
                    "manifest_sha256": manifest_sha256,
                }
                return task1_input

            def task2(planning_input, *, capability_routes=None, approved_decisions=()):
                calls["task2"] = {
                    "planning_input": planning_input,
                    "capability_routes": capability_routes,
                    "approved_decisions": list(approved_decisions),
                }
                return {
                    "status": "DECISION_REQUIRED",
                    "model_recipe": None,
                    "decision_proposals": [{
                        "decision_id": "SYNTHETIC_TEST-decision",
                        "options": [{"option_id": "A"}, {"option_id": "B"}],
                    }],
                    "evidence_gaps": [],
                    "implementation_gaps": [],
                    "required_capabilities": [],
                    "provenance": {"data_classification": SYNTHETIC_TEST},
                }

            planning_dir = root / "planning"
            planning_dir.mkdir()
            def fake_plan_project_run(*args, **kwargs):
                calls["planning"] = kwargs
                return {
                    "project_run_id": pipeline.run_id,
                    "planning_directory": str(planning_dir),
                    "bundle_sha256": "a" * 64,
                    "files": {},
                    "workflow_created": False,
                    "calculation_plan_created": False,
                }

            resolver = {
                "pipeline_contracts.scientific_planning.manifest_adapter": task1,
                "pipeline_contracts.scientific_planning.model_recipe_planner": task2,
            }
            with patch.object(
                planning_orchestrator, "_load_required_model_flow_function",
                side_effect=lambda module, function: resolver.get(module),
            ), patch.object(planning_orchestrator, "plan_project_run", side_effect=fake_plan_project_run):
                result = planning_orchestrator.prepare_manifest_model_planning(
                    pipeline, pipeline.run_id,
                    capability_routes={"SYNTHETIC_TEST": "route"},
                )

            self.assertEqual(result["status"], "DECISION_REQUIRED")
            self.assertIsNone(result["model_recipe"])
            self.assertEqual(calls["task1"]["manifest_sha256"], manifest_sha)
            self.assertEqual(calls["task2"]["capability_routes"], {"SYNTHETIC_TEST": "route"})
            self.assertEqual(calls["task2"]["approved_decisions"], [])
            self.assertEqual(
                calls["planning"]["model_recipe_planner_result"]["status"],
                "DECISION_REQUIRED",
            )
            self.assertTrue(Path(result["planning_input_path"]).is_file())
            self.assertTrue((planning_dir / "model_recipe_planning_result.json").is_file())

    def test_missing_task2_returns_implementation_gap_after_persisting_task1_input(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = _PlanningPipeline(root)
            manifest_path = pipeline._run_root(pipeline.run_id) / "manifest.json"
            manifest_sha = _sha(manifest_path)
            task1_input = _planning_input(pipeline.project_id, pipeline.run_id, manifest_sha)
            resolver = {
                "pipeline_contracts.scientific_planning.manifest_adapter":
                    lambda manifest, **kwargs: task1_input,
            }
            with patch.object(
                planning_orchestrator, "_load_required_model_flow_function",
                side_effect=lambda module, function: resolver.get(module),
            ), patch.object(planning_orchestrator, "plan_project_run") as plan:
                result = planning_orchestrator.prepare_manifest_model_planning(
                    pipeline, pipeline.run_id,
                )
            self.assertEqual(result["status"], "IMPLEMENTATION_GAP")
            self.assertEqual(result["stage"], "MODEL_RECIPE_PLANNER")
            self.assertTrue(Path(result["planning_input_path"]).is_file())
            self.assertFalse(plan.called)

    def test_manifest_adapter_identity_or_sha_mismatch_is_rejected_before_task2(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = _PlanningPipeline(root)
            manifest_sha = _sha(pipeline._run_root(pipeline.run_id) / "manifest.json")
            invalid = _planning_input("another-project", pipeline.run_id, manifest_sha)
            resolver = {
                "pipeline_contracts.scientific_planning.manifest_adapter":
                    lambda manifest, **kwargs: invalid,
                "pipeline_contracts.scientific_planning.model_recipe_planner":
                    lambda *args, **kwargs: self.fail("Task2 must not be invoked for invalid Task1 identity"),
            }
            with patch.object(
                planning_orchestrator, "_load_required_model_flow_function",
                side_effect=lambda module, function: resolver.get(module),
            ):
                with self.assertRaisesRegex(ValueError, "does not match"):
                    planning_orchestrator.prepare_manifest_model_planning(
                        pipeline, pipeline.run_id,
                    )


    def test_cli_generate_models_does_not_require_internal_model_generation_config(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            da_root = root / "data-analysis"
            da_root.mkdir()
            api = object()
            calls = {}

            class FakePipeline:
                def __init__(self, state_db, output_root):
                    calls["created"] = (state_db, output_root)

                def _run_root(self, run_id):
                    return root / run_id

                def generate_models(self, run_id, model_config, **kwargs):
                    calls["generate"] = {"run_id": run_id, "model_config": model_config, "kwargs": kwargs}
                    return {"status": "IMPLEMENTATION_GAP", "stage": "SYNTHETIC_TEST"}

                def close(self):
                    calls["closed"] = True

            def fake_factory(factory, *, project_root, run_root, factory_options):
                calls["factory"] = factory
                return {
                    "data_analysis_api": api,
                    "data_analysis_project_root": da_root,
                    "preview_renderer": None,
                    "structure_writer": None,
                }

            source_resolutions = [{
                "field_path": "scientific_goals.research_question",
                "value": "SYNTHETIC_TEST research question",
                "source_evidence_refs": [{"evidence_id": "SYNTHETIC_TEST-evidence"}],
            }]
            source_resolutions_path = root / "source-resolutions.json"
            source_resolutions_path.write_text(
                json.dumps(source_resolutions), encoding="utf-8",
            )
            args = [
                "project", "generate-models", "synthetic-run",
                "--state-db", str(root / "state.sqlite"),
                "--output-root", str(root / "runs"),
                "--integration-factory", "SYNTHETIC_TEST:factory",
                "--data-analysis-source-root", str(root / "data-analysis-source"),
                "--data-analysis-project-root", str(da_root),
                "--source-resolutions-file", str(source_resolutions_path),
            ]
            with patch("pipeline_contracts.project_pipeline.ProjectPipeline", FakePipeline), patch(
                "pipeline_contracts.project_pipeline.load_integration_factory", side_effect=fake_factory
            ):
                exit_code = cli_main(args)

            self.assertEqual(exit_code, 0)
            self.assertIsNone(calls["generate"]["model_config"])
            self.assertEqual(calls["generate"]["run_id"], "synthetic-run")
            self.assertIs(calls["generate"]["kwargs"]["data_analysis_api"], api)
            self.assertEqual(calls["generate"]["kwargs"]["source_resolutions"], source_resolutions)
            self.assertTrue(calls["closed"])


class _FakeDataAnalysis:
    """SYNTHETIC_TEST Data_analysis facade for source intake and canonical ObjectRef read-back."""
    def __init__(self, project_root: Path):
        self.root = project_root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.files = {}
        self.records = {}
        self.registrations = []
        self.intake_ids = []

    def register_inputs(self, project_root, input_path, *, source_class, received_from):
        self.assert_root(project_root)
        assert source_class in {"literature_document", "computational_output", "other"}
        source = Path(input_path).resolve(strict=True)
        if source_class == "literature_document":
            artifact_id = "SYNTHETIC-ARTIFACT-DOCX"
        else:
            artifact_id = f"SYNTHETIC-ARTIFACT-STRUCTURE-{len(self.registrations) + 1}"
        stored = self.root / "data" / "original_received" / artifact_id / source.name
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_bytes(source.read_bytes())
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
        self.files[artifact_id] = stored
        self.records[artifact_id] = record
        self.intake_ids.append(artifact_id)
        if source_class != "literature_document":
            self.registrations.append(record)
        return {"batch_id": "SYNTHETIC-BATCH", "registered_count": 1,
                "failures": [], "artifact_ids": [artifact_id]}

    def read_artifact_record(self, project_root, artifact_id):
        self.assert_root(project_root)
        return dict(self.records[artifact_id])

    def register_derived_artifact(self, project_root, file_path, *, source_artifact_ids,
                                  format_id, provenance):
        raise AssertionError("legacy derived-structure registration must not be called")

    def resolve_artifact_path(self, project_root, artifact_id):
        self.assert_root(project_root)
        return str(self.files[artifact_id])

    def assert_root(self, root):
        assert Path(root).resolve() == self.root


class ProjectPipelineManifestModelFlowTests(unittest.TestCase):
    def _make_run(self, root: Path):
        pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
        docx = root / "SYNTHETIC_TEST.docx"
        docx.write_bytes(DOCX_BYTES)
        manifest = {
            "schema_version": "1.0.0",
            "project": {
                "project_id": "synthetic-project",
                "source_format": "docx",
                "project_adapter_id": "corr_dft_v4_1",
                "project_adapter_version": "4.1.0",
                "project_adapter": {
                    "id": "corr_dft_v4_1", "version": "4.1.0", "api_version": "1.0.0",
                },
            },
            "source_document": {
                "file_name": docx.name, "size_bytes": len(DOCX_BYTES), "sha256": DOCX_SHA,
                "parser": "SYNTHETIC_TEST",
            },
            "diagnostics": [], "unresolved_definitions": [],
        }
        run_id = pipeline.lifecycle.create("synthetic-project", manifest)
        run_root = pipeline._run_root(run_id)
        run_root.mkdir(parents=True, exist_ok=True)
        _write_json(run_root / "manifest.json", manifest)
        profile_path = run_root / "source" / "project_profile.json"
        profile = {
            "project_id": "synthetic-project",
            "systems": {},
            "project_adapter": {
                "id": "corr_dft_v4_1", "version": "4.1.0", "api_version": "1.0.0",
            },
        }
        _write_json(profile_path, profile)
        pipeline.lifecycle.transition(
            run_id, "DOCX_INGEST", "COMPLETED",
            outputs={
                "source_docx": str(docx),
                "source_sha256": _sha(docx),
                "manifest_path": str(run_root / "manifest.json"),
                "project_profile_path": str(profile_path),
                "project_profile_sha256": _sha(profile_path),
                "project_adapter_id": "corr_dft_v4_1",
                "project_adapter_version": "4.1.0",
                "project_adapter_api_version": "1.0.0",
            },
        )
        pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED")
        # This fixture models a historical DOCX Run whose owner review was
        # already completed before the Manifest-first Evidence Review package existed.
        pipeline.lifecycle.transition(
            run_id, "EVIDENCE_REVIEW", "COMPLETED", outputs={"reviewed": True},
        )
        return pipeline, run_id, docx

    def test_user_supplied_structure_registers_once_without_planner_or_builder(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline, run_id, _ = self._make_run(root)
            inventory, selection = _confirm_synthetic_scope_selection(pipeline, run_id)
            target_id = inventory["inventory"]["targets"][0]["target_id"]
            self.assertEqual(selection["selection"]["selected_target_ids"], [target_id])

            source = root / "user-supplied.extxyz"
            atoms = Atoms(
                symbols=["Cu", "O"],
                positions=[[0.0, 0.0, 0.0], [1.9, 0.0, 0.0]],
                cell=[12.0, 12.0, 12.0],
                pbc=[False, False, False],
            )
            atoms.new_array("atom_id", np.asarray(["Cu1", "O1"], dtype=str))
            write(str(source), atoms, format="extxyz")
            original = source.read_bytes()

            data_analysis_root = root / "Data_analysis_project"
            api = _FakeDataAnalysis(data_analysis_root)
            with patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning"
            ) as planner, patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator._load_required_model_flow_function"
            ) as builder_loader:
                result = pipeline.generate_models(
                    run_id,
                    {"user_supplied_structure": {
                        "source_path": str(source),
                        "format": "extxyz",
                        "expected_sha256": hashlib.sha256(original).hexdigest(),
                    }},
                    data_analysis_api=api,
                    preview_renderer=None,
                    data_analysis_project_root=data_analysis_root,
                )
                planner.assert_not_called()
                builder_loader.assert_not_called()

            self.assertEqual(result["status"], "USER_SUPPLIED_STRUCTURE_READY")
            self.assertEqual(result["source_type"], "USER_SUPPLIED")
            self.assertEqual(result["project_id"], "synthetic-project")
            self.assertEqual(result["project_run_id"], run_id)
            self.assertEqual(result["target_id"], target_id)
            self.assertEqual(result["builder_invocations"], 0)
            self.assertTrue(result["no_builder_invoked"])
            self.assertFalse(result["workflow_created"])
            self.assertFalse(result["calculation_plan_created"])
            self.assertTrue(result["no_approval_created"])
            self.assertEqual(result["scientific_validity_status"], "NOT_ASSESSED")
            self.assertEqual(result["owner_approval_status"], "NOT_REQUESTED")
            self.assertEqual(set(result["object_ref"]), {
                "object_type", "object_id", "schema_version", "sha256",
            })
            self.assertEqual(result["object_ref"]["object_type"], "DataAnalysisArtifact")
            self.assertEqual(result["object_ref"]["sha256"], hashlib.sha256(original).hexdigest())
            self.assertEqual(Path(result["resolved_structure_path"]).read_bytes(), original)
            self.assertEqual(len(api.registrations), 1)
            self.assertEqual(len(api.intake_ids), 1)
            record = api.read_artifact_record(data_analysis_root, result["object_ref"]["object_id"])
            self.assertEqual(record["sha256"], result["object_ref"]["sha256"])
            self.assertEqual(record["source_class"], "other")
            self.assertEqual(Path(api.resolve_artifact_path(
                data_analysis_root, result["object_ref"]["object_id"],
            )).read_bytes(), original)
            self.assertTrue(Path(result["handoff_path"]).is_file())
            pipeline.close()

    def test_user_supplied_structure_mismatched_target_fails_before_registration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline, run_id, _ = self._make_run(root)
            _confirm_synthetic_scope_selection(pipeline, run_id)
            source = root / "wrong-target.extxyz"
            wrong_atoms = Atoms(
                symbols=["Cu", "Cu"],
                positions=[[0.0, 0.0, 0.0], [2.0, 0.0, 0.0]],
                cell=[12.0, 12.0, 12.0],
                pbc=[False, False, False],
            )
            wrong_atoms.new_array("atom_id", np.asarray(["Cu1", "Cu2"], dtype=str))
            write(str(source), wrong_atoms, format="extxyz")
            api = _FakeDataAnalysis(root / "Data_analysis_project")
            with patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator._load_required_model_flow_function"
            ) as builder_loader:
                with self.assertRaisesRegex(ValueError, "element composition"):
                    pipeline.generate_models(
                        run_id,
                        {"user_supplied_structure": {"source_path": str(source), "format": "extxyz"}},
                        data_analysis_api=api,
                        preview_renderer=None,
                        data_analysis_project_root=api.root,
                    )
                builder_loader.assert_not_called()
            self.assertEqual(api.registrations, [])
            self.assertEqual(api.intake_ids, [])
            pipeline.close()

    def test_model_recipe_scope_mismatch_blocks_before_builder_or_registration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline, run_id, _ = self._make_run(root)
            _confirm_synthetic_scope_selection(pipeline, run_id)
            da_root = root / "data-analysis"
            da_root.mkdir()
            api = _FakeDataAnalysis(da_root)
            recipe = {
                "schema_version": "1.0.0",
                "recipe_id": "SYNTHETIC_TEST-wrong-run",
                "project_id": "synthetic-project",
                "project_run_id": "SYNTHETIC_TEST-foreign-run",
                "target_id": "SYNTHETIC_TEST-scope-target",
                "model_type": "MOLECULE",
                "composition": {"Cu": 1, "O": 1},
            }
            planning = {
                "status": "READY",
                "planning": {
                    "bundle_id": "SYNTHETIC_TEST-bundle",
                    "bundle_sha256": "c" * 64,
                    "files": {"planning_bundle.json": "SYNTHETIC_TEST"},
                },
                "model_recipe": recipe,
                "model_recipe_sha256": "b" * 64,
                "planning_input": {"evidence_refs": []},
                "planning_input_sha256": "d" * 64,
            }
            with patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning",
                return_value=planning,
            ), patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator._load_required_model_flow_function"
            ) as builder_loader:
                result = pipeline.generate_models(
                    run_id, None, data_analysis_api=api,
                    preview_renderer=None, data_analysis_project_root=da_root,
                )
                builder_loader.assert_not_called()
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["stage"], "MODEL_RECIPE_SCOPE")
            mismatch = result["diagnostics"][0]["mismatches"]["project_run_id"]
            self.assertEqual(mismatch["expected"], run_id)
            self.assertEqual(mismatch["actual"], "SYNTHETIC_TEST-foreign-run")
            self.assertTrue(result["no_builder_invoked"])
            self.assertTrue(result["no_artifact_registered"])
            self.assertFalse(result["workflow_created"])
            self.assertFalse(result["calculation_plan_created"])
            self.assertEqual(api.intake_ids, [])
            self.assertEqual(api.registrations, [])
            pipeline.close()

    def test_generate_models_blocks_cross_run_approval_before_adapters_builder_or_artifacts(self):
        from pipeline_contracts.scientific_planning.bundle import canonical_sha256

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            source_docx = root / "SYNTHETIC_TEST.docx"
            source_docx.write_bytes(DOCX_BYTES)
            manifest = {
                "schema_version": "1.0.0",
                "project": {"project_id": "synthetic-project", "source_format": "docx"},
                "source_document": {
                    "file_name": source_docx.name,
                    "size_bytes": len(DOCX_BYTES),
                    "sha256": DOCX_SHA,
                    "parser": "SYNTHETIC_TEST",
                },
                "diagnostics": [],
                "unresolved_definitions": [],
            }

            def create_run():
                run_id = pipeline.lifecycle.create("synthetic-project", manifest)
                run_root = pipeline._run_root(run_id)
                run_root.mkdir(parents=True, exist_ok=True)
                _write_json(run_root / "manifest.json", manifest)
                return run_id, run_root

            parent_run, _ = create_run()
            foreign_run, _ = create_run()
            child_run, child_root = create_run()
            child_docx = child_root / "source" / source_docx.name
            child_docx.parent.mkdir(parents=True)
            child_docx.write_bytes(DOCX_BYTES)
            pipeline.lifecycle.transition(
                child_run, "DOCX_INGEST", "COMPLETED",
                outputs={
                    "source_docx": str(child_docx),
                    "parent_project_run_id": parent_run,
                },
            )
            pipeline.lifecycle.transition(child_run, "PLAN_COMPILE", "COMPLETED")
            pipeline.lifecycle.transition(child_run, "EVIDENCE_REVIEW", "COMPLETED")

            decision = {
                "decision_id": "SYNTHETIC_TEST-cross-run-public-entry",
                "issue_id": "SYNTHETIC_TEST-issue",
                "subject": "model_recipe.model_type",
                "options": [{
                    "option_id": "SYNTHETIC_TEST-option",
                    "value": "MOLECULE",
                    "supporting_evidence_ids": ["SYNTHETIC_TEST-evidence"],
                    "challenging_evidence_ids": [],
                }],
                "assessment": {"evidence_ids": []},
            }
            dossier = {
                "schema_version": "1.0.0",
                "dossier_id": "SYNTHETIC_TEST-foreign-dossier-public-entry",
                "project_run_id": foreign_run,
                "created_at": "2026-11-29T10:00:00+00:00",
                "evidence_matrix": [{
                    "evidence_id": "SYNTHETIC_TEST-evidence",
                    "excerpt": "SYNTHETIC_TEST evidence excerpt",
                    "locator": {"kind": "paragraph", "value": "1"},
                    "source_urls": ["https://example.invalid/source"],
                }],
                "decisions": [decision],
            }
            dossier["dossier_sha256"] = canonical_sha256(dossier)
            dossier_path = _write_json(root / "foreign-dossier-public-entry.json", dossier)
            pipeline.lifecycle.persist_research_dossier(
                parent_run, dossier["dossier_id"], dossier["dossier_sha256"],
                str(dossier_path), str(root / "foreign-dossier-public-entry.md"), {},
            )
            approval = pipeline.lifecycle.create_scientific_decision_record(
                project_run_id=parent_run,
                decision_id=decision["decision_id"],
                issue_id=decision["issue_id"],
                field_path=decision["subject"],
                option_id="SYNTHETIC_TEST-option",
                selected_value="MOLECULE",
                approved_by="SYNTHETIC_TEST-reviewer",
                rationale="SYNTHETIC_TEST cross-Run public-entry rejection",
                dossier_id=dossier["dossier_id"],
                dossier_sha256=dossier["dossier_sha256"],
                evidence_ids=["SYNTHETIC_TEST-evidence"],
            )
            _write_json(child_root / "revision.json", {
                "project_run_id": child_run,
                "parent_project_run_id": parent_run,
                "decision_record_id": approval["decision_record_id"],
                "dossier_id": dossier["dossier_id"],
                "dossier_sha256": dossier["dossier_sha256"],
                "frozen_source_sha256": DOCX_SHA,
            })
            pipeline.lifecycle.attach_decision_revision(approval["decision_record_id"], child_run)

            data_analysis_root = root / "data-analysis"
            api = _FakeDataAnalysis(data_analysis_root)
            before_approvals = pipeline.store._db.execute(
                "SELECT COUNT(*) AS n FROM scientific_decision_records"
            ).fetchone()["n"]
            before_workflows = pipeline.store._db.execute(
                "SELECT COUNT(*) AS n FROM workflow_runs"
            ).fetchone()["n"]
            adapter_builder_lookups = []

            def unexpected_resolver(module_name, function_name):
                adapter_builder_lookups.append((module_name, function_name))
                self.fail(
                    "invalid approval must block before Task 1/Task 2 adapter resolution "
                    "or Task 3 Builder resolution"
                )

            try:
                with patch.object(
                    planning_orchestrator,
                    "_load_required_model_flow_function",
                    side_effect=unexpected_resolver,
                ):
                    result = pipeline.generate_models(
                        child_run, None,
                        data_analysis_api=api,
                        preview_renderer=None,
                        data_analysis_project_root=data_analysis_root,
                    )

                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["stage"], "APPROVED_DECISION_VALIDATION")
                self.assertTrue(result["no_builder_invoked"])
                self.assertTrue(result["no_artifact_registered"])
                self.assertFalse(result["workflow_created"])
                self.assertEqual(adapter_builder_lookups, [])
                self.assertEqual(api.registrations, [])
                self.assertEqual(api.intake_ids, [])
                self.assertFalse((child_root / "manifest_planning_input.json").exists())
                self.assertFalse((child_root / "structures").exists())
                self.assertFalse((child_root / "model_candidates").exists())
                self.assertEqual(
                    pipeline.store._db.execute(
                        "SELECT COUNT(*) AS n FROM scientific_decision_records"
                    ).fetchone()["n"],
                    before_approvals,
                )
                self.assertEqual(
                    pipeline.store._db.execute(
                        "SELECT COUNT(*) AS n FROM workflow_runs"
                    ).fetchone()["n"],
                    before_workflows,
                )
                # The explicit BLOCKED diagnostic is intentionally persisted.
                status_path = Path(result["flow_status_path"])
                self.assertTrue(status_path.is_file())
                self.assertEqual(json.loads(status_path.read_text(encoding="utf-8"))["status"], "BLOCKED")
            finally:
                pipeline.close()

    def test_default_cli_model_flow_stops_at_decision_required_without_builder_or_artifacts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline, run_id, _ = self._make_run(root)
            da_root = root / "data-analysis"
            da_root.mkdir()
            api = _FakeDataAnalysis(da_root)
            planning = {
                "status": "DECISION_REQUIRED",
                "decision_proposals": [{"decision_id": "SYNTHETIC_TEST-choice"}],
                "no_builder_invoked": True,
            }
            with patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning",
                return_value=planning,
            ), patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator._load_required_model_flow_function"
            ) as builder_resolver:
                result = pipeline.generate_models(
                    run_id, None, data_analysis_api=api,
                    preview_renderer=None, data_analysis_project_root=da_root,
                )
            self.assertEqual(result["status"], "DECISION_REQUIRED")
            self.assertEqual(result["decision_proposals"], planning["decision_proposals"])
            self.assertFalse(builder_resolver.called)
            self.assertEqual(api.registrations, [])
            self.assertEqual(api.intake_ids, [])
            self.assertEqual(pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["status"], "PENDING")
            self.assertEqual(pipeline.lifecycle.stage(run_id, "MODEL_APPROVAL")["status"], "PENDING")
            workflow_count = pipeline.store._db.execute("SELECT COUNT(*) AS n FROM workflow_runs").fetchone()["n"]
            self.assertEqual(workflow_count, 0)
            pipeline.close()

    def test_builder_candidate_is_registered_but_blocked_without_independent_validation(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            pipeline, run_id, _ = self._make_run(root)
            da_root = root / "data-analysis"
            da_root.mkdir()
            api = _FakeDataAnalysis(da_root)
            recipe_sha = "b" * 64
            topology = {
                "atoms": [{"atom_id": "Cu1", "element": "Cu"}, {"atom_id": "O1", "element": "O"}],
                "bonds": [{"atom1": "Cu1", "atom2": "O1", "kind": "coordination"}],
            }
            recipe = {
                "schema_version": "1.0.0",
                "recipe_id": "SYNTHETIC_TEST-recipe",
                "project_id": "synthetic-project",
                "project_run_id": run_id,
                "target_id": "SYNTHETIC_TEST-scope-target",
                "model_type": "MOLECULE",
                "composition": {"Cu": 1, "O": 1},
                "topology": topology,
                "input_artifact_refs": [],
                "source_artifact_refs": [],
            }
            planning = {
                "status": "READY",
                "planning": {
                    "bundle_id": "SYNTHETIC_TEST-bundle",
                    "bundle_sha256": "c" * 64,
                    "files": {"planning_bundle.json": "SYNTHETIC_TEST"},
                },
                "model_recipe": recipe,
                "model_recipe_sha256": recipe_sha,
                "planning_input": {"evidence_refs": []},
                "planning_input_sha256": "d" * 64,
            }

            builder_calls = {"count": 0}
            def build(recipe_input, *, output_dir, **kwargs):
                builder_calls["count"] += 1
                self.assertEqual(recipe_input["recipe_id"], recipe["recipe_id"])
                candidate_dir = Path(output_dir) / "candidate-001"
                candidate_dir.mkdir(parents=True)
                structure_path = candidate_dir / "candidate.extxyz"
                atoms = Atoms(
                    symbols=["Cu", "O"],
                    positions=[[0.0, 0.0, 0.0], [1.9, 0.0, 0.0]],
                    cell=[12.0, 12.0, 12.0],
                    pbc=[False, False, False],
                )
                atoms.new_array("atom_id", np.asarray(["Cu1", "O1"], dtype=str))
                write(str(structure_path), atoms, format="extxyz")
                topology_path = candidate_dir / "topology.json"
                _write_json(topology_path, topology)
                from pipeline_contracts.scientific_planning.structure_builder_handoff import (
                    write_pipeline_generated_structure_handoff,
                )
                registrar = kwargs.get("structure_artifact_registrar")
                self.assertTrue(callable(registrar))
                handoff = write_pipeline_generated_structure_handoff(
                    structure_path,
                    custody_root=Path(output_dir),
                    project_id=recipe_input["project_id"],
                    project_run_id=recipe_input["project_run_id"],
                    target_id=recipe_input["target_id"],
                    format_id="extxyz",
                    expected_composition=recipe_input["composition"],
                    recipe_id=recipe_input["recipe_id"],
                    step_id="SYNTHETIC_TEST-builder-step",
                    builder_provenance={
                        "plugin_id": "SYNTHETIC_TEST-builder",
                        "capability_id": "SYNTHETIC_TEST-structure-builder",
                        "capability_version": "1.0.0",
                        "implementation_sha256": "a" * 64,
                        "parameter_schema_sha256": "b" * 64,
                    },
                )
                object_ref = registrar(
                    handoff["artifact"], handoff["validation_report"], handoff["binding"],
                )
                return {
                    "status": "STRUCTURES_BUILT",
                    "candidate_structures": [{
                        "candidate_id": "SYNTHETIC_TEST-candidate-001",
                        "data_analysis_artifact_ref": object_ref,
                        "path": str(structure_path),
                        "format_id": "extxyz",
                        "sha256": _sha(structure_path),
                        "atom_count": 2,
                        "composition": {"Cu": 1, "O": 1},
                        "builder_id": "SYNTHETIC_TEST-builder",
                        "builder_version": "SYNTHETIC_TEST-1",
                        "parameters": {"synthetic": True},
                        "random_seed": 7,
                        "source_artifacts": [],
                        "validation": {"status": "PASS", "topology_path": str(topology_path)},
                        "data_classification": SYNTHETIC_TEST,
                    }],
                    "provenance": {"synthetic": True, "data_classification": SYNTHETIC_TEST},
                    "diagnostics": [],
                }

            def preview(candidate, path):
                Path(path).write_bytes(b"SYNTHETIC_TEST preview bytes")

            def fail_preview(candidate, path):
                raise RuntimeError("SYNTHETIC_TEST preview failure after Artifact registration")

            inventory, selection = _confirm_synthetic_scope_selection(pipeline, run_id)
            recipe["target_id"] = selection["selection"]["selected_target_ids"][0]
            self.assertEqual(inventory["inventory"]["targets"][0]["name"], "SYNTHETIC_TEST CuO model")
            self.assertEqual(selection["selection"]["selected_target_ids"],
                             [inventory["inventory"]["targets"][0]["target_id"]])

            with patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning",
                return_value=planning,
            ), patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator._load_required_model_flow_function",
                return_value=build,
            ):
                # The T3 Builder reports read-back PASS, but this legacy adapter
                # does not provide #169's independent Geometry + Topology receipts.
                # The caller must stop before invoking the Review preview renderer.
                result = pipeline.generate_models(
                    run_id, None, data_analysis_api=api,
                    preview_renderer=fail_preview, data_analysis_project_root=da_root,
                )

            self.assertEqual(result["status"], "INDEPENDENT_VALIDATION_BLOCKED")
            self.assertTrue(result["no_approval_created"])
            self.assertFalse(result["workflow_created"])
            self.assertFalse(result["calculation_plan_created"])
            self.assertEqual(builder_calls["count"], 1)
            self.assertEqual(len(api.registrations), 1, "exactly one canonical structure Artifact must be registered")
            self.assertEqual(len(api.intake_ids), 2, "the retained source and structure are distinct Artifact inputs")
            record = api.registrations[0]
            self.assertEqual(record["source_class"], "computational_output")
            candidate = result["candidate_results"][0]
            structure_path = Path(candidate["structure_path"])
            self.assertEqual(record["sha256"], _sha(structure_path))
            self.assertEqual(set(candidate["object_ref"]), {"object_type", "object_id", "schema_version", "sha256"})
            self.assertEqual(candidate["object_ref"]["object_type"], "DataAnalysisArtifact")
            self.assertEqual(candidate["object_ref"]["sha256"], _sha(structure_path))
            self.assertEqual(api.read_artifact_record(da_root, candidate["object_ref"]["object_id"]), record)
            self.assertEqual(candidate["validation_report"]["status"], "PASS")
            self.assertEqual(candidate["independent_validation_reports"], [])
            self.assertNotIn("independent_validation_receipt", candidate)
            self.assertEqual(pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["status"], "COMPLETED")
            self.assertEqual(pipeline.lifecycle.stage(run_id, "MODEL_VALIDATE")["status"], "BLOCKED")
            self.assertEqual(pipeline.lifecycle.stage(run_id, "MODEL_REVIEW")["status"], "PENDING")
            self.assertEqual(pipeline.lifecycle.stage(run_id, "MODEL_APPROVAL")["status"], "PENDING")
            self.assertEqual(pipeline.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE")["status"], "PENDING")
            approval_count = pipeline.store._db.execute(
                "SELECT COUNT(*) AS n FROM model_approval_records"
            ).fetchone()["n"]
            self.assertEqual(approval_count, 0)
            workflow_count = pipeline.store._db.execute(
                "SELECT COUNT(*) AS n FROM workflow_runs"
            ).fetchone()["n"]
            self.assertEqual(workflow_count, 0)
            pipeline.close()

    def test_task3_failure_result_is_reused_instead_of_running_builder_twice(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline, run_id, _ = self._make_run(root)
            da_root = root / "data-analysis"
            da_root.mkdir()
            api = _FakeDataAnalysis(da_root)
            recipe = {
                "schema_version": "1.0.0",
                "recipe_id": "SYNTHETIC_TEST-blocked",
                "project_id": "synthetic-project",
                "project_run_id": run_id,
                "target_id": "SYNTHETIC_TEST-scope-target",
                "model_type": "MOLECULE",
            }
            planning = {
                "status": "READY",
                "planning": {"bundle_id": "SYNTHETIC_TEST-bundle", "bundle_sha256": "c" * 64, "files": {}},
                "model_recipe": recipe,
                "model_recipe_sha256": "b" * 64,
                "planning_input": {"evidence_refs": []},
                "planning_input_sha256": "d" * 64,
            }
            calls = {"builder": 0}

            def unavailable_builder(recipe_input, *, output_dir, **kwargs):
                calls["builder"] += 1
                return {
                    "status": "IMPLEMENTATION_GAP",
                    "candidate_structures": [],
                    "provenance": {"recipe_id": recipe_input["recipe_id"], "synthetic": True},
                    "diagnostics": [{"code": "SYNTHETIC_TEST_BUILDER_GAP"}],
                }

            inventory, selection = _confirm_synthetic_scope_selection(pipeline, run_id)
            recipe["target_id"] = selection["selection"]["selected_target_ids"][0]
            self.assertEqual(inventory["inventory"]["target_count"], 1)
            self.assertEqual(selection["selection"]["mode"], "ALL")

            with patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning",
                return_value=planning,
            ), patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator._load_required_model_flow_function",
                return_value=unavailable_builder,
            ):
                first = pipeline.generate_models(
                    run_id, None, data_analysis_api=api,
                    preview_renderer=None, data_analysis_project_root=da_root,
                )
                second = pipeline.generate_models(
                    run_id, None, data_analysis_api=api,
                    preview_renderer=None, data_analysis_project_root=da_root,
                )

            self.assertEqual(first["status"], "IMPLEMENTATION_GAP")
            self.assertEqual(second["status"], "IMPLEMENTATION_GAP")
            self.assertEqual(calls["builder"], 1)
            self.assertEqual(api.registrations, [])
            self.assertEqual(api.intake_ids, [])
            self.assertEqual(pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["status"], "PENDING")
            pipeline.close()


if __name__ == "__main__":
    unittest.main()


def _confirm_synthetic_multi_target_selection(pipeline: ProjectPipeline, run_id: str):
    """Create two READY molecule targets plus one deliberately unselected unclassified target."""
    manifest = pipeline.lifecycle.manifest(run_id)
    manifest["evidence"] = [
        {
            "evidence_id": f"SYNTHETIC_TEST-multi-target-evidence-{index}",
            "source": {"paragraph": index},
            "block_kind": "paragraph",
        }
        for index in (1, 2, 3)
    ]
    manifest["model_targets"] = [
        {
            "target_id": "SYNTHETIC_TEST-H2",
            "name": "SYNTHETIC_TEST H2",
            "role": "model_target",
            "model_type": "MOLECULE",
            "composition": {"H": 2},
            "atom_count": 2,
            "smiles": "[H][H]",
            "charge": 0,
            "multiplicities": [1],
            "random_seed": 7,
            "evidence_ids": ["SYNTHETIC_TEST-multi-target-evidence-1"],
        },
        {
            "target_id": "SYNTHETIC_TEST-H2CCO",
            "name": "SYNTHETIC_TEST H2CCO",
            "role": "model_target",
            "model_type": "MOLECULE",
            "composition": {"C": 2, "H": 2, "O": 1},
            "atom_count": 5,
            "smiles": "C=C=O",
            "charge": 0,
            "multiplicities": [1],
            "random_seed": 7,
            "evidence_ids": ["SYNTHETIC_TEST-multi-target-evidence-2"],
        },
        {
            "target_id": "SYNTHETIC_TEST-unclassified",
            "name": "SYNTHETIC_TEST unclassified context",
            "role": "context",
            "evidence_ids": ["SYNTHETIC_TEST-multi-target-evidence-3"],
        },
    ]
    pipeline.lifecycle.update_manifest(run_id, manifest)
    run_root = pipeline._run_root(run_id)
    _write_json(run_root / "manifest.json", manifest)
    plugin_routes = {
        "molecule/conformer": {
            "status": "SUPPORTED",
            "provider": "SYNTHETIC_TEST",
            "entrypoint": "synthetic_test_builder",
        },
    }
    with patch("pipeline_contracts.model_plugins.structure.plugin_routes", return_value=plugin_routes):
        inventory_result = pipeline.build_structure_inventory(run_id)
        inventory = inventory_result["inventory"]
        # Structure Inventory assigns custody IDs from the normalized source
        # identity; these intentionally differ from source Manifest target_id.
        # Resolve the explicit source IDs through each target's retained source
        # record rather than pretending Manifest IDs are Inventory IDs.
        source_targets = {}
        for inventory_target in inventory["targets"]:
            for source_record in inventory_target.get("source_records", []):
                raw_record = source_record.get("raw_record")
                source_id = raw_record.get("target_id") if isinstance(raw_record, Mapping) else None
                if source_id in {
                    "SYNTHETIC_TEST-H2", "SYNTHETIC_TEST-H2CCO",
                    "SYNTHETIC_TEST-unclassified",
                }:
                    previous = source_targets.get(source_id)
                    if previous is not None and previous["target_id"] != inventory_target["target_id"]:
                        raise AssertionError(f"SYNTHETIC_TEST source target {source_id!r} maps to multiple Inventory IDs")
                    source_targets[source_id] = inventory_target
        required_source_ids = (
            "SYNTHETIC_TEST-H2", "SYNTHETIC_TEST-H2CCO",
            "SYNTHETIC_TEST-unclassified",
        )
        if set(source_targets) != set(required_source_ids):
            raise AssertionError(f"SYNTHETIC_TEST source target mapping is incomplete: {source_targets}")
        by_id = {item["target_id"]: item for item in inventory["targets"]}
        selected_ids = [
            source_targets["SYNTHETIC_TEST-H2"]["target_id"],
            source_targets["SYNTHETIC_TEST-H2CCO"]["target_id"],
        ]
        unselected_target_id = source_targets["SYNTHETIC_TEST-unclassified"]["target_id"]
        if unselected_target_id in selected_ids:
            raise AssertionError("SYNTHETIC_TEST unclassified target must remain unselected")
        if any(by_id[target_id].get("status") != "READY" for target_id in selected_ids):
            raise AssertionError(f"SYNTHETIC_TEST molecule targets are not READY: {by_id}")
        selection_result = pipeline.select_structure_targets(
            run_id, mode="SPECIFIED", target_ids=selected_ids,
            selected_by="SYNTHETIC_TEST reviewer",
            rationale="SYNTHETIC_TEST explicitly selects only H2 and H2CCO.",
            expected_inventory_sha256=inventory_result["inventory_sha256"],
        )
        pipeline.validate_structure_selection(run_id)
    if selection_result.get("builder_invoked") or selection_result.get("artifact_registered"):
        raise AssertionError("SYNTHETIC_TEST Selection must not invoke Builder or register Artifacts")
    return inventory_result, selection_result




def test_single_selected_target_is_bound_into_manifest_planner_call():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        pipeline, run_id, _ = ProjectPipelineManifestModelFlowTests()._make_run(root)
        try:
            inventory, selection = _confirm_synthetic_scope_selection(pipeline, run_id)
            frozen_selection_sha = pipeline.validate_structure_selection(run_id)["selection"]["selection_sha256"]
            target_id = selection["selection"]["selected_target_ids"][0]
            assert len(selection["selection"]["selected_target_ids"]) == 1
            data_root = root / "Data_analysis_project"
            api = _FakeDataAnalysis(data_root)
            observed = {}

            def stop_after_planner_binding(_pipeline, _run_id, **kwargs):
                observed.update(kwargs)
                return {
                    "status": "SYNTHETIC_TEST_STOP",
                    "stage": "SYNTHETIC_TEST",
                    "diagnostics": [],
                }

            with patch(
                "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning",
                side_effect=stop_after_planner_binding,
            ):
                result = pipeline.generate_models(
                    run_id, model_config=None,
                    data_analysis_api=api, preview_renderer=None,
                    data_analysis_project_root=data_root,
                )

            assert result["status"] == "SYNTHETIC_TEST_STOP"
            assert observed.get("target_id") == target_id
            assert observed.get("source_resolutions") is None
            # The original Selection and frozen Inventory are untouched.
            current = pipeline.validate_structure_selection(run_id)
            assert current["inventory"]["inventory_sha256"] == inventory["inventory_sha256"]
            assert current["selection"]["selection_sha256"] == frozen_selection_sha
        finally:
            pipeline.close()


class MultiTargetScopedExecutionTests(unittest.TestCase):
    def _setup_multi_run(self, root: Path):
        pipeline, run_id, _ = ProjectPipelineManifestModelFlowTests()._make_run(root)
        try:
            inventory, selection = _confirm_synthetic_multi_target_selection(pipeline, run_id)
            return pipeline, run_id, inventory, selection
        except Exception:
            pipeline.close()
            raise

    def test_multi_target_gate_is_exact_and_manifest_selection_tampering_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline, run_id, inventory, selection = self._setup_multi_run(root)
            try:
                selected_ids = selection["selection"]["selected_target_ids"]
                inventory_targets = inventory["inventory"]["targets"]
                source_to_inventory_id = {}
                for inventory_target in inventory_targets:
                    for source_record in inventory_target.get("source_records", []):
                        raw_record = source_record.get("raw_record")
                        source_id = raw_record.get("target_id") if isinstance(raw_record, Mapping) else None
                        if source_id:
                            source_to_inventory_id[str(source_id)] = inventory_target["target_id"]
                expected_selected_ids = {
                    source_to_inventory_id["SYNTHETIC_TEST-H2"],
                    source_to_inventory_id["SYNTHETIC_TEST-H2CCO"],
                }
                unselected_target_id = source_to_inventory_id["SYNTHETIC_TEST-unclassified"]
                self.assertEqual(set(selected_ids), expected_selected_ids)
                self.assertEqual(len(selected_ids), 2)
                for target_id in selected_ids:
                    gate = pipeline._single_target_structure_selection_gate(
                        run_id, expected_model_family="MOLECULE", target_id=target_id,
                    )
                    self.assertEqual(gate["status"], "READY")
                    self.assertEqual(gate["target"]["target_id"], target_id)
                unselected = pipeline._single_target_structure_selection_gate(
                    run_id, expected_model_family="MOLECULE", target_id=unselected_target_id,
                )
                self.assertEqual(unselected["status"], "BLOCKED")
                self.assertEqual(
                    unselected["diagnostics"][0]["code"], "SELECTED_TARGET_SCOPE_INVALID",
                )
                no_target = pipeline._single_target_structure_selection_gate(
                    run_id, expected_model_family="MOLECULE",
                )
                self.assertEqual(no_target["status"], "BLOCKED")
                self.assertEqual(no_target["diagnostics"][0]["code"], "TARGET_SCOPE_REQUIRED")

                selection_path = pipeline._run_root(run_id) / "structure_selection.json"
                original_selection = json.loads(selection_path.read_text(encoding="utf-8"))
                altered_selection = dict(original_selection)
                altered_selection["selected_target_ids"] = [selected_ids[0], unselected_target_id]
                _write_json(selection_path, altered_selection)
                stale_selection = pipeline._single_target_structure_selection_gate(
                    run_id, expected_model_family="MOLECULE", target_id=selected_ids[0],
                )
                self.assertEqual(stale_selection["status"], "BLOCKED")
                _write_json(selection_path, original_selection)

                manifest_path = pipeline._run_root(run_id) / "manifest.json"
                original_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                altered_manifest = dict(original_manifest)
                altered_manifest["tamper_probe"] = "SYNTHETIC_TEST"
                _write_json(manifest_path, altered_manifest)
                stale_manifest = pipeline._single_target_structure_selection_gate(
                    run_id, expected_model_family="MOLECULE", target_id=selected_ids[0],
                )
                self.assertEqual(stale_manifest["status"], "BLOCKED")
                self.assertTrue(stale_manifest["no_builder_invoked"])
                self.assertTrue(stale_manifest["no_artifact_registered"])
            finally:
                pipeline.close()

    def test_selected_molecule_targets_run_real_planner_rdkit_builder_and_independent_ase_readback(self):
        """Exercise each selected target through the real Task 2 and RDKit/ASE execution APIs."""
        from pipeline_contracts.scientific_planning.bundle import canonical_sha256
        from pipeline_contracts.scientific_planning.model_recipe_planner import plan_model_recipe_from_context
        from pipeline_contracts.scientific_planning.molecule_conformer_execution import (
            execute_molecule_conformer_step,
        )
        from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline, run_id, inventory, selection = self._setup_multi_run(root)
            selected_ids = list(selection["selection"]["selected_target_ids"])
            selected_set = set(selected_ids)
            inventory_targets = {
                item["target_id"]: item for item in inventory["inventory"]["targets"]
            }
            unselected_ids = set(inventory_targets) - selected_set
            self.assertEqual(len(selected_ids), 2)
            self.assertEqual(len(unselected_ids), 1)
            unselected_id = next(iter(unselected_ids))
            manifest_sha = _sha(pipeline._run_root(run_id) / "manifest.json")
            inventory_sha = inventory["inventory_sha256"]
            selection_sha = selection["selection"]["selection_sha256"]
            project_id = str(pipeline.lifecycle.run_info(run_id)["project_id"])
            source_docx = Path(
                pipeline.lifecycle.stage(run_id, "DOCX_INGEST")["outputs"]["source_docx"]
            )
            source_sha = _sha(source_docx)

            smiles_by_target = {
                selected_ids[0]: "[H][H]",
                selected_ids[1]: "C=C=O",
            }
            expected_composition = {
                selected_ids[0]: {"H": 2},
                selected_ids[1]: {"C": 2, "H": 2, "O": 1},
            }
            planned_targets = []
            builder_invocations = {target_id: 0 for target_id in selected_ids}
            registrations = {target_id: [] for target_id in selected_ids}
            execution_results = {}
            data_analysis_root = root / "Data_analysis_multi_target"
            data_analysis_api = _FakeDataAnalysis(data_analysis_root)

            class TargetRegistry:
                def __init__(self, target_id):
                    self.target_id = target_id

                def operation_descriptors(self, model_type):
                    return MODEL_PLUGIN_REGISTRY.operation_descriptors(model_type)

                def invoke(self, operation, arguments, output_dir=None):
                    self_outer.assertIn(self.target_id, selected_set)
                    self_outer.assertEqual(operation, "build_molecule_conformer_from_smiles")
                    builder_invocations[self.target_id] += 1
                    return MODEL_PLUGIN_REGISTRY.invoke(operation, arguments, output_dir=output_dir)

            self_outer = self
            route = {
                "MOLECULE": {
                    "status": "SUPPORTED",
                    "plugin_id": "rdkit_conformer",
                    "provider": "RDKit ETKDG + ASE I/O",
                    "entrypoint": "build_molecule_conformer_from_smiles",
                    "builder_operation_id": "build_molecule_conformer_from_smiles",
                    "parameter_fields": ["smiles", "random_seed"],
                    "required_parameters": ["smiles"],
                    "structure_import": {"status": "AVAILABLE", "operation_id": "load_structure_model"},
                },
            }

            try:
                for ordinal, target_id in enumerate(selected_ids, start=1):
                    planned_targets.append(target_id)
                    target = inventory_targets[target_id]
                    target_source_refs = [
                        dict(item) for item in (target.get("source_evidence_refs") or [])
                        if isinstance(item, Mapping) and item.get("evidence_id")
                    ]
                    target_evidence_ids = list(target.get("source_evidence_ids") or [])
                    evidence_by_id = {
                        str(item["evidence_id"]): item for item in target_source_refs
                    }
                    if not target_evidence_ids or set(target_evidence_ids) != set(evidence_by_id):
                        raise AssertionError(
                            f"selected target {target_id!r} lacks exact Inventory-bound EvidenceRefs"
                        )
                    evidence_id = str(target_evidence_ids[0])
                    evidence_ref = evidence_by_id[evidence_id]
                    self.assertEqual(evidence_ref["source_type"], "document")
                    self.assertEqual(str(evidence_ref["source_sha256"]).lower(), source_sha)
                    self.assertTrue(evidence_ref.get("locator"))

                    def claim(field_path, value):
                        return {
                            "field_path": field_path,
                            "value": value,
                            "claim_id": f"{evidence_id}-{field_path.replace('.', '-')}",
                            "claim_status": "CONFIRMED",
                            "evidence_ids": [evidence_id],
                        }

                    planning_input = {
                        "schema_version": "manifest-planning-input/v1",
                        "project": {
                            "project_id": project_id,
                            "project_run_id": run_id,
                            "target_id": target_id,
                            "manifest_sha256": manifest_sha,
                            "frozen_docx_sha256": source_sha,
                        },
                        "provenance": {
                            "manifest_sha256": manifest_sha,
                            "structure_inventory_sha256": inventory_sha,
                            "structure_selection_sha256": selection_sha,
                        },
                        "target_scope": {
                            "target_id": target_id,
                            "source_paths": sorted({
                                str(row.get("source_path")) for row in target.get("source_records", [])
                                if row.get("source_path")
                            }),
                            "source_evidence_ids": target_evidence_ids,
                            "evidence_owners": {
                                evidence_id: sorted({
                                    str(owner.get("target_id"))
                                    for owner in inventory_targets.values()
                                    if evidence_id in (owner.get("source_evidence_ids") or [])
                                })
                                for evidence_id in evidence_by_id
                            },
                            "target_identity_sha256": str(target.get("identity_sha256") or ""),
                            "model_family": "MOLECULE",
                            "role": "model_target",
                        },
                        "scientific_goals": [
                            claim("scientific_goals.scientific_role",
                                  "Generate an idealized molecular starting conformer for explicit review."),
                        ],
                        "systems": [claim("systems.model_type", "MOLECULE")],
                        "task_intents": [claim("task_intents.task_family", "STRUCTURE")],
                        "model_requirements": [
                            claim("model_requirements.smiles", smiles_by_target[target_id]),
                            claim("model_requirements.random_seed", 314159 + ordinal),
                            claim("model_requirements.composition", expected_composition[target_id]),
                            claim("model_requirements.charge", 0),
                            # Do not invent/approve a spin state for the RDKit-only
                            # conformer route; explicit multiplicity requires the
                            # separately registered electronic-state validator.
                        ],
                        "scientific_constraints": [],
                        "method_requirements": [],
                        "evidence_refs": [evidence_ref],
                        "unresolved_or_unmapped": [],
                    }

                    # Task 2 is the actual evidence-scoped ModelRecipe planner, not a dispatch mock.
                    planned = plan_model_recipe_from_context(
                        planning_input,
                        capability_routes=route,
                        target_id=target_id,
                    )
                    self.assertEqual(planned["status"], "READY", planned)
                    recipe = planned["model_recipe"]
                    self.assertEqual(recipe["project_id"], project_id)
                    self.assertEqual(recipe["project_run_id"], run_id)
                    self.assertEqual(recipe["target_id"], target_id)
                    self.assertEqual(recipe["model_type"], "MOLECULE")
                    self.assertEqual(recipe["construction_steps"][0]["parameters"]["smiles"], smiles_by_target[target_id])
                    self.assertEqual(recipe["electronic_state"]["charge"], 0)
                    self.assertIsNone(recipe["electronic_state"]["multiplicity"])
                    self.assertIsNone(recipe["electronic_state"]["spin_label"])
                    self.assertEqual(planning_input["project"]["target_id"], target_id)
                    self.assertEqual(planning_input["provenance"]["manifest_sha256"], manifest_sha)
                    self.assertEqual(planning_input["provenance"]["structure_inventory_sha256"], inventory_sha)
                    self.assertEqual(planning_input["provenance"]["structure_selection_sha256"], selection_sha)

                    scope_root = (
                        pipeline._run_root(run_id) / "target_scopes"
                        / canonical_sha256({"target_id": target_id})[:20]
                    )
                    from pipeline_contracts.model_plugins.structure.data_analysis_artifact_bridge import (
                        StructureDataAnalysisArtifactRegistrar,
                    )

                    class ScopedCustodyRegistrar:
                        """Resolve this target's immutable handoff, then use the official Data_analysis bridge."""

                        def __init__(self, scope_root, target):
                            self.scope_root = scope_root
                            self.target = target
                            self.data_analysis_api = data_analysis_api
                            self.data_analysis_project_root = data_analysis_root

                        def register_with_provenance(self, artifact, report, binding):
                            record_path = next(
                                (
                                    candidate for candidate in self.scope_root.rglob("structure_artifact.json")
                                    if candidate.is_file()
                                    and json.loads(candidate.read_text(encoding="utf-8")).get("artifact_id")
                                    == artifact.get("artifact_id")
                                ),
                                None,
                            )
                            if record_path is None:
                                raise AssertionError("exact target StructureArtifact custody record was not found")
                            custody_root = record_path.parents[4]
                            bridge = StructureDataAnalysisArtifactRegistrar(
                                custody_root=custody_root,
                                data_analysis_api=data_analysis_api,
                                data_analysis_project_root=data_analysis_root,
                            )
                            details = bridge.register_with_provenance(artifact, report, binding)
                            registrations[self.target].append(details)
                            return details

                        def __call__(self, artifact, report, binding):
                            return self.register_with_provenance(artifact, report, binding)["object_ref"]

                    def resolve_inventory_evidence(ref, expected=smiles_by_target[target_id]):
                        # Inventory EvidenceRefs retain the source's declared URI (often
                        # a document filename), not a fabricated absolute filesystem path.
                        # Resolve bytes only through this Run's frozen DOCX_INGEST output.
                        self.assertIn(ref["evidence_id"], target_evidence_ids)
                        self.assertEqual(dict(ref), evidence_by_id[ref["evidence_id"]])
                        declared_source = pipeline.lifecycle.manifest(run_id)["source_document"]
                        expected_uri = declared_source.get("source_uri") or declared_source.get("file_name")
                        self.assertEqual(ref.get("source_uri"), expected_uri)
                        self.assertEqual(str(ref["source_sha256"]).lower(), source_sha)
                        source_bytes = source_docx.read_bytes()
                        actual_sha = hashlib.sha256(source_bytes).hexdigest()
                        self.assertEqual(actual_sha, source_sha)
                        return {
                            "status": "VERIFIED",
                            "evidence_id": ref["evidence_id"],
                            "source_sha256": str(ref["source_sha256"]).lower(),
                            "source_readback_sha256": actual_sha,
                            "locator": dict(ref["locator"]),
                            "identity_type": "SMILES",
                            "identity_status": "UNAMBIGUOUS",
                            "identity_value": expected,
                        }

                    result = execute_molecule_conformer_step(
                        project_id=project_id,
                        project_run_id=run_id,
                        target_id=target_id,
                        model_recipe=recipe,
                        run_root=scope_root,
                        capability_registry=TargetRegistry(target_id),
                        operation_registry=TargetRegistry(target_id),
                        evidence_resolver=resolve_inventory_evidence,
                        artifact_registrar=ScopedCustodyRegistrar(scope_root, target_id),
                    )
                    self.assertEqual(result["status"], "STRUCTURE_BUILT_FOR_REVIEW", result)
                    self.assertEqual(result["target_id"], target_id)
                    self.assertEqual(result["artifact_registration"], "REGISTERED")
                    self.assertEqual(result["independent_validation"]["status"], "PASS")
                    self.assertEqual(
                        result["independent_validation"]["validator_id"],
                        "molecule_conformer_execution.ase_exact_byte_readback",
                    )
                    self.assertEqual(result["independent_validation"]["composition"], expected_composition[target_id])
                    self.assertEqual(result["structure_sha256"], result["independent_validation"]["sha256"])
                    self.assertEqual(registrations[target_id][0]["provenance"]["target_id"], target_id)
                    self.assertEqual(registrations[target_id][0]["object_ref"], result["data_analysis_artifact_ref"])
                    artifact_id = result["data_analysis_artifact_ref"]["object_id"]
                    record = data_analysis_api.read_artifact_record(data_analysis_root, artifact_id)
                    resolved_artifact = Path(data_analysis_api.resolve_artifact_path(data_analysis_root, artifact_id))
                    self.assertEqual(record["sha256"], result["structure_sha256"])
                    self.assertEqual(_sha(resolved_artifact), result["structure_sha256"])
                    self.assertEqual(record["source_class"], "computational_output")
                    marker = "pipeline-structure-artifact-bridge/1:"
                    self.assertTrue(record["received_from"].startswith(marker))
                    bridge_scope = json.loads(record["received_from"][len(marker):])
                    self.assertEqual(bridge_scope["project_id"], project_id)
                    self.assertEqual(bridge_scope["project_run_id"], run_id)
                    self.assertEqual(bridge_scope["target_id"], target_id)
                    self.assertTrue(Path(result["generation_receipt_path"]).is_file())
                    receipt = json.loads(Path(result["generation_receipt_path"]).read_text(encoding="utf-8"))
                    self.assertEqual(receipt["project_run_id"], run_id)
                    self.assertEqual(receipt["target_id"], target_id)
                    self.assertEqual(receipt["independent_validation"]["status"], "PASS")
                    execution_results[target_id] = result

                self.assertEqual(planned_targets, selected_ids)
                self.assertEqual(set(builder_invocations), selected_set)
                self.assertEqual(builder_invocations, {target_id: 1 for target_id in selected_ids})
                self.assertEqual(set(registrations), selected_set)
                self.assertTrue(all(len(rows) == 1 for rows in registrations.values()))
                self.assertEqual(len(data_analysis_api.registrations), 2)
                self.assertNotIn(unselected_id, planned_targets)
                self.assertNotIn(unselected_id, builder_invocations)
                self.assertNotIn(unselected_id, registrations)
                output_paths = {Path(item["structure_path"]).resolve() for item in execution_results.values()}
                self.assertEqual(len(output_paths), 2, "each selected target must have an independent Builder output")
            finally:
                pipeline.close()

    def test_multi_target_dispatch_runs_only_selected_targets_and_keeps_per_target_sha_lineage(self):
        from pipeline_contracts.scientific_planning.bundle import canonical_sha256

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline, run_id, inventory, selection = self._setup_multi_run(root)
            selected_ids = selection["selection"]["selected_target_ids"]
            manifest_sha = _sha(pipeline._run_root(run_id) / "manifest.json")
            inventory_sha = inventory["inventory_sha256"]
            selection_sha = selection["selection"]["selection_sha256"]
            data_root = root / "Data_analysis"
            data_root.mkdir()

            class ReviewAdapter:
                def build_review_package(self, candidates, output_dir, *, preview_renderer):
                    path = Path(output_dir) / "review_package.json"
                    _write_json(path, {
                        "review_status": "AWAITING_USER_REVIEW",
                        "candidate_ids": [item["candidate_id"] for item in candidates],
                        "target_ids": [item["target_id"] for item in candidates],
                    })
                    return path

            invoked = []
            source_resolutions = [{
                "field_path": "scientific_goals.research_question",
                "value": "SYNTHETIC_TEST per-target source resolution",
            }]

            def fake_child(run_id_value, *, _target_id, _target_scope_batch, _defer_lifecycle, **kwargs):
                self.assertEqual(run_id_value, run_id)
                self.assertTrue(_target_scope_batch)
                self.assertTrue(_defer_lifecycle)
                self.assertEqual(kwargs.get("source_resolutions"), source_resolutions)
                invoked.append(_target_id)
                scope_key = canonical_sha256({"target_id": _target_id})[:20]
                scope_root = pipeline._run_root(run_id) / "target_scopes" / scope_key
                scope_root.mkdir(parents=True, exist_ok=True)
                planning_input = {
                    "project_run_id": run_id,
                    "project": {"project_id": pipeline.lifecycle.run_info(run_id).get("project_id"), "project_run_id": run_id, "target_id": _target_id},
                    "provenance": {
                        "manifest_sha256": manifest_sha,
                        "structure_inventory_sha256": inventory_sha,
                        "structure_selection_sha256": selection_sha,
                    },
                    "evidence_refs": [],
                }
                planning_path = _write_json(scope_root / "manifest_planning_input.json", planning_input)
                recipe_path = _write_json(scope_root / "model_recipe.json", {
                    "recipe_id": f"recipe-{_target_id}", "target_id": _target_id,
                })
                builder_path = _write_json(scope_root / "structure_generation_result.json", {
                    "target_id": _target_id, "validated": True,
                })
                candidate_id = f"candidate-{_target_id}"
                candidate_artifact = {
                    "candidate_id": candidate_id,
                    "target_id": _target_id,
                    "artifact_id": f"artifact-{_target_id}",
                    "structure_sha256": "b" * 64,
                    "object_ref": {"object_type": "DataAnalysisArtifact", "object_id": f"artifact-{_target_id}", "schema_version": "1.0.0", "sha256": "b" * 64},
                    "artifact_ref": {"artifact_id": f"artifact-{_target_id}", "sha256": "b" * 64, "verified": True},
                }
                custody_body = {
                    "schema_version": "project_target_structure_custody/1.0.0",
                    "project_id": pipeline.lifecycle.run_info(run_id).get("project_id"),
                    "project_run_id": run_id,
                    "target_id": _target_id,
                    "manifest_sha256": manifest_sha,
                    "structure_inventory_sha256": inventory_sha,
                    "structure_selection_sha256": selection_sha,
                    "target_identity_sha256": "c" * 64,
                    "planning_input_path": str(scope_root / "manifest_planning_input.json"),
                    "planning_input_sha256": canonical_sha256(planning_input),
                    "planning_input_file_sha256": _sha(scope_root / "manifest_planning_input.json"),
                    "planning_bundle_id": f"bundle-{_target_id}",
                    "planning_bundle_sha256": "a" * 64,
                    "model_recipe_id": f"recipe-{_target_id}",
                    "model_recipe_sha256": _sha(recipe_path),
                    "structure_generation_result_path": str(builder_path),
                    "structure_generation_result_sha256": _sha(builder_path),
                    "artifacts": [candidate_artifact],
                }
                custody_record = {**custody_body, "custody_sha256": canonical_sha256(custody_body)}
                custody_path = _write_json(scope_root / "structure_artifact_custody.json", custody_record)
                meta = {
                    "target_id": _target_id,
                    "manifest_sha256": manifest_sha,
                    "structure_inventory_sha256": inventory_sha,
                    "structure_selection_sha256": selection_sha,
                    "model_recipe_id": f"recipe-{_target_id}",
                    "model_recipe_sha256": _sha(recipe_path),
                    "model_recipe_path": str(recipe_path),
                    "planning_bundle_id": f"bundle-{_target_id}",
                    "planning_bundle_sha256": "a" * 64,
                    "manifest_planning_input_path": str(planning_path),
                    "manifest_planning_input_sha256": canonical_sha256(planning_input),
                    "manifest_planning_input_file_sha256": _sha(planning_path),
                    "model_type": "MOLECULE",
                    "structure_generation_result_path": str(builder_path),
                    "structure_artifact_custody_path": str(custody_path),
                    "structure_artifact_custody_sha256": _sha(custody_path),
                }
                return {
                    "status": "TARGET_SCOPE_READY",
                    "target_id": _target_id,
                    "target_execution": {
                        "metadata": meta,
                        "candidate_results": [{
                            "candidate_id": candidate_id,
                            "target_id": _target_id,
                            "model_type": "MOLECULE",
                            "artifact_id": f"artifact-{_target_id}",
                            "structure_sha256": "b" * 64,
                            "object_ref": candidate_artifact["object_ref"],
                            "artifact_ref": candidate_artifact["artifact_ref"],
                        }],
                        "review_candidates": [{
                            "candidate_id": candidate_id,
                            "target_id": _target_id,
                            "structure_path": str(builder_path),
                        }],
                        "registrations": {candidate_id: {"artifact_id": f"artifact-{_target_id}"}},
                    },
                }

            try:
                with patch.object(pipeline, "_generate_models_from_manifest_planning", side_effect=fake_child), patch.object(
                    pipeline, "_project_adapter_for_run", return_value=ReviewAdapter(),
                ):
                    result = pipeline._run_selected_target_model_scopes(
                        run_id, model_config=None, data_analysis_api=None, preview_renderer=lambda *args: None,
                        calculator_bindings=None, project_profile=None, project_profile_path=None,
                        data_analysis_project_root=data_root, request_mode=None, workflow_plan_adapter=None,
                        information_gap_loop=None, context_store=None, semantic_transport=None,
                        source_resolutions=source_resolutions,
                    )
                self.assertEqual(result["status"], "AWAITING_APPROVAL")
                self.assertEqual(invoked, selected_ids)
                selected_set = set(selected_ids)
                unselected_target_ids = {
                    item["target_id"] for item in inventory["inventory"]["targets"]
                    if item["target_id"] not in selected_set
                }
                self.assertEqual(len(unselected_target_ids), 1)
                self.assertTrue(unselected_target_ids.isdisjoint(invoked))
                self.assertEqual(result["target_ids"], selected_ids)
                target_ids = {item["target_id"] for item in result["pipeline_result"]["candidate_results"]}
                self.assertEqual(target_ids, set(selected_ids))
                self.assertEqual(
                    pipeline.lifecycle.stage(run_id, "MODEL_APPROVAL")["status"], "AWAITING_APPROVAL",
                )
                stored = json.loads(Path(result["pipeline_result_path"]).read_text(encoding="utf-8"))
                self.assertEqual(stored["structure_inventory_sha256"], inventory_sha)
                self.assertEqual(stored["structure_selection_sha256"], selection_sha)
                self.assertEqual(set(stored["target_recipes"]), set(selected_ids))
            finally:
                pipeline.close()

    def test_multi_target_dispatch_rejects_cross_target_and_mutated_parent_sha_bindings(self):
        from pipeline_contracts.scientific_planning.bundle import canonical_sha256

        tamper_modes = ("planning_target_id", "manifest_sha256", "selection_sha256", "candidate_target_id")
        for tamper_mode in tamper_modes:
            with self.subTest(tamper_mode=tamper_mode), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                pipeline, run_id, inventory, selection = self._setup_multi_run(root)
                selected_ids = selection["selection"]["selected_target_ids"]
                manifest_sha = _sha(pipeline._run_root(run_id) / "manifest.json")
                inventory_sha = inventory["inventory_sha256"]
                selection_sha = selection["selection"]["selection_sha256"]
                data_root = root / "Data_analysis"
                data_root.mkdir()

                class ReviewAdapter:
                    def build_review_package(self, candidates, output_dir, *, preview_renderer):
                        path = Path(output_dir) / "review_package.json"
                        _write_json(path, {"review_status": "AWAITING_USER_REVIEW"})
                        return path

                def fake_child(run_id_value, *, _target_id, **kwargs):
                    scope_root = pipeline._run_root(run_id) / "target_scopes" / canonical_sha256({"target_id": _target_id})[:20]
                    scope_root.mkdir(parents=True, exist_ok=True)
                    bad_target = selected_ids[1] if tamper_mode in {"planning_target_id", "candidate_target_id"} and _target_id == selected_ids[0] else _target_id
                    planning_input = {
                        "project_run_id": run_id,
                        "project": {"project_id": "synthetic-project", "target_id": bad_target},
                        "provenance": {
                            "manifest_sha256": "f" * 64 if tamper_mode == "manifest_sha256" else manifest_sha,
                            "structure_inventory_sha256": inventory_sha,
                            "structure_selection_sha256": "e" * 64 if tamper_mode == "selection_sha256" else selection_sha,
                        },
                        "evidence_refs": [],
                    }
                    planning_path = _write_json(scope_root / "manifest_planning_input.json", planning_input)
                    recipe_path = _write_json(scope_root / "model_recipe.json", {"recipe_id": f"recipe-{_target_id}"})
                    builder_path = _write_json(scope_root / "structure_generation_result.json", {"target_id": _target_id})
                    candidate_target = bad_target if tamper_mode == "candidate_target_id" else _target_id
                    candidate_id = f"candidate-{_target_id}"
                    custody_artifact = {
                        "candidate_id": candidate_id,
                        "target_id": _target_id,
                        "artifact_id": f"artifact-{_target_id}",
                        "structure_sha256": "b" * 64,
                        "object_ref": {"artifact_id": f"artifact-{_target_id}", "sha256": "b" * 64},
                        "artifact_ref": {"artifact_id": f"artifact-{_target_id}", "sha256": "b" * 64},
                    }
                    custody_body = {
                        "schema_version": "project_target_structure_custody/1.0.0",
                        "project_id": "synthetic-project",
                        "project_run_id": run_id,
                        "target_id": _target_id,
                        "manifest_sha256": manifest_sha,
                        "structure_inventory_sha256": inventory_sha,
                        "structure_selection_sha256": selection_sha,
                        "target_identity_sha256": "c" * 64,
                        "planning_input_path": str(planning_path),
                        "planning_input_sha256": canonical_sha256(planning_input),
                        "planning_input_file_sha256": _sha(planning_path),
                        "planning_bundle_id": "bundle",
                        "planning_bundle_sha256": "a" * 64,
                        "model_recipe_id": f"recipe-{_target_id}",
                        "model_recipe_sha256": _sha(recipe_path),
                        "structure_generation_result_path": str(builder_path),
                        "structure_generation_result_sha256": _sha(builder_path),
                        "artifacts": [custody_artifact],
                    }
                    custody_path = _write_json(
                        scope_root / "structure_artifact_custody.json",
                        {**custody_body, "custody_sha256": canonical_sha256(custody_body)},
                    )
                    meta = {
                        "target_id": _target_id,
                        "manifest_sha256": manifest_sha,
                        "structure_inventory_sha256": inventory_sha,
                        "structure_selection_sha256": selection_sha,
                        "model_recipe_id": f"recipe-{_target_id}",
                        "model_recipe_sha256": _sha(recipe_path),
                        "model_recipe_path": str(recipe_path),
                        "planning_bundle_id": "bundle",
                        "planning_bundle_sha256": "a" * 64,
                        "manifest_planning_input_path": str(planning_path),
                        "manifest_planning_input_sha256": canonical_sha256(planning_input),
                        "manifest_planning_input_file_sha256": _sha(planning_path),
                        "structure_artifact_custody_path": str(custody_path),
                        "structure_artifact_custody_sha256": _sha(custody_path),
                        "model_type": "MOLECULE",
                        "structure_generation_result_path": str(builder_path),
                    }
                    return {
                        "status": "TARGET_SCOPE_READY",
                        "target_execution": {
                            "metadata": meta,
                            "candidate_results": [{
                                "candidate_id": candidate_id,
                                "target_id": candidate_target,
                                "artifact_id": f"artifact-{_target_id}",
                                "structure_sha256": "b" * 64,
                                "object_ref": custody_artifact["object_ref"],
                                "artifact_ref": custody_artifact["artifact_ref"],
                            }],
                            "review_candidates": [{"candidate_id": f"candidate-{_target_id}", "target_id": _target_id}],
                            "registrations": {},
                        },
                    }

                try:
                    with patch.object(pipeline, "_generate_models_from_manifest_planning", side_effect=fake_child), patch.object(
                        pipeline, "_project_adapter_for_run", return_value=ReviewAdapter(),
                    ):
                        with self.assertRaisesRegex(ValueError, "target_id|Manifest/Inventory/Selection|SHA"):
                            pipeline._run_selected_target_model_scopes(
                                run_id, model_config=None, data_analysis_api=None, preview_renderer=lambda *args: None,
                                calculator_bindings=None, project_profile=None, project_profile_path=None,
                                data_analysis_project_root=data_root, request_mode=None, workflow_plan_adapter=None,
                                information_gap_loop=None, context_store=None, semantic_transport=None,
                            )
                finally:
                    pipeline.close()


class TargetScopedPlannerRecordTests(unittest.TestCase):
    def test_model_recipe_planner_uses_only_selected_target_records_and_global_goals(self):
        from pipeline_contracts.scientific_planning.model_recipe_planner import _all_records

        target_a = "target-a"
        target_b = "target-b"
        planning_input = {
            "project": {"target_id": target_a},
            "target_scope": {
                "target_id": target_a,
                "source_paths": ["systems[0]"],
                "source_evidence_ids": ["evidence-a"],
                "evidence_owners": {
                    "evidence-a": [target_a],
                    "evidence-b": [target_b],
                },
            },
            "scientific_goals": [{
                "source_manifest_path": "claims[0]",
                "field_path": "research_question",
                "value": "Which source-backed target should be evaluated?",
                "evidence_ids": ["project-goal-evidence"],
                "claim_status": "confirmed",
            }],
            "systems": [
                {
                    "source_manifest_path": "systems[0]",
                    "record_kind": "system_summary",
                    "raw_value": {"model_type": "MOLECULE", "smiles": "[H][H]"},
                    "evidence_ids": ["evidence-a"],
                },
                {
                    "source_manifest_path": "systems[1]",
                    "record_kind": "system_summary",
                    "raw_value": {"model_type": "MOLECULE", "smiles": "C=C=O"},
                    "evidence_ids": ["evidence-b"],
                },
            ],
            "model_requirements": [
                {
                    "source_manifest_path": "claims[1]",
                    "field_path": "charge",
                    "value": 0,
                    "evidence_ids": ["evidence-a"],
                    "claim_status": "confirmed",
                },
                {
                    "source_manifest_path": "claims[2]",
                    "field_path": "multiplicity",
                    "value": 1,
                    "evidence_ids": ["evidence-b"],
                    "claim_status": "confirmed",
                },
            ],
        }
        records = _all_records(planning_input, target_id=target_a)
        selected_sources = {
            str(item.get("source_manifest_path"))
            for _, item in records if item.get("source_manifest_path")
        }
        self.assertIn("systems[0]", selected_sources)
        self.assertNotIn("systems[1]", selected_sources)
        self.assertIn("claims[1]", selected_sources)
        self.assertNotIn("claims[2]", selected_sources)
        self.assertIn("claims[0]", selected_sources)
        with self.assertRaisesRegex(ValueError, "target_id"):
            _all_records(planning_input, target_id=target_b)
 
    def test_source_backed_decision_dossier_is_idempotent_and_approve_decision_can_sign(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline, run_id, docx = ProjectPipelineManifestModelFlowTests()._make_run(root)
            evidence_a = {
                "evidence_id": "SYNTHETIC_TEST-ase-vibrations-source-a",
                "source_type": "document",
                "source_uri": str(docx),
                "source_sha256": _sha(docx),
                "locator": {"kind": "paragraph", "value": "1"},
            }
            evidence_b = {
                "evidence_id": "SYNTHETIC_TEST-ase-vibrations-source-b",
                "source_type": "document",
                "source_uri": str(docx),
                "source_sha256": _sha(docx),
                "locator": {"kind": "paragraph", "value": "2"},
            }
            planning_input = {"evidence_refs": [evidence_a, evidence_b]}
            proposals = [{
                "decision_id": "ase_vibrations_cp2k",
                "issue_id": "ase_vibrations_cp2k",
                "subject": "method.ase_vibrations_cp2k",
                "question": "Should ASE vibrational analysis be run through the cited CP2K method?",
                "source_evidence_refs": [evidence_a, evidence_b],
                "options": [
                    {
                        "option_id": "enable",
                        "label": "Enable ASE vibrational analysis",
                        "value": True,
                        "supporting_evidence_ids": [evidence_a["evidence_id"]],
                        "supporting_evidence_refs": [evidence_a],
                    },
                    {
                        "option_id": "defer",
                        "label": "Defer ASE vibrational analysis",
                        "value": False,
                        "challenging_evidence_ids": [evidence_b["evidence_id"]],
                        "challenging_evidence_refs": [evidence_b],
                    },
                ],
            }]
            try:
                manifest_sha = _sha(pipeline._run_root(run_id) / "manifest.json")
                first = pipeline._persist_manifest_decision_dossier(
                    run_id, planning_input, proposals,
                    manifest_sha256=manifest_sha, origin="SYNTHETIC_TEST",
                )
                second = pipeline._persist_manifest_decision_dossier(
                    run_id, planning_input, proposals,
                    manifest_sha256=manifest_sha, origin="SYNTHETIC_TEST",
                )
                self.assertEqual(first["dossier_id"], second["dossier_id"])
                self.assertEqual(first["dossier_sha256"], second["dossier_sha256"])
                dossier = pipeline.scientific_decisions(run_id)
                decision = next(item for item in dossier["decisions"] if item["decision_id"] == "ase_vibrations_cp2k")
                self.assertEqual(decision["status"], "PROPOSED")
                self.assertEqual(decision["approval_status"], "PENDING")
                self.assertEqual(
                    {item["option_id"] for item in decision["options"]},
                    {"enable", "defer"},
                )
                approved = pipeline.approve_scientific_decision(
                    run_id,
                    decision_id="ase_vibrations_cp2k",
                    option_id="enable",
                    approved_by="SYNTHETIC_TEST reviewer",
                    rationale="SYNTHETIC_TEST explicit owner approval with source-backed options.",
                )
                self.assertEqual(approved["decision_status"], "APPROVED")
                self.assertEqual(approved["approved_decision"]["value"], True)
                self.assertEqual(approved["decision_record"]["status"], "APPROVED")
                self.assertTrue(approved["new_project_run_id"])
                self.assertEqual(approved["parent_project_run_id"], run_id)
            finally:
                pipeline.close()


class ProjectPlanMultiTargetDispatchTests(unittest.TestCase):
    def test_manifest_adapter_field_claim_projects_only_confirmed_source_backed_research_question(self):
        from pipeline_contracts.scientific_planning.manifest_adapter import (
            adapt_manifest_for_scientific_planning,
        )
        from pipeline_contracts.scientific_planning.planning_orchestrator import (
            _confirmed_manifest_research_questions,
        )

        manifest = {
            "schema_version": "1.0.0",
            "project": {"project_id": "SYNTHETIC_TEST"},
            "source_document": {
                "file_name": "SYNTHETIC_TEST.docx",
                "sha256": DOCX_SHA,
            },
            "evidence": [{
                "evidence_id": "SYNTHETIC_TEST-research-question-evidence",
                "source": {"paragraph": 7},
                "block_kind": "paragraph",
            }],
            "claims": [{
                "claim_id": "SYNTHETIC_TEST-research-question-claim",
                "field": "research_question",
                "value": "SYNTHETIC_TEST Which source-backed question should be answered?",
                "status": "confirmed",
                "evidence_ids": ["SYNTHETIC_TEST-research-question-evidence"],
            }],
        }
        planning_input = adapt_manifest_for_scientific_planning(
            manifest,
            project_id="SYNTHETIC_TEST",
            project_run_id="SYNTHETIC_TEST-run",
            manifest_sha256="a" * 64,
        )
        self.assertEqual(
            _confirmed_manifest_research_questions(planning_input),
            ["SYNTHETIC_TEST Which source-backed question should be answered?"],
        )

        unconfirmed = json.loads(json.dumps(planning_input))
        unconfirmed["scientific_goals"][0]["claim_status"] = "requires_confirmation"
        unconfirmed["scientific_goals"][0]["raw_claim"]["status"] = "requires_confirmation"
        self.assertEqual(_confirmed_manifest_research_questions(unconfirmed), [])

        missing_evidence = json.loads(json.dumps(planning_input))
        missing_evidence["scientific_goals"][0]["evidence_ids"] = [
            "SYNTHETIC_TEST-not-present"
        ]
        missing_evidence["scientific_goals"][0]["raw_claim"]["evidence_ids"] = [
            "SYNTHETIC_TEST-not-present"
        ]
        self.assertEqual(_confirmed_manifest_research_questions(missing_evidence), [])

        altered_locator = json.loads(json.dumps(planning_input))
        altered_locator["scientific_goals"][0]["docx_locators"][0]["locator"] = {
            "kind": "paragraph", "value": "999",
        }
        self.assertEqual(_confirmed_manifest_research_questions(altered_locator), [])

        wrong_field = json.loads(json.dumps(planning_input))
        wrong_field["scientific_goals"][0]["source_field"] = "research_goal"
        wrong_field["scientific_goals"][0]["raw_claim"]["field"] = "research_goal"
        self.assertEqual(_confirmed_manifest_research_questions(wrong_field), [])

    def test_start_resolved_revision_reuses_exact_frozen_manifest_evidence_refs(self):
        from copy import deepcopy
        from pipeline_contracts.scientific_planning.manifest_adapter import (
            adapt_manifest_for_scientific_planning,
        )

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline = ProjectPipeline(root / "workflow.sqlite", root / "runs")
            docx = root / "SYNTHETIC_TEST-source-resolution.docx"
            docx.write_bytes(DOCX_BYTES)
            evidence_id = "SYNTHETIC_TEST-research-question-evidence"
            manifest = {
                "schema_version": "1.0.0",
                "project": {"project_id": "synthetic-project", "source_format": "docx"},
                "source_document": {
                    "file_name": docx.name,
                    "size_bytes": docx.stat().st_size,
                    "sha256": _sha(docx),
                    "parser": "SYNTHETIC_TEST",
                },
                "evidence": [{
                    "evidence_id": evidence_id,
                    "source": {"paragraph": 12},
                    "block_kind": "paragraph",
                }],
                "diagnostics": [],
                "unresolved_definitions": [],
            }
            run_id = pipeline.lifecycle.create("synthetic-project", manifest)
            run_root = pipeline._run_root(run_id)
            run_root.mkdir(parents=True, exist_ok=True)
            manifest_path = _write_json(run_root / "manifest.json", manifest)
            pipeline.lifecycle.transition(
                run_id, "DOCX_INGEST", "COMPLETED",
                outputs={"source_docx": str(docx), "source_sha256": _sha(docx)},
            )
            pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED")
            pipeline.lifecycle.transition(
                run_id, "EVIDENCE_REVIEW", "COMPLETED",
                outputs={"reviewed": True, "reviewed_source_sha256": _sha(docx)},
            )
            planning_input = adapt_manifest_for_scientific_planning(
                manifest,
                project_id="synthetic-project",
                project_run_id=run_id,
                manifest_sha256=_sha(manifest_path),
            )
            evidence_ref = planning_input["evidence_refs"][0]
            issue = {
                "issue_id": "SYNTHETIC_TEST-research-question-issue",
                "affected_fields": ["scientific_goals.research_question"],
                "source_resolution": {
                    "resolved_value": "SYNTHETIC_TEST source-backed research question",
                    "evidence_locations": [{
                        "evidence_id": evidence_id,
                        "source_sha256": _sha(docx),
                        "locator": dict(evidence_ref["locator"]),
                    }],
                },
            }
            dossier = {
                "dossier_id": "SYNTHETIC_TEST-source-resolution-dossier",
                "dossier_sha256": "a" * 64,
                "created_at": "2026-12-04T00:00:00Z",
            }
            captured = {}

            def fake_plan_scientific(child_run_id, *, source_resolutions, **kwargs):
                captured["child_run_id"] = child_run_id
                captured["source_resolutions"] = deepcopy(source_resolutions)
                return {"status": "READY", "planning_mode": "manifest_target_scoped"}

            try:
                with patch.object(pipeline, "plan_scientific", side_effect=fake_plan_scientific):
                    result = pipeline._create_source_resolution_revision(
                        run_id, [issue], dossier,
                    )
                self.assertEqual(result["status"], "RECOMPILED")
                exact_ref = captured["source_resolutions"][0]["source_evidence_refs"][0]
                self.assertEqual(exact_ref, evidence_ref)
                self.assertEqual(captured["child_run_id"], result["new_project_run_id"])
                child_docx = Path(
                    pipeline.lifecycle.stage(result["new_project_run_id"], "DOCX_INGEST")["outputs"]["source_docx"]
                )
                self.assertEqual(_sha(child_docx), _sha(docx))

                run_dirs_before = {path.name for path in (root / "runs").iterdir() if path.is_dir()}
                tampered = deepcopy(issue)
                tampered["source_resolution"]["evidence_locations"][0]["source_sha256"] = "0" * 64
                with self.assertRaisesRegex(ValueError, "source-resolution EvidenceRef"):
                    pipeline._create_source_resolution_revision(run_id, [tampered], dossier)
                run_dirs_after = {path.name for path in (root / "runs").iterdir() if path.is_dir()}
                self.assertEqual(run_dirs_after, run_dirs_before)
            finally:
                pipeline.close()

    def test_project_plan_dispatches_selected_targets_to_independent_planning_inputs(self):
        from pipeline_contracts.scientific_planning.bundle import canonical_sha256
        from pipeline_contracts.scientific_planning import planning_orchestrator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pipeline, run_id, _ = ProjectPipelineManifestModelFlowTests()._make_run(root)
            inventory, selection = _confirm_synthetic_multi_target_selection(pipeline, run_id)
            selected_ids = selection["selection"]["selected_target_ids"]
            manifest_sha = _sha(pipeline._run_root(run_id) / "manifest.json")
            inventory_sha = inventory["inventory_sha256"]
            selection_sha = selection["selection"]["selection_sha256"]
            invoked = []
            source_resolutions = [{
                "issue_id": "SYNTHETIC_TEST-resolve-research-question",
                "field_path": "scientific_goals.research_question",
                "value": "SYNTHETIC_TEST evidence-backed research question",
                "source_evidence_refs": [],
            }]

            def fake_prepare(pipeline_value, run_id_value, *, target_id, **kwargs):
                self.assertIs(pipeline_value, pipeline)
                self.assertEqual(run_id_value, run_id)
                self.assertEqual(kwargs.get("source_resolutions"), source_resolutions)
                invoked.append(target_id)
                scope_root = pipeline._run_root(run_id) / "target_scopes" / canonical_sha256({"target_id": target_id})[:20]
                scope_root.mkdir(parents=True, exist_ok=True)
                planning_input = {
                    "project_run_id": run_id,
                    "project": {
                        "project_id": pipeline.lifecycle.run_info(run_id).get("project_id"),
                        "target_id": target_id,
                    },
                    "provenance": {
                        "manifest_sha256": manifest_sha,
                        "structure_inventory_sha256": inventory_sha,
                        "structure_selection_sha256": selection_sha,
                    },
                }
                path = _write_json(scope_root / "manifest_planning_input.json", planning_input)
                return {
                    "status": "READY",
                    "planning_input_path": str(path),
                    "planning_input_sha256": canonical_sha256(planning_input),
                    "planning_input_file_sha256": _sha(path),
                    "planning": {
                        "bundle_id": f"bundle-{target_id}",
                        "bundle_sha256": "a" * 64,
                    },
                    "model_recipe_sha256": "b" * 64,
                    "information_gap": {"status": "NO_GAPS", "session_id": f"session-{target_id}"},
                    "information_gap_policy": {"status": "READY"},
                    "decision_proposals": [],
                    "diagnostics": [],
                }

            try:
                with patch.object(
                    planning_orchestrator, "prepare_manifest_model_planning", side_effect=fake_prepare,
                ):
                    result = pipeline.plan_scientific(
                        run_id, source_resolutions=source_resolutions,
                    )
                self.assertEqual(result["status"], "READY")
                self.assertEqual(result["planning_mode"], "manifest_target_scoped")
                self.assertEqual(result["target_ids"], selected_ids)
                self.assertEqual(invoked, selected_ids)
                self.assertFalse(result["builder_invoked"])
                self.assertFalse(result["workflow_created"])
                self.assertFalse(result["calculation_plan_created"])
                self.assertEqual(set(result["target_results"]), set(selected_ids))
                self.assertEqual(
                    {item["information_gap"]["session_id"] for item in result["target_results"].values()},
                    {f"session-{target_id}" for target_id in selected_ids},
                )
            finally:
                pipeline.close()


def test_start_resolved_research_question_requires_exact_frozen_source_evidenceref():
    from pipeline_contracts.scientific_planning.planning_orchestrator import (
        _confirmed_source_resolution_research_questions,
    )

    evidence = {
        "evidence_id": "SYNTHETIC_TEST-source-resolution-evidence",
        "source_type": "docx",
        "source_sha256": "c" * 64,
        "locator": {"kind": "section", "value": "Research Plan / 1"},
    }
    accepted = {
        "field_path": "scientific_goals.research_question",
        "value": "SYNTHETIC_TEST exact question",
        "source_evidence_refs": [dict(evidence)],
    }
    assert _confirmed_source_resolution_research_questions([accepted], [evidence]) == [
        "SYNTHETIC_TEST exact question"
    ]

    stale_locator = {
        **accepted,
        "source_evidence_refs": [{
            **evidence, "locator": {"kind": "section", "value": "different locator"},
        }],
    }
    stale_sha = {
        **accepted,
        "source_evidence_refs": [{**evidence, "source_sha256": "d" * 64}],
    }
    unpinned_source = [{**evidence, "source_sha256": "not-a-sha256"}]
    wrong_field = {**accepted, "field_path": "scientific_goals.objective"}
    assert _confirmed_source_resolution_research_questions([stale_locator], [evidence]) == []
    assert _confirmed_source_resolution_research_questions([stale_sha], [evidence]) == []
    assert _confirmed_source_resolution_research_questions([accepted], unpinned_source) == []
    assert _confirmed_source_resolution_research_questions([wrong_field], [evidence]) == []


class MoleculeGenerateModelsIndependentValidationTests(unittest.TestCase):
    def test_h2_and_h2cco_generate_models_complete_independent_model_validate_receipt_chain(self):
        from rdkit import Chem

        for target_id, smiles in (("SYNTHETIC_TEST-H2", "[H][H]"),
                                  ("SYNTHETIC_TEST-H2CCO", "C=C=O")):
            with self.subTest(target_id=target_id), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                pipeline, run_id, _ = ProjectPipelineManifestModelFlowTests()._make_run(root)
                try:
                    evidence_id = f"{target_id}-source-evidence"
                    manifest = pipeline.lifecycle.manifest(run_id)
                    manifest["evidence"] = [{
                        "evidence_id": evidence_id,
                        "source": {"paragraph": 1},
                        "block_kind": "paragraph",
                    }]
                    molecule = Chem.AddHs(Chem.MolFromSmiles(smiles))
                    composition = {}
                    for atom in molecule.GetAtoms():
                        composition[atom.GetSymbol()] = composition.get(atom.GetSymbol(), 0) + 1
                    manifest["model_targets"] = [{
                        "target_id": target_id,
                        "name": target_id,
                        "role": "model_target",
                        "model_type": "MOLECULE",
                        "composition": composition,
                        "atom_count": molecule.GetNumAtoms(),
                        "smiles": smiles,
                        "random_seed": 314159,
                        "evidence_ids": [evidence_id],
                    }]
                    pipeline.lifecycle.update_manifest(run_id, manifest)
                    run_root = pipeline._run_root(run_id)
                    _write_json(run_root / "manifest.json", manifest)
                    fake_routes = {
                        "molecule/conformer": {
                            "status": "SUPPORTED",
                            "provider": "SYNTHETIC_TEST inventory route",
                            "entrypoint": "synthetic_test_builder",
                        },
                    }
                    with patch("pipeline_contracts.model_plugins.structure.plugin_routes",
                               return_value=fake_routes):
                        inventory_result = pipeline.build_structure_inventory(run_id)
                        inventory = inventory_result["inventory"]
                        self.assertEqual(inventory["target_count"], 1)
                        self.assertEqual(inventory["targets"][0]["status"], "READY")
                        selected_target_id = inventory["targets"][0]["target_id"]
                        selection = pipeline.select_structure_targets(
                            run_id, mode="ALL", selected_by="SYNTHETIC_TEST reviewer",
                            rationale="SYNTHETIC_TEST selects the single source-backed molecule target.",
                            expected_inventory_sha256=inventory_result["inventory_sha256"],
                        )
                        pipeline.validate_structure_selection(run_id)
                    self.assertEqual(selection["selection"]["selected_target_ids"], [selected_target_id])

                    step_id = "build-" + target_id.lower().replace("_", "-")
                    candidate_id = step_id + "-candidate-001"
                    atom_ids = [
                        f"{candidate_id}:atom:{index + 1:06d}"
                        for index in range(molecule.GetNumAtoms())
                    ]
                    topology_bonds = [{
                        "atom1": atom_ids[bond.GetBeginAtomIdx()],
                        "atom2": atom_ids[bond.GetEndAtomIdx()],
                        "bond_order": float(bond.GetBondTypeAsDouble()),
                        "kind": "internal",
                    } for bond in molecule.GetBonds()]
                    recipe = {
                        "schema_version": "1.0.0",
                        "recipe_id": "recipe-" + target_id,
                        "project_id": "synthetic-project",
                        "project_run_id": run_id,
                        "target_id": selected_target_id,
                        "status": "READY_FOR_REVIEW",
                        "model_type": "MOLECULE",
                        "plugin_id": "rdkit_conformer",
                        "plugin_version": "1.0.0",
                        "target_definition": {
                            "scientific_role": "source-backed idealized molecular starting conformer for review",
                            "model_origin": "GENERATED",
                        },
                        "composition": composition,
                        "topology": {"bonds": topology_bonds},
                        "electronic_state": {
                            "charge": 0, "multiplicity": None, "spin_label": None,
                            "source_evidence_refs": [],
                        },
                        "construction_steps": [{
                            "step_id": step_id,
                            "operation_id": "build_molecule_conformer_from_smiles",
                            "inputs": ["source-backed molecular identity"],
                            "parameters": {
                                "smiles": smiles, "random_seed": 314159, "optimize": False,
                            },
                            "parameter_sources": [{
                                "parameter_path": "smiles",
                                "source_kind": "SOURCE_EVIDENCE",
                                "evidence_id": evidence_id,
                                "source_sha256": DOCX_SHA,
                            }],
                            "expected_artifacts": [
                                "candidate_structure", "builder_provenance", "readback_validation",
                            ],
                        }],
                        "constraints": [],
                        "validation_contract": {
                            "execution_status": "NOT_EXECUTED",
                            "geometry_status": "NOT_GENERATED",
                            "data_classification": "SYNTHETIC",
                            "required_capabilities": [],
                            "min_interatomic_distance_angstrom": 0.69,
                        },
                        "source_evidence_refs": [{
                            "evidence_id": evidence_id,
                            "source_type": "docx",
                            "source_sha256": DOCX_SHA,
                            "locator": {"kind": "paragraph", "value": "1"},
                        }],
                        "decision_records": [],
                        "evidence_gaps": [],
                        "provenance": {
                            "generated_by": {
                                "component_id": "synthetic-project-model-flow-test",
                                "version": "1.0.0",
                            },
                            "transform_sha256": "e" * 64,
                        },
                    }
                    recipe_sha = hashlib.sha256(json.dumps(
                        recipe, sort_keys=True, separators=(",", ":"),
                        ensure_ascii=False, allow_nan=False,
                    ).encode("utf-8")).hexdigest()
                    recipe_path = run_root / "planning" / (target_id + "-model_recipe.json")
                    _write_json(recipe_path, recipe)
                    manifest_sha = _sha(run_root / "manifest.json")
                    planning_input = _planning_input("synthetic-project", run_id, manifest_sha)
                    planning_input["project"]["target_id"] = selected_target_id
                    planning = {
                        "status": "READY",
                        "bundle_id": "SYNTHETIC_TEST-" + target_id,
                        "bundle_sha256": "f" * 64,
                        "files": {"model_recipe.json": str(recipe_path)},
                    }
                    planning_flow = {
                        "status": "READY",
                        "planning": planning,
                        "model_recipe": recipe,
                        "model_recipe_sha256": recipe_sha,
                        "planning_input": planning_input,
                        "model_recipe_planner_result": {
                            "status": "READY", "model_recipe": recipe,
                            "model_recipe_sha256": recipe_sha,
                        },
                        "model_recipe_planner_status": "READY",
                        "diagnostics": [],
                    }

                    data_analysis_root = root / "Data_analysis_project"
                    api = _FakeDataAnalysis(data_analysis_root)

                    def preview_renderer(candidate, path):
                        preview_path = Path(path)
                        preview_path.parent.mkdir(parents=True, exist_ok=True)
                        preview_path.write_bytes(
                            ("SYNTHETIC_TEST preview " + str(candidate.get("candidate_id"))).encode("utf-8")
                        )
                        return {"status": "PASS", "path": str(preview_path)}

                    with patch.object(
                        planning_orchestrator, "prepare_manifest_model_planning",
                        return_value=planning_flow,
                    ):
                        result = pipeline.generate_models(
                            run_id, None, data_analysis_api=api,
                            preview_renderer=preview_renderer,
                            data_analysis_project_root=data_analysis_root,
                        )

                    self.assertEqual(result["status"], "AWAITING_APPROVAL", result)
                    self.assertEqual(pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["status"], "COMPLETED")
                    self.assertEqual(pipeline.lifecycle.stage(run_id, "MODEL_VALIDATE")["status"], "COMPLETED")
                    candidate = result["pipeline_result"]["candidate_results"][0]
                    self.assertEqual(candidate["candidate_id"], candidate_id)
                    self.assertEqual(candidate["candidate_sha256"], candidate["candidate_definition_sha256"])
                    self.assertEqual(len(candidate["candidate_definition_sha256"]), 64)
                    self.assertEqual(candidate["builder_request_id"], candidate["builder_request"]["request_id"])
                    self.assertEqual(len(candidate["builder_request_id"]), 64)
                    reports = candidate["independent_validation_reports"]
                    self.assertEqual(
                        {report["validator_id"] for report in reports},
                        {"validate_candidate_geometry", "validate_candidate_topology"},
                    )
                    self.assertTrue(all(report["status"] == "PASS" for report in reports))
                    self.assertEqual(
                        candidate["independent_validation_receipt"]["status"], "PASS",
                    )
                    self.assertEqual(
                        candidate["independent_validation_receipt"]["candidate_definition_sha256"],
                        candidate["candidate_definition_sha256"],
                    )
                    self.assertEqual(
                        candidate["independent_validation_receipt"]["builder_request_id"],
                        candidate["builder_request_id"],
                    )
                    artifact_provenance = candidate["artifact_provenance"]
                    self.assertEqual(artifact_provenance["status"], "PASS")
                    self.assertEqual(
                        artifact_provenance["artifact"]["artifact_id"], candidate["artifact_id"],
                    )
                    self.assertEqual(
                        artifact_provenance["artifact"]["structure_sha256"], candidate["structure_sha256"],
                    )
                    self.assertEqual(
                        artifact_provenance["candidate_definition_sha256"],
                        candidate["candidate_definition_sha256"],
                    )
                    self.assertEqual(
                        artifact_provenance["builder_request_id"], candidate["builder_request_id"],
                    )
                    provenance_path = Path(candidate["artifact_provenance_path"])
                    self.assertTrue(provenance_path.is_file())
                    self.assertEqual(_sha(provenance_path), candidate["artifact_provenance_file_sha256"])
                    persisted_artifact_provenance = json.loads(
                        provenance_path.read_text(encoding="utf-8")
                    )
                    self.assertEqual(
                        persisted_artifact_provenance["provenance_sha256"],
                        artifact_provenance["provenance_sha256"],
                    )
                    validate_outputs = pipeline.lifecycle.stage(run_id, "MODEL_VALIDATE")["outputs"]
                    self.assertEqual(
                        validate_outputs["artifact_provenance_records"],
                        [candidate["artifact_provenance_path"]],
                    )
                    self.assertEqual(len(api.registrations), 1)
                    self.assertEqual(
                        api.registrations[0]["sha256"], candidate["structure_sha256"],
                    )
                    self.assertTrue(Path(candidate["metadata_path"]).is_file())
                    persisted_metadata = json.loads(
                        Path(candidate["metadata_path"]).read_text(encoding="utf-8")
                    )
                    self.assertEqual(
                        persisted_metadata["candidate_definition_sha256"],
                        candidate["candidate_definition_sha256"],
                    )
                    self.assertEqual(
                        persisted_metadata["builder_request_id"], candidate["builder_request_id"],
                    )
                    for report in reports:
                        self.assertTrue(Path(report["report_path"]).is_file())
                        self.assertEqual(_sha(Path(report["report_path"])), report["report_file_sha256"])
                finally:
                    pipeline.close()
