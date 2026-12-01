from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from pipeline_contracts.cli import main as cli_main
from pipeline_contracts.plan_compiler.compiler import write_manifest
from pipeline_contracts.project_pipeline import ProjectPipeline
from projects.corr_dft_v4_1.plan_compiler import compile_v41_docx
from projects.corr_dft_v4_1.plan_rules import confirm_v41_resolutions, load_v41_profile


REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECT_PROFILE = REPO_ROOT / "projects" / "corr_dft_v4_1" / "project_profile.json"
PROJECT_ID = "corr_dft_v4_1"
EXPECTED_ORIENTATION_SCOPE = "per_catalyst"
EXPECTED_FRAGMENT_SPIN_RESOLUTION = "retain_all_six"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_synthetic_docx(path: Path) -> Path:
    """Create an explicitly synthetic Frozen DOCX; it is not the user's CORR DFT source."""
    xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
    <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
      <w:body>
        <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
          <w:r><w:t>SYNTHETIC_TEST — WP1 source-preservation fixture</w:t></w:r></w:p>
        <w:p><w:r><w:t>Cutoff: 500 Ry</w:t></w:r></w:p>
        <w:p><w:r><w:t>WP1: preserve the source evidence for acceptance testing only</w:t></w:r></w:p>
      </w:body>
    </w:document>"""
    with ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return path


def _write_json(path: Path, value: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _make_inputs(root: Path) -> dict:
    """Compile a deterministic SYNTHETIC_TEST parent and resolve only the two approved WP1 choices."""
    root.mkdir(parents=True, exist_ok=True)
    docx_path = _write_synthetic_docx(root / "synthetic-frozen-source.docx")
    parent = dict(compile_v41_docx(docx_path, plan_version="SYNTHETIC_TEST").manifest)
    parent["synthetic_test_fixture"] = "SYNTHETIC_TEST"

    # This adapter acceptance fixture represents a historical unresolved parent
    # Manifest from before the integrated Profile count was reconciled. The current
    # Profile no longer emits this stale mismatch; it is retained here only to
    # keep the legacy start-resolved parent-shape contract covered synthetically.
    parent.setdefault("diagnostics", []).append({
        "code": "WP1_FRAGMENT_SPIN_COUNT_MISMATCH",
        "severity": "error",
        "field": "tasks.WP1.isolated_fragment_spin_candidate_count",
        "detailed_list_count": 6,
        "summary_count": 4,
        "blocks_execution": True,
        "synthetic_test_legacy_fixture": True,
    })

    # Keep at least one explicit unresolved item so the resolved Manifest remains
    # NEEDS_REVIEW after the two WP1 blockers are resolved.
    if not parent.get("unresolved_definitions"):
        evidence_id = parent["evidence"][0]["evidence_id"]
        parent["unresolved_definitions"] = [{
            "field": "synthetic_test.review_only",
            "label": "SYNTHETIC_TEST review-only field",
            "value": "NOT_APPROVED",
            "evidence_id": evidence_id,
            "evidence_ids": [evidence_id],
            "source": {"fixture": "SYNTHETIC_TEST"},
            "source_text": "SYNTHETIC_TEST only; deliberately remains for review.",
        }]

    resolved = confirm_v41_resolutions(
        parent,
        orientation_scope=EXPECTED_ORIENTATION_SCOPE,
        fragment_spin_resolution=EXPECTED_FRAGMENT_SPIN_RESOLUTION,
        confirmed_by="SYNTHETIC_TEST owner",
        rationale="SYNTHETIC_TEST verifies the recorded resolution lineage; not a real CORR DFT approval.",
    )
    parent_path = write_manifest(parent, root / "original_manifest.json")
    resolved_path = write_manifest(resolved, root / "resolved_manifest.json")
    profile_path = PROJECT_PROFILE.resolve(strict=True)
    return {
        "docx_path": docx_path,
        "parent_path": parent_path,
        "resolved_path": resolved_path,
        "profile_path": profile_path,
        "parent": parent,
        "resolved": resolved,
        "docx_sha": _sha(docx_path),
        "parent_sha": _sha(parent_path),
        "resolved_sha": _sha(resolved_path),
        "profile_sha": _sha(profile_path),
    }


def _run_cli(argv: list[str]) -> tuple[dict, int]:
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main(argv)
    return json.loads(output.getvalue()), code


def _start_resolved_cli(inputs: dict, state_db: Path, output_root: Path) -> tuple[dict, int]:
    return _run_cli([
        "project", "start-resolved", str(inputs["resolved_path"]),
        "--parent-manifest-file", str(inputs["parent_path"]),
        "--docx-file", str(inputs["docx_path"]),
        "--project-id", PROJECT_ID,
        "--project-profile", str(inputs["profile_path"]),
        "--state-db", str(state_db),
        "--output-root", str(output_root),
        "--expected-resolved-manifest-sha256", inputs["resolved_sha"],
        "--expected-parent-manifest-sha256", inputs["parent_sha"],
        "--expected-frozen-docx-sha256", inputs["docx_sha"],
    ])


class ResolvedManifestProjectRunTests(unittest.TestCase):
    def test_start_resolved_cli_preserves_source_lineage_and_review_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = _make_inputs(root / "inputs")
            original_bytes = {
                "docx": inputs["docx_path"].read_bytes(),
                "parent": inputs["parent_path"].read_bytes(),
                "resolved": inputs["resolved_path"].read_bytes(),
            }
            state_db = root / "workflow.sqlite"
            output_root = root / "project_runs"

            created, code = _start_resolved_cli(inputs, state_db, output_root)
            self.assertEqual(code, 0)
            self.assertTrue(created["project_run_id"].startswith("project-"))
            self.assertEqual(created["project_id"], PROJECT_ID)
            self.assertEqual(created["compilation_status"], "NEEDS_REVIEW")
            self.assertEqual(created["status"], "RUNNING")
            self.assertEqual(created["review_status"], "RUNNING")
            self.assertEqual(created["resolved_manifest_sha256"], inputs["resolved_sha"])
            self.assertEqual(created["parent_manifest_sha256"], inputs["parent_sha"])
            self.assertEqual(created["frozen_docx_sha256"], inputs["docx_sha"])
            self.assertTrue(Path(created["project_run_root"]).is_dir())

            run_id = created["project_run_id"]
            run_root = output_root / run_id
            source_docx = next((run_root / "source").glob("*.docx"))
            parent_copy = run_root / "source" / "parent_manifest.json"
            resolved_copy = run_root / "source" / "resolved_manifest.json"
            active_manifest = run_root / "manifest.json"
            profile_copy = run_root / "source" / "project_profile.json"
            lineage_path = run_root / "source_lineage.json"

            self.assertEqual(_sha(source_docx), inputs["docx_sha"])
            self.assertEqual(_sha(parent_copy), inputs["parent_sha"])
            self.assertEqual(_sha(resolved_copy), inputs["resolved_sha"])
            self.assertEqual(_sha(active_manifest), inputs["resolved_sha"])
            self.assertEqual(_sha(profile_copy), inputs["profile_sha"])
            self.assertEqual(active_manifest.read_bytes(), original_bytes["resolved"])
            self.assertEqual(parent_copy.read_bytes(), original_bytes["parent"])
            self.assertEqual(source_docx.read_bytes(), original_bytes["docx"])

            lineage = json.loads(lineage_path.read_text(encoding="utf-8"))
            self.assertEqual(lineage["project_id"], PROJECT_ID)
            self.assertEqual(lineage["project_run_id"], run_id)
            self.assertEqual(len(lineage["pipeline_git_commit"]), 40)
            self.assertEqual(lineage["manifest_parent_relation"]["verification"],
                             "RECONSTRUCTED_CONFIRM_V41_RESOLUTIONS_EXACT_MATCH")
            self.assertEqual(lineage["wp1_confirmations"][0]["value"], "per_catalyst")
            self.assertEqual(lineage["wp1_confirmations"][1]["value"], "retain_all_six")
            self.assertEqual(len(lineage["wp1_confirmations"][1]["candidate_ids"]), 6)
            self.assertEqual(len(set(lineage["wp1_confirmations"][1]["candidate_ids"])), 6)
            self.assertEqual(
                lineage["evidence_ids"],
                [item["evidence_id"] for item in inputs["parent"]["evidence"]],
            )

            # No execution/model stage is advanced by the Run-creation command.
            store_check = ProjectPipeline(state_db, output_root)
            try:
                self.assertEqual(
                    store_check.lifecycle.stage(run_id, "DOCX_INGEST")["status"], "COMPLETED"
                )
                self.assertEqual(
                    store_check.lifecycle.stage(run_id, "PLAN_COMPILE")["status"], "COMPLETED"
                )
                self.assertEqual(
                    store_check.lifecycle.stage(run_id, "EVIDENCE_REVIEW")["status"], "RUNNING"
                )
                for stage in (
                    "MODEL_GENERATE", "MODEL_VALIDATE", "MODEL_REVIEW", "MODEL_APPROVAL",
                    "MODEL_ARTIFACT_FREEZE", "CALCULATION_PLAN", "WORKFLOW_EXECUTION",
                    "RESULT_DELIVERY",
                ):
                    self.assertEqual(store_check.lifecycle.stage(run_id, stage)["status"], "PENDING")
                self.assertEqual(
                    store_check.store._db.execute(
                        "SELECT COUNT(*) AS n FROM workflow_runs"
                    ).fetchone()["n"],
                    0,
                )
                self.assertEqual(
                    store_check.lifecycle.manifest(run_id)["compilation_status"],
                    "NEEDS_REVIEW",
                )
            finally:
                store_check.close()

            status, status_code = _run_cli([
                "project", "status", run_id, "--state-db", str(state_db),
                "--output-root", str(output_root),
            ])
            review, review_code = _run_cli([
                "project", "review", run_id, "--state-db", str(state_db),
                "--output-root", str(output_root),
            ])
            report, report_code = _run_cli([
                "project", "report", run_id, "--state-db", str(state_db),
                "--output-root", str(output_root),
            ])
            self.assertEqual((status_code, review_code, report_code), (0, 0, 0))
            self.assertEqual(status["compilation_status"], "NEEDS_REVIEW")
            self.assertEqual(review["manifest"]["compilation_status"], "NEEDS_REVIEW")
            self.assertEqual(report["compilation_status"], "NEEDS_REVIEW")
            self.assertEqual(status["source_lineage"]["created_from"]["resolved_manifest"]["sha256"], inputs["resolved_sha"])
            self.assertEqual(review["source_lineage"]["created_from"]["parent_manifest"]["sha256"], inputs["parent_sha"])
            self.assertEqual(report["source_lineage"]["created_from"]["frozen_docx"]["sha256"], inputs["docx_sha"])
            self.assertEqual(
                review["profile_reconciliation"],
                inputs["resolved"]["profile_reconciliation"],
            )
            self.assertEqual(
                report["diagnostics"]["blocking"],
                [item for item in inputs["resolved"]["diagnostics"] if item.get("blocks_execution")],
            )
            self.assertTrue((run_root / "final_project_report.json").is_file())

            # The caller's three source files remain byte-identical.
            self.assertEqual(inputs["docx_path"].read_bytes(), original_bytes["docx"])
            self.assertEqual(inputs["parent_path"].read_bytes(), original_bytes["parent"])
            self.assertEqual(inputs["resolved_path"].read_bytes(), original_bytes["resolved"])

    def test_rejects_frozen_docx_sha_mismatch_before_creating_a_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = _make_inputs(root / "inputs")
            inputs["docx_path"].write_bytes(inputs["docx_path"].read_bytes() + b"tamper")
            pipeline = ProjectPipeline(root / "state.sqlite", root / "runs")
            try:
                with self.assertRaisesRegex(ValueError, "Frozen DOCX SHA-256 mismatch"):
                    pipeline.start_from_resolved_manifest(
                        inputs["resolved_path"], parent_manifest_path=inputs["parent_path"],
                        frozen_docx_path=inputs["docx_path"], project_id=PROJECT_ID,
                        project_profile_path=inputs["profile_path"],
                        expected_frozen_docx_sha256=inputs["docx_sha"],
                    )
                self.assertEqual(
                    pipeline.store._db.execute(
                        "SELECT COUNT(*) FROM project_lifecycle_runs"
                    ).fetchone()[0],
                    0,
                )
            finally:
                pipeline.close()

    def test_rejects_parent_manifest_sha_or_parent_content_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = _make_inputs(root / "inputs")
            pipeline = ProjectPipeline(root / "state.sqlite", root / "runs")
            try:
                with self.assertRaisesRegex(ValueError, "parent Manifest SHA-256 mismatch"):
                    pipeline.start_from_resolved_manifest(
                        inputs["resolved_path"], parent_manifest_path=inputs["parent_path"],
                        frozen_docx_path=inputs["docx_path"], project_id=PROJECT_ID,
                        project_profile_path=inputs["profile_path"],
                        expected_parent_manifest_sha256="0" * 64,
                    )

                tampered_parent = json.loads(inputs["parent_path"].read_text(encoding="utf-8"))
                tampered_parent["evidence"][0]["text"] += " TAMPERED"
                _write_json(inputs["parent_path"], tampered_parent)
                with self.assertRaisesRegex(ValueError, "not the exact result"):
                    pipeline.start_from_resolved_manifest(
                        inputs["resolved_path"], parent_manifest_path=inputs["parent_path"],
                        frozen_docx_path=inputs["docx_path"], project_id=PROJECT_ID,
                        project_profile_path=inputs["profile_path"],
                    )
                self.assertEqual(
                    pipeline.store._db.execute(
                        "SELECT COUNT(*) FROM project_lifecycle_runs"
                    ).fetchone()[0],
                    0,
                )
            finally:
                pipeline.close()

    def test_rejects_resolved_manifest_that_loses_original_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = _make_inputs(root / "inputs")
            damaged = json.loads(inputs["resolved_path"].read_text(encoding="utf-8"))
            damaged["evidence"].pop()
            damaged_path = _write_json(root / "damaged-resolved.json", damaged)
            pipeline = ProjectPipeline(root / "state.sqlite", root / "runs")
            try:
                with self.assertRaisesRegex(ValueError, "not the exact result"):
                    pipeline.start_from_resolved_manifest(
                        damaged_path, parent_manifest_path=inputs["parent_path"],
                        frozen_docx_path=inputs["docx_path"], project_id=PROJECT_ID,
                        project_profile_path=inputs["profile_path"],
                    )
            finally:
                pipeline.close()

    def test_rejects_incomplete_or_duplicate_six_fragment_spin_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = _make_inputs(root / "inputs")
            base = json.loads(inputs["resolved_path"].read_text(encoding="utf-8"))
            pipeline = ProjectPipeline(root / "state.sqlite", root / "runs")
            try:
                for changed in (
                    base["confirmed_resolutions"]["wp1_selected_fragment_spin_candidates"][:-1],
                    base["confirmed_resolutions"]["wp1_selected_fragment_spin_candidates"][:-1]
                    + [base["confirmed_resolutions"]["wp1_selected_fragment_spin_candidates"][0]],
                ):
                    damaged = json.loads(json.dumps(base))
                    damaged["confirmed_resolutions"]["wp1_selected_fragment_spin_candidates"] = changed
                    damaged["project_decision_records"][-1]["resolutions"][
                        "wp1_selected_fragment_spin_candidates"
                    ] = changed
                    damaged_path = _write_json(root / f"damaged-spin-{len(list(root.glob('damaged-spin-*.json')))}.json", damaged)
                    with self.assertRaisesRegex(ValueError, "all six unique"):
                        pipeline.start_from_resolved_manifest(
                            damaged_path, parent_manifest_path=inputs["parent_path"],
                            frozen_docx_path=inputs["docx_path"], project_id=PROJECT_ID,
                            project_profile_path=inputs["profile_path"],
                        )
            finally:
                pipeline.close()

    def test_rejects_changed_wp1_decision_values_and_invalid_manifest_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = _make_inputs(root / "inputs")
            base = json.loads(inputs["resolved_path"].read_text(encoding="utf-8"))
            pipeline = ProjectPipeline(root / "state.sqlite", root / "runs")
            try:
                altered = json.loads(json.dumps(base))
                altered["confirmed_resolutions"]["wp1_orientation_scope"] = "across_both_systems"
                altered["project_decision_records"][-1]["resolutions"][
                    "wp1_orientation_scope"
                ] = "across_both_systems"
                altered_path = _write_json(root / "altered-decision.json", altered)
                with self.assertRaisesRegex(ValueError, "approved orientation_scope"):
                    pipeline.start_from_resolved_manifest(
                        altered_path, parent_manifest_path=inputs["parent_path"],
                        frozen_docx_path=inputs["docx_path"], project_id=PROJECT_ID,
                        project_profile_path=inputs["profile_path"],
                    )

                invalid = json.loads(json.dumps(base))
                invalid.pop("evidence")
                invalid_path = _write_json(root / "invalid-schema.json", invalid)
                with self.assertRaisesRegex(ValueError, "does not satisfy project_manifest.schema.json"):
                    pipeline.start_from_resolved_manifest(
                        invalid_path, parent_manifest_path=inputs["parent_path"],
                        frozen_docx_path=inputs["docx_path"], project_id=PROJECT_ID,
                        project_profile_path=inputs["profile_path"],
                    )
                self.assertEqual(
                    pipeline.store._db.execute(
                        "SELECT COUNT(*) FROM project_lifecycle_runs"
                    ).fetchone()[0],
                    0,
                )
            finally:
                pipeline.close()

    def test_duplicate_creation_never_overwrites_existing_run_or_input_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = _make_inputs(root / "inputs")
            original_docx = inputs["docx_path"].read_bytes()
            original_parent = inputs["parent_path"].read_bytes()
            original_resolved = inputs["resolved_path"].read_bytes()
            pipeline = ProjectPipeline(root / "state.sqlite", root / "runs")
            try:
                first = pipeline.start_from_resolved_manifest(
                    inputs["resolved_path"], parent_manifest_path=inputs["parent_path"],
                    frozen_docx_path=inputs["docx_path"], project_id=PROJECT_ID,
                    project_profile_path=inputs["profile_path"],
                )
                first_run_id = first["project_run_id"]
                first_manifest = root / "runs" / first_run_id / "manifest.json"
                first_bytes = first_manifest.read_bytes()

                second = pipeline.start_from_resolved_manifest(
                    inputs["resolved_path"], parent_manifest_path=inputs["parent_path"],
                    frozen_docx_path=inputs["docx_path"], project_id=PROJECT_ID,
                    project_profile_path=inputs["profile_path"],
                )
                self.assertNotEqual(first_run_id, second["project_run_id"])
                self.assertEqual(first_manifest.read_bytes(), first_bytes)
                self.assertNotEqual(
                    first["project_run_root"], second["project_run_root"]
                )
                self.assertEqual(inputs["docx_path"].read_bytes(), original_docx)
                self.assertEqual(inputs["parent_path"].read_bytes(), original_parent)
                self.assertEqual(inputs["resolved_path"].read_bytes(), original_resolved)
                first_copy = Path(first["project_run_root"]) / "source" / inputs["docx_path"].name
                second_copy = Path(second["project_run_root"]) / "source" / inputs["docx_path"].name
                self.assertEqual(_sha(first_copy), inputs["docx_sha"])
                self.assertEqual(_sha(second_copy), inputs["docx_sha"])
                self.assertNotEqual(first_copy.resolve(), second_copy.resolve())
            finally:
                pipeline.close()


if __name__ == "__main__":
    unittest.main()
