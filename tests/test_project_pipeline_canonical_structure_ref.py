"""Synthetic tests for strict ProjectPipeline DataAnalysisArtifact ObjectRef read-back."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pipeline_contracts.project_pipeline import _resolve_canonical_structure_object_ref


class _FakeArtifactAPI:
    def __init__(self, root: Path, payload: bytes):
        self.root = root.resolve()
        self.file = self.root / "data" / "artifact.extxyz"
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_bytes(payload)
        self.record = {
            "schema_version": "1.0.0",
            "artifact_id": "SYNTHETIC-ARTIFACT-1",
            "sha256": hashlib.sha256(payload).hexdigest(),
            "size_bytes": len(payload),
            "format_id": "extxyz",
        }

    def read_artifact_record(self, project_root, artifact_id):
        assert Path(project_root).resolve() == self.root
        # Return the registry payload as stored, even when the requested ID is
        # wrong; the consumer must compare the returned record ID to the ObjectRef.
        return dict(self.record)

    def resolve_artifact_path(self, project_root, artifact_id):
        assert Path(project_root).resolve() == self.root
        assert artifact_id == self.record["artifact_id"]
        return self.file


def _fixture(tmp_path: Path):
    payload = b"SYNTHETIC_TEST structure bytes\n"
    api = _FakeArtifactAPI(tmp_path, payload)
    object_ref = {
        "object_type": "DataAnalysisArtifact",
        "object_id": "SYNTHETIC-ARTIFACT-1",
        "schema_version": "1.0.0",
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    return api, object_ref, hashlib.sha256(payload).hexdigest()


def test_exact_four_field_object_ref_is_read_back_by_id_schema_size_and_sha(tmp_path):
    api, object_ref, digest = _fixture(tmp_path)
    ref, record, resolved = _resolve_canonical_structure_object_ref(
        api, tmp_path, object_ref, digest, candidate_id="SYNTHETIC_TEST-candidate",
    )
    assert ref == object_ref
    assert record["artifact_id"] == object_ref["object_id"]
    assert resolved.read_bytes() == b"SYNTHETIC_TEST structure bytes\n"


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_field",
        "extra_field",
        "wrong_object_type",
        "wrong_object_id",
        "wrong_schema",
        "wrong_sha",
    ],
)
def test_malformed_or_mismatched_object_ref_fails_closed(tmp_path, mutation):
    api, object_ref, digest = _fixture(tmp_path)
    changed = dict(object_ref)
    if mutation == "missing_field":
        changed.pop("schema_version")
    elif mutation == "extra_field":
        changed["artifact_id"] = changed["object_id"]
    elif mutation == "wrong_object_type":
        changed["object_type"] = "OtherArtifact"
    elif mutation == "wrong_object_id":
        changed["object_id"] = "SYNTHETIC-OTHER"
    elif mutation == "wrong_schema":
        changed["schema_version"] = "9.9.9"
    elif mutation == "wrong_sha":
        changed["sha256"] = "0" * 64
    with pytest.raises((ValueError, KeyError)):
        _resolve_canonical_structure_object_ref(
            api, tmp_path, changed, digest, candidate_id="SYNTHETIC_TEST-candidate",
        )


@pytest.mark.parametrize("record_field", ["artifact_id", "schema_version", "sha256", "size_bytes"])
def test_registry_record_mismatch_fails_closed(tmp_path, record_field):
    api, object_ref, digest = _fixture(tmp_path)
    if record_field == "artifact_id":
        api.record[record_field] = "SYNTHETIC-OTHER"
    elif record_field == "schema_version":
        api.record[record_field] = "9.9.9"
    elif record_field == "sha256":
        api.record[record_field] = "0" * 64
    elif record_field == "size_bytes":
        api.record[record_field] += 1
    with pytest.raises(ValueError):
        _resolve_canonical_structure_object_ref(
            api, tmp_path, object_ref, digest, candidate_id="SYNTHETIC_TEST-candidate",
        )


def test_resolved_bytes_must_remain_inside_data_analysis_project_root(tmp_path):
    api, object_ref, digest = _fixture(tmp_path)
    outside = tmp_path.parent / "outside-structure.extxyz"
    outside.write_bytes(b"SYNTHETIC_TEST structure bytes\n")
    api.resolve_artifact_path = lambda project_root, artifact_id: outside
    with pytest.raises(ValueError, match="escaped"):
        _resolve_canonical_structure_object_ref(
            api, tmp_path, object_ref, digest, candidate_id="SYNTHETIC_TEST-candidate",
        )
