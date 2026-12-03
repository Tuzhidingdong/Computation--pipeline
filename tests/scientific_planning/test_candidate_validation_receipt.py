"""Unit regressions for the immutable same-Run Geometry/Topology receipt."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from pipeline_contracts.project_pipeline import _build_candidate_validation_receipt
from pipeline_contracts.scientific_planning.bundle import canonical_sha256


PROJECT_ID = "SYNTHETIC_TEST_PROJECT"
RUN_ID = "SYNTHETIC_TEST_RUN"
CANDIDATE_ID = "SYNTHETIC_TEST_CANDIDATE"
ARTIFACT_ID = "SYNTHETIC_TEST_ARTIFACT"
SOURCE_IDS = ["SYNTHETIC_TEST_SOURCE_ARTIFACT"]
CANDIDATE_SHA = "a" * 64
MODEL_RECIPE_SHA = "b" * 64
INVENTORY_SHA = "c" * 64
SELECTION_SHA = "d" * 64


def _report(root: Path, validator_id: str, structure_sha: str, *,
            candidate_id: str = CANDIDATE_ID,
            builder_request_id: str = "SYNTHETIC_TEST_BUILDER_REQUEST",
            source_ids: list[str] | None = None,
            candidate_sha: str = CANDIDATE_SHA) -> dict:
    source_ids = list(SOURCE_IDS if source_ids is None else source_ids)
    body = {
        "schema_version": "StructureValidationReport/1.0.0",
        "validator_id": validator_id,
        "validator_version": "SYNTHETIC_TEST_1.0",
        "operation_id": validator_id,
        "status": "PASS",
        "candidate_id": candidate_id,
        "builder_request_id": builder_request_id,
        "input_ids": {
            "source_artifact_ids": source_ids,
            "candidate_id": candidate_id,
            "builder_request_id": builder_request_id,
        },
        "input_sha256s": {"candidate": candidate_sha},
        "output_sha256s": {"builder_structure": structure_sha},
        "policy_ref": "SYNTHETIC_TEST_POLICY",
        "policy_sha256": "e" * 64,
        "parser_versions": {"SYNTHETIC_TEST": "1.0"},
        "checks": [{"check_id": "SYNTHETIC_TEST", "status": "PASS", "message": "Synthetic receipt fixture."}],
        "violations": [],
        "blockers": [],
        "warnings": [],
        "provenance": {
            "validator_id": validator_id,
            "validator_version": "SYNTHETIC_TEST_1.0",
            "source_artifact_ids": source_ids,
            "candidate_id": candidate_id,
            "builder_request_id": builder_request_id,
            "policy_sha256": "e" * 64,
        },
    }
    report = dict(body)
    report["report_id"] = "validation-report-" + canonical_sha256(body)[:24]
    report["output_report_sha256"] = canonical_sha256(report)
    path = root / "validator_reports" / f"{validator_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    path.write_text(payload, encoding="utf-8")
    return {
        "validator_id": validator_id,
        "status": "PASS",
        "report_path": str(path),
        "report_file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "report_id": report["report_id"],
        "output_report_sha256": report["output_report_sha256"],
        "candidate_id": candidate_id,
    }


def _receipt(root: Path, reports: list[dict], *,
             receipt_name: str = "independent_validation_receipt.json") -> dict:
    structure = root / "registered_candidate.extxyz"
    if not structure.exists():
        structure.write_bytes(b"SYNTHETIC_TEST registered candidate bytes\n")
    digest = hashlib.sha256(structure.read_bytes()).hexdigest()
    return _build_candidate_validation_receipt(
        project_id=PROJECT_ID,
        project_run_id=RUN_ID,
        run_root=root,
        candidate_id=CANDIDATE_ID,
        artifact_id=ARTIFACT_ID,
        structure_path=structure,
        structure_sha256=digest,
        candidate_sha256=CANDIDATE_SHA,
        builder_request_id="SYNTHETIC_TEST_BUILDER_REQUEST",
        source_artifact_ids=SOURCE_IDS,
        independent_validation_reports=reports,
        manifest_sha256="1" * 64,
        structure_inventory_sha256=INVENTORY_SHA,
        structure_selection_sha256=SELECTION_SHA,
        model_recipe_id="SYNTHETIC_TEST_RECIPE",
        model_recipe_sha256=MODEL_RECIPE_SHA,
        receipt_path=root / "validation" / receipt_name,
    )


def _passing_reports(
    root: Path, *, candidate_sha: str = CANDIDATE_SHA,
    builder_request_id: str = "SYNTHETIC_TEST_BUILDER_REQUEST",
) -> list[dict]:
    structure = root / "registered_candidate.extxyz"
    structure.write_bytes(b"SYNTHETIC_TEST registered candidate bytes\n")
    digest = hashlib.sha256(structure.read_bytes()).hexdigest()
    return [
        _report(root, "validate_candidate_geometry", digest,
                candidate_sha=candidate_sha, builder_request_id=builder_request_id),
        _report(root, "validate_candidate_topology", digest,
                candidate_sha=candidate_sha, builder_request_id=builder_request_id),
    ]


def test_same_run_geometry_and_topology_reports_produce_immutable_receipt(tmp_path):
    reports = _passing_reports(tmp_path)
    receipt = _receipt(tmp_path, reports)

    assert receipt["status"] == "PASS"
    assert receipt["project_id"] == PROJECT_ID
    assert receipt["project_run_id"] == RUN_ID
    assert receipt["artifact_id"] == ARTIFACT_ID
    assert receipt["candidate_artifact_sha256"] == hashlib.sha256(
        (tmp_path / "registered_candidate.extxyz").read_bytes()
    ).hexdigest()
    assert [row["validator_id"] for row in receipt["validator_reports"]] == [
        "validate_candidate_geometry", "validate_candidate_topology",
    ]
    persisted = json.loads(Path(receipt["receipt_path"]).read_text(encoding="utf-8"))
    assert persisted["receipt_sha256"] == receipt["receipt_sha256"]
    assert "receipt_file_sha256" not in persisted


def test_missing_independent_topology_report_blocks_receipt(tmp_path):
    reports = [_passing_reports(tmp_path)[0]]
    with pytest.raises(ValueError, match="both independent Geometry and Topology"):
        _receipt(tmp_path, reports)


def test_non_pass_or_candidate_mismatch_blocks_receipt(tmp_path):
    reports = _passing_reports(tmp_path)
    reports[1]["candidate_id"] = "SYNTHETIC_TEST_OTHER_CANDIDATE"
    with pytest.raises(ValueError, match="different candidate"):
        _receipt(tmp_path, reports)


def test_geometry_and_topology_must_validate_identical_structure_bytes(tmp_path):
    reports = _passing_reports(tmp_path)
    other_structure = tmp_path / "other.extxyz"
    other_structure.write_bytes(b"SYNTHETIC_TEST other candidate bytes\n")
    other_digest = hashlib.sha256(other_structure.read_bytes()).hexdigest()
    # Change both report file and receipt metadata to a different structure digest.
    reports[1] = _report(tmp_path, "validate_candidate_topology", other_digest)
    with pytest.raises(ValueError, match="exact registered candidate Artifact bytes"):
        _receipt(tmp_path, reports)


def test_reports_must_match_registered_candidate_definition_sha(tmp_path):
    reports = _passing_reports(tmp_path, candidate_sha="f" * 64)

    with pytest.raises(ValueError, match="candidate definition SHA-256 differs from the registered candidate"):
        _receipt(tmp_path, reports)


def test_reports_must_match_registered_builder_request_id(tmp_path):
    reports = _passing_reports(tmp_path, builder_request_id="SYNTHETIC_TEST_OTHER_BUILDER_REQUEST")

    with pytest.raises(ValueError, match="Builder request ID differs from the registered candidate"):
        _receipt(tmp_path, reports)


def test_validator_report_outside_project_run_is_rejected(tmp_path):
    reports = _passing_reports(tmp_path)
    external = tmp_path.parent / "outside-run-validator.json"
    external.write_bytes(Path(reports[0]["report_path"]).read_bytes())
    reports[0]["report_path"] = str(external)
    reports[0]["report_file_sha256"] = hashlib.sha256(external.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="outside this Project Run"):
        _receipt(tmp_path, reports)


def test_tampered_report_bytes_are_rejected_even_when_receipt_metadata_is_unchanged(tmp_path):
    reports = _passing_reports(tmp_path)
    report_path = Path(reports[0]["report_path"])
    report_path.write_text(report_path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(ValueError, match="report file SHA-256 mismatch"):
        _receipt(tmp_path, reports)
