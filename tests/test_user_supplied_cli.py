from __future__ import annotations

import hashlib
import importlib
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pipeline_contracts.cli import main
from pipeline_contracts.hpc_callable import file_uri_to_path
from pipeline_contracts.integrations.data_analysis import (
    DataAnalysisArtifactAPI,
    EXPECTED_DATA_ANALYSIS_COMMIT,
)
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


class _SyntheticCliDataAnalysisAPI:
    """Protocol-only facade for the pre-existing adapter-isolated CLI regression."""

    @staticmethod
    def _unused(*args, **kwargs):
        raise AssertionError("the isolated CLI fixture must not call the synthetic Data_analysis facade")

    register_inputs = _unused
    register_derived_artifact = _unused
    resolve_artifact_path = _unused
    read_artifact_record = _unused
    load_artifact_record = _unused
    open_artifact = _unused
    list_dft_readers = _unused
    list_dft_operations = _unused
    get_dft_operation = _unused
    run_dft_operation = _unused
    run_dft_analysis = _unused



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
            vibration_deck = CP2K_DECK.replace(
                "RUN_TYPE ENERGY", "RUN_TYPE VIBRATIONAL_ANALYSIS", 1
            ).replace(
                "&END GLOBAL\n",
                "&END GLOBAL\n"
                "&VIBRATIONAL_ANALYSIS\n"
                "  &PRINT\n"
                "    &PROGRAM_RUN_INFO ON\n"
                "      FILENAME =case-alpha.vibLog\n"
                "    &END PROGRAM_RUN_INFO\n"
                "  &END PRINT\n"
                "&END VIBRATIONAL_ANALYSIS\n",
                1,
            )
            deck.write_text(vibration_deck, encoding="utf-8")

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
                    return_value={"data_analysis_api": _SyntheticCliDataAnalysisAPI()},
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
                    self.assertEqual(
                        validated["cases"][0]["workflow_operation"],
                        "cp2k.vibrational_analysis",
                    )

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
                    from pipeline_contracts.workflow import WorkflowStore
                    workflow_store = WorkflowStore(state_db)
                    persisted_tasks = workflow_store.tasks(ran["workflow_run_id"])
                    self.assertEqual(
                        persisted_tasks[0]["operation"], "cp2k.vibrational_analysis"
                    )
                    persisted_task = json.loads(persisted_tasks[0]["task_json"])
                    self.assertIn("case-alpha.vibLog", persisted_task["expected_outputs"])
                    workflow_store.close()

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
                    self.assertEqual(resume_code, 0, json.dumps(resumed, ensure_ascii=False, sort_keys=True))
                    self.assertEqual(resumed["workflow_run_id"], ran["workflow_run_id"])
                    self.assertEqual(resumed["status"], "COMPLETED")


    def test_run_authorize_submit_with_real_adapter_and_complete_data_analysis_api(self):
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
            vibration_deck = CP2K_DECK.replace(
                "RUN_TYPE ENERGY", "RUN_TYPE VIBRATIONAL_ANALYSIS", 1
            ).replace(
                "&END GLOBAL\n",
                "&END GLOBAL\n"
                "&VIBRATIONAL_ANALYSIS\n"
                "  &PRINT\n"
                "    &PROGRAM_RUN_INFO ON\n"
                "      FILENAME =case-alpha.vibLog\n"
                "    &END PROGRAM_RUN_INFO\n"
                "  &END PRINT\n"
                "&END VIBRATIONAL_ANALYSIS\n",
                1,
            )
            deck.write_text(vibration_deck, encoding="utf-8")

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

            next_artifact = {"value": 0}
            api_calls = {"list_readers": 0, "list_operations": 0, "get_operation": 0}
            registered_output_ids = []
            output_validation_calls = []

            def register_inputs(project_root, input_path, *, source_class, received_from):
                project = Path(project_root).resolve(strict=True)
                incoming = Path(input_path)
                if incoming.is_symlink() or not incoming.is_file():
                    raise ValueError("synthetic register_inputs refuses symlink/non-file inputs")
                incoming = incoming.resolve(strict=True)
                raw = incoming.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                next_artifact["value"] += 1
                artifact_id = "ART-" + hashlib.sha256(
                    f"{next_artifact['value']}:{received_from}:{digest}".encode("utf-8")
                ).hexdigest()[:16].upper()
                relative = Path("data") / "original_received" / artifact_id / incoming.name
                destination = project / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(incoming, destination)
                record = {
                    "schema_version": "1.0.0",
                    "artifact_id": artifact_id,
                    "custody_class": "original_as_received",
                    "source_class": source_class,
                    "original_name": incoming.name,
                    "stored_relative_path": relative.as_posix(),
                    "relative_path": relative.as_posix(),
                    "size_bytes": len(raw),
                    "sha256": digest,
                    "format_id": "cp2k_input" if incoming.suffix.lower() == ".inp" else incoming.suffix.lstrip("."),
                    "received_from": received_from,
                }
                if source_class == "computational_output":
                    registered_output_ids.append(artifact_id)
                record_dir = project / "registry" / "artifacts"
                record_dir.mkdir(parents=True, exist_ok=True)
                record_path = record_dir / f"{artifact_id}.json"
                record_path.write_text(
                    json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                    encoding="utf-8",
                )
                return {"registered_count": 1, "failures": [], "artifact_ids": [artifact_id]}

            def resolve_artifact_path(project_root, artifact_id):
                project = Path(project_root).resolve(strict=True)
                registry = project / "registry"
                artifact_dir = registry / "artifacts"
                record_path = artifact_dir / f"{artifact_id}.json"
                if registry.is_symlink() or artifact_dir.is_symlink() or record_path.is_symlink():
                    raise ValueError("synthetic resolver refuses registry symlinks")
                record = json.loads(record_path.read_text(encoding="utf-8"))
                relative = record.get("stored_relative_path")
                relative_path = Path(str(relative or ""))
                if relative_path.is_absolute() or "\\" in str(relative) or any(
                    part in {"", ".", ".."} for part in relative_path.parts
                ):
                    raise ValueError("synthetic resolver refuses unsafe Artifact paths")
                candidate = project.joinpath(*relative_path.parts)
                current = project
                for part in relative_path.parts:
                    current = current / part
                    if current.is_symlink():
                        raise ValueError("synthetic resolver refuses Artifact symlinks")
                resolved = candidate.resolve(strict=True)
                resolved.relative_to(project)
                if not resolved.is_file():
                    raise FileNotFoundError(resolved)
                actual = hashlib.sha256(resolved.read_bytes()).hexdigest()
                if actual != record.get("sha256") or resolved.stat().st_size != record.get("size_bytes"):
                    raise ValueError("synthetic resolver detected Artifact byte corruption")
                return resolved

            def list_dft_readers(format_id=None):
                api_calls["list_readers"] += 1
                return [{
                    "reader_id": "cp2k-output-tools",
                    "format_id": "cp2k_output",
                    "available": True,
                    "availability_reason": None,
                }] if format_id in (None, "cp2k_output") else []

            operations = [
                {"operation_id": "dft.artifact.read", "status": "implemented"},
                {"operation_id": "dft.normalized_result.package", "status": "implemented"},
            ]

            def list_dft_operations():
                api_calls["list_operations"] += 1
                return [dict(item) for item in operations]

            def get_dft_operation(operation_id):
                api_calls["get_operation"] += 1
                return next((dict(item) for item in operations if item["operation_id"] == operation_id), None)

            def run_dft_operation(operation_id, **parameters):
                return {"status": "synthetic", "operation_id": operation_id, "parameters": parameters}

            def dft_capabilities(format_id=None):
                return {"readers": list_dft_readers(format_id), "operations": list_dft_operations()}

            api = DataAnalysisArtifactAPI(
                register_inputs_function=register_inputs,
                register_derived_artifact_function=lambda *args, **kwargs: (_ for _ in ()).throw(
                    AssertionError("USER_SUPPLIED direct-deck execution must not register a generated deck")
                ),
                resolve_artifact_path_function=resolve_artifact_path,
                list_dft_readers_function=list_dft_readers,
                list_dft_operations_function=list_dft_operations,
                get_dft_operation_function=get_dft_operation,
                run_dft_operation_function=run_dft_operation,
                dft_capabilities_function=dft_capabilities,
                checkout_root=root,
                checkout_commit=EXPECTED_DATA_ANALYSIS_COMMIT,
                module_origins={"synthetic": str(root)},
            )

            hpc_calls = []

            class SyntheticNativeHpcCallable:
                def preflight(self):
                    hpc_calls.append("backend_preflight")
                    return SimpleNamespace(ready=True, capabilities=("prepare", "submit"), diagnostics=())

                def validate_user_supplied_input(self, task, verified, *, resource_profile):
                    hpc_calls.append("validate_input")
                    return {
                        "cp2k_version": "2025.2",
                        "cp2k_executable_path": "/opt/cp2k/test-version/bin/cp2k.psmp",
                        "cp2k_executable_sha256": "c" * 64,
                        "cp2k_check_status": "passed",
                        "resource_profile": resource_profile,
                    }

                def stage_inputs(self, task_manifest):
                    hpc_calls.append("prepare")
                    return SimpleNamespace(stage_reference="prepared:synthetic")

                def submit(self, task_manifest, *, on_submission_intent=None, on_job_submitted=None):
                    hpc_calls.append("submit")
                    return SimpleNamespace(
                        job_id="beilong-job:synthetic",
                        task_id=task_manifest.task_id,
                        backend_id="beilong",
                    )

                def attach_task(self, task_manifest, prepared_reference=None, runtime_state=None, backend_job_reference=None):
                    hpc_calls.append("attach")

                def get_status(self, job_reference):
                    hpc_calls.append("status")
                    status_count = hpc_calls.count("status")
                    if status_count == 1:
                        return SimpleNamespace(
                            state=SimpleNamespace(value="SUBMITTED"),
                            scheduler_state="SUBMITTED",
                            diagnostics=(),
                        )
                    return SimpleNamespace(
                        state=SimpleNamespace(value="AWAITING_VALIDATION"),
                        scheduler_state="COMPLETED",
                        diagnostics=(),
                    )

                def get_record(self, job_reference):
                    return SimpleNamespace(
                        scheduler_state="COMPLETED",
                        application_exit_code=0,
                    )

                def retrieve_selected_outputs(self, job_reference, output_roles):
                    hpc_calls.append("collect")
                    output_root = root / "synthetic-hpc-outputs"
                    output_root.mkdir(parents=True, exist_ok=True)
                    staged = []
                    for role in output_roles:
                        output_names = {
                            "cp2k_output": "cp2k.out",
                            "optimized_structure": "optimized_structure.xyz",
                            "slurm_stdout": "slurm.out",
                            "slurm_stderr": "slurm.err",
                            "vibrational_analysis": "case-alpha.vibLog",
                        }
                        output_path = output_root / output_names.get(role, f"{role}.dat")
                        if role == "cp2k_output":
                            output_bytes = (
                                b"CP2K version 2025.2\\n"
                                b"SCF run converged\\n"
                                b"PROGRAM ENDED AT synthetic time\\n"
                            )
                        elif role == "optimized_structure":
                            output_bytes = (
                                b"1\\nsynthetic optimized structure\\n"
                                b"X 5.0 5.0 5.0\\n"
                            )
                        else:
                            output_bytes = f"synthetic {role}\\n".encode("utf-8")
                        output_path.write_bytes(output_bytes)
                        digest = hashlib.sha256(output_bytes).hexdigest()
                        staged.append(SimpleNamespace(
                            artifact_id="STAGED-" + role,
                            sha256=digest,
                            uri=output_path.resolve().as_uri(),
                            source_system="HPC:beilong",
                        ))
                    return tuple(staged)

                def verify_hashes(self, staged_artifacts):
                    return SimpleNamespace(
                        verified=all(
                            hashlib.sha256(Path(file_uri_to_path(item.uri)).read_bytes()).hexdigest()
                            == item.sha256
                            for item in staged_artifacts
                        ),
                        failures=(),
                    )

                def execution_state(self, task_id):
                    return {}

            synthetic_hpc = SyntheticNativeHpcCallable()
            def validate_output(**kwargs):
                output_validation_calls.append(dict(kwargs))
                return {
                    "status": "passed",
                    "program_normal_termination": True,
                    "scf_converged": True,
                    "geometry_optimization_completed": True,
                    "cp2k_version": "2025.2",
                }

            fake_workflows = SimpleNamespace(
                validate_cp2k_input=lambda **kwargs: {"status": "passed"},
                validate_cp2k_output=validate_output,
            )
            original_import_module = importlib.import_module

            def import_module_with_synthetic_cp2k(name, package=None):
                if name == "my_sci_toolkit.simulation.cp2k.dft_workflows":
                    return fake_workflows
                return original_import_module(name, package)

            with (
                patch(
                    "pipeline_contracts.user_supplied.build_real_cp2k_input_linter",
                    return_value=_fake_linter,
                ),
                patch(
                    "pipeline_contracts.integrations.data_analysis.build_data_analysis_integration",
                    return_value={
                        "data_analysis_api": api,
                        "data_analysis_project_root": str(workspace),
                        "data_analysis_integration": {
                            "status": "AVAILABLE",
                            "api_commit": EXPECTED_DATA_ANALYSIS_COMMIT,
                        },
                    },
                ),
                patch(
                    "pipeline_contracts.real_workflow.BackendCallableHpcAdapter",
                    return_value=synthetic_hpc,
                ),
                patch(
                    "pipeline_contracts.real_workflow.importlib.import_module",
                    side_effect=import_module_with_synthetic_cp2k,
                ),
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

            self.assertEqual(run_code, 0)
            self.assertEqual(resume_code, 0)
            self.assertEqual(resumed["workflow_run_id"], ran["workflow_run_id"])
            self.assertEqual(resumed["status"], "COMPLETED")
            self.assertEqual(ran["source_kind"], "USER_SUPPLIED")
            self.assertEqual(ran["status"], "SUBMITTED")
            self.assertEqual(ran["execution_mode"], "real")
            self.assertEqual(ran["independent_tasks"], 1)
            self.assertEqual(hpc_calls.count("backend_preflight"), 2)
            # validate_input is intentionally not repeated during the one-pass
            # resume after the durable Job ID has been recorded.
            self.assertEqual(hpc_calls.count("validate_input"), 2)
            self.assertEqual(hpc_calls.count("prepare"), 1)
            self.assertEqual(hpc_calls.count("submit"), 1)
            self.assertEqual(hpc_calls.count("status"), 2)
            self.assertEqual(hpc_calls.count("collect"), 1)
            self.assertEqual(len(output_validation_calls), 1)
            self.assertEqual(output_validation_calls[0]["run_type"], "VIBRATIONAL_ANALYSIS")
            self.assertGreaterEqual(len(registered_output_ids), 2)
            self.assertGreaterEqual(api_calls["list_readers"], 1)
            self.assertGreaterEqual(api_calls["list_operations"], 1)
            self.assertGreaterEqual(api_calls["get_operation"], 2)

            structure_id = ran["structure_object_ref"]["object_id"]
            record = api.load_artifact_record(workspace, structure_id)
            self.assertEqual(record["artifact_id"], structure_id)
            with api.open_artifact(workspace, structure_id) as stream:
                self.assertEqual(
                    hashlib.sha256(stream.read()).hexdigest(),
                    ran["structure_object_ref"]["sha256"],
                )
            with self.assertRaises(TypeError):
                api.open_artifact(workspace, structure_id, "wb")

            # Collected CP2K output has been registered as a Data_analysis
            # Artifact, resolved back from its registry, and byte-read for a
            # second digest check before the task is marked completed.
            output_id = registered_output_ids[0]
            output_record = api.load_artifact_record(workspace, output_id)
            self.assertEqual(output_record["artifact_id"], output_id)
            with api.open_artifact(workspace, output_id) as stream:
                self.assertEqual(
                    hashlib.sha256(stream.read()).hexdigest(),
                    output_record["sha256"],
                )
            for extra_output_id in registered_output_ids[1:]:
                extra_record = api.load_artifact_record(workspace, extra_output_id)
                self.assertEqual(extra_record["artifact_id"], extra_output_id)
                with api.open_artifact(workspace, extra_output_id) as stream:
                    self.assertEqual(
                        hashlib.sha256(stream.read()).hexdigest(),
                        extra_record["sha256"],
                    )
            self.assertEqual(
                api.run_dft_analysis("dft.artifact.read", format_id="cp2k_output")["status"],
                "synthetic",
            )



if __name__ == "__main__":
    unittest.main()
