"""CLI support for an explicit local Project Profile file using the #282 resolver."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pipeline_contracts.cli import _project_profile_cli_options, main


def _profile(project_id: str = "example-project", **extra):
    return {
        "schema_version": "1.0.0",
        "project_id": project_id,
        "project_adapter": {
            "id": "fixture-profile-adapter",
            "version": "1.0.0",
            "api_version": "1.0.0",
        },
        "authorized_policy": {"scope": "project"},
        **extra,
    }


class _FakeRegisteredProjectAdapter:
    adapter_id = "fixture-profile-adapter"
    version = "1.0.0"
    api_version = "1.0.0"

    def validate_project_profile(self, profile, *, project_id):
        return (
            project_id == "example-project"
            and profile.get("project_id") == project_id
            and profile.get("schema_version") == "1.0.0"
            and profile.get("authorized_policy") == {"scope": "project"}
        )


class CliProfileFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project_root = self.root / "project"
        self.run_root = self.root / "run"
        self.project_root.mkdir()
        self.run_root.mkdir()
        self.profile_path = self.root / "profile.json"

    def tearDown(self):
        self.temp.cleanup()

    def _options(self):
        args = SimpleNamespace(
            profile_file=str(self.profile_path),
            project_profile=None,
            profile_resolver=None,
            project_profile_adapter=None,
        )
        with patch(
            "pipeline_contracts.project_adapters.get_project_adapter",
            return_value=_FakeRegisteredProjectAdapter(),
        ) as get_adapter:
            options = _project_profile_cli_options(args, lambda _spec: None)
        get_adapter.assert_called_once_with(
            "fixture-profile-adapter", expected_version="1.0.0"
        )
        return options

    def _resolve(self, project_id="example-project"):
        options = self._options()
        return options["profile_resolver"](
            project_id=project_id,
            project_run_id="run-1",
            project_root=self.project_root,
            run_root=self.run_root,
            explicit_profile_path=options["profile_path"],
            project_profile_adapter=options["project_profile_adapter"],
        )

    def _write_profile(self, value):
        self.profile_path.write_text(
            json.dumps(value, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )

    def test_registered_project_profile_works_without_a_custom_factory_script(self):
        profile_file = (
            Path(__file__).resolve().parents[1]
            / "projects" / "corr_dft_v4_1" / "project_profile.json"
        )
        args = SimpleNamespace(
            profile_file=str(profile_file),
            project_profile=None,
            profile_resolver=None,
            project_profile_adapter=None,
        )

        options = _project_profile_cli_options(args, lambda _spec: None)
        result = options["profile_resolver"](
            project_id="corr_dft_v4_1",
            project_run_id="run-registered-adapter",
            project_root=self.project_root,
            run_root=self.run_root,
            explicit_profile_path=options["profile_path"],
            project_profile_adapter=options["project_profile_adapter"],
        )

        self.assertEqual(result["status"], "FOUND")
        self.assertEqual(result["profile_ref"]["source_kind"], "EXPLICIT_PROFILE_FILE")
        self.assertEqual(
            result["profile_ref"]["source_sha256"],
            hashlib.sha256(profile_file.read_bytes()).hexdigest(),
        )

    def test_valid_profile_file_is_resolved_found_with_source_and_canonical_digests(self):
        value = _profile()
        self._write_profile(value)

        result = self._resolve()

        self.assertEqual(result["status"], "FOUND")
        self.assertEqual(result["profile"], value)
        self.assertEqual(result["profile_ref"]["source_kind"], "EXPLICIT_PROFILE_FILE")
        self.assertEqual(
            result["profile_ref"]["source_sha256"],
            hashlib.sha256(self.profile_path.read_bytes()).hexdigest(),
        )
        from pipeline_contracts.project_profile_resolution import canonical_profile_sha256
        self.assertEqual(
            result["profile_ref"]["canonical_sha256"],
            canonical_profile_sha256(value),
        )

    def test_cross_project_project_id_mismatch_is_invalid_and_returns_no_profile(self):
        self._write_profile(_profile(project_id="another-project"))

        result = self._resolve(project_id="example-project")

        self.assertEqual(result["status"], "INVALID")
        self.assertIsNone(result["profile"])
        self.assertIn(
            "PROJECT_PROFILE_SCHEMA_OR_IDENTITY_INVALID",
            [item.get("code") for item in result["blockers"]],
        )

    def test_invalid_json_is_rejected_before_adapter_selection(self):
        self.profile_path.write_text('{"schema_version":', encoding="utf-8")
        args = SimpleNamespace(
            profile_file=str(self.profile_path),
            project_profile=None,
            profile_resolver=None,
            project_profile_adapter=None,
        )

        with self.assertRaisesRegex(ValueError, "strict UTF-8"):
            _project_profile_cli_options(args, lambda _spec: None)

    def test_schema_required_field_missing_is_invalid_and_never_accepted(self):
        invalid = _profile()
        invalid.pop("authorized_policy")
        self._write_profile(invalid)

        result = self._resolve()

        self.assertEqual(result["status"], "INVALID")
        self.assertIsNone(result["profile"])

    def test_profile_file_cannot_be_overridden_by_legacy_resolver_or_path(self):
        self._write_profile(_profile())
        args = SimpleNamespace(
            profile_file=str(self.profile_path),
            project_profile="other.json",
            profile_resolver=None,
            project_profile_adapter=None,
        )
        with self.assertRaisesRegex(ValueError, "cannot be combined"):
            _project_profile_cli_options(args, lambda _spec: None)
        args.project_profile = None
        args.profile_resolver = "custom:resolver"
        with self.assertRaisesRegex(ValueError, "built-in #282 resolver"):
            _project_profile_cli_options(args, lambda _spec: None)

    def test_profile_file_flag_is_registered_for_all_three_project_commands(self):
        commands = (
            [
                "project", "start-input", "--mode", "TEXT",
                "--project-id", "example-project", "--text", "request",
            ],
            ["project", "resume-input", "run-1"],
            [
                "project", "start-text", "--text", "request",
                "--project-id", "example-project",
            ],
        )
        for command in commands:
            with self.subTest(command=command):
                captured = []
                with patch(
                    "pipeline_contracts.cli._project_cli",
                    side_effect=lambda parsed: captured.append(parsed) or 0,
                ):
                    code = main([
                        *command,
                        "--profile-file", str(self.profile_path),
                        "--state-db", str(self.root / "state.sqlite"),
                        "--output-root", str(self.root / "runs"),
                    ])
                self.assertEqual(code, 0)
                self.assertEqual(captured[0].profile_file, str(self.profile_path))


if __name__ == "__main__":
    unittest.main()
