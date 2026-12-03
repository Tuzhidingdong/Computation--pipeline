from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pipeline_contracts.cli import main
from pipeline_contracts.user_supplied import (
    UserSuppliedArtifactRegistration,
    UserSuppliedPackage,
)
from pipeline_contracts.workflow import ExecutionResult


CP2K_DECK = """&GLOBAL
  PROJECT synthetic-user-case
  RUN_TYPE ENERGY
&END GLOBAL
&FORCE_EVAL
  METHOD QS
  &DFT
    BASIS_SET_FILE_NAME ../basis/BASIS_LIBRARY
    POTENTIAL_FILE_NAME ../basis/POTENTIAL_LIBRARY
  &END DFT
  &SUBSYS
    &CELL
      A 10.0 0.0 0.0
      B 0.0 10.0 0.0
      C 0.0 0.0 10.0
      PERIODIC NONE
      UNIT ANGSTROM
    &END CELL
    @INCLUDE ../includes/kind.inc
    &COORD
      UNIT ANGSTROM
      X 5.0 5.0 5.0
    &END COORD
  &END SUBSYS
&END FORCE_EVAL
"""


def _fake_linter(deck_path, dependency_paths, cp2k_version):
    return {
        "status": "passed",
        "exit_code": 0,
        "cp2k_version": cp2k_version,
        "tool_name": "synthetic-cp2k-input-linter",
        "tool_version": "test-1",
        "executable_sha256": "b" * 64,
        "cp2k_executable_path": "/opt/cp2k/test-version/bin/cp2k.psmp",
        "cp2k_executable_sha256": "c" * 64,
        "cp2k_check_status": "passed",
        "cp2k_check_output": "SUCCESS, the input could be parsed correctly.",
        "dependency_count": len(tuple(dependency_paths)),
    }


def _synthetic_registration(package, report, workspace):
    structure_path = package.manifest["structure_path"]
    file_artifact_ids = {
        item["path"]: "ART-FILE-" + item["sha256"][:16]
        for item in package.manifest["files"]
        if item["path"] != structure_path
    }
    structure_sha = report["structure"]["sha256"]
    return UserSuppliedArtifactRegistration(
        file_artifact_ids=file_artifact_ids,
        structure_object_ref={
            "object_type": "DataAnalysisArtifact",
            "object_id": "ART-STRUCTURE",
            "schema_version": "1.0.0",
            "sha256": structure_sha,
        },
        structure_locator={
            "source_system": "Data_analysis",
            "data_analysis_project_root": str(workspace),
            "resolved_path": str(package.package_path / structure_path),
        },
        structure_provenance={
            "project_id": package.manifest["project_id"],
            "project_run_id": package.manifest["run_id"],
            "target_id": report["structure_target_id"],
            "source_type": "USER_SUPPLIED",
            "structure_artifact_id": "STR-STRUCTURE",
            "source_sha256": structure_sha,
            "validation_report_sha256": "d" * 64,
            "binding_sha256": "e" * 64,
            "derived_structure_sha256": "f" * 64,
            "structure_fingerprint_sha256": report["structure"]["fingerprint"],
        },
        structure_custody_root=str(workspace / "structure-custody"),
        structure_artifact_record_path="project/run/structure_artifact.json",
        structure_artifact_record_sha256="b" * 64,
        structure_validation_report_path="project/run/validation.json",
        structure_validation_report_sha256="d" * 64,
        structure_binding_path="project/run/binding.json",
        structure_binding_sha256="e" * 64,
    )


class _SyntheticUserSuppliedAdapter:
    execution_mode = "real"

    def __init__(self, plan, project_root, *, runtime_config, data_analysis_api):
        self.plan = plan

    def preflight_user_supplied(self, task, handoff):
        return {"ready": True, "status": "SYNTHETIC_BACKEND_READY"}

    def execute_user_supplied(self, task, handoff, existing_job_id=None, **kwargs):
        return ExecutionResult(
            status="COMPLETED",
            job_id=existing_job_id or "beilong-job:synthetic",
            scheduler_state="COMPLETED",
            application_exit_code=0,
            output_artifacts=({
                "artifact_id": "synthetic-output-" + task["task_id"],
                "sha256": "a" * 64,
                "kind": "cp2k_output",
            },),
            execution_mode="real",
        )


