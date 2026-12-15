from __future__ import annotations

import json
import tempfile
import unittest
import sys
from pathlib import Path

from pipeline_contracts.user_supplied import (
    UserSuppliedArtifactRegistration,
    UserSuppliedPackage,
    UserSuppliedPackageError,
    UserSuppliedWorkflowPlan,
)
from pipeline_contracts.workflow import (
    ExecutionResult,
    WorkflowController,
    WorkflowStore,
)


CP2K_DECK = """&GLOBAL
  PROJECT case-{case_name}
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


class FakeUserSuppliedAdapter:
    execution_mode = "mock"

    def __init__(self):
        self.preflights = []
        self.executions = []

    def preflight_user_supplied(self, task, handoff):
        self.preflights.append((task["task_id"], handoff["case_id"]))
        return {"ready": True, "status": "MOCK_TECHNICAL_PREFLIGHT"}

    def execute_user_supplied(self, task, handoff, existing_job_id=None, **kwargs):
        self.executions.append((task["task_id"], handoff["deck_sha256"]))
        return ExecutionResult(
            status="COMPLETED",
            job_id=existing_job_id or "mock-" + task["task_id"],
            scheduler_state="COMPLETED",
            application_exit_code=0,
            output_artifacts=({
                "artifact_id": "mock-output-" + task["task_id"],
                "sha256": "a" * 64,
                "kind": "cp2k_output",
            },),
            execution_mode="mock",
        )

    def analyze(self, task, artifacts):
        raise AssertionError("USER_SUPPLIED execution must not create scientific Evidence")


class UserSuppliedPackageTests(unittest.TestCase):
    def make_source(self, root: Path) -> tuple[Path, Path]:
        source = root / "source"
        (source / "decks").mkdir(parents=True)
        (source / "includes").mkdir()
        (source / "basis").mkdir()
        structure = source / "structure.extxyz"
        structure.write_text(
            '1\nLattice="10 0 0 0 10 0 0 0 10" Properties=species:S:1:pos:R:3 pbc="F F F"\n'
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
            "X SYNTHETIC-BASIS\n", encoding="utf-8"
        )
        (source / "basis" / "POTENTIAL_LIBRARY").write_text(
            "X SYNTHETIC-POTENTIAL\n", encoding="utf-8"
        )
        decks = []
        for case_name in ("alpha", "beta", "gamma"):
            deck = source / "decks" / f"case-{case_name}.inp"
            deck.write_text(CP2K_DECK.format(case_name=case_name), encoding="utf-8")
            decks.append(deck)
        return source, structure

    @staticmethod
    def fake_linter(deck_path, dependency_paths, cp2k_version):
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

    def import_three_decks(self, root: Path):
        source, structure = self.make_source(root)
        return UserSuppliedPackage.import_package(
            source,
            structure_file=structure,
            input_files=sorted((source / "decks").glob("*.inp")),
            store_root=root / "packages",
            project_id="project-fixture",
            run_id="source-run-fixture",
            imported_by="test-owner",
        )

    def fake_artifact_registration(self, package, report, artifact_ids):
        structure_path = package.manifest["structure_path"]
        file_ids = {key: value for key, value in artifact_ids.items() if key != structure_path}
        structure_sha = report["structure"]["sha256"]
        return UserSuppliedArtifactRegistration(
            file_artifact_ids=file_ids,
            structure_object_ref={
                "object_type": "DataAnalysisArtifact",
                "object_id": "ART-STRUCTURE",
                "schema_version": "1.0.0",
                "sha256": structure_sha,
            },
            structure_locator={
                "source_system": "Data_analysis",
                "data_analysis_project_root": str(package.package_path.parent),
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
            structure_custody_root=str(package.package_path.parent),
            structure_artifact_record_path="project/run/structure_artifact.json",
            structure_artifact_record_sha256="b"*64,
            structure_validation_report_path="project/run/validation.json",
            structure_validation_report_sha256="d"*64,
            structure_binding_path="project/run/binding.json",
            structure_binding_sha256="e"*64,
        )

    def validated_authorized_package(self, root: Path, *, real_adapter: bool = False):
        package = self.import_three_decks(root)
        target = {"backend": "ucas", "resources": {"profile": "fixture-small"}}
        if real_adapter:
            workspace = root / "data-analysis"
            active = root / "active-project"
            workspace.mkdir()
            active.mkdir()
            runtime = {
                "execution": target,
                "active_project_root": str(active),
                "data_analysis": {"project_root": str(workspace), "source_root": ""},
                "chem_scitoolkit": {"source_root": ""},
                "hpc_backends": {
                    "ucas": {
                        "enabled": True,
                        "command": [sys.executable, "-c", "pass"],
                        "timeout_seconds": 5,
                    }
                },
                "resource_profiles": {"fixture-small": {"backend_id": "ucas", "nodes": 1}},
            }
            cp2k_version = "2025.2"

            def linter(deck_path, dependency_paths, selected_version):
                result = self.fake_linter(deck_path, dependency_paths, selected_version)
                result["cp2k_executable_path"] = "/opt/cp2k/2025.2/bin/cp2k.psmp"
                result["cp2k_executable_sha256"] = "c" * 64
                return result
        else:
            runtime = {
                "execution": target,
                "hpc_backends": {"ucas": {"enabled": True}},
                "resource_profiles": {"fixture-small": {"nodes": 1}},
            }
            cp2k_version = "test-version"
            linter = self.fake_linter
        report = package.validate(
            cp2k_version=cp2k_version,
            linter=linter,
            execution_target=target,
            structure_target_id="target-fixture",
        )
        self.assertEqual(report["status"], "READY_FOR_USER_CONFIRMATION")
        self.assertEqual(
            [case["stages"] for case in report["cases"]],
            [
                {
                    "PARSED": "PASS",
                    "DEPENDENCIES_RESOLVED": "PASS",
                    "STRUCTURE_MATCHED": "PASS",
                    "VERSION_COMPATIBLE": "PASS",
                }
            ] * 3,
        )
        authorization = package.confirm_execution(
            report,
            runtime_config=runtime,
            actor="test-owner",
            confirm_exact_package=True,
        )
        return package, runtime, report, authorization

    def test_module_uri_executable_identity_validates_confirms_and_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = self.import_three_decks(root)
            target = {"backend": "ucas", "resources": {"profile": "fixture-small"}}
            runtime = {
                "execution": target,
                "hpc_backends": {"ucas": {"enabled": True}},
                "resource_profiles": {"fixture-small": {"nodes": 1}},
            }
            module_uri = "module://cp2k%2F2025.2/cp2k.psmp"

            def module_uri_linter(deck_path, dependency_paths, cp2k_version):
                result = self.fake_linter(deck_path, dependency_paths, cp2k_version)
                result["cp2k_executable_path"] = module_uri
                return result

            report = package.validate(
                cp2k_version="test-version",
                linter=module_uri_linter,
                execution_target=target,
                structure_target_id="module-uri-target",
            )
            self.assertEqual(report["status"], "READY_FOR_USER_CONFIRMATION")
            self.assertTrue(all(
                case["stages"]["VERSION_COMPATIBLE"] == "PASS"
                and case["linter"]["cp2k_executable_path"] == module_uri
                for case in report["cases"]
            ))

            authorization = package.confirm_execution(
                report,
                runtime_config=runtime,
                actor="test-owner",
                confirm_exact_package=True,
            )
            package.verify_execution_authorization(
                authorization, runtime_config=runtime, report=report,
            )

            artifact_ids = {package.manifest["structure_path"]: "ART-STRUCTURE"}
            for index, case in enumerate(report["cases"], start=1):
                artifact_ids[case["deck_path"]] = f"ART-DECK-{index}"
                for dependency in case["dependencies"]:
                    artifact_ids[dependency["path"]] = "ART-DEP-" + dependency["sha256"][:12]
            registration = self.fake_artifact_registration(package, report, artifact_ids)
            plan, tasks = package.build_workflow(
                report, authorization, runtime_config=runtime,
                project_root=root, artifact_registration=registration,
            )
            store = WorkflowStore(root / "module-uri-workflow.sqlite")
            try:
                adapter = FakeUserSuppliedAdapter()
                controller = WorkflowController(store, adapter)
                workflow_run_id = controller.create_user_supplied(plan, tasks)
                self.assertEqual(controller.run(workflow_run_id, plan), "COMPLETED")
                self.assertEqual(len(adapter.preflights), len(report["cases"]))
                self.assertEqual(len(adapter.executions), len(report["cases"]))
            finally:
                store.close()

    def test_invalid_executable_identity_and_missing_sha_fail_closed(self):
        invalid_identities = (
            ("empty path", "", "c" * 64),
            ("relative path", "cp2k.psmp", "c" * 64),
            ("module URI with whitespace", "module://cp2k%2F2025.2/cp2k psmp", "c" * 64),
            ("module URI with parent traversal", "module://cp2k/../2025.2/cp2k.psmp", "c" * 64),
            ("module URI with control character", "module://cp2k/2025.2/\x00cp2k.psmp", "c" * 64),
            ("missing executable SHA", "module://cp2k%2F2025.2/cp2k.psmp", None),
            ("uppercase executable SHA", "module://cp2k%2F2025.2/cp2k.psmp", "C" * 64),
        )
        for index, (label, executable_path, executable_sha) in enumerate(invalid_identities):
            with self.subTest(identity=label), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                package = self.import_three_decks(root)
                target = {"backend": "ucas", "resources": {"profile": "fixture-small"}}
                runtime = {
                    "execution": target,
                    "hpc_backends": {"ucas": {"enabled": True}},
                    "resource_profiles": {"fixture-small": {"nodes": 1}},
                }

                def invalid_linter(deck_path, dependency_paths, cp2k_version):
                    result = self.fake_linter(deck_path, dependency_paths, cp2k_version)
                    result["cp2k_executable_path"] = executable_path
                    if executable_sha is None:
                        result.pop("cp2k_executable_sha256", None)
                    else:
                        result["cp2k_executable_sha256"] = executable_sha
                    return result

                report = package.validate(
                    cp2k_version="test-version",
                    linter=invalid_linter,
                    execution_target=target,
                    structure_target_id=f"invalid-identity-{index}",
                )
                self.assertEqual(report["status"], "BLOCKED")
                self.assertEqual(report["cases"][0]["stages"]["VERSION_COMPATIBLE"], "BLOCKED")
                with self.assertRaises(UserSuppliedPackageError):
                    package.confirm_execution(
                        report,
                        runtime_config=runtime,
                        actor="test-owner",
                        confirm_exact_package=True,
                    )

    def test_electronic_property_energy_deck_uses_authorized_user_supplied_submit_path(self):
        from pipeline_contracts.cp2k_input_policy import apply_cp2k_electronic_properties_policy

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, structure = self.make_source(root)
            deck = source / "decks" / "case-alpha.inp"
            generated = apply_cp2k_electronic_properties_policy(
                CP2K_DECK.format(case_name="alpha"),
                base_dir=deck.parent,
                pdos=True,
                pdos_nlumo=4,
                ldos_groups=[
                    {"group_label": "all-atoms", "atom_indices_1based": [1]},
                ],
                e_density_cube=True,
                v_hartree_cube=True,
                molden=True,
            )
            deck.write_text(generated["deck"], encoding="utf-8")
            self.assertIn("&E_DENSITY_CUBE", generated["deck"])
            self.assertIn("&V_HARTREE_CUBE", generated["deck"])
            self.assertIn("&MO_MOLDEN", generated["deck"])
            self.assertNotIn("&E_DENSITY_SPIN", generated["deck"])

            package = UserSuppliedPackage.import_package(
                source,
                structure_file=structure,
                input_files=[deck],
                store_root=root / "electronic-packages",
                project_id="electronic-user-supplied-project",
                run_id="electronic-user-supplied-run",
                imported_by="test-owner",
            )
            target = {"backend": "ucas", "resources": {"profile": "fixture-small"}}
            runtime = {
                "execution": target,
                "hpc_backends": {"ucas": {"enabled": True}},
                "resource_profiles": {"fixture-small": {"nodes": 1}},
            }
            report = package.validate(
                cp2k_version="2025.2",
                linter=self.fake_linter,
                execution_target=target,
                structure_target_id="electronic-target",
            )
            self.assertEqual(report["status"], "READY_FOR_USER_CONFIRMATION")
            self.assertEqual(report["cases"][0]["run_type"], "ENERGY")
            self.assertEqual(report["cases"][0]["workflow_operation"], "cp2k.energy")
            authorization = package.confirm_execution(
                report,
                runtime_config=runtime,
                actor="test-owner",
                confirm_exact_package=True,
            )
            artifact_ids = {package.manifest["structure_path"]: "ART-STRUCTURE"}
            artifact_ids[report["cases"][0]["deck_path"]] = "ART-ELECTRONIC-DECK"
            for dependency in report["cases"][0]["dependencies"]:
                artifact_ids[dependency["path"]] = "ART-DEP-" + dependency["sha256"][:12]
            registration = self.fake_artifact_registration(package, report, artifact_ids)
            plan, tasks = package.build_workflow(
                report,
                authorization,
                runtime_config=runtime,
                project_root=root,
                artifact_registration=registration,
            )
            self.assertEqual(plan.calculations[0]["operation"], "cp2k.energy")
            self.assertEqual(tasks[0]["user_supplied_input_handoff"]["deck_sha256"], report["cases"][0]["deck_sha256"])

            adapter = FakeUserSuppliedAdapter()
            store = WorkflowStore(root / "electronic-user-supplied.sqlite")
            controller = WorkflowController(store, adapter)
            workflow_run_id = controller.create_user_supplied(plan, tasks)
            self.assertEqual(controller.run(workflow_run_id, plan), "COMPLETED")
            self.assertEqual(adapter.executions[0][1], report["cases"][0]["deck_sha256"])
            self.assertEqual(store.tasks(workflow_run_id)[0]["operation"], "cp2k.energy")
            store.close()

    def test_vibrational_analysis_is_registered_and_runs_through_authorized_user_supplied_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, structure = self.make_source(root)
            deck = source / "decks" / "case-alpha.inp"
            vibration_deck = CP2K_DECK.format(case_name="alpha").replace(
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
            package = UserSuppliedPackage.import_package(
                source,
                structure_file=structure,
                input_files=[deck],
                store_root=root / "vibrational-packages",
                project_id="vibrational-user-supplied-project",
                run_id="vibrational-user-supplied-run",
                imported_by="test-owner",
            )
            target = {"backend": "ucas", "resources": {"profile": "fixture-small"}}
            runtime = {
                "execution": target,
                "hpc_backends": {"ucas": {"enabled": True}},
                "resource_profiles": {"fixture-small": {"nodes": 1}},
            }
            report = package.validate(
                cp2k_version="2025.2",
                linter=self.fake_linter,
                execution_target=target,
                structure_target_id="vibrational-target",
            )
            self.assertEqual(report["status"], "READY_FOR_USER_CONFIRMATION")
            case = report["cases"][0]
            self.assertEqual(case["run_type"], "VIBRATIONAL_ANALYSIS")
            self.assertEqual(case["workflow_operation"], "cp2k.vibrational_analysis")
            self.assertEqual(case["vibrational_analysis_output"], "case-alpha.vibLog")

            authorization = package.confirm_execution(
                report,
                runtime_config=runtime,
                actor="test-owner",
                confirm_exact_package=True,
            )
            artifact_ids = {package.manifest["structure_path"]: "ART-STRUCTURE"}
            artifact_ids[case["deck_path"]] = "ART-VIBRATIONAL-DECK"
            for dependency in case["dependencies"]:
                artifact_ids[dependency["path"]] = "ART-DEP-" + dependency["sha256"][:12]
            registration = self.fake_artifact_registration(package, report, artifact_ids)
            plan, tasks = package.build_workflow(
                report,
                authorization,
                runtime_config=runtime,
                project_root=root,
                artifact_registration=registration,
            )
            self.assertEqual(plan.calculations[0]["operation"], "cp2k.vibrational_analysis")
            self.assertEqual(
                plan.calculations[0]["output_files"]["vibrational_analysis"],
                "case-alpha.vibLog",
            )
            self.assertIn("case-alpha.vibLog", tasks[0]["expected_outputs"])

            adapter = FakeUserSuppliedAdapter()
            store = WorkflowStore(root / "vibrational-user-supplied.sqlite")
            controller = WorkflowController(store, adapter)
            workflow_run_id = controller.create_user_supplied(plan, tasks)
            self.assertEqual(controller.run(workflow_run_id, plan), "COMPLETED")
            self.assertEqual(adapter.preflights, [(tasks[0]["task_id"], case["case_id"])])
            self.assertEqual(len(adapter.executions), 1)
            self.assertEqual(store.tasks(workflow_run_id)[0]["operation"], "cp2k.vibrational_analysis")
            store.close()

    def test_byte_preserving_import_validates_and_confirms_three_independent_decks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package, runtime, report, authorization = self.validated_authorized_package(root)

            self.assertEqual(package.manifest["source_kind"], "USER_SUPPLIED")
            self.assertEqual(len(report["cases"]), 3)
            self.assertEqual(
                {case["deck_path"] for case in report["cases"]},
                {"decks/case-alpha.inp", "decks/case-beta.inp", "decks/case-gamma.inp"},
            )
            manifest_entries = {item["path"]: item for item in package.manifest["files"]}
            for relative, entry in manifest_entries.items():
                stored = package.package_path / relative
                self.assertEqual(stored.stat().st_size, entry["size_bytes"])
                import hashlib
                self.assertEqual(hashlib.sha256(stored.read_bytes()).hexdigest(), entry["sha256"])

            package.verify_execution_authorization(
                authorization, runtime_config=runtime, report=report,
            )
            artifact_ids = {package.manifest["structure_path"]: "ART-STRUCTURE"}
            for index, case in enumerate(report["cases"], start=1):
                artifact_ids[case["deck_path"]] = f"ART-DECK-{index}"
                for dependency in case["dependencies"]:
                    artifact_ids[dependency["path"]] = "ART-DEP-" + dependency["sha256"][:12]
            registration = self.fake_artifact_registration(package, report, artifact_ids)
            plan, tasks = package.build_workflow(
                report, authorization, runtime_config=runtime,
                project_root=root, artifact_registration=registration,
            )
            self.assertEqual(len(tasks), 3)
            self.assertEqual(len({task["task_id"] for task in tasks}), 3)
            self.assertEqual(plan.structure["object_ref"], registration.structure_object_ref)
            calculation_inputs = [task["calculation_input"] for task in tasks]
            self.assertEqual(len({item["input_id"] for item in calculation_inputs}), 3)
            for task in tasks:
                calculation_input = task["calculation_input"]
                handoff = task["user_supplied_input_handoff"]
                self.assertEqual(calculation_input["run_id"], handoff["project_run_id"])
                self.assertEqual(calculation_input["target_id"], handoff["structure_target_id"])
                self.assertEqual(calculation_input["source"]["project_id"], handoff["project_id"])
                self.assertEqual(calculation_input["source"]["structure_target_id"], handoff["structure_target_id"])
                self.assertEqual(calculation_input["file"]["sha256"], handoff["deck_sha256"])
                self.assertEqual(calculation_input["file"]["artifact_id"], handoff["deck_artifact_id"])
                self.assertNotIn("authorization_id", calculation_input["source"])
                self.assertNotIn("authorization_digest", calculation_input["source"])
                self.assertEqual(task["input"]["object_ref"], registration.structure_object_ref)
                self.assertEqual(handoff["structure_object_ref"], registration.structure_object_ref)
                self.assertEqual(handoff["structure_source_artifact_id"], "STR-STRUCTURE")
                self.assertEqual(handoff["structure_target_id"], report["structure_target_id"])
                self.assertEqual(handoff["structure_artifact_record_sha256"], "b"*64)
            self.assertTrue(all(task["dependencies"] == [] for task in tasks))
            self.assertEqual(
                {task["user_supplied_input_handoff"]["deck_path"] for task in tasks},
                {"decks/case-alpha.inp", "decks/case-beta.inp", "decks/case-gamma.inp"},
            )
            self.assertEqual(plan.metadata["source_kind"], "USER_SUPPLIED")
            self.assertNotIn("ModelRecipe", json.dumps(plan.as_dict()))
            self.assertNotIn("model_approval", json.dumps(plan.as_dict()).lower())

    def test_data_analysis_registration_uses_canonical_structure_object_ref_and_original_inputs(self):
        import hashlib
        import shutil

        class FakeDataAnalysis:
            def __init__(self):
                self.records = {}
                self.paths = {}
                self.calls = []

            def register_inputs(self, project_root, input_path, *, source_class, received_from):
                root = Path(project_root)
                source = Path(input_path)
                artifact_id = "ART-" + hashlib.sha256((str(source) + str(len(self.calls))).encode()).hexdigest()[:16].upper()
                destination = root / "data" / "original_received" / artifact_id / source.name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
                record = {
                    "schema_version": "1.0.0",
                    "artifact_id": artifact_id,
                    "custody_class": "original_as_received",
                    "source_class": source_class,
                    "received_from": received_from,
                    "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
                    "size_bytes": destination.stat().st_size,
                    "format_id": "cp2k_input" if source.suffix == ".inp" else None,
                }
                self.records[artifact_id] = record
                self.paths[artifact_id] = destination
                registry = root / "registry" / "artifacts"
                registry.mkdir(parents=True, exist_ok=True)
                (registry / f"{artifact_id}.json").write_text(
                    json.dumps(record, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                self.calls.append((str(source), source_class, received_from))
                return {"registered_count":1,"artifact_ids":[artifact_id],"failures":[]}

            def resolve_artifact_path(self, project_root, artifact_id):
                return self.paths[artifact_id]

            def read_artifact_record(self, project_root, artifact_id):
                return self.records[artifact_id]

        class FakeStructureRegistrar:
            def __init__(self, api, package, target_id, workspace):
                self.api = api
                self.package = package
                self.target_id = target_id
                self.workspace = workspace
                self.cached_result = None

            def register_with_provenance(self, artifact, report, binding):
                if self.cached_result is not None:
                    return self.cached_result
                expected_sha = next(
                    item["sha256"] for item in self.package.manifest["files"]
                    if item["path"] == self.package.manifest["structure_path"]
                )
                scope = {
                    "project_id": self.package.manifest["project_id"],
                    "project_run_id": self.package.manifest["run_id"],
                    "target_id": self.target_id,
                }
                provenance = {
                    **scope,
                    "source_type":"USER_SUPPLIED",
                    "structure_artifact_id":artifact["artifact_id"],
                    "source_sha256":expected_sha,
                    "validation_report_id":"SVR-TEST",
                    "validation_report_sha256":"d"*64,
                    "binding_id":"STB-TEST",
                    "binding_sha256":"e"*64,
                    "derived_structure_sha256":"f"*64,
                    "structure_fingerprint_sha256":"a"*64,
                }
                marker_payload = {
                    **scope,
                    "source_type":"USER_SUPPLIED",
                    "source_sha256":expected_sha,
                    "derived_structure_sha256":provenance["derived_structure_sha256"],
                    "structure_fingerprint_sha256":provenance["structure_fingerprint_sha256"],
                }
                marker = "pipeline-structure-artifact-bridge/1:" + json.dumps(
                    marker_payload,ensure_ascii=False,sort_keys=True,separators=(",",":")
                )
                source_path = self.package.package_path / self.package.manifest["structure_path"]
                receipt = self.api.register_inputs(
                    str(self.workspace), str(source_path),
                    source_class="other", received_from=marker,
                )
                artifact_id = receipt["artifact_ids"][0]
                resolved = Path(
                    self.api.resolve_artifact_path(str(self.workspace), artifact_id)
                ).resolve(strict=True)
                record = self.api.read_artifact_record(str(self.workspace),artifact_id)
                self.cached_result = {
                    "registration_status":"REGISTERED",
                    "object_ref":{
                        "object_type":"DataAnalysisArtifact",
                        "object_id":artifact_id,
                        "schema_version":record["schema_version"],
                        "sha256":expected_sha,
                    },
                    "locator":{
                        "source_system":"Data_analysis",
                        "data_analysis_project_root":str(self.workspace),
                        "resolved_path":str(resolved),
                    },
                    "provenance":provenance,
                }
                return self.cached_result

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package, runtime, report, authorization = self.validated_authorized_package(root, real_adapter=True)
            workspace = Path(runtime["data_analysis"]["project_root"])
            api = FakeDataAnalysis()
            registrar = FakeStructureRegistrar(api,package,report["structure_target_id"],workspace)
            structure_sha = report["structure"]["sha256"]
            handoff = {
                "route":"USER_SUPPLIED_STRUCTURE_IMPORT",
                "builder_invocations":0,
                "artifact":{
                    "artifact_id":"STR-TEST",
                    "source_type":"USER_SUPPLIED",
                    "project_id":package.manifest["project_id"],
                    "project_run_id":package.manifest["run_id"],
                    "target_id":report["structure_target_id"],
                    "sha256":structure_sha,
                    "size_bytes":(package.package_path/package.manifest["structure_path"]).stat().st_size,
                    "artifact_record_path":"project-fixture/run-fixture/structure_artifact.json",
                    "record_sha256":"b"*64,
                },
                "validation_report":{
                    "artifact_sha256":structure_sha,
                    "derived_structure_sha256":"f"*64,
                    "structure_fingerprint_sha256":"a"*64,
                    "validation_report_path":"project-fixture/run-fixture/validation.json",
                    "report_sha256":"d"*64,
                },
                "binding":{
                    "binding_path":"project-fixture/run-fixture/binding.json",
                    "binding_sha256":"e"*64,
                },
            }
            custody_root = root / "structure-custody"
            custody_documents = (
                ("project-fixture/run-fixture/structure_artifact.json", {"record_sha256": "b" * 64}),
                ("project-fixture/run-fixture/validation.json", {"report_sha256": "d" * 64}),
                ("project-fixture/run-fixture/binding.json", {"binding_sha256": "e" * 64}),
            )
            for relative, document in custody_documents:
                path = custody_root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(document), encoding="utf-8")
            registration = package.register_package_artifacts(
                data_analysis_api=api,
                data_analysis_project_root=workspace,
                structure_registrar=registrar,
                structure_handoff=handoff,
                structure_target_id=report["structure_target_id"],
                structure_custody_root=custody_root,
            )
            first_call_count=len(api.calls)
            repeated_registration = package.register_package_artifacts(
                data_analysis_api=api,
                data_analysis_project_root=workspace,
                structure_registrar=registrar,
                structure_handoff=handoff,
                structure_target_id=report["structure_target_id"],
                structure_custody_root=custody_root,
            )
            self.assertEqual(repeated_registration.file_artifact_ids,registration.file_artifact_ids)
            self.assertEqual(repeated_registration.structure_object_ref,registration.structure_object_ref)
            self.assertEqual(len(api.calls),first_call_count)
            expected = {entry["path"] for entry in package.manifest["files"]}
            structure_path = package.manifest["structure_path"]
            self.assertNotIn(structure_path,registration.file_artifact_ids)
            self.assertEqual(set(registration.file_artifact_ids),expected-{structure_path})
            self.assertEqual(registration.structure_object_ref["object_type"],"DataAnalysisArtifact")
            self.assertEqual(registration.structure_object_ref["sha256"],structure_sha)
            self.assertEqual(registration.structure_provenance["structure_artifact_id"],"STR-TEST")
            self.assertEqual(len(api.calls),len(expected))
            self.assertTrue(all(record["custody_class"]=="original_as_received"
                                for record in api.records.values()))
            for relative, artifact_id in registration.file_artifact_ids.items():
                expected_sha = next(item["sha256"] for item in package.manifest["files"]
                                    if item["path"]==relative)
                self.assertEqual(api.records[artifact_id]["sha256"],expected_sha)
                self.assertEqual(hashlib.sha256(api.paths[artifact_id].read_bytes()).hexdigest(),expected_sha)
            structure_id=registration.structure_object_ref["object_id"]
            self.assertEqual(api.records[structure_id]["source_class"],"other")
            self.assertTrue(api.records[structure_id]["received_from"].startswith(
                "pipeline-structure-artifact-bridge/1:"
            ))
            self.assertEqual(hashlib.sha256(api.paths[structure_id].read_bytes()).hexdigest(),structure_sha)
            self.assertFalse(any("derived" in str(path).lower() for path in api.paths.values()))

            # Exercise the production USER_SUPPLIED real adapter from the signed
            # handoff through custody JSON read-back, native validate_input and
            # the normal HPC submit/status path. The HPC callable is synthetic
            # and can never contact a scheduler.
            from types import ModuleType, SimpleNamespace
            from unittest.mock import patch
            from pipeline_contracts.real_workflow import UserSuppliedRealCP2KWorkflowAdapter

            api.list_dft_readers = lambda format_id: [
                {"reader_id": "cp2k-output-tools", "format_id": format_id, "available": True}
            ]
            api.list_dft_operations = lambda: [
                {"operation_id": "dft.artifact.read"},
                {"operation_id": "dft.normalized_result.package"},
            ]
            api.get_dft_operation = lambda operation_id: {"status": "implemented"}

            class FakeDAAdapter:
                def resolve_artifact_path(self, reference):
                    return api.paths[reference.artifact_id]

            class FakeCSTAdapter:
                def _load_components(self):
                    workflows = SimpleNamespace(
                        validate_cp2k_input=lambda *args, **kwargs: None,
                        validate_cp2k_output=lambda *args, **kwargs: None,
                    )
                    return object(), workflows, object()

            class SyntheticNativeHPC:
                def __init__(self):
                    self.validation_calls = []
                    self.submitted_manifest = None

                def preflight(self):
                    return SimpleNamespace(ready=True, capabilities=("stage", "submit"), diagnostics=())

                def validate_user_supplied_input(self, task, verified, *, resource_profile):
                    self.validation_calls.append((task["task_id"], resource_profile))
                    return {
                        "cp2k_executable_path": "/opt/cp2k/2025.2/bin/cp2k.psmp",
                        "cp2k_executable_sha256": "c" * 64,
                        "cp2k_version": "CP2K version 2025.2",
                        "cp2k_check_status": "passed",
                    }

                def stage_inputs(self, manifest):
                    self.submitted_manifest = manifest
                    return SimpleNamespace(stage_reference="synthetic-stage-reference")

                def submit(self, manifest, **kwargs):
                    self.submitted_manifest = manifest
                    return SimpleNamespace(job_id="synthetic-job-001")

                def get_status(self, job):
                    return SimpleNamespace(
                        state=SimpleNamespace(value="RUNNING"),
                        scheduler_state="RUNNING",
                        diagnostics=(),
                    )

                def execution_state(self, task_id):
                    return {"task_id": task_id, "scheduler_state": "RUNNING"}

            plan, tasks = package.build_workflow(
                report, authorization, runtime_config=runtime,
                project_root=workspace, artifact_registration=registration,
            )
            # Match the real Workflow run store boundary: task mappings are
            # serialized to JSON and reloaded before execution/resume.
            task = json.loads(json.dumps(tasks[0], sort_keys=True))
            task_handoff = task["user_supplied_input_handoff"]
            persisted_report_path = (
                package.package_path / "validation_reports"
                / (str(task_handoff["validation_report_digest"]) + ".json")
            )
            persisted_report = json.loads(persisted_report_path.read_text(encoding="utf-8"))
            synthetic_hpc = SyntheticNativeHPC()
            adapter = UserSuppliedRealCP2KWorkflowAdapter(
                plan, workspace, runtime,
                cst_adapter=FakeCSTAdapter(),
                data_analysis_adapter=FakeDAAdapter(),
                hpc_backend=synthetic_hpc,
                data_analysis_api=api,
            )
            bridge_path = (
                "pipeline_contracts.model_plugins.structure.data_analysis_artifact_bridge."
                "make_structure_artifact_registrar"
            )
            with patch(bridge_path, return_value=registrar), patch.dict(
                sys.modules, {"ase": ModuleType("ase")}
            ):
                from pipeline_contracts.user_supplied import canonical_sha256

                report_case = next(
                    item for item in persisted_report["cases"]
                    if item["case_id"] == task_handoff["case_id"]
                )
                expected_task_id = report_case["case_id"] + "-" + canonical_sha256(
                    {"package": package.package_digest, "case": report_case["case_id"]}
                )[:12]
                object_ref = task_handoff["structure_object_ref"]
                task_input = task.get("input") or {}
                parameters = task.get("parameters") or {}
                identity_mismatches = {
                    "task_id": (task.get("task_id"), expected_task_id),
                    "stage_id": (task.get("stage_id"), report_case["case_id"]),
                    "operation": (task.get("operation"), report_case.get("workflow_operation")),
                    "execution_input_mode": (task.get("execution_input_mode"), "USER_SUPPLIED"),
                    "input_artifact_id": (task_input.get("artifact_id"), object_ref.get("object_id")),
                    "input_sha256": (task_input.get("sha256"), task_handoff.get("structure_sha256")),
                    "input_object_ref": (task_input.get("object_ref"), object_ref),
                    "object_ref_keys": (set(object_ref), {"object_type", "object_id", "schema_version", "sha256"}),
                    "object_ref_type": (object_ref.get("object_type"), "DataAnalysisArtifact"),
                    "object_ref_sha256": (object_ref.get("sha256"), task_handoff.get("structure_sha256")),
                    "tool_version": (task.get("tool_version"), persisted_report.get("target_cp2k_version")),
                    "backend": (task.get("backend"), task_handoff.get("backend_id")),
                    "resource_profile": ((task.get("resources") or {}).get("profile"), task_handoff.get("resource_profile")),
                    "multiplicity": (str(parameters.get("multiplicity")), str(report_case.get("multiplicity"))),
                    "charge": (str(parameters.get("charge")), str(report_case.get("charge"))),
                    "key_parameters": (parameters.get("key_parameters") or {}, report_case.get("key_parameters") or {}),
                }
                identity_mismatches = {
                    key: pair for key, pair in identity_mismatches.items() if pair[0] != pair[1]
                }
                self.assertEqual(identity_mismatches, {}, json.dumps(identity_mismatches, default=str))

                verified = adapter._verify_user_supplied_handoff(task, task_handoff)
                self.assertEqual(verified["structure_ref"].artifact_id, structure_id)
                self.assertEqual(verified["case"]["case_id"], task["stage_id"])

                preflight = adapter.preflight_user_supplied(task, task_handoff)
                self.assertTrue(preflight["ready"], preflight.get("reason"))
                self.assertEqual(preflight["status"], "USER_SUPPLIED_TECHNICAL_PREFLIGHT_PASSED")

                result = adapter.execute_user_supplied(task, task_handoff)
                self.assertEqual(result.status, "RUNNING", result.diagnostics)
                self.assertEqual(result.job_id, "synthetic-job-001")

            self.assertGreaterEqual(len(synthetic_hpc.validation_calls), 2)
            self.assertIsNotNone(synthetic_hpc.submitted_manifest)
            self.assertEqual(
                synthetic_hpc.submitted_manifest.payload["source_kind"], "USER_SUPPLIED"
            )
            self.assertEqual(
                synthetic_hpc.submitted_manifest.payload["local_files"][0]["role"], "primary_input"
            )

    def test_three_cases_may_keep_independent_basis_and_dependency_closures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, structure = self.make_source(root)
            alternate_basis = source / "basis" / "BASIS_ALTERNATE"
            alternate_basis.write_text(
                "X SYNTHETIC-BASIS\n",encoding="utf-8",
            )
            middle = source / "decks" / "case-beta.inp"
            middle.write_text(
                middle.read_text(encoding="utf-8").replace(
                    "../basis/BASIS_LIBRARY", "../basis/BASIS_ALTERNATE",
                ),
                encoding="utf-8",
            )
            package = UserSuppliedPackage.import_package(
                source,structure_file=structure,
                input_files=sorted((source/"decks").glob("*.inp")),
                store_root=root/"packages",project_id="per-case-dependencies",
                run_id="per-case-run",imported_by="tester",
            )
            target={"backend":"ucas","resources":{"profile":"fixture-small"}}
            runtime={
                "execution":target,
                "hpc_backends":{"ucas":{"enabled":True}},
                "resource_profiles":{"fixture-small":{"nodes":1}},
            }
            report=package.validate(
                cp2k_version="test-version",linter=self.fake_linter,
                execution_target=target,structure_target_id="per-case-target",
            )
            self.assertEqual(report["status"],"READY_FOR_USER_CONFIRMATION")
            by_deck={case["deck_path"]:case for case in report["cases"]}
            self.assertIn("basis/BASIS_ALTERNATE",{
                item["path"] for item in by_deck["decks/case-beta.inp"]["dependencies"]
            })
            self.assertNotIn("basis/BASIS_ALTERNATE",{
                item["path"] for item in by_deck["decks/case-alpha.inp"]["dependencies"]
            })
            authorization=package.confirm_execution(
                report,runtime_config=runtime,actor="tester",
                confirm_exact_package=True,
            )
            artifact_ids={package.manifest["structure_path"]:"ART-STRUCTURE"}
            for index,case in enumerate(report["cases"],start=1):
                artifact_ids[case["deck_path"]]=f"ART-DECK-{index}"
                for dependency in case["dependencies"]:
                    artifact_ids[dependency["path"]]="ART-DEP-"+dependency["sha256"][:12]
            registration=self.fake_artifact_registration(package,report,artifact_ids)
            plan,tasks=package.build_workflow(
                report,authorization,runtime_config=runtime,
                project_root=root,artifact_registration=registration,
            )
            self.assertEqual(len(tasks),3)
            self.assertEqual(len({task["task_id"] for task in tasks}),3)
            handoffs={task["stage_id"]:task["user_supplied_input_handoff"]
                      for task in tasks}
            beta_case_id=by_deck["decks/case-beta.inp"]["case_id"]
            alpha_case_id=by_deck["decks/case-alpha.inp"]["case_id"]
            self.assertIn("basis/BASIS_ALTERNATE",{
                item["path"] for item in handoffs[beta_case_id]["dependencies"]
            })
            self.assertNotIn("basis/BASIS_ALTERNATE",{
                item["path"] for item in handoffs[alpha_case_id]["dependencies"]
            })
            case_dependencies=plan.metadata["case_dependencies"]
            self.assertTrue(any(
                item["case_id"]==beta_case_id and item["role"]=="basis"
                and item["relative_path"]=="basis/BASIS_ALTERNATE"
                for item in case_dependencies
            ))

    def test_workflow_executes_three_decks_without_generated_geo_opt_energy_expansion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package, runtime, report, authorization = self.validated_authorized_package(root)
            artifact_ids = {package.manifest["structure_path"]: "ART-STRUCTURE"}
            for index, case in enumerate(report["cases"], start=1):
                artifact_ids[case["deck_path"]] = f"ART-DECK-{index}"
                for dependency in case["dependencies"]:
                    artifact_ids[dependency["path"]] = "ART-DEP-" + dependency["sha256"][:12]
            registration = self.fake_artifact_registration(package, report, artifact_ids)
            plan, tasks = package.build_workflow(
                report, authorization, runtime_config=runtime,
                project_root=root, artifact_registration=registration,
            )
            adapter = FakeUserSuppliedAdapter()
            store = WorkflowStore(root / "workflow.sqlite")
            controller = WorkflowController(store, adapter)
            workflow_run_id = controller.create_user_supplied(plan, tasks)
            repeated_workflow_run_id = controller.create_user_supplied(plan, tasks)
            self.assertEqual(repeated_workflow_run_id, workflow_run_id)
            self.assertEqual(len(store.tasks(workflow_run_id)), 3)

            self.assertEqual(controller.run(workflow_run_id, plan), "COMPLETED")
            persisted = store.tasks(workflow_run_id)
            self.assertEqual(len(persisted), 3)
            self.assertEqual([row["status"] for row in persisted], ["COMPLETED"] * 3)
            self.assertEqual(len(adapter.preflights), 3)
            self.assertEqual(len(adapter.executions), 3)
            self.assertTrue(
                all(json.loads(row["result_json"])["scientific_qc"] == "NOT_ASSESSED" for row in persisted)
            )
            self.assertTrue(
                all(json.loads(row["result_json"])["scientific_approval"] == "NOT_CLAIMED" for row in persisted)
            )
            self.assertFalse(any(row["operation"] == "cp2k.geo_opt" for row in persisted))
            events = [row["event"] for row in store.events(workflow_run_id)]
            self.assertEqual(events.count("USER_SUPPLIED_CASE_COMPLETED"), 3)
            self.assertNotIn("DYNAMIC_TASK_ADDED", events)
            store.close()

    def test_modified_calculation_input_blocks_before_user_adapter_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package, runtime, report, authorization = self.validated_authorized_package(root)
            artifact_ids = {package.manifest["structure_path"]: "ART-STRUCTURE"}
            for index, case in enumerate(report["cases"], start=1):
                artifact_ids[case["deck_path"]] = f"ART-DECK-{index}"
                for dependency in case["dependencies"]:
                    artifact_ids[dependency["path"]] = "ART-DEP-" + dependency["sha256"][:12]
            registration = self.fake_artifact_registration(package, report, artifact_ids)
            plan, tasks = package.build_workflow(
                report, authorization, runtime_config=runtime,
                project_root=root, artifact_registration=registration,
            )
            tasks[0]["calculation_input"]["file"]["path"] += ".tampered"
            adapter = FakeUserSuppliedAdapter()
            store = WorkflowStore(root / "tampered-calculation-input.sqlite")
            controller = WorkflowController(store, adapter)
            run_id = controller.create_user_supplied(plan, tasks)

            self.assertEqual(controller.run(run_id, plan), "BLOCKED")
            self.assertEqual(adapter.preflights, [])
            self.assertEqual(adapter.executions, [])
            persisted = store.tasks(run_id)
            self.assertEqual(persisted[0]["status"], "BLOCKED")
            events = [item["event"] for item in store.events(run_id)]
            self.assertIn("USER_SUPPLIED_HANDOFF_INVALID", events)
            store.close()

    def test_user_mode_marker_alone_cannot_bypass_generated_energy_analysis(self):
        class GeneratedModeAdapter(FakeUserSuppliedAdapter):
            def __init__(self):
                super().__init__()
                self.analysis_calls = 0

            def preflight(self, task):
                return {"ready": True, "status": "MOCK_GENERATED_PREFLIGHT"}

            def execute(self, task, existing_job_id=None, **kwargs):
                return ExecutionResult(
                    status="COMPLETED",
                    job_id=existing_job_id or "generated-" + task["task_id"],
                    scheduler_state="COMPLETED",
                    application_exit_code=0,
                    output_artifacts=({
                        "artifact_id": "generated-output-" + task["task_id"],
                        "sha256": "d" * 64,
                        "kind": "cp2k_output",
                    },),
                    execution_mode="mock",
                )

            def analyze(self, task, artifacts):
                self.analysis_calls += 1
                return ExecutionResult(
                    status="COMPLETED",
                    analysis_run_id="analysis-existing-route",
                    evidence_package_id="evidence-existing-route",
                    execution_mode="mock",
                )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = UserSuppliedWorkflowPlan(
                plan_id="generated-route-regression",
                project_root=str(root),
                structure={"artifact_id":"ART-STRUCTURE"},
                method={},
                calculations=({"id":"energy-case","operation":"cp2k.energy","tool_version":"test-version",
                               "output_files":{"cp2k_output":"cp2k.out"}},),
                execution={"backend":"ucas","resources":{"profile":"fixture-small"}},
                analysis={"operation":"dft.artifact.read"},
                scientific_question="Generated route regression fixture",
                metadata={},
            )
            task = {
                "task_id":"generated-energy-regression",
                "stage_id":"energy-case",
                "operation":"cp2k.energy",
                "dependencies":[],
                "input":{"artifact_id":"ART-STRUCTURE","sha256":"a"*64},
                "parameters":{"source_kind":"USER_SUPPLIED","package_digest":"synthetic",
                              "deck_sha256":"b"*64,"run_type":"ENERGY"},
                "parameter_hash":"c"*64,
                "input_hash":"a"*64,
                "tool_version":"test-version",
                "backend":"ucas",
                "resources":{"profile":"fixture-small"},
                "expected_outputs":["cp2k_output"],
                "execution_input_mode":"USER_SUPPLIED",
                "user_supplied_input_handoff":{"source_kind":"USER_SUPPLIED","case_id":"energy-case"},
                "status":"PENDING",
            }
            adapter = GeneratedModeAdapter()
            store = WorkflowStore(root / "generated-route.sqlite")
            run_id = store.create_run(plan, adapter.execution_mode)
            store.add_task(run_id, task)
            controller = WorkflowController(store, adapter)
            self.assertEqual(controller.run(run_id, plan), "COMPLETED")
            self.assertEqual(adapter.analysis_calls, 1)
            events = [item["event"] for item in store.events(run_id)]
            self.assertNotIn("USER_SUPPLIED_CASE_COMPLETED", events)
            store.close()

    def test_execution_authorization_is_invalidated_by_runtime_or_package_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package, runtime, report, authorization = self.validated_authorized_package(root)

            changed_runtime = json.loads(json.dumps(runtime))
            changed_runtime["execution"]["resources"]["profile"] = "different-profile"
            with self.assertRaises(UserSuppliedPackageError):
                package.verify_execution_authorization(
                    authorization, runtime_config=changed_runtime, report=report,
                )

            basis = package.package_path / "basis" / "BASIS_LIBRARY"
            basis.write_text("modified after user confirmation\n", encoding="utf-8")
            with self.assertRaises(UserSuppliedPackageError):
                package.verify_execution_authorization(
                    authorization, runtime_config=runtime, report=report,
                )

    def test_single_user_authored_deck_needs_no_pipeline_builder_or_owner_objects(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, structure = self.make_source(root)
            deck = source / "decks" / "case-alpha.inp"
            package = UserSuppliedPackage.import_package(
                source, structure_file=structure, input_files=[deck],
                store_root=root / "packages", project_id="single-project",
                run_id="single-source-run", imported_by="local-owner",
            )
            target = {"backend":"ucas","resources":{"profile":"fixture-small"}}
            runtime = {
                "execution": target,
                "hpc_backends": {"ucas":{"enabled":True}},
                "resource_profiles": {"fixture-small":{"nodes":1}},
            }
            report = package.validate(
                cp2k_version="test-version", linter=self.fake_linter,
                execution_target=target,
                structure_target_id="single-target",
            )
            self.assertEqual(report["status"], "READY_FOR_USER_CONFIRMATION")
            self.assertEqual(len(report["cases"]), 1)
            authorization = package.confirm_execution(
                report, runtime_config=runtime, actor="local-owner",
                confirm_exact_package=True,
            )
            artifact_ids = {package.manifest["structure_path"]:"ART-STRUCTURE",
                            deck.relative_to(source).as_posix():"ART-DECK"}
            for dependency in report["cases"][0]["dependencies"]:
                artifact_ids[dependency["path"]] = "ART-" + dependency["sha256"][:16]
            registration = self.fake_artifact_registration(package, report, artifact_ids)
            plan, tasks = package.build_workflow(
                report, authorization, runtime_config=runtime,
                project_root=root, artifact_registration=registration,
            )
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]["execution_input_mode"], "USER_SUPPLIED")
            self.assertEqual(plan.metadata["source_kind"], "USER_SUPPLIED")
            self.assertEqual(report["scientific_approval"], "NOT_CLAIMED")
            self.assertNotEqual(report["status"], "COMPLETED")
            serialized = json.dumps(plan.as_dict()).lower()
            for forbidden in ("candidateset", "modelrecipe", "decisionrecord", "model_approval", "model_freeze"):
                self.assertNotIn(forbidden.lower(), serialized)

    def test_external_coordinate_file_and_relative_dependency_closure_are_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, structure = self.make_source(root)
            (source / "coords").mkdir()
            (source / "coords" / "positions.xyz").write_text(
                "1\nexternal coordinate fixture\nX 5.0 5.0 5.0\n",
                encoding="utf-8",
            )
            deck = source / "decks" / "case-alpha.inp"
            original = deck.read_text(encoding="utf-8")
            inline = (
                "    &COORD\n"
                "      UNIT ANGSTROM\n"
                "      X 5.0 5.0 5.0\n"
                "    &END COORD"
            )
            external = (
                "    &COORD\n"
                "      COORD_FILE_NAME ../coords/positions.xyz\n"
                "      COORD_FILE_FORMAT XYZ\n"
                "    &END COORD"
            )
            deck.write_text(original.replace(inline, external), encoding="utf-8")
            package = UserSuppliedPackage.import_package(
                source, structure_file=structure, input_files=[deck],
                store_root=root / "packages", project_id="external-coord",
                run_id="external-coord-run", imported_by="tester",
            )
            report = package.validate(
                cp2k_version="test-version", linter=self.fake_linter,
                execution_target={"backend":"ucas","resources":{"profile":"fixture-small"}},
                structure_target_id="external-coordinate-target",
            )
            self.assertEqual(report["status"], "READY_FOR_USER_CONFIRMATION")
            case = report["cases"][0]
            self.assertEqual(case["coordinates_source"], "../coords/positions.xyz")
            self.assertEqual(deck.read_text(encoding="utf-8").count("COORD_FILE_NAME ../coords/positions.xyz"), 1)
            self.assertIn("coords/positions.xyz", [item["path"] for item in case["dependencies"]])
            self.assertEqual(
                package.manifest["deck_dependencies"]["decks/case-alpha.inp"]["resolved_dependency_paths"],
                sorted(item["path"] for item in case["dependencies"]),
            )

    def test_element_and_periodicity_mismatches_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, structure = self.make_source(root)
            deck = source / "decks" / "case-alpha.inp"
            original = deck.read_text(encoding="utf-8")
            bad_element = original.replace("      X 5.0 5.0 5.0", "      Y 5.0 5.0 5.0")
            bad_periodic = bad_element.replace("PERIODIC NONE", "PERIODIC XYZ")
            deck.write_text(bad_periodic, encoding="utf-8")
            package = UserSuppliedPackage.import_package(
                source, structure_file=structure, input_files=[deck],
                store_root=root / "packages", project_id="mismatch",
                run_id="mismatch-run", imported_by="tester",
            )
            report = package.validate(
                cp2k_version="test-version", linter=self.fake_linter,
                execution_target={"backend":"ucas","resources":{"profile":"fixture-small"}},
            )
            self.assertEqual(report["status"], "BLOCKED")
            blockers = " ".join(report["cases"][0]["blockers"])
            self.assertIn("element/order differs", blockers)
            self.assertIn("periodicity differs", blockers)

    def test_confirmation_rejects_forged_or_unpersisted_validation_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = self.import_three_decks(root)
            target = {"backend":"ucas","resources":{"profile":"fixture-small"}}
            runtime = {
                "execution": target,
                "hpc_backends": {"ucas":{"enabled":True}},
                "resource_profiles": {"fixture-small":{"nodes":1}},
            }
            report = package.validate(
                cp2k_version="test-version", linter=self.fake_linter,
                execution_target=target,
                structure_target_id="forged-report-target",
            )
            forged = json.loads(json.dumps(report))
            forged["cases"][0]["run_type"] = "INVALID"
            forged.pop("report_digest")
            from pipeline_contracts.user_supplied import canonical_sha256
            forged["report_digest"] = canonical_sha256(forged)
            with self.assertRaises(UserSuppliedPackageError):
                package.confirm_execution(
                    forged, runtime_config=runtime, actor="test-owner",
                    confirm_exact_package=True,
                )
            with self.assertRaises(UserSuppliedPackageError):
                package.confirm_execution(
                    {**report, "scientific_approval":"APPROVED"},
                    runtime_config=runtime, actor="test-owner",
                    confirm_exact_package=True,
                )

    def test_user_confirmation_must_be_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = self.import_three_decks(root)
            target = {"backend":"ucas","resources":{"profile":"fixture-small"}}
            report = package.validate(
                cp2k_version="test-version", linter=self.fake_linter,
                execution_target=target,
            )
            with self.assertRaises(UserSuppliedPackageError):
                package.confirm_execution(
                    report,
                    runtime_config={"execution":target},
                    actor="test-owner",
                    confirm_exact_package=False,
                )

    def test_structure_mismatch_and_missing_linter_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, structure = self.make_source(root)
            structure.write_text(
                '1\nLattice="10 0 0 0 10 0 0 0 10" Properties=species:S:1:pos:R:3 pbc="F F F"\n'
                "X 5.5 5.0 5.0\n",
                encoding="utf-8",
            )
            package = UserSuppliedPackage.import_package(
                source, structure_file=structure, input_files=sorted((source / "decks").glob("*.inp")),
                store_root=root / "packages", project_id="p", run_id="r", imported_by="owner",
            )
            target = {"backend": "ucas", "resources": {"profile": "fixture-small"}}
            report = package.validate(cp2k_version="test-version", execution_target=target)
            self.assertEqual(report["status"], "BLOCKED")
            self.assertTrue(all(case["status"] == "BLOCKED" for case in report["cases"]))
            self.assertTrue(any("no target-version" in item.lower()
                                for case in report["cases"] for item in case["blockers"]))

    def test_nonperiodic_deck_may_translate_geometry_into_a_different_execution_box(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, structure = self.make_source(root)
            deck = source / "decks" / "case-alpha.inp"
            text = deck.read_text(encoding="utf-8")
            text = text.replace("A 10.0 0.0 0.0", "A 30.0 0.0 0.0")
            text = text.replace("B 0.0 10.0 0.0", "B 0.0 30.0 0.0")
            text = text.replace("C 0.0 0.0 10.0", "C 0.0 0.0 30.0")
            text = text.replace("X 5.0 5.0 5.0", "X 15.0 15.0 15.0")
            deck.write_text(text, encoding="utf-8")
            package = UserSuppliedPackage.import_package(
                source, structure_file=structure, input_files=[deck],
                store_root=root / "packages", project_id="nonperiodic-translation",
                run_id="translation-run", imported_by="tester",
            )
            report = package.validate(
                cp2k_version="test-version", linter=self.fake_linter,
                execution_target={"backend":"ucas","resources":{"profile":"fixture-small"}},
                structure_target_id="translated-target",
            )
            self.assertEqual(report["status"], "READY_FOR_USER_CONFIRMATION")
            comparison = report["cases"][0]["structure_comparison"]
            self.assertEqual(comparison["coordinate_relation"], "RIGID_TRANSLATION")
            self.assertEqual(comparison["translation_angstrom"], [10.0, 10.0, 10.0])
            self.assertEqual(comparison["cell_relation"], "DIFFERENT_NONPERIODIC_EXECUTION_BOX")
            authorization = package.confirm_execution(
                report,
                runtime_config={
                    "execution":{"backend":"ucas","resources":{"profile":"fixture-small"}},
                    "hpc_backends":{"ucas":{"enabled":True}},
                    "resource_profiles":{"fixture-small":{"nodes":1}},
                },
                actor="tester",
                confirm_exact_package=True,
            )
            self.assertEqual(authorization["execution_binding"]["structure_target_id"],"translated-target")

    def test_preview_not_for_execution_decks_cannot_be_authorized(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, structure = self.make_source(root)
            deck = source / "decks" / "case-alpha.inp"
            deck.write_text(
                "# PREVIEW_NOT_FOR_EXECUTION - local parser preview only\n"
                                + deck.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            package = UserSuppliedPackage.import_package(
                source, structure_file=structure, input_files=[deck],
                store_root=root / "packages", project_id="preview-only",
                run_id="preview-only-run", imported_by="tester",
            )
            target = {"backend":"ucas","resources":{"profile":"fixture-small"}}
            report = package.validate(
                cp2k_version="test-version", linter=self.fake_linter,
                execution_target=target, structure_target_id="preview-target",
            )
            self.assertEqual(report["status"], "BLOCKED")
            blockers = " ".join(report["cases"][0]["blockers"])
            self.assertIn("PREVIEW_NOT_FOR_EXECUTION", blockers)
            self.assertNotEqual(report["cases"][0]["status"], "READY_FOR_USER_CONFIRMATION")
            with self.assertRaises(UserSuppliedPackageError):
                package.confirm_execution(
                    report,
                    runtime_config={"execution":target},
                    actor="tester",
                    confirm_exact_package=True,
                )

    def test_wrong_target_cp2k_version_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = self.import_three_decks(root)
            target = {"backend":"ucas","resources":{"profile":"fixture-small"}}

            def wrong_version(deck_path, dependency_paths, cp2k_version):
                result = self.fake_linter(deck_path, dependency_paths, cp2k_version)
                result["cp2k_version"] = "2024.1"
                return result

            report = package.validate(
                cp2k_version="test-version", linter=wrong_version,
                execution_target=target,
            )
            self.assertEqual(report["status"], "BLOCKED")
            self.assertTrue(all(case["stages"]["VERSION_COMPATIBLE"] == "BLOCKED"
                                for case in report["cases"]))
            self.assertTrue(all("parser/version" in " ".join(case["blockers"])
                                for case in report["cases"]))

    def test_invalid_cp2k_keyword_is_blocked_by_target_parser(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = self.import_three_decks(root)
            target = {"backend":"ucas","resources":{"profile":"fixture-small"}}

            def parser_rejects_invalid_keyword(deck_path, dependency_paths, cp2k_version):
                result = self.fake_linter(deck_path, dependency_paths, cp2k_version)
                result.update({
                    "status":"failed",
                    "exit_code":1,
                    "cp2k_check_status":"failed",
                    "cp2k_check_output":"Unknown keyword INVALID_CP2K_KEYWORD at line 12",
                })
                return result

            report = package.validate(
                cp2k_version="test-version",
                linter=parser_rejects_invalid_keyword,
                execution_target=target,
                structure_target_id="invalid-keyword-target",
            )
            self.assertEqual(report["status"],"BLOCKED")
            self.assertTrue(all(case["stages"]["VERSION_COMPATIBLE"]=="BLOCKED"
                                for case in report["cases"]))
            self.assertTrue(all("parser/version" in " ".join(case["blockers"])
                                for case in report["cases"]))
            with self.assertRaises(UserSuppliedPackageError):
                package.confirm_execution(
                    report,
                    runtime_config={"execution":target},
                    actor="test-owner",
                    confirm_exact_package=True,
                )

    def test_missing_basis_and_potential_are_blocked_individually(self):
        for reference in ("../basis/MISSING_BASIS", "../basis/MISSING_POTENTIAL"):
            with self.subTest(reference=reference), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                source, structure = self.make_source(root)
                deck = source / "decks" / "case-alpha.inp"
                original = deck.read_text(encoding="utf-8")
                field = "BASIS_SET_FILE_NAME" if "BASIS" in reference else "POTENTIAL_FILE_NAME"
                original_lines = original.splitlines()
                replaced = [
                    line.split()[0] + " " + reference if line.strip().startswith(field) else line
                    for line in original_lines
                ]
                deck.write_text("\n".join(replaced) + "\n",encoding="utf-8")
                package = UserSuppliedPackage.import_package(
                    source,structure_file=structure,input_files=[deck],
                    store_root=root/"packages",project_id="missing-cp2k-data",
                    run_id="missing-cp2k-data-run",imported_by="tester",
                )
                report = package.validate(
                    cp2k_version="test-version",linter=self.fake_linter,
                    execution_target={"backend":"ucas","resources":{"profile":"fixture-small"}},
                    structure_target_id="missing-data-target",
                )
                self.assertEqual(report["status"],"BLOCKED")
                blockers=" ".join(report["cases"][0]["blockers"]).lower()
                self.assertIn("missing",blockers)
                self.assertIn("DEPENDENCIES_RESOLVED",report["cases"][0]["stages"])
                self.assertEqual(report["cases"][0]["stages"]["DEPENDENCIES_RESOLVED"],"BLOCKED")

    def test_missing_and_traversing_include_references_are_blocked(self):
        for reference in ("../includes/missing.inc", "../../outside.inc"):
            with self.subTest(reference=reference), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                source, structure = self.make_source(root)
                deck = source / "decks" / "case-alpha.inp"
                deck.write_text(
                    deck.read_text(encoding="utf-8").replace(
                        "@INCLUDE ../includes/kind.inc", f"@INCLUDE {reference}",
                    ),
                    encoding="utf-8",
                )
                package = UserSuppliedPackage.import_package(
                    source, structure_file=structure, input_files=[deck],
                    store_root=root / "packages", project_id="bad-include",
                    run_id="bad-include-run", imported_by="tester",
                )
                report = package.validate(
                    cp2k_version="test-version", linter=self.fake_linter,
                    execution_target={"backend":"ucas","resources":{"profile":"fixture-small"}},
                )
                self.assertEqual(report["status"], "BLOCKED")
                blockers = " ".join(report["cases"][0]["blockers"]).lower()
                self.assertTrue("missing" in blockers or "escapes" in blockers or "outside" in blockers)

    def test_ambiguous_relative_include_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, structure = self.make_source(root)
            for kind_path in (source / "decks" / "kind.inc", source / "kind.inc"):
                kind_path.write_text(
                    "&KIND X\n  ELEMENT X\n  BASIS_SET SYNTHETIC-BASIS\n"
                    "  POTENTIAL SYNTHETIC-POTENTIAL\n&END KIND\n",
                    encoding="utf-8",
                )
            deck = source / "decks" / "case-alpha.inp"
            deck.write_text(
                deck.read_text(encoding="utf-8").replace(
                    "@INCLUDE ../includes/kind.inc", "@INCLUDE kind.inc",
                ),
                encoding="utf-8",
            )
            package = UserSuppliedPackage.import_package(
                source, structure_file=structure, input_files=[deck],
                store_root=root / "packages", project_id="ambiguous-include",
                run_id="ambiguous-include-run", imported_by="tester",
            )
            report = package.validate(
                cp2k_version="test-version", linter=self.fake_linter,
                execution_target={"backend":"ucas","resources":{"profile":"fixture-small"}},
            )
            self.assertEqual(report["status"], "BLOCKED")
            self.assertTrue(any("ambiguous" in item.lower()
                                for item in report["cases"][0]["blockers"]))
            relationship = package.manifest["deck_dependencies"]["decks/case-alpha.inp"]
            self.assertEqual(
                set(relationship["candidate_dependency_paths"]),
                {"decks/kind.inc", "kind.inc"},
            )
            manifest_paths = {item["path"] for item in package.manifest["files"]}
            self.assertTrue(set(relationship["candidate_dependency_paths"]).issubset(manifest_paths))

    def test_unicode_and_spaces_in_windows_style_source_paths_are_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "科研 input files with spaces"
            decks = source / "方案 A"
            includes = source / "includes"
            basis = source / "basis"
            for directory in (decks, includes, basis):
                directory.mkdir(parents=True)
            structure = source / "结构 file.extxyz"
            structure.write_text(
                '1\nLattice="10 0 0 0 10 0 0 0 10" Properties=species:S:1:pos:R:3 pbc="F F F"\n'
                "X 5.0 5.0 5.0\n", encoding="utf-8",
            )
            (includes / "kind definition.inc").write_text(
                "&KIND X\n ELEMENT X\n BASIS_SET SYNTHETIC-BASIS\n"
                " POTENTIAL SYNTHETIC-POTENTIAL\n&END KIND\n", encoding="utf-8",
            )
            (basis / "basis library.dat").write_text("X SYNTHETIC-BASIS\n",encoding="utf-8")
            (basis / "potential library.dat").write_text("X SYNTHETIC-POTENTIAL\n",encoding="utf-8")
            deck = decks / "synthetic case-alpha input.inp"
            deck_bytes = CP2K_DECK.format(case_name="alpha").replace(
                "../basis/BASIS_LIBRARY", "\"../basis/basis library.dat\""
            ).replace(
                "../basis/POTENTIAL_LIBRARY", "\"../basis/potential library.dat\""
            ).replace(
                "../includes/kind.inc", "\"../includes/kind definition.inc\""
            ).encode("utf-8")
            deck.write_bytes(deck_bytes)
            package = UserSuppliedPackage.import_package(
                source, structure_file=structure, input_files=[deck],
                store_root=root / "packages", project_id="unicode-project",
                run_id="unicode-run", imported_by="tester",
            )
            report = package.validate(
                cp2k_version="test-version", linter=self.fake_linter,
                execution_target={"backend":"ucas","resources":{"profile":"fixture-small"}},
                structure_target_id="unicode-target",
            )
            self.assertEqual(report["status"], "READY_FOR_USER_CONFIRMATION")
            stored_deck = package.package_path / "方案 A" / "synthetic case-alpha input.inp"
            self.assertEqual(stored_deck.read_bytes(), deck_bytes)
            self.assertTrue(any("科研 input files with spaces" in item["original_filename"] or
                                "结构 file.extxyz" == item["original_filename"]
                                for item in package.manifest["files"]))

    def test_import_rejects_source_path_escape_and_symlink_dependency(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, structure = self.make_source(root)
            outside = root / "outside.inp"
            outside.write_text("&GLOBAL\nRUN_TYPE ENERGY\n&END GLOBAL\n", encoding="utf-8")
            with self.assertRaises(UserSuppliedPackageError):
                UserSuppliedPackage.import_package(
                    source, structure_file=structure, input_files=[outside],
                    store_root=root / "packages", project_id="p", run_id="r", imported_by="owner",
                )

            link = source / "basis" / "LINK_BASIS"
            try:
                link.symlink_to(source / "basis" / "BASIS_LIBRARY")
            except (OSError, NotImplementedError):
                self.skipTest("symlink creation is unavailable in this environment")
            deck = source / "decks" / "case-alpha.inp"
            deck.write_text(CP2K_DECK.format(case_name="alpha").replace(
                "BASIS_LIBRARY", "LINK_BASIS"
            ), encoding="utf-8")
            package = UserSuppliedPackage.import_package(
                source, structure_file=structure, input_files=[deck],
                store_root=root / "packages", project_id="p", run_id="r", imported_by="owner",
            )
            report = package.validate(
                cp2k_version="test-version", linter=self.fake_linter,
                execution_target={"backend":"ucas","resources":{"profile":"fixture-small"}},
            )
            self.assertEqual(report["status"], "BLOCKED")
            self.assertTrue(any("symlink" in item.lower()
                                for case in report["cases"] for item in case["blockers"]))


if __name__ == "__main__":
    unittest.main()
