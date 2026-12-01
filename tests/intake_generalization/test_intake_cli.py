"""Focused CLI tests for generic Intake generation and compilation.

The fixture is deliberately synthetic and non-CORR. These tests exercise only
schema/template/Manifest commands; they never execute a Builder or calculation.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import tomllib

import pytest

from pipeline_contracts.cli import main
from pipeline_contracts.intake.compiler import IntakeAdapterRegistry


ROOT = Path(__file__).resolve().parents[2]
SYNTHETIC = ROOT / "tests" / "fixtures" / "intake_generalization" / "synthetic_scalar_grid"
PACK_SOURCE = SYNTHETIC / "schema_pack.json"
INTAKE_SOURCE = SYNTHETIC / "owner_intake.toml"
PROFILE_SOURCE = SYNTHETIC / "project_profile.json"


@pytest.fixture
def cli_fixture(tmp_path):
    registry_dir = tmp_path / "schema-packs"
    registry_dir.mkdir()
    # The public registry discovers only explicitly named *.schema-pack.json files.
    pack_path = registry_dir / "synthetic.schema-pack.json"
    shutil.copyfile(PACK_SOURCE, pack_path)
    pack = json.loads(pack_path.read_text(encoding="utf-8"))
    return {
        "registry_dir": registry_dir,
        "pack_id": pack["schema_pack_id"],
        "pack_version": pack["schema_pack_version"],
        "intake": INTAKE_SOURCE,
        "profile": PROFILE_SOURCE,
        "tmp_path": tmp_path,
    }


def _pack_args(fixture):
    return [
        "--schema-pack-dir", str(fixture["registry_dir"]),
        "--schema-pack-id", fixture["pack_id"],
        "--schema-pack-version", fixture["pack_version"],
    ]


def _compile_args(fixture, output, *, adapter_id=None, profile=True):
    args = [
        "compile-intake", str(fixture["intake"]),
        *_pack_args(fixture),
        "--output", str(output),
    ]
    if profile:
        args.extend([
            "--project-profile", str(fixture["profile"]),
            "--profile-version", "0.1.0",
        ])
    if adapter_id is not None:
        args.extend(["--adapter-id", adapter_id])
    return args


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["generate-intake-template", "--help"], ["--schema-pack-id", "--schema-pack-version", "--task-context", "--output"]),
        (["compile-intake", "--help"], ["intake_file", "--schema-pack-id", "--project-profile", "--profile-version", "--adapter-id", "--output"]),
        (["compile-v41-intake", "--help"], ["intake_file", "--plan-version", "--output"]),
        (["compile-v41-docx", "--help"], ["docx_file", "--plan-version", "--output"]),
    ],
)
def test_generic_and_legacy_command_usage_is_available(command, expected, capsys):
    with pytest.raises(SystemExit) as raised:
        main(command)
    assert raised.value.code == 0
    help_text = capsys.readouterr().out
    for token in expected:
        assert token in help_text


def test_generate_template_is_deterministic_and_parses_as_toml(cli_fixture, capsys):
    first = cli_fixture["tmp_path"] / "generated-one.toml"
    second = cli_fixture["tmp_path"] / "generated-two.toml"
    common = [
        "generate-intake-template",
        *_pack_args(cli_fixture),
        "--project-profile", str(cli_fixture["profile"]),
        "--profile-version", "0.1.0",
    ]

    assert main([*common, "--output", str(first)]) == 0
    first_payload = json.loads(capsys.readouterr().out)
    assert first_payload["valid"] is True
    assert first_payload["schema_pack_id"] == cli_fixture["pack_id"]
    assert first_payload["schema_pack_version"] == cli_fixture["pack_version"]
    assert first_payload["profile_version"] == "0.1.0"
    first_bytes = first.read_bytes()
    assert first_payload["template_sha256"] == hashlib.sha256(first_bytes).hexdigest()
    parsed = tomllib.loads(first.read_text(encoding="utf-8"))
    assert parsed["schema_pack_id"] == cli_fixture["pack_id"]
    assert parsed["schema_pack_version"] == cli_fixture["pack_version"]
    assert parsed["project_id"] == "SYNTHETIC_TEST: scalar-grid metadata fixture"
    assert parsed["profile_version"] == "0.1.0"

    assert main([*common, "--output", str(second)]) == 0
    second_payload = json.loads(capsys.readouterr().out)
    second_bytes = second.read_bytes()
    assert first_bytes == second_bytes
    assert second_payload["template_sha256"] == hashlib.sha256(second_bytes).hexdigest()
    assert second_payload["template_sha256"] == first_payload["template_sha256"]


def test_partial_non_corr_intake_compiles_to_manifest_with_source_pending_conflict_and_decisions(
    cli_fixture, capsys,
):
    output = cli_fixture["tmp_path"] / "manifest.json"
    exit_code = main(_compile_args(cli_fixture, output))
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0  # A valid partial Intake is reviewable, not a command failure.
    assert payload["valid"] is True
    assert payload["compilation_status"] == "NEEDS_REVIEW"
    assert payload["source_sha256"] == hashlib.sha256(cli_fixture["intake"].read_bytes()).hexdigest()
    assert payload["pending_records"]
    assert payload["conflict_records"]
    assert payload["decision_records"] == []
    assert Path(payload["manifest"]) == output.resolve()

    manifest = json.loads(output.read_text(encoding="utf-8"))
    assert manifest["intake_source"]["sha256"] == payload["source_sha256"]
    assert manifest["unresolved_structured_fields"] == payload["pending_records"]
    assert manifest["source_conflicts"] == payload["conflict_records"]
    assert manifest["intake_decision_records"] == payload["decision_records"]


def test_unregistered_pack_and_exact_version_mismatch_fail_with_json_diagnostics(cli_fixture, capsys):
    output = cli_fixture["tmp_path"] / "manifest.json"
    wrong_version = _compile_args(cli_fixture, output)
    wrong_version[wrong_version.index("--schema-pack-version") + 1] = "9.9.9"
    assert main(wrong_version) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is False
    assert payload["error_code"] == "COMPILATION_ERROR"
    assert "version mismatch" in payload["error"]

    unregistered = _compile_args(cli_fixture, output)
    unregistered[unregistered.index("--schema-pack-id") + 1] = "example.not-registered"
    assert main(unregistered) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is False
    assert "not registered" in payload["error"]


def test_malformed_toml_and_project_profile_version_mismatch_fail_closed(cli_fixture, capsys):
    malformed = cli_fixture["tmp_path"] / "malformed.toml"
    malformed.write_text('intake_schema_version = "1.0.0"\ninvalid = [\n', encoding="utf-8")
    args = _compile_args(cli_fixture, cli_fixture["tmp_path"] / "bad.json")
    args[1] = str(malformed)
    assert main(args) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is False
    assert payload["error_code"] == "COMPILATION_ERROR"
    assert "invalid TOML" in payload["error"]

    args = _compile_args(cli_fixture, cli_fixture["tmp_path"] / "profile-mismatch.json")
    args[args.index("--profile-version") + 1] = "9.9.9"
    assert main(args) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is False
    assert "Project Profile version mismatch" in payload["error"]


def test_output_path_error_has_distinct_nonzero_exit_code(cli_fixture, capsys):
    output_directory = cli_fixture["tmp_path"] / "already-a-directory"
    output_directory.mkdir()
    assert main(_compile_args(cli_fixture, output_directory)) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is False
    assert payload["error_code"] == "OUTPUT_ERROR"


def test_adapter_selection_resolves_only_a_registered_key_and_rejects_module_paths(
    cli_fixture, capsys,
):
    registry = IntakeAdapterRegistry()
    registry.register(
        "test.capture",
        lambda manifest, **context: {
            "captured_project_id": context["project_id"],
            "captured_pack_id": context["schema_pack_id"],
        },
    )
    output = cli_fixture["tmp_path"] / "adapter-manifest.json"
    assert main(
        _compile_args(cli_fixture, output, adapter_id="test.capture"),
        intake_adapter_registry=registry,
    ) == 0
    capsys.readouterr()
    manifest = json.loads(output.read_text(encoding="utf-8"))
    assert manifest["adapter_handoff"] == {
        "adapter_id": "test.capture",
        "result": {
            "captured_project_id": "SYNTHETIC_TEST: scalar-grid metadata fixture",
            "captured_pack_id": cli_fixture["pack_id"],
        },
    }

    unsafe = _compile_args(
        cli_fixture, cli_fixture["tmp_path"] / "unsafe.json",
        adapter_id="../../untrusted.module:hook",
    )
    assert main(unsafe) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is False
    assert "module paths" in payload["error"]
