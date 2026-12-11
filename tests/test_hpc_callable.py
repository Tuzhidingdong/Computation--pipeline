from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pipeline_contracts.hpc_callable import (
    BackendCallableBlocked,
    BackendCallableError,
    BackendCallableClient,
    BackendCallableHpcAdapter,
    BackendCallableUnavailable,
    file_uri_to_path,
    BackendSubmissionUnknown,
    canonical_sha256,
    extract_supported_operations,
    file_uri_to_path,
    local_file_descriptor,
    package_identity,
    stable_idempotency_key,
)


def base_package():
    return {
        "calculation_operation": "cp2k.geo_opt",
        "resource_profile": "ucas-cpu",
        "inputs": [{
            "artifact_id": "ART-INPUT",
            "sha256": "a" * 64,
            "format_id": "cp2k_input",
            "role": "primary_input",
        }],
        "dependencies": [],
        "requested_outputs": ["cp2k_output", "optimized_structure"],
    }


class RecordingRunner:
    def __init__(self, *, state="PREPARED", mutate=None, returncode=0, timeout=False):
        self.calls = []
        self.state = state
        self.mutate = mutate
        self.returncode = returncode
        self.timeout = timeout
        self.request_path = None
        self.request_payload = None

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), dict(kwargs)))
        self.asserted_no_shell = kwargs.get("shell") is False
        operation = argv[-3]
        self.request_path = Path(argv[-1])
        self.request_payload = json.loads(self.request_path.read_text(encoding="utf-8"))
        if not hasattr(self, "request_payloads"):
            self.request_payloads = []
        self.request_payloads.append(self.request_payload)
        if self.timeout:
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        response = {
            "contract_id": "pipeline-hpc-call",
            "contract_version": "1.0.0",
            "backend_id": self.request_payload["backend_id"],
            "operation": operation,
            "invocation_id": self.request_payload["invocation_id"],
            "state": self.state,
            "backend_interface_version": "1.0.0",
            "backend_workflow_revision": "fixture-rev",
            "package_sha256": self.request_payload.get("package_sha256"),
            "prepared_reference": "PREP-OPAQUE-1" if operation == "prepare" else None,
            "job_reference": {"opaque_id": "JOB-OPAQUE-1"} if operation in {"submit", "status", "reconcile"} else None,
            "outputs": [],
            "diagnostics": [],
        }
        if operation == "capabilities":
            response["capabilities"] = ["preflight", "prepare", "submit", "status", "reconcile", "collect"]
        if self.mutate:
            self.mutate(response, self.request_payload)
        return subprocess.CompletedProcess(argv, self.returncode, json.dumps(response), "")


