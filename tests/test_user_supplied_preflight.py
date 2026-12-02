from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pipeline_contracts.user_supplied_preflight import diagnose_user_supplied_runtime


class UserSuppliedPreflightTests(unittest.TestCase):
    def test_missing_runtime_config_is_reported_as_local_prerequisite(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = diagnose_user_supplied_runtime(
                Path(tmp) / ".pipeline" / "runtime.local.json",
                backend_id="ucas",
                resource_profile="cpu-small",
                cp2k_version="2025.2",
            )

        self.assertEqual(report["status"], "BLOCKED")
        self.assertFalse(report["submission_performed"])
        self.assertFalse(report["execution_authorization_created"])
        self.assertEqual(report["input_content_validation"]["status"], "NOT_RUN")
        self.assertEqual(len(report["checks"]), 1)
        self.assertEqual(report["checks"][0]["id"], "runtime_config")
        self.assertEqual(report["checks"][0]["category"], "LOCAL_PREREQUISITE")
        self.assertEqual(report["checks"][0]["status"], "BLOCKED")
        self.assertIn("runtime.local.json", report["checks"][0]["remediation"])

    def test_invalid_runtime_json_is_not_misreported_as_input_content_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "runtime.local.json"
            config.write_text("{not-json", encoding="utf-8")
            report = diagnose_user_supplied_runtime(
                config,
                backend_id="ucas",
                resource_profile="cpu-small",
                cp2k_version="2025.2",
            )

        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"][0]["id"], "runtime_config")
        self.assertEqual(report["checks"][0]["category"], "LOCAL_PREREQUISITE")
        self.assertEqual(report["input_content_validation"]["category"], "INPUT_CONTENT")
        self.assertEqual(report["input_content_validation"]["status"], "NOT_RUN")


if __name__ == "__main__":
    unittest.main()
