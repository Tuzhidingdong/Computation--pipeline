from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pipeline_contracts.calculation_plan import CalculationPlan, compile_initial_tasks
from pipeline_contracts.real_workflow import (
    RealCP2KWorkflowAdapter,
    RealMultiEngineWorkflowAdapter,
    UnavailableWorkflowAdapter,
    build_real_workflow_adapter,
)


class OfflineCallableRunner:
    """Exercise the real Pipeline callable client without SSH, Slurm or a cluster."""

    def __init__(self, *, cluster_packages=("MANYBODY", "MOLECULE"), backend_id="ucas"):
        self.cluster_packages = {str(item).upper() for item in cluster_packages}
        self.backend_id = backend_id
        self.requests = []
        self.job_id = "MOCK-ENGINE-JOB-1"

    def __call__(self, argv, **kwargs):
        request_path = Path(argv[-1])
        request = json.loads(request_path.read_text(encoding="utf-8"))
        self.requests.append(request)
        operation = request["operation"]
        engine = request.get("engine_name") or (request.get("package") or {}).get("engine_name")
        package = request.get("package") or {}
        digest = request.get("package_sha256")
        state = "READY"
        outputs = []
        response = {
            "contract_id": "pipeline-hpc-call",
            "contract_version": "1.0.0",
            "backend_id": self.backend_id,
            "operation": operation,
            "invocation_id": request["invocation_id"],
            "state": state,
            "package_sha256": digest,
            "prepared_reference": None,
            "job_reference": None,
            "outputs": outputs,
            "diagnostics": [],
        }

        if operation == "capabilities":
            response["capabilities"] = {
                "supported_operations": [
                    "capabilities", "preflight", "validate_input", "prepare",
                    "submit", "status", "reconcile", "collect",
                ],
                "engine_names": ["cp2k", "orca", "lammps"],
            }
        elif operation == "preflight":
            if engine == "lammps":
                primary = Path(package["inputs"][0]["local_path"])
                deck = primary.read_text(encoding="utf-8")
                required = {"MANYBODY"} if "pair_style eam/alloy" in deck.casefold() else set()
                missing = sorted(required - self.cluster_packages)
                if missing:
                    response["state"] = "BLOCKED"
                    response["diagnostics"] = [{
                        "code": "MISSING_LAMMPS_PACKAGE",
                        "message": "target LAMMPS package whitelist is missing: " + ", ".join(missing),
                        "severity": "error",
                    }]
        elif operation == "validate_input":
            response["state"] = "VALIDATED"
            response["validation"] = {
                "engine_name": engine,
                "input_hashes_verified": True,
                "validation_status": "PASS",
            }
        elif operation == "prepare":
            response["state"] = "PREPARED"
            response["prepared_reference"] = "MOCK-PREPARED-1"
        elif operation == "submit":
            auth = request.get("authorization") or {}
            if (
                auth.get("authorization_ref")
                and auth.get("package_sha256") == digest
                and auth.get("calculation_operation") == package.get("calculation_operation")
            ):
                response["state"] = "SUBMITTED"
                response["job_reference"] = {"opaque_id": self.job_id}
            else:
                response["state"] = "BLOCKED"
                response["diagnostics"] = [{
                    "code": "OWNER_AUTHORIZATION_REQUIRED",
                    "message": "exact package/operation owner authorization is required",
                    "severity": "error",
                }]
        elif operation == "status":
            response["state"] = "COMPLETED"
            response["job_reference"] = {"opaque_id": self.job_id}
            response["scheduler_state"] = "COMPLETED"
            response["application_exit_code"] = 0
        elif operation == "collect":
            response["state"] = "COMPLETED"
            response["job_reference"] = {"opaque_id": self.job_id}
            primary = Path(package["inputs"][0]["local_path"])
            for role in package["requested_outputs"]:
                output_path = primary.parent / f"mock-{role}.out"
                output_path.write_text(f"{engine} mock output for {role}\n", encoding="utf-8")
                data = output_path.read_bytes()
                outputs.append({
                    "artifact_id": "MOCK-OUTPUT-" + role.upper(),
                    "role": role,
                    "format_id": "text",
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "local_path": str(output_path.resolve()),
                    "uri": output_path.resolve().as_uri(),
                })
        else:
            response["state"] = "BLOCKED"
            response["diagnostics"] = [{
                "code": "UNEXPECTED_OPERATION",
                "message": f"unexpected mock operation {operation}",
                "severity": "error",
            }]

        return subprocess.CompletedProcess(
            argv, 0, json.dumps(response, ensure_ascii=False), ""
        )


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _runtime(root: Path) -> dict:
    active = root / "active"
    active.mkdir()
    return {
        "active_project_root": str(active),
        "data_analysis": {"project_root": str(root), "source_root": ""},
        "hpc_backends": {
            "ucas": {
                "enabled": True,
                "protocol": "pipeline_hpc_callable_v1",
                "command": [sys.executable, "-c", "pass"],
                "timeout_seconds": 5,
            }
        },
        "resource_profiles": {"test-ucas-profile": {"backend_id": "ucas"}},
    }


