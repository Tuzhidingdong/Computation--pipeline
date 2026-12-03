from __future__ import annotations

from contextlib import contextmanager
import hashlib
import io
import json
from pathlib import Path

import pytest

from pipeline_contracts.data_analysis_artifact_readback import (
    DataAnalysisArtifactCapabilityError,
    DataAnalysisArtifactVerificationError,
    read_data_analysis_artifact,
)


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class FakeOfficialArtifactAPI:
    """Synthetic contract double; never counted as live Provider acceptance."""

    def __init__(self, root: Path, payload: bytes = b"canonical result bytes"):
        self.root = root
        self.payload = payload
        self.stream_payload = payload
        self.calls: list[tuple] = []
        self.record_path = root / "registry" / "artifacts" / "ART-READBACK-001.json"
        self.file_path = root / "data" / "original_received" / "batch" / "result.out"
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.file_path.write_bytes(payload)
        self.record_path.parent.mkdir(parents=True, exist_ok=True)
        self.record = {
            "schema_version": "1.0.0",
            "artifact_id": "ART-READBACK-001",
            "custody_class": "original_as_received",
            "storage_mode": "local_copy",
            "source_class": "computational_output",
            "stored_relative_path": "data/original_received/batch/result.out",
            "size_bytes": len(payload),
            "sha256": _sha(payload),
            "format_id": "cp2k_output",
            "parent_artifact_ids": [],
        }
        self._write_record()

    def _write_record(self):
        self.record_path.write_text(json.dumps(self.record), encoding="utf-8")

    def load_artifact_record(self, project_root, artifact_id):
        self.calls.append(("load_artifact_record", artifact_id))
        if artifact_id != self.record["artifact_id"]:
            raise FileNotFoundError(artifact_id)
        return json.loads(self.record_path.read_text(encoding="utf-8"))

    def resolve_artifact_path(self, project_root, artifact_id):
        self.calls.append(("resolve_artifact_path", artifact_id))
        if artifact_id != self.record["artifact_id"]:
            raise FileNotFoundError(artifact_id)
        return self.file_path

    @contextmanager
    def open_artifact(self, project_root, artifact_id):
        self.calls.append(("open_artifact", artifact_id))
        if artifact_id != self.record["artifact_id"]:
            raise FileNotFoundError(artifact_id)
        yield io.BytesIO(self.stream_payload)


def _read(api, root, **kwargs):
    return read_data_analysis_artifact(
        "ART-READBACK-001", project_root=root, api=api, **kwargs
    )


def test_verified_readback_returns_canonical_record_bytes_and_safe_locator(tmp_path: Path):
    api = FakeOfficialArtifactAPI(tmp_path)
    result = _read(api, tmp_path)

    assert result.verified is True
    assert result.record["artifact_id"] == result.artifact_id
    assert result.schema_version == "1.0.0"
    assert result.sha256 == _sha(api.payload)
    assert result.bytes_sha256 == result.sha256
    assert result.size_bytes == len(api.payload)
    assert result.format_id == "cp2k_output"
    assert result.source_class == "computational_output"
    assert result.parent_artifact_ids == ()
    assert result.read_bytes() == api.payload
    assert result.locator_evidence["relative_path"] == "data/original_received/batch/result.out"
    assert "storage_root" not in result.locator_evidence
    assert [call[0] for call in api.calls[:3]] == [
        "load_artifact_record", "open_artifact", "resolve_artifact_path"
    ]


def test_unknown_artifact_id_is_not_resolved_from_a_path(tmp_path: Path):
    api = FakeOfficialArtifactAPI(tmp_path)
    with pytest.raises(DataAnalysisArtifactVerificationError) as error:
        read_data_analysis_artifact("ART-UNKNOWN", project_root=tmp_path, api=api)
    assert error.value.code == "ARTIFACT_NOT_FOUND"


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"expected_sha256": "0" * 64}, "ARTIFACT_EXPECTED_SHA_MISMATCH"),
        ({"expected_size_bytes": 999}, "ARTIFACT_EXPECTED_SIZE_MISMATCH"),
        ({"expected_format_id": "vasp_output"}, "ARTIFACT_EXPECTED_FORMAT_MISMATCH"),
        ({"expected_source_class": "user_input"}, "ARTIFACT_EXPECTED_SOURCE_CLASS_MISMATCH"),
        ({"expected_parent_artifact_ids": ["ART-PARENT-WRONG"]}, "ARTIFACT_EXPECTED_PARENTAGE_MISMATCH"),
    ],
)
def test_wrong_expected_metadata_fails_closed(tmp_path: Path, kwargs, code):
    api = FakeOfficialArtifactAPI(tmp_path)
    with pytest.raises(DataAnalysisArtifactVerificationError) as error:
        _read(api, tmp_path, **kwargs)
    assert error.value.code == code


