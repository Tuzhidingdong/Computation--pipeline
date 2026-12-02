from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid

import pytest

from pipeline_contracts.integrations.data_analysis import (
    DataAnalysisIntegrationUnavailable,
    build_data_analysis_integration,
)
from pipeline_contracts.model_plugins.structure.data_analysis_artifact_bridge import (
    StructureArtifactBridgeError,
    StructureDataAnalysisArtifactRegistrar,
    make_structure_artifact_registrar,
)
from pipeline_contracts.model_plugins.structure import intake_validate_and_bind_structure
from pipeline_contracts.scientific_planning.structure_builder_handoff import (
    StructureBuilderHandoffError,
    write_pipeline_generated_structure_handoff,
)
from pipeline_contracts.scientific_planning.structure_builder_runtime import (
    register_structure_artifact,
)


PROJECT = "SYNTHETIC_PROJECT"
RUN = "SYNTHETIC_PROJECT_RUN"
TARGET = "SYNTHETIC_TARGET"


def _sha_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _canonical(value: dict) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _record_sha(value: dict, field: str) -> str:
    return _sha_bytes(_canonical({key: item for key, item in value.items() if key != field}))


def _pretty(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _fixture(tmp_path: Path, name: str = "salt.extxyz") -> tuple[Path, dict]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    source = tmp_path / name
    if name.endswith(".extxyz"):
        raw = (
            b'2\nLattice="5 0 0 0 5 0 0 0 5" Properties=species:S:1:pos:R:3 pbc="T T T"\n'
            b"Na 0 0 0\nCl 2.5 2.5 2.5\n"
        )
    else:
        raw = b"2\nsynthetic binary-free salt\nNa 0 0 0\nCl 2.5 2.5 2.5\n"
    source.write_bytes(raw)
    custody = tmp_path / "structure-custody"
    result = intake_validate_and_bind_structure(
        {
            "schema_version": "structure_input/1.0.0",
            "source_type": "USER_SUPPLIED",
            "source_path": str(source),
            "project_id": PROJECT,
            "project_run_id": RUN,
            "target_id": TARGET,
        },
        custody_root=custody,
    )
    return custody, result


def _convert_to_generated(custody: Path, result: dict) -> None:
    """Create a generated-source fixture with the same immutable record envelope."""
    artifact = result["artifact"]
    artifact["source_type"] = "PIPELINE_GENERATED"
    artifact["record_sha256"] = _record_sha(artifact, "record_sha256")
    (custody / artifact["artifact_record_path"]).write_bytes(_pretty(artifact))

    report = result["validation_report"]
    mapping = dict(report["structure_mapping"])
    mapping_source = dict(mapping["source"])
    mapping_source["source_type"] = "PIPELINE_GENERATED"
    mapping["source"] = mapping_source
    mapping_bytes = _pretty(mapping)
    mapping_path = custody / report["derived_structure_path"]
    mapping_path.write_bytes(mapping_bytes)
    report["structure_mapping"] = mapping
    report["derived_structure_sha256"] = _sha_bytes(mapping_bytes)
    report["report_sha256"] = _record_sha(report, "report_sha256")
    (custody / report["validation_report_path"]).write_bytes(_pretty(report))

    binding = result["binding"]
    binding["source_type"] = "PIPELINE_GENERATED"
    binding["validation_report_sha256"] = report["report_sha256"]
    binding["derived_structure_sha256"] = report["derived_structure_sha256"]
    scope = {key: binding[key] for key in ("project_id", "project_run_id", "target_id")}
    binding["binding_id"] = "STB-" + hashlib.sha256(_canonical({
        **scope,
        "artifact_id": artifact["artifact_id"],
        "sha": artifact["sha256"],
        "report_sha": report["report_sha256"],
    })).hexdigest()[:24]
    old_path = Path(binding["binding_path"])
    binding["binding_path"] = (old_path.parent / (binding["binding_id"] + ".json")).as_posix()
    binding["binding_sha256"] = _record_sha(binding, "binding_sha256")
    new_binding_path = custody / binding["binding_path"]
    new_binding_path.parent.mkdir(parents=True, exist_ok=True)
    new_binding_path.write_bytes(_pretty(binding))


class FakeDataAnalysisAPI:
    """Small API double matching the pinned Data_analysis public facade."""

    def __init__(self):
        self.register_calls = 0

    def register_inputs(self, project_root, input_path, *, source_class, received_from):
        self.register_calls += 1
        root = Path(project_root)
        artifact_id = "ART-" + uuid.uuid4().hex[:16].upper()
        batch_id = "BATCH-" + uuid.uuid4().hex[:12].upper()
        relative = Path("data") / "original_received" / batch_id / Path(input_path).name
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(input_path, destination)
        source_sha = hashlib.sha256(destination.read_bytes()).hexdigest()
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "batch_id": batch_id,
            "custody_class": "original_as_received",
            "source_class": source_class,
            "original_name": Path(input_path).name,
            "received_relative_path": Path(input_path).name,
            "stored_relative_path": relative.as_posix(),
            "relative_path": relative.as_posix(),
            "size_bytes": destination.stat().st_size,
            "sha256": source_sha,
            "format": {"format_id": Path(input_path).suffix.lstrip(".")},
            "format_id": Path(input_path).suffix.lstrip("."),
            "receipt_time": "2026-12-02T00:00:00+00:00",
            "received_from": received_from,
            "exact_duplicate_of": None,
        }
        artifact_dir = root / "registry" / "artifacts"
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / f"{artifact_id}.json").write_text(
            json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        return {
            "registered_count": 1,
            "failures": [],
            "artifact_ids": [artifact_id],
        }

    def read_artifact_record(self, project_root, artifact_id):
        path = Path(project_root) / "registry" / "artifacts" / f"{artifact_id}.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        assert value["artifact_id"] == artifact_id
        return value

    def resolve_artifact_path(self, project_root, artifact_id):
        record = self.read_artifact_record(project_root, artifact_id)
        path = Path(project_root).joinpath(*Path(record["stored_relative_path"]).parts)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == record["sha256"]
        return path


def _registrar(tmp_path: Path, custody: Path, api=None):
    project_root = tmp_path / "data-analysis-project"
    project_root.mkdir(exist_ok=True)
    return make_structure_artifact_registrar(
        custody_root=custody,
        data_analysis_api=api or FakeDataAnalysisAPI(),
        data_analysis_project_root=project_root,
    )


def test_user_supplied_xyz_registers_original_bytes_as_canonical_object_ref(tmp_path):
    custody, handoff = _fixture(tmp_path, "salt.xyz")
    api = FakeDataAnalysisAPI()
    registrar = _registrar(tmp_path, custody, api)
    result = registrar.register_with_provenance(
        handoff["artifact"], handoff["validation_report"], handoff["binding"]
    )
    object_ref = result["object_ref"]
    assert object_ref == {
        "object_type": "DataAnalysisArtifact",
        "object_id": object_ref["object_id"],
        "schema_version": "1.0.0",
        "sha256": handoff["artifact"]["sha256"],
    }
    record = api.read_artifact_record(
        tmp_path / "data-analysis-project", object_ref["object_id"]
    )
    resolved = api.resolve_artifact_path(
        tmp_path / "data-analysis-project", object_ref["object_id"]
    )
    assert hashlib.sha256(resolved.read_bytes()).hexdigest() == handoff["artifact"]["sha256"]
    assert record["source_class"] == "other"
    assert result["provenance"]["derived_structure_sha256"] == handoff["validation_report"]["derived_structure_sha256"]
    assert result["provenance"]["source_sha256"] == handoff["artifact"]["sha256"]
    assert result["locator"]["source_system"] == "Data_analysis"
    assert result["registration_status"] == "REGISTERED"


def test_pipeline_generated_extxyz_uses_the_same_bridge_callback(tmp_path):
    custody, handoff = _fixture(tmp_path)
    _convert_to_generated(custody, handoff)
    api = FakeDataAnalysisAPI()
    registrar = _registrar(tmp_path, custody, api)
    object_ref = registrar(
        handoff["artifact"], handoff["validation_report"], handoff["binding"]
    )
    record = api.read_artifact_record(
        tmp_path / "data-analysis-project", object_ref["object_id"]
    )
    resolved = api.resolve_artifact_path(
        tmp_path / "data-analysis-project", object_ref["object_id"]
    )
    assert object_ref["object_type"] == "DataAnalysisArtifact"
    assert object_ref["sha256"] == handoff["artifact"]["sha256"]
    assert record["source_class"] == "computational_output"
    assert hashlib.sha256(resolved.read_bytes()).hexdigest() == handoff["artifact"]["sha256"]


def test_same_bytes_and_scope_are_idempotent_after_verified_readback(tmp_path):
    custody, handoff = _fixture(tmp_path)
    api = FakeDataAnalysisAPI()
    registrar = _registrar(tmp_path, custody, api)
    first = registrar.register_with_provenance(
        handoff["artifact"], handoff["validation_report"], handoff["binding"]
    )
    second = registrar.register_with_provenance(
        handoff["artifact"], handoff["validation_report"], handoff["binding"]
    )
    assert api.register_calls == 1
    assert first["object_ref"] == second["object_ref"]
    assert first["registration_status"] == "REGISTERED"
    assert second["registration_status"] == "REUSED"


@pytest.mark.parametrize("tamper", ["raw_bytes", "source_sha", "artifact_identity", "report_digest", "path_escape"])
def test_tampered_or_stale_handoff_fails_closed_before_registration(tmp_path, tamper):
    custody, handoff = _fixture(tmp_path)
    api = FakeDataAnalysisAPI()
    registrar = _registrar(tmp_path, custody, api)
    artifact = dict(handoff["artifact"])
    report = dict(handoff["validation_report"])
    binding = dict(handoff["binding"])
    if tamper == "raw_bytes":
        raw = custody / artifact["custody_path"]
        raw.write_bytes(raw.read_bytes() + b"tampered")
    elif tamper == "source_sha":
        artifact["sha256"] = "0" * 64
    elif tamper == "artifact_identity":
        artifact["artifact_id"] = "STR-" + "f" * 24
    elif tamper == "report_digest":
        report["report_sha256"] = "0" * 64
    elif tamper == "path_escape":
        artifact["custody_path"] = "../escaped.xyz"
    with pytest.raises(StructureArtifactBridgeError):
        registrar(artifact, report, binding)
    assert api.register_calls == 0


def test_wrong_run_target_binding_and_stale_binding_fail_closed(tmp_path):
    custody, handoff = _fixture(tmp_path)
    api = FakeDataAnalysisAPI()
    registrar = _registrar(tmp_path, custody, api)
    binding = dict(handoff["binding"])
    binding["target_id"] = "OTHER_TARGET"
    with pytest.raises(StructureArtifactBridgeError):
        registrar(handoff["artifact"], handoff["validation_report"], binding)
    assert api.register_calls == 0


def test_conflicting_same_scope_registry_metadata_is_never_overwritten(tmp_path):
    custody, handoff = _fixture(tmp_path)
    api = FakeDataAnalysisAPI()
    registrar = _registrar(tmp_path, custody, api)
    first = registrar.register_with_provenance(
        handoff["artifact"], handoff["validation_report"], handoff["binding"]
    )
    record_path = Path(first["locator"]["record_path"])
    record = json.loads(record_path.read_text(encoding="utf-8"))
    marker_prefix, marker_json = record["received_from"].split(":", 1)
    payload = json.loads(marker_json)
    payload["structure_fingerprint_sha256"] = "f" * 64
    record["received_from"] = marker_prefix + ":" + json.dumps(
        payload, sort_keys=True, separators=(",", ":")
    )
    record_path.write_text(json.dumps(record, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    with pytest.raises(StructureArtifactBridgeError, match="conflicting bridge metadata"):
        registrar(handoff["artifact"], handoff["validation_report"], handoff["binding"])
    assert api.register_calls == 1


def test_missing_data_analysis_api_reports_specific_blocker(tmp_path):
    custody, _ = _fixture(tmp_path)
    project_root = tmp_path / "data-analysis-project"
    project_root.mkdir()
    with pytest.raises(DataAnalysisIntegrationUnavailable, match="missing public methods"):
        StructureDataAnalysisArtifactRegistrar(
            custody_root=custody,
            data_analysis_api=object(),
            data_analysis_project_root=project_root,
        )


def test_real_pinned_data_analysis_api_registers_and_reads_back_user_and_generated_fixtures(tmp_path):
    source_root = os.environ.get("PIPELINE_DATA_ANALYSIS_SOURCE_ROOT")
    if not source_root:
        pytest.skip("requires the pinned Data_analysis PR #11 checkout")
    project_root = tmp_path / "existing-data-analysis-project"
    project_root.mkdir()
    run_root = tmp_path / "pipeline-run"
    run_root.mkdir()
    integration = build_data_analysis_integration(
        run_root,
        run_root,
        source_root=source_root,
        data_analysis_project_root=project_root,
    )
    api = integration["data_analysis_api"]
    # The two fixtures use the same API and callback; their source kinds remain distinct.
    user_custody, user_handoff = _fixture(tmp_path / "user-case", "salt.xyz")
    generated_custody, generated_handoff = _fixture(tmp_path / "generated-case")
    _convert_to_generated(generated_custody, generated_handoff)
    user_registrar = make_structure_artifact_registrar(
        custody_root=user_custody,
        data_analysis_api=api,
        data_analysis_project_root=project_root,
    )
    generated_registrar = make_structure_artifact_registrar(
        custody_root=generated_custody,
        data_analysis_api=api,
        data_analysis_project_root=project_root,
    )
    for callback, handoff in (
        (user_registrar, user_handoff),
        (generated_registrar, generated_handoff),
    ):
        object_ref = callback(
            handoff["artifact"], handoff["validation_report"], handoff["binding"]
        )
        record = api.read_artifact_record(project_root, object_ref["object_id"])
        resolved = api.resolve_artifact_path(project_root, object_ref["object_id"])
        assert record["sha256"] == handoff["artifact"]["sha256"] == object_ref["sha256"]
        assert hashlib.sha256(resolved.read_bytes()).hexdigest() == object_ref["sha256"]
        assert resolved.stat().st_size == handoff["artifact"]["size_bytes"]
        assert object_ref["object_type"] == "DataAnalysisArtifact"


def _pipeline_generated_handoff(tmp_path: Path, *, composition=None):
    from ase import Atoms
    from ase.io import write

    source = tmp_path / "registered-builder-output.extxyz"
    atoms = Atoms(
        symbols=["Co", "Ni"],
        positions=[[0.0, 0.0, 0.0], [2.1, 0.0, 0.0]],
        cell=[10.0, 10.0, 10.0],
        pbc=False,
    )
    write(str(source), atoms, format="extxyz")
    custody = tmp_path / "pipeline-structure-custody"
    handoff = write_pipeline_generated_structure_handoff(
        source,
        custody_root=custody,
        project_id=PROJECT,
        project_run_id=RUN,
        target_id=TARGET,
        format_id="extxyz",
        expected_composition=composition or {"Co": 1, "Ni": 1},
        recipe_id="synthetic-builder-recipe",
        step_id="synthetic-builder-step",
        builder_provenance={
            "plugin_id": "synthetic_registered_builder",
            "capability_id": "structure.builder.synthetic",
            "capability_version": "1.0.0",
            "implementation_sha256": "a" * 64,
            "parameter_schema_sha256": "b" * 64,
        },
    )
    return source, custody, handoff


def test_builder_runtime_emits_full_immutable_handoff_and_registers_exact_original_bytes(tmp_path):
    source, custody, handoff = _pipeline_generated_handoff(tmp_path)
    artifact = handoff["artifact"]
    report = handoff["validation_report"]
    binding = handoff["binding"]

    assert artifact["schema_version"] == "structure_artifact/1.0.0"
    assert artifact["source_type"] == "PIPELINE_GENERATED"
    assert artifact["project_id"] == PROJECT
    assert artifact["project_run_id"] == RUN
    assert artifact["target_id"] == TARGET
    assert artifact["sha256"] == _sha_bytes(source.read_bytes())
    assert (custody / artifact["custody_path"]).read_bytes() == source.read_bytes()
    assert report["schema_version"] == "structure_validation_report/1.0.0"
    assert report["status"] == "PASS"
    assert report["validator_id"] == "structure_builder_runtime.ase_readback"
    assert report["artifact_sha256"] == artifact["sha256"]
    assert report["derived_structure_sha256"] == _sha_bytes(
        (custody / report["derived_structure_path"]).read_bytes()
    )
    assert report["derived_structure_sha256"] != artifact["sha256"]
    assert report["structure_fingerprint_sha256"] != artifact["sha256"]
    assert report["builder_provenance"]["plugin_id"] == "synthetic_registered_builder"
    assert binding["schema_version"] == "structure_binding/1.0.0"
    assert binding["binding_status"] == "BOUND_TO_EXACT_RUN_TARGET"
    assert binding["artifact_sha256"] == artifact["sha256"]
    assert binding["validation_report_sha256"] == report["report_sha256"]
    assert binding["derived_structure_sha256"] == report["derived_structure_sha256"]

    api = FakeDataAnalysisAPI()
    registrar = _registrar(tmp_path, custody, api)
    object_ref = register_structure_artifact(
        registrar, artifact, report, binding, custody_root=custody
    )
    assert set(object_ref) == {"object_type", "object_id", "schema_version", "sha256"}
    assert object_ref["object_type"] == "DataAnalysisArtifact"
    assert object_ref["sha256"] == artifact["sha256"]
    record = api.read_artifact_record(tmp_path / "data-analysis-project", object_ref["object_id"])
    stored = api.resolve_artifact_path(tmp_path / "data-analysis-project", object_ref["object_id"])
    assert record["source_class"] == "computational_output"
    assert stored.read_bytes() == source.read_bytes()
    assert _sha_bytes(stored.read_bytes()) == artifact["sha256"]
    assert api.register_calls == 1


@pytest.mark.parametrize(
    "tamper",
    ["original_bytes", "missing_artifact_field", "stale_report", "wrong_run", "wrong_target", "mapping_bytes"],
)
def test_builder_handoff_rejects_tampering_stale_report_and_wrong_run_target_before_registration(tmp_path, tamper):
    _, custody, handoff = _pipeline_generated_handoff(tmp_path)
    artifact = dict(handoff["artifact"])
    report = dict(handoff["validation_report"])
    binding = dict(handoff["binding"])
    if tamper == "original_bytes":
        raw = custody / artifact["custody_path"]
        raw.write_bytes(raw.read_bytes() + b"tampered")
    elif tamper == "missing_artifact_field":
        artifact.pop("artifact_record_path")
    elif tamper == "stale_report":
        report["report_sha256"] = "0" * 64
    elif tamper == "wrong_run":
        binding["project_run_id"] = "OTHER_RUN"
    elif tamper == "wrong_target":
        binding["target_id"] = "OTHER_TARGET"
    elif tamper == "mapping_bytes":
        mapping = custody / report["derived_structure_path"]
        mapping.write_bytes(mapping.read_bytes() + b"tampered")

    api = FakeDataAnalysisAPI()
    registrar = _registrar(tmp_path, custody, api)
    with pytest.raises((StructureArtifactBridgeError, StructureBuilderHandoffError, ValueError, OSError)):
        register_structure_artifact(
            registrar, artifact, report, binding, custody_root=custody
        )
    assert api.register_calls == 0


def test_builder_handoff_rejects_noncanonical_or_mismatched_object_ref(tmp_path):
    _, custody, handoff = _pipeline_generated_handoff(tmp_path)

    def mismatched_registrar(artifact, report, binding):
        return {
            "object_type": "DataAnalysisArtifact",
            "object_id": "ART-WRONG-SHA",
            "schema_version": "1.0.0",
            "sha256": "0" * 64,
        }

    with pytest.raises(ValueError, match="ObjectRef"):
        register_structure_artifact(
            mismatched_registrar,
            handoff["artifact"],
            handoff["validation_report"],
            handoff["binding"],
            custody_root=custody,
        )


def test_user_supplied_structure_still_uses_same_registrar_contract_with_zero_builder_calls(tmp_path):
    custody, handoff = _fixture(tmp_path, "salt.xyz")
    assert handoff["route"] == "USER_SUPPLIED_STRUCTURE_IMPORT"
    assert handoff["builder_invocations"] == 0
    api = FakeDataAnalysisAPI()
    registrar = _registrar(tmp_path, custody, api)
    object_ref = register_structure_artifact(
        registrar,
        handoff["artifact"],
        handoff["validation_report"],
        handoff["binding"],
        custody_root=custody,
    )
    record = api.read_artifact_record(tmp_path / "data-analysis-project", object_ref["object_id"])
    assert object_ref["sha256"] == handoff["artifact"]["sha256"]
    assert record["source_class"] == "other"
    assert api.register_calls == 1