class BackendCallableContractTests(unittest.TestCase):
    def test_local_paths_with_spaces_and_unicode_are_private_argv_request_fields(self):
        with tempfile.TemporaryDirectory(prefix="hpc contract 测试 ") as tmp:
            root = Path(tmp)
            source = root / "输入 文件.inp"
            source.write_text("CP2K input fixture", encoding="utf-8")
            descriptor = local_file_descriptor(source, role="primary_input", artifact_id="ART-1", format_id="cp2k_input")
            self.assertEqual(descriptor["local_path"], str(source.resolve()))
            self.assertEqual(descriptor["sha256"], hashlib.sha256(source.read_bytes()).hexdigest())

            runner = RecordingRunner(state="PREPARED")
            client = BackendCallableClient(
                "ucas",
                {"command": ["python.exe", "-m", "ucas_hpc"], "timeout_seconds": 8},
                runner=runner,
                temp_dir=root,
            )
            package = base_package()
            digest = package_identity(package)[1]
            response = client.invoke(
                "prepare",
                invocation_id="inv-1",
                idempotency_key="idem-1",
                pipeline_reference={"task_id": "task-1"},
                package={**package, "inputs": [{**package["inputs"][0], "local_path": descriptor["local_path"]}]},
                package_sha256=digest,
            )
            self.assertEqual(response.state, "PREPARED")
            argv, kwargs = runner.calls[0]
            self.assertIs(kwargs["shell"], False)
            self.assertEqual(argv[-3], "prepare")
            self.assertEqual(runner.request_payload["package"]["inputs"][0]["local_path"], descriptor["local_path"])
            self.assertFalse(runner.request_path.exists(), "temporary request file must be removed after invocation")

    def test_file_uri_to_path_round_trips_unicode_and_windows_drive_separators(self):
        with tempfile.TemporaryDirectory(prefix="file uri 路径 ") as tmp:
            source = Path(tmp) / "结果 文件 ü.inp"
            source.write_text("fixture", encoding="utf-8")
            expected = source.resolve(strict=True)
            self.assertEqual(file_uri_to_path(source.as_uri()).resolve(strict=True), expected)

            localhost_uri = source.as_uri().replace("file:///", "file://localhost/", 1)
            self.assertEqual(file_uri_to_path(localhost_uri).resolve(strict=True), expected)

            if os.name == "nt":
                # Reproduce the redundant separator seen in the Windows local run:
                # file:///C://Users/... must normalize to the same drive path.
                drive_uri = source.as_uri().replace(f"{source.drive}/", f"{source.drive}//", 1)
                self.assertEqual(file_uri_to_path(drive_uri).resolve(strict=True), expected)

    def test_contract_and_response_identity_mismatch_fail_closed(self):
        def mutate(response, request):
            response["backend_id"] = "beilong"
        runner = RecordingRunner(state="READY", mutate=mutate)
        client = BackendCallableClient("ucas", {"command": ["ucas-hpc"]}, runner=runner)
        with self.assertRaisesRegex(BackendCallableUnavailable, "backend_id"):
            client.invoke(
                "capabilities", invocation_id="inv-2", idempotency_key="idem-2",
                pipeline_reference={"task_id": "task-2"},
            )

    def test_submit_requires_existing_authorization_bound_to_digest_and_operation(self):
        runner = RecordingRunner(state="SUBMITTED")
        client = BackendCallableClient("beilong", {"command": ["beilong-hpc"]}, runner=runner)
        package = base_package()
        digest = package_identity(package)[1]
        kwargs = {
            "invocation_id": "inv-3",
            "idempotency_key": "idem-3",
            "pipeline_reference": {"task_id": "task-3"},
            "package": package,
            "package_sha256": digest,
        }
        with self.assertRaises(BackendCallableBlocked):
            client.invoke("submit", **kwargs)
        self.assertEqual(runner.calls, [])
        with self.assertRaisesRegex(BackendCallableBlocked, "not bound"):
            client.invoke(
                "submit", **kwargs,
                authorization={
                    "authorization_ref": "AUTH-1",
                    "package_sha256": "b" * 64,
                    "calculation_operation": "cp2k.geo_opt",
                },
            )
        self.assertEqual(runner.calls, [])

    def test_beilong_submit_forwards_validated_resource_overrides(self):
        runner = RecordingRunner(state="SUBMITTED")
        client = BackendCallableClient("beilong", {"command": ["beilong-hpc"]}, runner=runner)
        package = base_package()
        digest = package_identity(package)[1]
        response = client.invoke(
            "submit",
            invocation_id="inv-beilong-resources",
            idempotency_key="idem-beilong-resources",
            pipeline_reference={"task_id": "task-resource-override"},
            package=package,
            package_sha256=digest,
            authorization={
                "authorization_ref": "AUTH-RESOURCE-OVERRIDE",
                "package_sha256": digest,
                "calculation_operation": "cp2k.geo_opt",
            },
            resource_overrides={"ntasks": 8, "cpus_per_task": 2, "memory": "64G"},
        )
        self.assertEqual(response.state, "SUBMITTED")
        self.assertEqual(
            runner.request_payload["resource_overrides"],
            {"ntasks": 8, "cpus_per_task": 2, "memory": "64G"},
        )
        self.assertEqual(
            runner.request_payload["package"]["resource_overrides"],
            {"ntasks": 8, "cpus_per_task": 2, "memory": "64G"},
        )

    def test_beilong_prepare_and_submit_preserve_resource_and_authorization_source_contract(self):
        class TwoPhaseRunner:
            def __init__(self):
                self.requests = []

            def __call__(self, argv, **kwargs):
                operation = argv[-3]
                request = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
                self.requests.append((operation, request))
                response = {
                    "contract_id": "pipeline-hpc-call",
                    "contract_version": "1.0.0",
                    "backend_id": "beilong",
                    "operation": operation,
                    "invocation_id": request["invocation_id"],
                    "state": "PREPARED" if operation == "prepare" else "SUBMITTED",
                    "backend_interface_version": "1.0.0",
                    "backend_workflow_revision": "fixture",
                    "package_sha256": request.get("package_sha256"),
                    "prepared_reference": "beilong-prepared:opaque-1" if operation == "prepare" else None,
                    "job_reference": "beilong-job:opaque-1" if operation == "submit" else None,
                    "outputs": [],
                    "diagnostics": [],
                }
                return subprocess.CompletedProcess(argv, 0, json.dumps(response), "")

        with tempfile.TemporaryDirectory() as tmp:
            runner = TwoPhaseRunner()
            adapter = BackendCallableHpcAdapter(
                "beilong",
                {"protocol": "beilong_hpc_cli_v1", "command": ["beilong-hpc"]},
                project_root=tmp,
                command_runner=runner,
            )
            package = base_package()
            digest = package_identity(package)[1]
            overrides = {"ntasks": 9, "cpus_per_task": 2, "memory": "64G"}
            authorization = {
                "authorization_ref": "AUTH-TWO-PHASE",
                "package_sha256": digest,
                "calculation_operation": "cp2k.geo_opt",
            }
            manifest = SimpleNamespace(
                task_id="task-two-phase",
                input_artifacts=(),
                payload={
                    "backend_package": package,
                    "pipeline_reference": {"task_id": "task-two-phase", "stage_id": "geo-opt"},
                    "resource_overrides": overrides,
                    "authorization": authorization,
                    "authorization_source": "backend_existing_user_authorization",
                },
            )

            staged = adapter.stage_inputs(manifest)
            self.assertEqual(staged.stage_reference, "beilong-prepared:opaque-1")
            submitted = adapter.submit(manifest)
            self.assertEqual(submitted.job_id, "beilong-job:opaque-1")
            self.assertEqual([item[0] for item in runner.requests], ["prepare", "submit"])
            for _operation, request in runner.requests:
                self.assertEqual(request["resource_overrides"], overrides)
                self.assertEqual(request["package"]["resource_overrides"], overrides)
                self.assertEqual(
                    request["authorization_source"],
                    "backend_existing_user_authorization",
                )
            self.assertIsNone(runner.requests[0][1]["authorization"])

            # The USER_SUPPLIED handoff carries provenance in its own source marker.
            user_package = base_package()
            user_package.update({
                "source_kind": "USER_SUPPLIED",
                "parent_package_sha256": "d" * 64,
            })
            user_auth = {
                "authorization_ref": "USER-SUPPLIED-AUTH",
                "package_sha256": "d" * 64,
                "calculation_operation": "cp2k.geo_opt",
                "receipt": {
                    "package_digest": "d" * 64,
                    "case_id": "case-two-phase",
                    "deck_sha256": "a" * 64,
                },
            }
            user_manifest = SimpleNamespace(
                task_id="task-user-supplied-two-phase",
                input_artifacts=(),
                payload={
                    "backend_package": user_package,
                    "pipeline_reference": {
                        "task_id": "task-user-supplied-two-phase",
                        "stage_id": "geo-opt",
                    },
                    "source_kind": "USER_SUPPLIED",
                    "user_supplied_input_handoff": {
                        "source_kind": "USER_SUPPLIED",
                        "authorization_source": "USER_SUPPLIED",
                    },
                    "resource_overrides": overrides,
                    "authorization": user_auth,
                },
            )
            adapter.stage_inputs(user_manifest)
            adapter.submit(user_manifest)
            self.assertEqual(
                [request["authorization_source"] for _, request in runner.requests[2:]],
                ["USER_SUPPLIED", "USER_SUPPLIED"],
            )
            for _operation, request in runner.requests[2:]:
                self.assertEqual(request["resource_overrides"], overrides)
                self.assertEqual(request["package"]["resource_overrides"], overrides)

    def test_beilong_prepare_resource_overrides_fail_closed_for_invalid_fields(self):
        package = base_package()
        digest = package_identity(package)[1]
        invalid_values = (
            {"ntasks": True},
            {"cpus_per_task": 0},
            {"memory": "not-a-memory-value"},
            {"memory": "0G"},
            {"memory": float("nan")},
            {"unsupported": 1},
        )
        for index, invalid in enumerate(invalid_values):
            with self.subTest(invalid=invalid):
                runner = RecordingRunner(state="PREPARED")
                client = BackendCallableClient(
                    "beilong",
                    {"protocol": "beilong_hpc_cli_v1", "command": ["beilong-hpc"]},
                    runner=runner,
                )
                with self.assertRaises(BackendCallableBlocked):
                    client.invoke(
                        "prepare",
                        invocation_id=f"inv-invalid-override-{index}",
                        idempotency_key=f"idem-invalid-override-{index}",
                        pipeline_reference={"task_id": "task-invalid-override"},
                        package=package,
                        package_sha256=digest,
                        resource_overrides=invalid,
                    )
                self.assertEqual(runner.calls, [])

    def test_ucas_submit_does_not_receive_beilong_only_resource_override_field(self):
        runner = RecordingRunner(state="SUBMITTED")
        client = BackendCallableClient("ucas", {"command": ["ucas-hpc"]}, runner=runner)
        package = base_package()
        digest = package_identity(package)[1]
        client.invoke(
            "submit",
            invocation_id="inv-ucas-resources",
            idempotency_key="idem-ucas-resources",
            pipeline_reference={"task_id": "task-ucas-resource-override"},
            package=package,
            package_sha256=digest,
            authorization={
                "authorization_ref": "AUTH-UCAS-RESOURCE",
                "package_sha256": digest,
                "calculation_operation": "cp2k.geo_opt",
            },
            resource_overrides={"ntasks": 8},
        )
        self.assertNotIn("resource_overrides", runner.request_payload)

    def test_submit_timeout_is_unknown_not_a_retryable_failure(self):
        runner = RecordingRunner(state="SUBMITTED", timeout=True)
        client = BackendCallableClient("ucas", {"command": ["ucas-hpc"]}, runner=runner)
        package = base_package()
        digest = package_identity(package)[1]
        with self.assertRaises(BackendSubmissionUnknown) as caught:
            client.invoke(
                "submit", invocation_id="inv-4", idempotency_key="idem-4",
                pipeline_reference={"task_id": "task-4"}, package=package,
                package_sha256=digest,
                authorization={
                    "authorization_ref": "AUTH-4",
                    "package_sha256": digest,
                    "calculation_operation": "cp2k.geo_opt",
                },
            )
        self.assertEqual(caught.exception.idempotency_key, "idem-4")
        self.assertIn("Reconcile", str(caught.exception))
        self.assertEqual(len(runner.calls), 1)

    def test_submit_nonzero_exit_and_invalid_receipt_are_unknown(self):
        for runner in (RecordingRunner(returncode=2), RecordingRunner(mutate=lambda r, p: r.update({"state": "INVALID"}))):
            client = BackendCallableClient("ucas", {"command": ["ucas-hpc"]}, runner=runner)
            package = base_package()
            digest = package_identity(package)[1]
            with self.assertRaises(BackendSubmissionUnknown):
                client.invoke(
                    "submit", invocation_id="inv-5", idempotency_key="idem-5",
                    pipeline_reference={"task_id": "task-5"}, package=package,
                    package_sha256=digest,
                    authorization={
                        "authorization_ref": "AUTH-5",
                        "package_sha256": digest,
                        "calculation_operation": "cp2k.geo_opt",
                    },
                )

    def test_package_hash_excludes_machine_local_paths_but_binds_input_digest(self):
        package = base_package()
        first = package_identity(package)
        package_with_path = base_package()
        package_with_path["inputs"][0]["local_path"] = "C:/private path/输入.inp"
        self.assertEqual(first, package_identity(package_with_path))
        changed = base_package()
        changed["inputs"][0]["sha256"] = "c" * 64
        self.assertNotEqual(first[1], package_identity(changed)[1])
        self.assertEqual(
            stable_idempotency_key("ucas", {"task_id": "task-1"}, first[1]),
            stable_idempotency_key("ucas", {"task_id": "task-1"}, first[1]),
        )
        self.assertNotEqual(
            stable_idempotency_key("ucas", {"task_id": "task-1"}, first[1]),
            stable_idempotency_key("beilong", {"task_id": "task-1"}, first[1]),
        )

    def test_prepared_package_rejects_a_supplied_digest_for_different_manifest(self):
        package = base_package()
        package["package_sha256"] = package_identity(package)[1]
        package["resource_profile"] = "ucas-large"
        with self.assertRaisesRegex(Exception, "differs from the canonical"):
            package_identity(package)

    def test_user_supplied_external_digest_is_preserved_for_existing_authorization(self):
        package = base_package()
        package["source_kind"] = "USER_SUPPLIED"
        package["package_sha256"] = "d" * 64
        self.assertEqual(package_identity(package)[1], "d" * 64)

    def test_hpc_facade_preflight_requires_each_lifecycle_capability(self):
        runner = RecordingRunner(state="READY", mutate=lambda r, p: r.update({"capabilities": ["preflight", "prepare", "submit"]}))
        adapter = BackendCallableHpcAdapter(
            "ucas", {"command": ["ucas-hpc"]}, project_root=".",
            command_runner=runner,
        )
        result = adapter.preflight()
        self.assertFalse(result.ready)
        self.assertIn("BACKEND_CAPABILITY_MISSING", [x.code for x in result.diagnostics])

    def test_published_ucas_cli_uses_shared_pipeline_contract_for_all_eight_operations(self):
        supported = [
            "capabilities", "preflight", "validate_input", "prepare",
            "submit", "status", "reconcile", "collect",
        ]
        states = {
            "capabilities": "READY",
            "preflight": "READY",
            "validate_input": "VALIDATED",
            "prepare": "PREPARED",
            "submit": "SUBMITTED",
            "status": "RUNNING",
            "reconcile": "SUBMITTED",
            "collect": "COMPLETED",
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            primary = root / "cp2k.inp"
            primary.write_text("&GLOBAL\\n  RUN_TYPE ENERGY\\n&END GLOBAL\\n", encoding="utf-8")
            descriptor = local_file_descriptor(
                primary, role="primary_input", artifact_id="ART-INPUT",
                format_id="cp2k_input",
            )
            package = {
                "calculation_operation": "cp2k.energy",
                "resource_profile": "ucas-cpu",
                "inputs": [descriptor],
                "dependencies": [],
                "requested_outputs": ["cp2k_output"],
            }
            package_sha = package_identity(package)[1]
            package["package_sha256"] = package_sha
            output = root / "cp2k.out"
            output_bytes = b"CP2K fixture output\\n"
            output.write_bytes(output_bytes)
            output_sha = hashlib.sha256(output_bytes).hexdigest()

            class UcasPipelineRunner:
                def __init__(self):
                    self.calls = []
                    self.requests = []

                def __call__(self, argv, **kwargs):
                    self.calls.append((list(argv), dict(kwargs)))
                    request = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
                    self.requests.append(request)
                    operation = argv[-3]
                    response = {
                        "contract_id": "pipeline-hpc-call",
                        "contract_version": "1.0.0",
                        "backend_id": "ucas",
                        "operation": operation,
                        "invocation_id": request["invocation_id"],
                        "state": states[operation],
                        "backend_interface_version": "1.1.0",
                        "backend_workflow_revision": "ucas-fixture-revision",
                        "package_sha256": request.get("package_sha256"),
                        "outputs": [],
                        "diagnostics": [],
                        "scheduler_state": states[operation],
                    }
                    if operation == "capabilities":
                        response["capabilities"] = {"supported_operations": supported}
                    if operation == "validate_input":
                        response["validation"] = {
                            "cp2k_version": "2025.2",
                            "cp2k_executable_path": "/mock/cp2k.psmp",
                            "cp2k_executable_sha256": "c" * 64,
                            "cp2k_check_status": "passed",
                        }
                    if operation == "prepare":
                        response["prepared_reference"] = "ucas-prepared:fixture"
                    if operation in {"submit", "status", "reconcile", "collect"}:
                        response["job_reference"] = {"opaque_id": "778"}
                    if operation == "collect":
                        response["outputs"] = [{
                            "artifact_id": "ART-OUTPUT",
                            "sha256": output_sha,
                            "format_id": "cp2k_output",
                            "role": "cp2k_output",
                            "local_path": str(output),
                            "uri": output.as_uri(),
                        }]
                    return subprocess.CompletedProcess(argv, 0, json.dumps(response), "")

            runner = UcasPipelineRunner()
            client = BackendCallableClient(
                "ucas",
                {
                    "protocol": "ucas_hpc_cli_v1",
                    "command": ["python.exe", r"C:\\Skills\\ucas_hpc_cli.py"],
                    "timeout_seconds": 5,
                },
                runner=runner,
                temp_dir=root,
            )

            for operation in supported:
                kwargs = {
                    "invocation_id": "inv-" + operation,
                    "idempotency_key": "idem-" + operation,
                    "pipeline_reference": {
                        "task_id": "task-1", "workflow_run_id": "run-1", "stage_id": "stage-1",
                    },
                }
                if operation not in {"capabilities", "preflight"}:
                    kwargs.update(package=package, package_sha256=package_sha)
                if operation == "submit":
                    kwargs["authorization"] = {
                        "authorization_ref": "ucas-owner-auth-1",
                        "credential": "one-time-owner-credential",
                        "package_sha256": package_sha,
                        "calculation_operation": package["calculation_operation"],
                    }
                    kwargs["prepared_reference"] = "ucas-prepared:fixture"
                if operation in {"status", "collect"}:
                    kwargs["backend_job_reference"] = {"opaque_id": "778"}
                if operation == "reconcile":
                    kwargs["prepared_reference"] = "ucas-prepared:fixture"

                response = client.invoke(operation, **kwargs)
                self.assertEqual(response.state, states[operation])
                self.assertEqual(response.operation, operation)
                self.assertEqual(response.backend_interface_version, "1.1.0")
                request = runner.requests[-1]
                argv, call_kwargs = runner.calls[-1]
                self.assertEqual(argv[:2], ["python.exe", r"C:\\Skills\\ucas_hpc_cli.py"])
                self.assertEqual(argv[-3], operation)
                self.assertEqual(argv[-2], "--request")
                self.assertIs(call_kwargs["shell"], False)
                self.assertEqual(request["contract_id"], "pipeline-hpc-call")
                self.assertEqual(request["contract_version"], "1.0.0")
                self.assertEqual(request["backend_id"], "ucas")
                self.assertEqual(request["operation"], operation)
                self.assertEqual(request["invocation_id"], "inv-" + operation)
                self.assertEqual(request["idempotency_key"], "idem-" + operation)
                self.assertEqual(request["pipeline_reference"]["task_id"], "task-1")
                self.assertNotIn("runtime", request)
                self.assertNotIn("ssh_config", request)

            self.assertEqual(len(runner.calls), 8)
            self.assertEqual(runner.requests[4]["authorization"]["package_sha256"], package_sha)
            self.assertEqual(runner.requests[4]["authorization"]["calculation_operation"], "cp2k.energy")
            self.assertEqual(runner.requests[6]["prepared_reference"], "ucas-prepared:fixture")
            self.assertEqual(runner.requests[7]["backend_job_reference"], {"opaque_id": "778"})

    def test_ucas_capability_probe_fails_closed_when_any_operation_is_not_advertised(self):
        all_operations = [
            "capabilities", "preflight", "validate_input", "prepare",
            "submit", "status", "reconcile", "collect",
        ]

        class UcasCapabilitiesRunner:
            def __init__(self, supported):
                self.supported = supported
                self.operations = []

            def __call__(self, argv, **kwargs):
                operation = argv[-3]
                self.operations.append(operation)
                request = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
                response = {
                    "contract_id": "pipeline-hpc-call",
                    "contract_version": "1.0.0",
                    "backend_id": "ucas",
                    "operation": operation,
                    "invocation_id": request["invocation_id"],
                    "state": "READY",
                    "backend_interface_version": "1.1.0",
                    "backend_workflow_revision": "fixture",
                    "package_sha256": None,
                    "outputs": [],
                    "diagnostics": [],
                    "capabilities": {"supported_operations": self.supported},
                }
                return subprocess.CompletedProcess(argv, 0, json.dumps(response), "")

        with tempfile.TemporaryDirectory() as tmp:
            for missing_operation in all_operations:
                runner = UcasCapabilitiesRunner([
                    operation for operation in all_operations
                    if operation != missing_operation
                ])
                adapter = BackendCallableHpcAdapter(
                    "ucas",
                    {
                        "protocol": "ucas_hpc_cli_v1",
                        "command": ["python.exe", "ucas_hpc_cli.py"],
                    },
                    project_root=tmp,
                    command_runner=runner,
                )
                result = adapter.preflight()
                self.assertFalse(result.ready, missing_operation)
                self.assertIn("BACKEND_CAPABILITY_MISSING", [item.code for item in result.diagnostics])
                self.assertIn(missing_operation, result.diagnostics[0].message)
                self.assertEqual(runner.operations, ["capabilities"])

    def test_ucas_submit_requires_exact_authorization_digest_and_operation(self):
        runner = RecordingRunner(state="SUBMITTED")
        client = BackendCallableClient(
            "ucas",
            {
                "protocol": "ucas_hpc_cli_v1",
                "command": ["python.exe", "ucas_hpc_cli.py"],
            },
            runner=runner,
        )
        package = base_package()
        digest = package_identity(package)[1]
        kwargs = {
            "invocation_id": "inv-ucas-submit",
            "idempotency_key": "idem-ucas-submit",
            "pipeline_reference": {"task_id": "task-ucas-submit"},
            "package": package,
            "package_sha256": digest,
        }
        with self.assertRaisesRegex(BackendCallableBlocked, "not bound"):
            client.invoke(
                "submit", **kwargs,
                authorization={
                    "authorization_ref": "UCAS-AUTH-1",
                    "credential": "one-time-credential",
                    "package_sha256": "b" * 64,
                    "calculation_operation": "cp2k.geo_opt",
                },
            )
        with self.assertRaisesRegex(BackendCallableBlocked, "calculation_operation"):
            client.invoke(
                "submit", **kwargs,
                authorization={
                    "authorization_ref": "UCAS-AUTH-1",
                    "credential": "one-time-credential",
                    "package_sha256": digest,
                    "calculation_operation": "cp2k.energy",
                },
            )
        self.assertEqual(runner.calls, [])

    def test_ucas_status_and_reconcile_use_shared_opaque_reference_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            primary = root / "cp2k.inp"
            primary.write_text("CP2K input", encoding="utf-8")
            package = {
                "calculation_operation": "cp2k.energy",
                "resource_profile": "ucas-cpu",
                "inputs": [local_file_descriptor(
                    primary, role="primary_input", artifact_id="ART-INPUT",
                    format_id="cp2k_input",
                )],
                "dependencies": [],
                "requested_outputs": ["cp2k_output"],
            }
            package_sha = package_identity(package)[1]
            package["package_sha256"] = package_sha

            class UcasLifecycleRunner:
                def __init__(self):
                    self.requests = []

                def __call__(self, argv, **kwargs):
                    request = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
                    self.requests.append(request)
                    operation = argv[-3]
                    if operation == "status":
                        state = "RUNNING"
                        job_reference = {"opaque_id": "778"}
                        returncode = 0
                    else:
                        state = "SUBMISSION_UNKNOWN"
                        job_reference = None
                        returncode = 5
                    response = {
                        "contract_id": "pipeline-hpc-call",
                        "contract_version": "1.0.0",
                        "backend_id": "ucas",
                        "operation": operation,
                        "invocation_id": request["invocation_id"],
                        "state": state,
                        "backend_interface_version": "1.1.0",
                        "backend_workflow_revision": "fixture",
                        "package_sha256": request["package_sha256"],
                        "job_reference": job_reference,
                        "outputs": [],
                        "diagnostics": [],
                    }
                    return subprocess.CompletedProcess(argv, returncode, json.dumps(response), "")

            runner = UcasLifecycleRunner()
            adapter = BackendCallableHpcAdapter(
                "ucas",
                {
                    "protocol": "ucas_hpc_cli_v1",
                    "command": ["python.exe", "ucas_hpc_cli.py"],
                },
                project_root=root,
                command_runner=runner,
            )
            pipeline_reference = {
                "task_id": "task-778", "workflow_run_id": "run-1", "stage_id": "stage-1",
            }
            adapter._tasks["task-778"] = {
                "invocation_id": "inv-status-778",
                "idempotency_key": "idem-778",
                "pipeline_reference": pipeline_reference,
                "package": package,
                "prepared_reference": "ucas-prepared:778",
                "job_reference": {"opaque_id": "778"},
            }
            job = type("JobReference", (), {"task_id": "task-778", "job_id": "778"})()

            status = adapter.get_status(job)
            self.assertEqual(status.state.name, "RUNNING")
            self.assertEqual(runner.requests[0]["backend_job_reference"], {"opaque_id": "778"})
            self.assertEqual(runner.requests[0]["package_sha256"], package_sha)
            self.assertEqual(runner.requests[0]["package"]["inputs"][0]["artifact_id"], "ART-INPUT")
            self.assertEqual(runner.requests[0]["prepared_reference"], "ucas-prepared:778")
            self.assertNotIn("runtime", runner.requests[0])
            self.assertNotIn("job", runner.requests[0])

            reconciled = adapter.reconcile_submission(
                "inv-status-778", "idem-778", pipeline_reference, package_sha,
            )
            self.assertIsNone(reconciled)
            self.assertEqual(runner.requests[1]["package_sha256"], package_sha)
            self.assertEqual(runner.requests[1]["package"]["inputs"][0]["artifact_id"], "ART-INPUT")
            self.assertEqual(runner.requests[1]["prepared_reference"], "ucas-prepared:778")
            self.assertEqual(runner.requests[1]["backend_job_reference"], {"opaque_id": "778"})

            adapter_without_package = BackendCallableHpcAdapter(
                "ucas",
                {
                    "protocol": "ucas_hpc_cli_v1",
                    "command": ["python.exe", "ucas_hpc_cli.py"],
                },
                project_root=root,
                command_runner=runner,
            )
            with self.assertRaisesRegex(BackendCallableError, "immutable package manifest"):
                adapter_without_package.reconcile_submission(
                    "inv-status-778", "idem-778", pipeline_reference, package_sha,
                )
            self.assertEqual(len(runner.requests), 2)

    def test_ucas_collect_rehashes_local_output_bytes_before_returning_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            primary = root / "cp2k.inp"
            primary.write_text("CP2K input", encoding="utf-8")
            primary_descriptor = local_file_descriptor(
                primary, role="primary_input", artifact_id="ART-INPUT",
                format_id="cp2k_input",
            )
            package = {
                "calculation_operation": "cp2k.energy",
                "resource_profile": "ucas-cpu",
                "inputs": [primary_descriptor],
                "dependencies": [],
                "requested_outputs": ["cp2k_output"],
            }
            package_sha = package_identity(package)[1]
            package["package_sha256"] = package_sha
            output = root / "cp2k.out"
            output_bytes = b"CP2K collected output\\n"
            output.write_bytes(output_bytes)
            actual_sha = hashlib.sha256(output_bytes).hexdigest()

            class UcasCollectRunner:
                def __init__(self, digest):
                    self.digest = digest

                def __call__(self, argv, **kwargs):
                    request = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
                    response = {
                        "contract_id": "pipeline-hpc-call",
                        "contract_version": "1.0.0",
                        "backend_id": "ucas",
                        "operation": "collect",
                        "invocation_id": request["invocation_id"],
                        "state": "COMPLETED",
                        "backend_interface_version": "1.1.0",
                        "backend_workflow_revision": "fixture",
                        "package_sha256": request.get("package_sha256"),
                        "job_reference": {"opaque_id": "778"},
                        "outputs": [{
                            "artifact_id": "ART-OUTPUT",
                            "sha256": self.digest,
                            "format_id": "cp2k_output",
                            "role": "cp2k_output",
                            "local_path": str(output),
                            "uri": output.as_uri(),
                        }],
                        "diagnostics": [],
                    }
                    return subprocess.CompletedProcess(argv, 0, json.dumps(response), "")

            context = {
                "invocation_id": "inv-collect",
                "idempotency_key": "idem-collect",
                "pipeline_reference": {"task_id": "task-collect", "workflow_run_id": "run-1"},
                "package": {
                    **package,
                },
                "job_reference": {"opaque_id": "778"},
            }
            job = type("JobReference", (), {"task_id": "task-collect", "job_id": "778"})()
            adapter = BackendCallableHpcAdapter(
                "ucas",
                {
                    "protocol": "ucas_hpc_cli_v1",
                    "command": ["python.exe", "ucas_hpc_cli.py"],
                },
                project_root=root,
                command_runner=UcasCollectRunner(actual_sha),
            )
            adapter._tasks["task-collect"] = context
            artifacts = adapter.retrieve_selected_outputs(job, ["cp2k_output"])
            self.assertEqual(len(artifacts), 1)
            self.assertEqual(artifacts[0].sha256, actual_sha)
            resolved_output = file_uri_to_path(artifacts[0].uri).resolve(strict=True)
            self.assertTrue(resolved_output.is_file())
            self.assertEqual(hashlib.sha256(resolved_output.read_bytes()).hexdigest(), actual_sha)

            tampered_adapter = BackendCallableHpcAdapter(
                "ucas",
                {
                    "protocol": "ucas_hpc_cli_v1",
                    "command": ["python.exe", "ucas_hpc_cli.py"],
                },
                project_root=root,
                command_runner=UcasCollectRunner("b" * 64),
            )
            tampered_adapter._tasks["task-collect"] = context
            with self.assertRaisesRegex(BackendCallableError, "bytes do not match"):
                tampered_adapter.retrieve_selected_outputs(job, ["cp2k_output"])

    def test_published_beilong_capabilities_are_parsed_and_execution_stays_gated(self):
        class BeiLongRunner:
            def __init__(self):
                self.calls = []
                self.request = None
            def __call__(self, argv, **kwargs):
                self.calls.append((list(argv), dict(kwargs)))
                self.request = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
                response = {
                    "contract_id": "pipeline-hpc-call",
                    "contract_version": "1.0.0",
                    "backend_id": "beilong",
                    "operation": "capabilities",
                    "invocation_id": None,
                    "state": "READY",
                    "backend_interface_version": "1.0.0",
                    "backend_workflow_revision": "bscc-a-hpc-workflow@fixture",
                    "package_sha256": None,
                    "prepared_reference": None,
                    "job_reference": None,
                    "outputs": [],
                    "diagnostics": [],
                    "capabilities": {
                        "supported_operations": [
                            "capabilities", "preflight", "prepare", "submit",
                            "status", "reconcile", "collect",
                        ],
                        "authorization": {"noninteractive_submission": "DENIED"},
                    },
                }
                return subprocess.CompletedProcess(argv, 0, json.dumps(response), "")

        with tempfile.TemporaryDirectory() as tmp:
            runner = BeiLongRunner()
            adapter = BackendCallableHpcAdapter(
                "beilong",
                {
                    "protocol": "beilong_hpc_cli_v1",
                    "command": ["python.exe", r"C:\\Installed Skills\\bscc_a_interface.py"],
                    "timeout_seconds": 5,
                },
                project_root=tmp,
                command_runner=runner,
            )
            preflight = adapter.preflight()
            self.assertFalse(preflight.ready)
            self.assertIn("BACKEND_CAPABILITY_MISSING", [x.code for x in preflight.diagnostics])
            self.assertIn("validate_input", preflight.diagnostics[0].message)
            argv, kwargs = runner.calls[0]
            self.assertEqual(argv[:2], ["python.exe", r"C:\\Installed Skills\\bscc_a_interface.py"])
            self.assertEqual(argv[-3], "capabilities")
            self.assertEqual(argv[-2], "--request")
            self.assertIs(kwargs["shell"], False)
            self.assertEqual(runner.request["contract_id"], "pipeline-hpc-call")
            self.assertEqual(runner.request["backend_id"], "beilong")
            self.assertEqual(runner.request["operation"], "capabilities")
            self.assertNotIn("connection", runner.request)
            self.assertNotIn("ssh_config", runner.request)

    def test_beilong_job_references_are_normalized_and_sent_back_as_opaque_strings(self):
        class BeiLongRunner:
            def __init__(self):
                self.request = None
            def __call__(self, argv, **kwargs):
                self.request = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
                response = {
                    "contract_id": "pipeline-hpc-call", "contract_version": "1.0.0",
                    "backend_id": "beilong", "operation": "status",
                    "invocation_id": self.request["invocation_id"], "state": "RUNNING",
                    "backend_interface_version": "1.0.0", "backend_workflow_revision": "fixture",
                    "package_sha256": "a" * 64,
                    "prepared_reference": None, "job_reference": "beilong-job:12345",
                    "outputs": [], "diagnostics": [],
                }
                return subprocess.CompletedProcess(argv, 0, json.dumps(response), "")

        runner = BeiLongRunner()
        client = BackendCallableClient(
            "beilong",
            {"protocol": "beilong_hpc_cli_v1", "command": ["python.exe", "bscc_a_interface.py"]},
            runner=runner,
        )
        response = client.invoke(
            "status", invocation_id="inv-beilong-1", idempotency_key="idem-beilong-1",
            pipeline_reference={"task_id": "task-1", "workflow_run_id": "run-1"},
            package_sha256="a" * 64,
            backend_job_reference={"opaque_id": "beilong-job:12345"},
        )
        self.assertEqual(response.job_reference["opaque_id"], "beilong-job:12345")
        self.assertEqual(runner.request["backend_job_reference"], "beilong-job:12345")

    def test_beilong_reconcile_uses_prepared_reference_when_job_id_is_unknown(self):
        class BeiLongRunner:
            def __call__(self, argv, **kwargs):
                request = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
                self.request = request
                response = {
                    "contract_id": "pipeline-hpc-call", "contract_version": "1.0.0",
                    "backend_id": "beilong", "operation": "reconcile",
                    "invocation_id": request["invocation_id"], "state": "SUBMISSION_UNKNOWN",
                    "backend_interface_version": "1.0.0", "backend_workflow_revision": "fixture",
                    "package_sha256": "a" * 64, "prepared_reference": None,
                    "job_reference": None, "outputs": [],
                    "diagnostics": [{"code": "SUBMISSION_UNKNOWN", "message": "reconcile only"}],
                }
                return subprocess.CompletedProcess(argv, 0, json.dumps(response), "")

        runner = BeiLongRunner()
        adapter = BackendCallableHpcAdapter(
            "beilong", {"protocol": "beilong_hpc_cli_v1", "command": ["python.exe", "bscc_a_interface.py"]},
            project_root=".", command_runner=runner,
        )
        adapter._tasks["task-1"] = {
            "prepared_reference": "beilong-prepared:opaque-preparation",
            "invocation_id": "inv-1", "idempotency_key": "idem-1",
        }
        found = adapter.reconcile_submission(
            "inv-1", "idem-1", {"task_id": "task-1", "workflow_run_id": "run-1"}, "a" * 64
        )
        self.assertIsNone(found)
        self.assertEqual(runner.request["backend_job_reference"], "beilong-prepared:opaque-preparation")

    def test_user_supplied_submit_passes_parent_receipt_separately_from_case_manifest_sha(self):
        package = base_package()
        package.update({
            "source_kind": "USER_SUPPLIED",
            "parent_package_sha256": "d" * 64,
        })
        case_package_sha = package_identity(package)[1]
        authorization = {
            "authorization_ref": "usa-exact-package",
            "authorization_digest": "e" * 64,
            "package_sha256": "d" * 64,
            "calculation_operation": "cp2k.geo_opt",
            "receipt": {
                "package_digest": "d" * 64,
                "case_id": "case-m2",
                "deck_sha256": "a" * 64,
            },
        }
        runner = RecordingRunner(state="SUBMITTED")
        client = BackendCallableClient(
            "beilong",
            {"protocol": "beilong_hpc_cli_v1", "command": ["python.exe", "bscc_a_interface.py"]},
            runner=runner,
        )
        client.invoke(
            "submit",
            invocation_id="inv-user-supplied-m2",
            idempotency_key="idem-user-supplied-m2",
            pipeline_reference={"task_id": "task-user-supplied-m2", "workflow_run_id": "run-1"},
            package=package,
            package_sha256=case_package_sha,
            authorization=authorization,
            prepared_reference="beilong-prepared:opaque",
        )
        self.assertEqual(runner.request_payload["package_sha256"], case_package_sha)
        self.assertNotEqual(runner.request_payload["package_sha256"], authorization["package_sha256"])
        self.assertEqual(runner.request_payload["authorization"], authorization)
        self.assertEqual(runner.request_payload["package"]["parent_package_sha256"], "d" * 64)
        self.assertEqual(runner.request_payload["authorization_source"], "USER_SUPPLIED")

    def test_beilong_collect_resolves_safe_relative_output_and_rechecks_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            primary = root / "Cu13_M2.inp"
            primary.write_text("fixture input", encoding="utf-8")
            output = root / "cp2k.out"
            output_bytes = b"CP2K| version 2025.2\\nPROGRAM ENDED AT\\n"
            output.write_bytes(output_bytes)
            output_sha = hashlib.sha256(output_bytes).hexdigest()

            class CollectRunner:
                def __call__(self, argv, **kwargs):
                    request = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
                    self.request = request
                    response = {
                        "contract_id": "pipeline-hpc-call",
                        "contract_version": "1.0.0",
                        "backend_id": "beilong",
                        "operation": "collect",
                        "invocation_id": request["invocation_id"],
                        "state": "COMPLETED",
                        "backend_interface_version": "1.0.0",
                        "backend_workflow_revision": "fixture",
                        "package_sha256": "a" * 64,
                        "prepared_reference": None,
                        "job_reference": "beilong-job:12345",
                        "outputs": [{
                            "artifact_id": "artifact-cp2k-output",
                            "sha256": output_sha,
                            "format_id": "cp2k_output",
                            "role": "cp2k_output",
                            "uri": "beilong-output:opaque-digest-ref",
                            "local_relative_path": "cp2k.out",
                            "size_bytes": len(output_bytes),
                        }],
                        "diagnostics": [],
                    }
                    return subprocess.CompletedProcess(argv, 0, json.dumps(response), "")

            runner = CollectRunner()
            adapter = BackendCallableHpcAdapter(
                "beilong",
                {"protocol": "beilong_hpc_cli_v1", "command": ["python.exe", "bscc_a_interface.py"]},
                project_root=root,
                command_runner=runner,
            )
            adapter._tasks["task-collect"] = {
                "invocation_id": "inv-collect",
                "idempotency_key": "idem-collect",
                "pipeline_reference": {"task_id": "task-collect", "workflow_run_id": "run-1"},
                "package": {
                    "package_sha256": "a" * 64,
                    "inputs": [{
                        "role": "primary_input",
                        "local_path": str(primary),
                    }],
                },
                "job_reference": {"opaque_id": "beilong-job:12345"},
            }
            job = type("JobReference", (), {"task_id": "task-collect", "job_id": "12345"})()
            artifacts = adapter.retrieve_selected_outputs(job, ["cp2k_output"])
            self.assertEqual(len(artifacts), 1)
            self.assertEqual(artifacts[0].sha256, output_sha)
            self.assertEqual(Path(__import__("urllib.parse", fromlist=["urlparse"]).urlparse(artifacts[0].uri).path).name, "cp2k.out")
            self.assertEqual(runner.request["backend_job_reference"], "beilong-job:12345")

    def test_extract_supported_operations_handles_both_native_backend_shapes(self):
        self.assertEqual(
            extract_supported_operations({"capabilities": {"supported_operations": ["capabilities", "prepare"]}}),
            {"capabilities", "prepare"},
        )
        self.assertEqual(
            extract_supported_operations({"capabilities": {
                "capabilities": {"supported": True}, "preflight": {"supported": True},
                "submit": {"supported": False},
            }}),
            {"capabilities", "preflight"},
        )



    def test_engine_name_is_forwarded_separately_from_hpc_backend_id(self):
        runner = RecordingRunner(state="PREPARED")
        client = BackendCallableClient("ucas", {"command": ["ucas-hpc"]}, runner=runner)
        package = base_package()
        package["calculation_operation"] = "orca.opt"
        digest = package_identity(package)[1]
        client.invoke(
            "prepare",
            invocation_id="inv-orca-engine",
            idempotency_key="idem-orca-engine",
            pipeline_reference={"task_id": "task-orca-engine"},
            package=package,
            package_sha256=digest,
            engine_name="ORCA",
        )
        self.assertEqual(runner.request_payload["backend_id"], "ucas")
        self.assertEqual(runner.request_payload["engine_name"], "orca")

    def test_hpc_client_rejects_engine_name_operation_mismatch(self):
        runner = RecordingRunner(state="PREPARED")
        client = BackendCallableClient("ucas", {"command": ["ucas-hpc"]}, runner=runner)
        package = base_package()
        digest = package_identity(package)[1]
        with self.assertRaisesRegex(BackendCallableError, "does not match calculation_operation"):
            client.invoke(
                "prepare",
                invocation_id="inv-mismatch-engine",
                idempotency_key="idem-mismatch-engine",
                pipeline_reference={"task_id": "task-mismatch-engine"},
                package=package,
                package_sha256=digest,
                engine_name="orca",
            )
        self.assertEqual(runner.calls, [])

    @staticmethod
    def request_backend_id(request):
        return request["backend_id"]


if __name__ == "__main__":
    unittest.main()