class UserSuppliedCliEndToEndTests(unittest.TestCase):
    def _invoke(self, argv):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = main(argv)
        output = stdout.getvalue().strip()
        self.assertTrue(output, "CLI must emit its JSON result")
        return exit_code, json.loads(output)

    def test_import_validate_confirm_run_and_resume_cli_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source data"
            (source / "decks").mkdir(parents=True)
            (source / "includes").mkdir()
            (source / "basis").mkdir()
            structure = source / "structure.extxyz"
            structure.write_text(
                '1\nLattice="10 0 0 0 10 0 0 0 10" '
                'Properties=species:S:1:pos:R:3 pbc="F F F"\n'
                "X 5.0 5.0 5.0\n",
                encoding="utf-8",
            )
            (source / "includes" / "kind.inc").write_text(
                "&KIND X\n"
                "  ELEMENT X\n"
                "  BASIS_SET SYNTHETIC-BASIS\n"
                "  POTENTIAL SYNTHETIC-POTENTIAL\n"
                "&END KIND\n",
                encoding="utf-8",
            )
            (source / "basis" / "BASIS_LIBRARY").write_text(
                "X SYNTHETIC-BASIS\n", encoding="utf-8",
            )
            (source / "basis" / "POTENTIAL_LIBRARY").write_text(
                "X SYNTHETIC-POTENTIAL\n", encoding="utf-8",
            )
            deck = source / "decks" / "case-alpha.inp"
            deck.write_text(CP2K_DECK, encoding="utf-8")

            workspace = root / "data-analysis"
            workspace.mkdir()
            custody_root = workspace / "structure-custody"
            custody_root.mkdir()
            runtime_file = root / "runtime.local.json"
            runtime_file.write_text(json.dumps({
                "schema_version": "1.0",
                "data_analysis": {"project_root": str(workspace)},
                "hpc_backends": {
                    "beilong": {
                        "enabled": True,
                        "protocol": "beilong_hpc_cli_v1",
                        "command": ["python", "synthetic_backend.py"],
                        "timeout_seconds": 120,
                    },
                },
                "resource_profiles": {"fixture-small": {"backend_id": "beilong"}},
            }), encoding="utf-8")

            store_root = root / "package-store"
            imported_code, imported = self._invoke([
                "user-supplied", "import",
                "--source-root", str(source),
                "--structure-file", str(structure),
                "--input-file", str(deck),
                "--store-root", str(store_root),
                "--project-id", "synthetic-project",
                "--run-id", "synthetic-project-run",
                "--imported-by", "synthetic-test-actor",
            ])
            self.assertEqual(imported_code, 0)
            self.assertEqual(imported["status"], "IMPORTED")
            package_path = imported["package_path"]

            report_path = root / "validation-report.json"
            with (
                patch(
                    "pipeline_contracts.user_supplied.build_real_cp2k_input_linter",
                    side_effect=lambda *a, **k: _fake_linter,
                ),
                patch(
                    "pipeline_contracts.integrations.data_analysis.build_data_analysis_integration",
                    return_value={"data_analysis_api": object()},
                ),
                patch(
                    "pipeline_contracts.model_plugins.structure.user_supplied_structure.intake_validate_and_bind_structure",
                    return_value={"route": "SYNTHETIC_STRUCTURE_INTAKE"},
                ),
                patch(
                    "pipeline_contracts.model_plugins.structure.data_analysis_artifact_bridge.make_structure_artifact_registrar",
                    return_value=object(),
                ),
                patch(
                    "pipeline_contracts.real_workflow.UserSuppliedRealCP2KWorkflowAdapter",
                    _SyntheticUserSuppliedAdapter,
                ),
            ):
                def register_package_artifacts(package, **kwargs):
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                    return _synthetic_registration(package, report, workspace)

                with patch.object(
                    UserSuppliedPackage, "register_package_artifacts",
                    new=register_package_artifacts,
                ):
                    validate_code, validated = self._invoke([
                        "user-supplied", "validate",
                        "--package", package_path,
                        "--runtime-config", str(runtime_file),
                        "--backend", "beilong",
                        "--resource-profile", "fixture-small",
                        "--cp2k-version", "2025.2",
                        "--structure-target-id", "target-fixture",
                        "--output", str(report_path),
                    ])
                    self.assertEqual(validate_code, 0)
                    self.assertEqual(validated["status"], "READY_FOR_USER_CONFIRMATION")

                    confirm_code, confirmed = self._invoke([
                        "user-supplied", "confirm",
                        "--package", package_path,
                        "--report", str(report_path),
                        "--runtime-config", str(runtime_file),
                        "--backend", "beilong",
                        "--resource-profile", "fixture-small",
                        "--actor", "synthetic-test-actor",
                        "--confirm-exact-package",
                    ])
                    self.assertEqual(confirm_code, 0)
                    self.assertEqual(confirmed["status"], "AUTHORIZED_FOR_EXECUTION")

                    state_db = workspace / ".pipeline" / "workflow.sqlite"
                    run_code, ran = self._invoke([
                        "user-supplied", "run",
                        "--package", package_path,
                        "--report", str(report_path),
                        "--authorization", confirmed["authorization"],
                        "--runtime-config", str(runtime_file),
                        "--backend", "beilong",
                        "--resource-profile", "fixture-small",
                        "--data-analysis-source-root", str(root),
                        "--data-analysis-project-root", str(workspace),
                        "--structure-custody-root", str(custody_root),
                        "--state-db", str(state_db),
                        "--authorize-submit",
                    ])
                    self.assertEqual(run_code, 0)
                    self.assertEqual(ran["source_kind"], "USER_SUPPLIED")
                    self.assertEqual(ran["status"], "COMPLETED")
                    self.assertEqual(ran["independent_tasks"], 1)

                    resume_code, resumed = self._invoke([
                        "user-supplied", "resume", ran["workflow_run_id"],
                        "--runtime-config", str(runtime_file),
                        "--backend", "beilong",
                        "--resource-profile", "fixture-small",
                        "--data-analysis-source-root", str(root),
                        "--data-analysis-project-root", str(workspace),
                        "--state-db", str(state_db),
                        "--authorize-submit",
                    ])
                    self.assertEqual(resume_code, 0)
                    self.assertEqual(resumed["workflow_run_id"], ran["workflow_run_id"])
                    self.assertEqual(resumed["status"], "COMPLETED")


if __name__ == "__main__":
    unittest.main()
