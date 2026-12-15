from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pipeline_contracts.input_backends.cp2k import _parse_cp2k_text
from pipeline_contracts.calculation_input import (
    CalculationInputError,
    calculation_input_from_user_supplied_handoff,
    get_calculation_input_backend,
    validate_user_supplied_handoff,
)


def _handoff(root: Path, *, project="project-a", run="run-a", target="target-a",
             case="case-a", package="package-a", package_digest="a" * 64):
    root.mkdir(parents=True, exist_ok=True)
    deck = root / "case α.inp"
    payload = b"""&GLOBAL
  PROJECT user_supplied_fixture
  RUN_TYPE ENERGY
&END GLOBAL
&FORCE_EVAL
  METHOD QS
  &DFT
    BASIS_SET_FILE_NAME BASIS_MOLOPT
    POTENTIAL_FILE_NAME GTH_POTENTIALS
    CHARGE 0
    MULTIPLICITY 1
    &MGRID
      CUTOFF 400
      REL_CUTOFF 60
    &END MGRID
    &QS
      METHOD GPW
    &END QS
    &SCF
      SCF_GUESS ATOMIC
      EPS_SCF 1.0E-6
      MAX_SCF 80
      &OT
        MINIMIZER DIIS
        PRECONDITIONER FULL_ALL
      &END OT
    &END SCF
    &POISSON
      POISSON_SOLVER WAVELET
      PERIODIC NONE
    &END POISSON
    &XC
      &XC_FUNCTIONAL PBE
      &END XC_FUNCTIONAL
    &END XC
  &END DFT
  &SUBSYS
    &CELL
      ABC 14.0 14.0 14.0
      PERIODIC NONE
    &END CELL
    &COORD
      UNIT ANGSTROM
      H 6.000000 6.000000 6.000000
      H 6.740000 6.000000 6.000000
    &END COORD
    &KIND H
      ELEMENT H
      BASIS_SET DZVP-MOLOPT-SR-GTH
      POTENTIAL GTH-PBE-q1
    &END KIND
  &END SUBSYS
&END FORCE_EVAL
"""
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
    # Exercise the lexical CP2K parser here; the deliberately minimal deck is
    # not a complete schema-valid ENERGY calculation and must not be sent
    # through the strict cp2klint execution gate.
    parsed = _parse_cp2k_text(deck.read_text(encoding="utf-8"))
    assert parsed["status"] == "PASS"
    assert parsed["run_type"] == "ENERGY"
    assert parsed["includes"] == ["relative/include!#name.inc"]

class _SuppliedInputPlan:
    execution = {"input_backend_id": "cp2k"}
    calculations = ({
        "id": "target-a",
        "operation": "cp2k.energy",
        "tool_version": "test-version",
    },)

    def require_valid(self, *, include_backend_plan=True):
        assert include_backend_plan is False


def test_validated_user_supplied_handoff_keeps_scoped_calculation_input_identity(tmp_path):
    handoff = _handoff(tmp_path / "package")
    handoff["calculation_input_backend_id"] = "cp2k"
    handoff["calculation_input_format_id"] = "cp2k_input"

    def fake_validator(input_path):
        assert Path(input_path).is_file()
        return {"status": "passed", "cp2k_version": "test-version"}

    result = validate_user_supplied_handoff(
        handoff,
        _SuppliedInputPlan(),
        input_backend_id="cp2k",
        format_id="cp2k_input",
        context={"cp2k_validator": fake_validator},
    )
    projected = calculation_input_from_user_supplied_handoff(
        handoff, input_backend_id="cp2k", format_id="cp2k_input"
    )
    record = result["calculation_input"]
    assert record["input_id"] == projected.input_id
    assert record["file"]["artifact_id"] == handoff["deck_artifact_id"]
    assert record["validation_status"] == "PASS"
    assert "authorization_digest" not in record["source"]


def test_validated_user_supplied_handoff_rejects_plan_backend_mismatch(tmp_path):
    handoff = _handoff(tmp_path / "package")
    with pytest.raises(CalculationInputError, match="backend differs"):
        validate_user_supplied_handoff(
            handoff,
            type("DifferentBackendPlan", (), {
                "execution": {"input_backend_id": "other"},
                "calculations": ({"id": "target-a", "operation": "cp2k.energy"},),
                "require_valid": lambda self, **kwargs: None,
            })(),
            input_backend_id="cp2k",
            format_id="cp2k_input",
        )
