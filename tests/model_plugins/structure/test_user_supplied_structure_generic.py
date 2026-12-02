from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from pipeline_contracts.model_plugins.structure import (
    STRUCTURE_PLUGIN_REGISTRY,
    bind_user_supplied_structure,
    intake_validate_and_bind_structure,
    make_structure_artifact_registrar,
)


PROJECT = "synthetic-project"
RUN = "synthetic-run"
TARGET = "synthetic-target"


class FakeDataAnalysisAPI:
    """Small public-facade double that preserves original bytes and registry metadata."""

    def __init__(self):
        self.register_calls = 0
        self.records = {}

    def register_inputs(self, project_root, input_path, *, source_class, received_from):
        self.register_calls += 1
        root = Path(project_root)
        artifact_id = "ART-SYNTHETIC-STRUCTURE"
        stored_relative = Path("data") / "original_received" / Path(input_path).name
        stored_path = root / stored_relative
        stored_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(input_path, stored_path)
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "custody_class": "original_as_received",
            "source_class": source_class,
            "original_name": Path(input_path).name,
            "stored_relative_path": stored_relative.as_posix(),
            "relative_path": stored_relative.as_posix(),
            "size_bytes": stored_path.stat().st_size,
            "sha256": hashlib.sha256(stored_path.read_bytes()).hexdigest(),
            "format_id": Path(input_path).suffix.lstrip("."),
            "received_from": received_from,
        }
        self.records[artifact_id] = record
        registry = root / "registry" / "artifacts"
        registry.mkdir(parents=True, exist_ok=True)
        (registry / f"{artifact_id}.json").write_text(
            json.dumps(record, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return {"registered_count": 1, "failures": [], "artifact_ids": [artifact_id]}

    def read_artifact_record(self, project_root, artifact_id):
        return dict(self.records[artifact_id])

    def resolve_artifact_path(self, project_root, artifact_id):
        return Path(project_root) / self.records[artifact_id]["stored_relative_path"]


def _structure_input(path: Path):
    return {
        "schema_version": "structure_input/1.0.0",
        "source_type": "USER_SUPPLIED",
        "source_path": str(path),
        "format": "extxyz",
        "project_id": PROJECT,
        "project_run_id": RUN,
        "target_id": TARGET,
    }


def test_existing_structure_is_custodied_bound_and_registered_as_original_bytes(tmp_path):
    source = tmp_path / "source structure.extxyz"
    original = (
        b'1\nLattice="8 0 0 0 8 0 0 0 8" Properties=species:S:1:pos:R:3 pbc="F F F"\n'
        b"X 0 0 0\n"
    )
    source.write_bytes(original)
    custody = tmp_path / "structure-custody"
    intake = intake_validate_and_bind_structure(
        _structure_input(source),
        custody_root=custody,
    )
    artifact = intake["artifact"]
    report = intake["validation_report"]
    binding = intake["binding"]

    assert intake["route"] == "USER_SUPPLIED_STRUCTURE_IMPORT"
    assert intake["builder_invocations"] == 0
    assert artifact["scientific_validity_status"] == "NOT_ASSESSED"
    assert artifact["owner_approval_status"] == "NOT_REQUESTED"
    assert report["status"] == "PASS"
    assert binding["binding_status"] == "BOUND_TO_EXACT_RUN_TARGET"
    assert (custody / artifact["custody_path"]).read_bytes() == original

    registry = STRUCTURE_PLUGIN_REGISTRY.importer_for("extxyz", platform="linux")
    assert registry["model_type_scope"] == "MODEL_NEUTRAL"
    assert registry["execution_status"] == "AVAILABLE"

    data_analysis_root = tmp_path / "data-analysis-project"
    data_analysis_root.mkdir()
    api = FakeDataAnalysisAPI()
    registrar = make_structure_artifact_registrar(
        custody_root=custody,
        data_analysis_api=api,
        data_analysis_project_root=data_analysis_root,
    )
    bridge = registrar.register_with_provenance(artifact, report, binding)

    registered_path = data_analysis_root / bridge["locator"]["stored_relative_path"]
    assert api.register_calls == 1
    assert registered_path.read_bytes() == original
    assert bridge["object_ref"] == {
        "object_type": "DataAnalysisArtifact",
        "object_id": "ART-SYNTHETIC-STRUCTURE",
        "schema_version": "1.0.0",
        "sha256": artifact["sha256"],
    }
    assert bridge["provenance"]["project_id"] == PROJECT
    assert bridge["provenance"]["project_run_id"] == RUN
    assert bridge["provenance"]["target_id"] == TARGET
    repeated = registrar.register_with_provenance(artifact, report, binding)
    assert repeated["registration_status"] == "REUSED"
    assert repeated["object_ref"] == bridge["object_ref"]
    assert api.register_calls == 1


def test_structure_intake_rejects_digest_mismatch_and_cross_run_binding(tmp_path):
    source = tmp_path / "source.extxyz"
    source.write_bytes(
        b'1\\nLattice="8 0 0 0 8 0 0 0 8" Properties=species:S:1:pos:R:3 pbc="F F F"\\n'
        b"X 0 0 0\\n"
    )
    from pipeline_contracts.model_plugins.structure import StructureInputError
    import pytest

    bad_digest = {**_structure_input(source), "expected_sha256": "0" * 64}
    with pytest.raises(StructureInputError):
        intake_validate_and_bind_structure(bad_digest, custody_root=tmp_path / "bad-custody")

    custody = tmp_path / "valid-custody"
    intake = intake_validate_and_bind_structure(_structure_input(source), custody_root=custody)
    with pytest.raises(StructureInputError):
        bind_user_supplied_structure(
            intake["artifact"],
            intake["validation_report"],
            custody_root=custody,
            project_id=PROJECT,
            project_run_id="different-run",
            target_id=TARGET,
        )
