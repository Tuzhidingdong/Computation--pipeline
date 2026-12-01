"""Regression tests for candidate-scoped ArtifactRef approval handoff."""
from __future__ import annotations

import hashlib

import pytest

from projects.corr_dft_v4_1.model_plugin.approval import verify_approval_record_integrity
from projects.corr_dft_v4_1.model_plugin.pipeline import approve_candidate


PROJECT_RUN_ID = "SYNTHETIC_TEST_PROJECT_RUN"
CANDIDATE_ID = "SYNTHETIC_TEST_CANDIDATE"


class _Lifecycle:
    def __init__(self):
        self.frozen = []

    def freeze_approval(self, project_run_id, record):
        self.frozen.append((project_run_id, record))


@pytest.mark.parametrize("artifact_field", ["artifact_ref", "artifact"])
def test_approval_consumes_candidate_artifact_ref_without_top_level_registrations(
    tmp_path, artifact_field
):
    structure = tmp_path / "SYNTHETIC_TEST_candidate.extxyz"
    structure.write_bytes(b"SYNTHETIC_TEST verified structure bytes\\n")
    digest = hashlib.sha256(structure.read_bytes()).hexdigest()
    artifact_ref = {
        "artifact_id": "SYNTHETIC_TEST_DATA_ANALYSIS_ARTIFACT",
        "sha256": digest,
        "source_system": "Data_analysis",
        "verified": True,
        "uri": structure.resolve().as_uri(),
    }
    candidate = {
        "candidate_id": CANDIDATE_ID,
        "artifact_id": artifact_ref["artifact_id"],
        "structure_sha256": digest,
        "structure_path": str(structure),
        "validation_report": {
            "status": "PASS",
            "structure_sha256": digest,
        },
        artifact_field: artifact_ref,
    }
    pipeline_result = {
        "status": "AWAITING_APPROVAL",
        "candidate_results": [candidate],
    }
    lifecycle = _Lifecycle()

    record = approve_candidate(
        pipeline_result,
        CANDIDATE_ID,
        approver="SYNTHETIC_TEST owner",
        approval_record_path=tmp_path / "approval" / "approval_record.json",
        lifecycle=lifecycle,
        project_run_id=PROJECT_RUN_ID,
        approved=True,
    )

    assert record["artifact_id"] == artifact_ref["artifact_id"]
    assert record["structure_sha256"] == digest
    assert verify_approval_record_integrity(record)
    assert lifecycle.frozen == [(PROJECT_RUN_ID, record)]
    assert "registrations" not in pipeline_result


def test_approval_rejects_candidate_artifact_id_mismatch(tmp_path):
    structure = tmp_path / "SYNTHETIC_TEST_candidate.extxyz"
    structure.write_bytes(b"SYNTHETIC_TEST verified structure bytes\\n")
    digest = hashlib.sha256(structure.read_bytes()).hexdigest()
    candidate = {
        "candidate_id": CANDIDATE_ID,
        "artifact_id": "SYNTHETIC_TEST_WRONG_ARTIFACT",
        "artifact_ref": {
            "artifact_id": "SYNTHETIC_TEST_DATA_ANALYSIS_ARTIFACT",
            "sha256": digest,
            "source_system": "Data_analysis",
            "verified": True,
            "uri": structure.resolve().as_uri(),
        },
        "structure_sha256": digest,
        "structure_path": str(structure),
        "validation_report": {"status": "PASS", "structure_sha256": digest},
    }

    with pytest.raises(ValueError, match="ArtifactRef ID does not match"):
        approve_candidate(
            {"status": "AWAITING_APPROVAL", "candidate_results": [candidate]},
            CANDIDATE_ID,
            approver="SYNTHETIC_TEST owner",
            approval_record_path=tmp_path / "approval.json",
            lifecycle=_Lifecycle(),
            project_run_id=PROJECT_RUN_ID,
            approved=True,
        )


def test_approval_does_not_fall_back_to_top_level_registrations(tmp_path):
    candidate = {
        "candidate_id": CANDIDATE_ID,
        "structure_path": str(tmp_path / "unused.extxyz"),
        "validation_report": {"status": "PASS"},
    }
    pipeline_result = {
        "status": "AWAITING_APPROVAL",
        "candidate_results": [candidate],
        "registrations": {
            CANDIDATE_ID: {
                "structure_artifact": {
                    "artifact_id": "SYNTHETIC_TEST_LEGACY_ARTIFACT",
                    "sha256": "a" * 64,
                    "source_system": "Data_analysis",
                    "verified": True,
                    "uri": "file:///SYNTHETIC_TEST",
                }
            }
        },
    }

    with pytest.raises(ValueError, match="candidate result must carry"):
        approve_candidate(
            pipeline_result,
            CANDIDATE_ID,
            approver="SYNTHETIC_TEST owner",
            approval_record_path=tmp_path / "approval.json",
            lifecycle=_Lifecycle(),
            project_run_id=PROJECT_RUN_ID,
            approved=True,
        )
