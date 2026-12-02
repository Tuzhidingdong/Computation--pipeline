from __future__ import annotations

import hashlib
from pathlib import Path

from pipeline_contracts.calculation_input import (
    calculation_input_from_user_supplied_handoff,
    get_calculation_input_backend,
)


def _handoff(root: Path, *, project="project-a", run="run-a", target="target-a",
             case="case-a", package="package-a", package_digest="a" * 64):
    root.mkdir(parents=True, exist_ok=True)
    deck = root / "case α.inp"
    payload = b"&GLOBAL\n  RUN_TYPE ENERGY\n&END GLOBAL\n"
    deck.write_bytes(payload)
    return {
        "source_kind": "USER_SUPPLIED",
        "package_id": package,
        "package_digest": package_digest,
        "package_path": str(root),
        "project_id": project,
        "project_run_id": run,
        "structure_target_id": target,
        "case_id": case,
        "deck_path": deck.name,
        "deck_sha256": hashlib.sha256(payload).hexdigest(),
        "deck_artifact_id": "artifact-deck",
        "structure_artifact_id": "artifact-structure",
        "structure_sha256": "b" * 64,
        "validation_report_digest": "c" * 64,
        # These fields belong to authorization, not CalculationInput provenance.
        "authorization_id": "authorization-must-not-be-copied",
        "authorization_digest": "d" * 64,
    }


def _project(root: Path, **scope):
    return calculation_input_from_user_supplied_handoff(
        _handoff(root, **scope),
        input_backend_id="cp2k",
        format_id="cp2k_input",
        validation_status="PASS",
    )


def test_calculation_input_identity_is_stable_for_same_scope_and_bytes(tmp_path):
    first = _project(tmp_path / "package")
    repeated = _project(tmp_path / "package")
    first.require_valid()
    assert first.input_id == repeated.input_id
    assert first.source["project_id"] == "project-a"
    assert first.source["project_run_id"] == "run-a"
    assert first.source["structure_target_id"] == "target-a"
    assert first.source["case_id"] == "case-a"
    assert "authorization_id" not in first.source
    assert "authorization_digest" not in first.source


def test_identical_input_bytes_do_not_alias_across_project_run_target_or_package(tmp_path):
    baseline = _project(tmp_path / "baseline")
    variants = [
        _project(tmp_path / "project", project="project-b"),
        _project(tmp_path / "run", run="run-b"),
        _project(tmp_path / "target", target="target-b"),
        _project(tmp_path / "case", case="case-b"),
        _project(tmp_path / "package-id", package="package-b"),
        _project(tmp_path / "package-digest", package_digest="e" * 64),
    ]
    assert len({baseline.input_id, *(item.input_id for item in variants)}) == 1 + len(variants)
    assert all(item.file["sha256"] == baseline.file["sha256"] for item in variants)


def test_cp2k_parser_recognizes_both_comment_markers_without_truncating_quoted_paths(tmp_path):
    deck = tmp_path / "comments.inp"
    deck.write_text(
        '&GLOBAL # section comment\n'
        '  RUN_TYPE ENERGY ! trailing comment\n'
        '&END GLOBAL\n'
        '&FORCE_EVAL\n'
        '  @INCLUDE "relative/include!#name.inc" ! include comment\n'
        '&END FORCE_EVAL\n',
        encoding="utf-8",
    )
    backend = get_calculation_input_backend("cp2k")
    parsed = backend.parse_input(deck, format_id="cp2k_input", context={})
    assert parsed["status"] == "PASS"
    assert parsed["run_type"] == "ENERGY"
    assert parsed["includes"] == ["relative/include!#name.inc"]