def test_corrupted_original_bytes_fail_sha_and_size_verification(tmp_path: Path):
    api = FakeOfficialArtifactAPI(tmp_path)
    api.stream_payload = b"tampered bytes"
    with pytest.raises(DataAnalysisArtifactVerificationError) as error:
        _read(api, tmp_path)
    assert error.value.code == "ARTIFACT_BYTES_CORRUPTED"


def test_path_escape_is_rejected_even_when_provider_returns_a_path(tmp_path: Path):
    api = FakeOfficialArtifactAPI(tmp_path)
    outside = tmp_path.parent / "outside-result.out"
    outside.write_bytes(api.payload)
    api.resolve_artifact_path = lambda project_root, artifact_id: outside
    with pytest.raises(DataAnalysisArtifactVerificationError) as error:
        _read(api, tmp_path)
    assert error.value.code == "ARTIFACT_LOCATOR_ESCAPE"


def test_changed_registry_record_during_readback_is_rejected(tmp_path: Path):
    api = FakeOfficialArtifactAPI(tmp_path)
    original = api.load_artifact_record
    calls = {"count": 0}

    def changing_record(project_root, artifact_id):
        calls["count"] += 1
        record = original(project_root, artifact_id)
        if calls["count"] == 2:
            record["format_id"] = "other_format"
        return record

    api.load_artifact_record = changing_record
    with pytest.raises(DataAnalysisArtifactVerificationError) as error:
        _read(api, tmp_path)
    assert error.value.code == "ARTIFACT_RECORD_CHANGED"


def test_missing_official_byte_api_returns_typed_capability_blocker(tmp_path: Path):
    api = FakeOfficialArtifactAPI(tmp_path)
    api.open_artifact = None
    with pytest.raises(DataAnalysisArtifactCapabilityError) as error:
        _read(api, tmp_path)
    assert error.value.status == "BLOCKED_CAPABILITY"
    assert "open_artifact" in error.value.missing_capabilities


def test_external_managed_artifact_requires_read_only_contained_locator(tmp_path: Path):
    api = FakeOfficialArtifactAPI(tmp_path)
    storage = tmp_path / "managed"
    storage.mkdir()
    external_file = storage / "result.dat"
    external_file.write_bytes(api.payload)

    api.record["storage_mode"] = "external_managed_reference"
    api.record["external_reference"] = {
        "storage_root": str(storage),
        "relative_path": "result.dat",
        "read_only": True,
        "access_mode": "read_only",
    }
    api._write_record()
    api.resolve_artifact_path = lambda project_root, artifact_id: external_file

    result = _read(api, tmp_path)
    assert result.verified is True
    assert result.locator_evidence["containment"] == "provider_declared_external_storage_root"
    assert result.locator_evidence["relative_path"] == "result.dat"
    assert result.locator_evidence["read_only"] is True


def test_non_read_only_external_reference_is_rejected(tmp_path: Path):
    api = FakeOfficialArtifactAPI(tmp_path)
    storage = tmp_path / "managed"
    storage.mkdir()
    external_file = storage / "result.dat"
    external_file.write_bytes(api.payload)

    api.record["storage_mode"] = "external_managed_reference"
    api.record["external_reference"] = {
        "storage_root": str(storage),
        "relative_path": "result.dat",
        "read_only": False,
        "access_mode": "read_write",
    }
    api._write_record()
    api.resolve_artifact_path = lambda project_root, artifact_id: external_file

    with pytest.raises(DataAnalysisArtifactVerificationError) as error:
        _read(api, tmp_path)
    assert error.value.code == "ARTIFACT_LOCATOR_NOT_READ_ONLY"