def _orca_plan(root: Path, version: str) -> CalculationPlan:
    dialect = "orca_5" if version.startswith("5.") else "orca_6"
    raw = {
        "schema_version": "1.0",
        "plan_id": "orca-test-" + version.replace(".", "-"),
        "title": "ORCA offline workflow fixture",
        "scientific_question": "Verify ORCA multi-engine wiring offline",
        "project_root": str(root),
        "structure": {
            "artifact_id": "STRUCTURE-ORCA",
            "model_family": "FINITE_CLUSTER",
            "elements": ["H", "H"],
            "positions": [[0.0, 0.0, 0.0], [0.74, 0.0, 0.0]],
        },
        "method": {
            "model_family": "FINITE_CLUSTER",
            "functional": "B3LYP",
            "basis_set": "def2-SVP",
            "charge": 0,
            "multiplicity": 1,
            "solvent": "none",
            "orca_version_dialect": dialect,
        },
        "calculations": [{
            "id": "opt",
            "operation": "orca.opt",
            "tool_version": version,
            "output_files": {"orca_output": {"relative_path": "orca.out", "format_id": "text"}},
        }],
        "execution": {
            "backend": "ucas",
            "input_backend_id": "orca",
            "resources": {"profile": "test-ucas-profile", "nprocs": 2},
        },
        "analysis": {},
        "quality_gates": {},
        "retry_policy": {"infrastructure_retries": 0},
        "metadata": {"engine_name": "orca"},
    }
    return CalculationPlan.from_mapping(raw)


def _lammps_plan(root: Path, potential_dir: Path, version: str) -> CalculationPlan:
    potential = potential_dir / "Cu.eam.alloy"
    potential.write_text("mock Cu EAM potential bytes\n", encoding="utf-8")
    digest = _sha(potential)
    profile = {
        "units": "metal",
        "atom_style": "atomic",
        "boundary": ["p", "p", "p"],
        "ensemble": {
            "kind": "nvt",
            "parameters": {
                "thermo_every": 5,
                "temp_start": 300.0,
                "temp_stop": 300.0,
                "temp_damp": 100.0,
                "timestep": 0.001,
                "steps": 10,
                "velocity_seed": 12345,
            },
        },
        "atom_masses": {"Cu": 63.546},
        "force_field": {
            "family": "eam",
            "pair_style": "eam/alloy",
            "pair_coeff": ["* * Cu.eam.alloy Cu"],
            "required_packages": ["MANYBODY"],
            "files": [{
                "path": str(potential),
                "input_name": "Cu.eam.alloy",
                "role": "potential",
                "sha256": digest,
            }],
        },
    }
    raw = {
        "schema_version": "1.0",
        "plan_id": "lammps-test-" + version.replace(" ", "-"),
        "title": "LAMMPS offline workflow fixture",
        "scientific_question": "Verify LAMMPS multi-engine wiring offline",
        "project_root": str(root),
        "structure": {
            "artifact_id": "STRUCTURE-LAMMPS",
            "model_family": "BULK",
            "atoms": [{"element": "Cu", "position": [0.0, 0.0, 0.0]}],
            "cell": {"bounds": [[0, 10], [0, 10], [0, 10]]},
        },
        "method": {"model_family": "BULK", "md_profile": profile},
        "calculations": [{
            "id": "nvt",
            "operation": "lammps.nvt",
            "tool_version": version,
            "output_files": {"lammps_output": {"relative_path": "log.lammps", "format_id": "text"}},
        }],
        "execution": {
            "backend": "ucas",
            "input_backend_id": "lammps",
            "resources": {"profile": "test-ucas-profile", "nprocs": 2},
            "runtime_packages": ["MANYBODY"],
        },
        "analysis": {},
        "quality_gates": {},
        "retry_policy": {"infrastructure_retries": 0},
        "metadata": {"engine_name": "lammps"},
    }
    return CalculationPlan.from_mapping(raw)


