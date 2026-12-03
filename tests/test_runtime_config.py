from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pipeline_contracts.runtime_config import (
    RuntimeConfigError,
    load_runtime_config,
    validate_runtime_for_backend,
)


class RuntimeConfigTests(unittest.TestCase):
    def test_native_command_argv_is_preserved_and_resource_profile_is_backend_owned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            active = root / "active project"
            active.mkdir()
            config = root / ".pipeline" / "runtime.local.json"
            config.parent.mkdir()
            command = ["/path with spaces/python.exe", "/skill path/cli.py", "--mode", "local"]
            config.write_text(json.dumps({
                "schema_version": "1.0",
                "active_project_root": "../active project",
                "python_executable": "",
                "data_analysis": {"source_root": "", "project_root": "../active project"},
                "chem_scitoolkit": {"source_root": ""},
                "hpc_backends": {
                    "ucas": {
                        "enabled": True,
                        "command": command,
                        "timeout_seconds": 75,
                    }
                },
                "resource_profiles": {"ucas-cpu": {"backend_id": "ucas"}},
                "input_files": {"basis": "", "potential": ""},
            }), encoding="utf-8")

            payload = load_runtime_config(config)
            backend, resources = validate_runtime_for_backend(payload, "ucas", "ucas-cpu")
            self.assertEqual(backend["command"], command)
            self.assertEqual(resources, {"backend_id": "ucas", "profile": "ucas-cpu"})
            self.assertEqual(Path(payload["active_project_root"]), active.resolve())

    def test_backend_command_must_be_an_explicit_argv_array(self):
        base = {
            "hpc_backends": {
                "ucas": {"enabled": True, "command": "ucas-hpc"},
            },
            "resource_profiles": {"ucas-cpu": {"backend_id": "ucas"}},
        }
        with self.assertRaisesRegex(RuntimeConfigError, "argv array"):
            validate_runtime_for_backend(base, "ucas", "ucas-cpu")

    def test_resource_profile_cannot_be_reused_across_backends(self):
        base = {
            "hpc_backends": {
                "ucas": {"enabled": True, "command": ["ucas-hpc"]},
            },
            "resource_profiles": {"beilong-cpu": {"backend_id": "beilong"}},
        }
        with self.assertRaisesRegex(RuntimeConfigError, "not owned"):
            validate_runtime_for_backend(base, "ucas", "beilong-cpu")

    def test_disabled_backend_is_blocked(self):
        with self.assertRaisesRegex(RuntimeConfigError, "not enabled"):
            validate_runtime_for_backend({
                "hpc_backends": {"beilong": {"enabled": False, "command": ["beilong-hpc"]}},
                "resource_profiles": {"beilong-cpu": {"backend_id": "beilong"}},
            }, "beilong", "beilong-cpu")


if __name__ == "__main__":
    unittest.main()
