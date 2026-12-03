from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from pipeline_contracts.hpc_callable import (
    BackendCallableBlocked,
    BackendCallableClient,
    BackendCallableHpcAdapter,
    BackendCallableUnavailable,
    BackendSubmissionUnknown,
    canonical_sha256,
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


if __name__ == "__main__":
    unittest.main()