class RealMultiEngineWorkflowTests(unittest.TestCase):
    def _run_positive_case(self, engine: str, version: str):
        with tempfile.TemporaryDirectory(prefix="multi-engine-") as tmp:
            root = Path(tmp)
            potential_dir = root / "potentials"
            potential_dir.mkdir()
            plan = (
                _orca_plan(root, version)
                if engine == "orca"
                else _lammps_plan(root, potential_dir, version)
            )
            task = compile_initial_tasks(plan)[0]
            runner = OfflineCallableRunner()
            runtime = _runtime(root)
            adapter = build_real_workflow_adapter(
                plan, root, runtime, engine_name=engine, command_runner=runner
            )
            self.assertIsInstance(adapter, RealMultiEngineWorkflowAdapter)
            preflight = adapter.preflight(task)
            self.assertTrue(preflight["ready"], preflight)
            self.assertEqual(preflight["engine_name"], engine)
            # Simulate a process restart: the next adapter must re-use its
            # persisted generated-input receipt and re-hash every local file.
            resumed_runner = OfflineCallableRunner()
            adapter = build_real_workflow_adapter(
                plan, root, runtime, engine_name=engine, command_runner=resumed_runner
            )
            resumed_preflight = adapter.preflight(task)
            self.assertTrue(resumed_preflight["ready"], resumed_preflight)
            self.assertEqual(resumed_preflight["package_sha256"], preflight["package_sha256"])
            if engine == "lammps":
                roles = {item["role"] for item in adapter._prepared[task["task_id"]]["generated_inputs"]}
                self.assertIn("structure_data", roles)
                self.assertIn("potential", roles)
                self.assertTrue((root / ".pipeline" / "real-workflow" / plan.plan_id / task["task_id"] / "in.lammps").is_file())
            else:
                self.assertTrue((root / ".pipeline" / "real-workflow" / plan.plan_id / task["task_id"] / "input.inp").is_file())

            authorization = {
                "authorization_ref": "MOCK-OWNER-AUTH",
                "package_sha256": preflight["package_sha256"],
                "calculation_operation": task["operation"],
            }
            result = adapter.execute(task, runtime_state={"authorization": authorization})
            self.assertEqual(result.status, "COMPLETED", result.diagnostics)
            self.assertEqual(result.scheduler_state, "COMPLETED")
            self.assertEqual(result.application_exit_code, 0)
            self.assertEqual(result.qc["status"], "NOT_ASSESSED")
            self.assertEqual(len(result.output_artifacts), 1)
            operations = [request["operation"] for request in resumed_runner.requests]
            for required in ("capabilities", "preflight", "validate_input", "prepare", "submit", "status", "collect"):
                self.assertIn(required, operations)
            self.assertTrue(all(request.get("engine_name") == engine for request in resumed_runner.requests if request["operation"] != "capabilities"))
            self.assertEqual(plan.sha256, result.runtime["calculation_plan_sha256"])

    def test_orca_501_end_to_end(self):
        self._run_positive_case("orca", "5.0.1")

    def test_orca_610_end_to_end(self):
        self._run_positive_case("orca", "6.1.0")

    def test_lammps_2019_end_to_end(self):
        self._run_positive_case("lammps", "7 Aug 2019")

    def test_lammps_2025_end_to_end(self):
        self._run_positive_case("lammps", "22 Jul 2025")

    def test_lammps_missing_target_package_fails_closed_before_submit(self):
        with tempfile.TemporaryDirectory(prefix="multi-engine-no-package-") as tmp:
            root = Path(tmp)
            potentials = root / "potentials"
            potentials.mkdir()
            plan = _lammps_plan(root, potentials, "22 Jul 2025")
            task = compile_initial_tasks(plan)[0]
            runner = OfflineCallableRunner(cluster_packages=("MOLECULE",))
            adapter = build_real_workflow_adapter(
                plan, root, _runtime(root), engine_name="lammps", command_runner=runner
            )
            self.assertIsInstance(adapter, RealMultiEngineWorkflowAdapter)
            result = adapter.preflight(task)
            self.assertFalse(result["ready"])
            self.assertIn("MANYBODY", result["reason"])
            self.assertNotIn("submit", [item["operation"] for item in runner.requests])

    def test_beilong_uses_its_native_owner_validation_report_gate(self):
        with tempfile.TemporaryDirectory(prefix="multi-engine-beilong-gate-") as tmp:
            root = Path(tmp)
            plan = _orca_plan(root, "6.1.0")
            task = compile_initial_tasks(plan)[0]
            runtime = _runtime(root)
            active = Path(runtime["active_project_root"])
            runtime["hpc_backends"] = {
                "beilong": {
                    "enabled": True,
                    "protocol": "beilong_hpc_cli_v1",
                    "command": [sys.executable, "-c", "pass"],
                    "timeout_seconds": 5,
                }
            }
            runtime["resource_profiles"] = {
                "test-beilong-profile": {"backend_id": "beilong"}
            }
            raw = plan.as_dict()
            raw["execution"]["backend"] = "beilong"
            raw["execution"]["resources"]["profile"] = "test-beilong-profile"
            plan = CalculationPlan.from_mapping(raw)
            task = compile_initial_tasks(plan)[0]
            runner = OfflineCallableRunner(backend_id="beilong")
            adapter = build_real_workflow_adapter(
                plan, root, runtime, engine_name="orca", command_runner=runner
            )
            self.assertIsInstance(adapter, RealMultiEngineWorkflowAdapter)
            result = adapter.preflight(task)
            self.assertTrue(result["ready"], result)
            self.assertEqual(
                result["validation"]["status"], "OWNER_VALIDATION_REPORT_REQUIRED"
            )
            operations = [item["operation"] for item in runner.requests]
            self.assertIn("preflight", operations)
            self.assertNotIn("validate_input", operations)

    def test_owner_authorization_is_not_synthesized(self):
        with tempfile.TemporaryDirectory(prefix="multi-engine-owner-gate-") as tmp:
            root = Path(tmp)
            plan = _orca_plan(root, "6.1.0")
            task = compile_initial_tasks(plan)[0]
            runner = OfflineCallableRunner()
            adapter = build_real_workflow_adapter(
                plan, root, _runtime(root), engine_name="orca", command_runner=runner
            )
            preflight = adapter.preflight(task)
            self.assertTrue(preflight["ready"], preflight)
            result = adapter.execute(task)
            self.assertEqual(result.status, "BLOCKED")
            self.assertNotIn("submit", [item["operation"] for item in runner.requests])
            self.assertIn("prepare", [item["operation"] for item in runner.requests])

    def test_explicit_engine_mismatch_never_falls_back_to_cp2k(self):
        with tempfile.TemporaryDirectory(prefix="multi-engine-dispatch-") as tmp:
            root = Path(tmp)
            plan = _orca_plan(root, "6.1.0")
            adapter = build_real_workflow_adapter(
                plan, root, _runtime(root), engine_name="cp2k"
            )
            self.assertIsInstance(adapter, UnavailableWorkflowAdapter)
            self.assertIn("conflicts", adapter.reason)


if __name__ == "__main__":
    unittest.main()
