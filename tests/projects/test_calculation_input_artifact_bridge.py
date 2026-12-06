from __future__ import annotations

import hashlib
import os
import json
import shutil
import uuid
from pathlib import Path

import pytest

from pipeline_contracts.calculation_input import write_prepared_calculation_input_handoff
from pipeline_contracts.calculation_input_artifact_bridge import (
    CalculationInputArtifactBridgeError,
    register_prepared_calculation_input_handoff,
)
from pipeline_contracts.integrations.data_analysis import build_data_analysis_integration


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FakeDataAnalysisAPI:
    """Small directory-capable double for the existing Data_analysis public API."""

    def __init__(self):
        self.register_calls = 0

    def register_inputs(
        self,
        project_root,
        input_path,
        *,
        source_class="unknown",
        received_from=None,
        project_id=None,
        project_run_id=None,
        task_id=None,
        calculation_family=None,
        metadata=None,
        provenance=None,
        **kwargs,
    ):
        self.register_calls += 1
        root = Path(project_root)
        source = Path(input_path)
        source_files = (
            [(p, p.relative_to(source).as_posix()) for p in sorted(source.rglob("*")) if p.is_file()]
            if source.is_dir() else [(source, source.name)]
        )
        batch_id = "BATCH-" + uuid.uuid4().hex[:12].upper()
        records = []
        artifact_dir = root / "registry" / "artifacts"
        artifact_dir.mkdir(parents=True, exist_ok=True)
        for original, relative in source_files:
            artifact_id = "ART-" + uuid.uuid4().hex[:16].upper()
            destination = root / "data" / "original_received" / batch_id / Path(relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original, destination)
            record = {
                "schema_version": "1.0.0",
                "artifact_id": artifact_id,
                "batch_id": batch_id,
                "custody_class": "original_as_received",
                "storage_mode": "local_copy",
                "source_class": source_class,
                "original_name": original.name,
                "received_relative_path": relative,
                "stored_relative_path": destination.relative_to(root).as_posix(),
                "size_bytes": destination.stat().st_size,
                "sha256": _sha(destination),
                "format": {"format_id": original.suffix.lstrip(".") or "unknown"},
                "format_id": original.suffix.lstrip(".") or "unknown",
                "project_id": project_id,
                "project_run_id": project_run_id,
                "task_id": task_id,
                "calculation_family": calculation_family,
                "metadata": dict(metadata or {}),
                "provenance": dict(provenance or {}),
                "receipt_time": "2026-12-05T00:00:00+00:00",
                "received_from": received_from,
                "exact_duplicate_of": None,
                "parse_status": "not_attempted",
                "parse_assurance": "not_applicable",
                "quality_status": "not_assessed",
                "analysis_eligibility": "not_assessed",
                "use_status": "undecided",
                "warnings": [],
            }
            (artifact_dir / f"{artifact_id}.json").write_text(
                json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
            records.append(record)
        return {
            "registered_count": len(records),
            "failures": [],
            "artifact_ids": [item["artifact_id"] for item in records],
        }

    def read_artifact_record(self, project_root, artifact_id):
        path = Path(project_root) / "registry" / "artifacts" / f"{artifact_id}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        assert record["artifact_id"] == artifact_id
        return record

    def resolve_artifact_path(self, project_root, artifact_id):
        record = self.read_artifact_record(project_root, artifact_id)
        path = Path(project_root).joinpath(*Path(record["stored_relative_path"]).parts)
        assert _sha(path) == record["sha256"]
        return path


def _make_prepared_package(tmp_path: Path, *, api=None, data_analysis_root=None):
    data_analysis_root = data_analysis_root or (tmp_path / "data-analysis-project")
    data_analysis_root.mkdir(parents=True, exist_ok=True)
    api = api or FakeDataAnalysisAPI()

    structure_source = tmp_path / "source-structure.xyz"
    structure_source.write_bytes(b"2\nsynthetic registered source structure\nH 0 0 0\nH 0 0 0.74\n")
    structure_registration = api.register_inputs(
        data_analysis_root,
        structure_source,
        source_class="other",
        received_from="SYNTHETIC_TEST_STRUCTURE_SOURCE",
        project_id="corr-dft-v4-1",
        project_run_id="corr-dft-v4-1-run",
        task_id="structure-intake",
        metadata={"artifact_role": "synthetic-test-source-structure"},
    )
    structure_id = structure_registration["artifact_ids"][0]
    structure_sha = _sha(structure_source)

    source_deck = tmp_path / "generated-cp2k.inp"
    source_deck.write_text(
        "&GLOBAL\n  PROJECT synthetic\n  RUN_TYPE GEO_OPT\n&END GLOBAL\n",
        encoding="utf-8",
    )
    input_sha = _sha(source_deck)
    basis = tmp_path / "BASIS_MOLOPT.synthetic"
    potential = tmp_path / "GTH_POTENTIALS.synthetic"
    basis.write_bytes(b"SYNTHETIC BASIS BYTES\n")
    potential.write_bytes(b"SYNTHETIC POTENTIAL BYTES\n")

    preparation = {
        "technical_validation_status": "PASS",
        "execution_authorized": False,
        "scientifically_approved": False,
        "input_path": str(source_deck),
        "input_sha256": input_sha,
        "calculation_input": {
            "schema_version": "1.0.0",
            "input_id": "calc-input-synthetic-cp2k",
            "run_id": "corr-dft-v4-1-run",
            "target_id": "cu20",
            "backend_id": "cp2k",
            "format_id": "cp2k_input",
            "source": {"kind": "GENERATED", "generator_called": True},
            "file": {
                "path": str(source_deck),
                "sha256": input_sha,
                "size_bytes": source_deck.stat().st_size,
            },
            "structure_ref": {
                "artifact_id": structure_id,
                "sha256": structure_sha,
                "format_id": "xyz",
            },
            "validation_status": "PASS",
        },
    }
    package = write_prepared_calculation_input_handoff(
        preparation,
        tmp_path / "prepared-input-package",
        project_id="corr-dft-v4-1",
        plan_id="corr-dft-v4-1-cp2k-geo-opt",
        plan_sha256="a" * 64,
        data_classification="SYNTHETIC_TEST_ONLY",
        dependencies={
            "basis": {
                "path": str(basis),
                "sha256": _sha(basis),
                "evidence_id": "SYNTHETIC_TEST_BASIS_SOURCE",
            },
            "potential": {
                "path": str(potential),
                "sha256": _sha(potential),
                "evidence_id": "SYNTHETIC_TEST_POTENTIAL_SOURCE",
            },
        },
    )
    return package, api, data_analysis_root, structure_id, structure_sha


def test_prepared_cp2k_handoff_registers_all_package_files_and_reads_back_exact_bytes(tmp_path):
    package, api, data_analysis_root, structure_id, structure_sha = _make_prepared_package(tmp_path)

    result = register_prepared_calculation_input_handoff(
        package,
        project_id="corr-dft-v4-1",
        project_run_id="corr-dft-v4-1-run",
        target_id="cu20",
        data_analysis_api=api,
        data_analysis_project_root=data_analysis_root,
    )

    assert result["status"] == "REGISTERED"
    assert result["artifact_registration_status"] == "REGISTERED"
    assert result["calculation_input"]["file"]["artifact_id"] == result["object_refs"]["input"]["object_id"]
    assert result["calculation_input"]["file"]["sha256"] == package["manifest"]["input"]["sha256"]
    assert result["structure"]["object_ref"]["object_id"] == structure_id
    assert result["structure"]["object_ref"]["sha256"] == structure_sha
    assert set(result["object_refs"]["dependencies"]) == {"basis", "potential"}
    assert len(result["artifacts"]) == 5
    assert all(row["object_ref"]["object_type"] == "DataAnalysisArtifact" for row in result["artifacts"].values())
    assert all(Path(row["path"]).is_file() and _sha(Path(row["path"])) == row["sha256"] for row in result["artifacts"].values())
    assert result["execution_authorized"] is False
    assert result["scientifically_approved"] is False
    assert result["owner_approval_status"] == "NOT_REQUESTED"

    # Repeating the exact same scope and package reuses the verified immutable
    # records in Data_analysis; it must not create another batch or overwrite.
    calls_after_first_registration = api.register_calls
    reused = register_prepared_calculation_input_handoff(
        package,
        project_id="corr-dft-v4-1",
        project_run_id="corr-dft-v4-1-run",
        target_id="cu20",
        data_analysis_api=api,
        data_analysis_project_root=data_analysis_root,
    )
    assert reused["status"] == "REUSED"
    assert reused["object_refs"] == result["object_refs"]
    assert api.register_calls == calls_after_first_registration


def test_prepared_cp2k_handoff_bridge_rejects_tampered_input_before_registration(tmp_path):
    package, api, data_analysis_root, _structure_id, _structure_sha = _make_prepared_package(tmp_path)
    package_root = Path(package["handoff_dir"])
    input_path = package_root / package["manifest"]["input"]["path"]
    input_path.write_bytes(input_path.read_bytes() + b"TAMPER")

    with pytest.raises(CalculationInputArtifactBridgeError) as exc:
        register_prepared_calculation_input_handoff(
            package,
            project_id="corr-dft-v4-1",
            project_run_id="corr-dft-v4-1-run",
            target_id="cu20",
            data_analysis_api=api,
            data_analysis_project_root=data_analysis_root,
        )
    assert exc.value.code == "CALCULATION_INPUT_HANDOFF_INPUT_SHA_MISMATCH"
    # Only the source Structure Artifact was registered by fixture setup.
    assert api.register_calls == 1


def test_prepared_cp2k_handoff_bridge_enforces_project_run_and_target_scope(tmp_path):
    package, api, data_analysis_root, _structure_id, _structure_sha = _make_prepared_package(tmp_path)
    with pytest.raises(CalculationInputArtifactBridgeError) as exc:
        register_prepared_calculation_input_handoff(
            package,
            project_id="corr-dft-v4-1",
            project_run_id="another-run",
            target_id="cu20",
            data_analysis_api=api,
            data_analysis_project_root=data_analysis_root,
        )
    assert exc.value.code == "CALCULATION_INPUT_HANDOFF_SCOPE_MISMATCH"
    assert api.register_calls == 1



def test_prepared_cp2k_handoff_registers_through_the_pinned_data_analysis_api(tmp_path):
    source_root = os.environ.get("PIPELINE_DATA_ANALYSIS_SOURCE_ROOT")
    if not source_root:
        pytest.skip("requires the pinned Data_analysis checkout configured by CI")

    project_root = tmp_path / "real-data-analysis-project"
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
    package, _, data_analysis_root, _structure_id, _structure_sha = _make_prepared_package(
        tmp_path,
        api=api,
        data_analysis_root=project_root,
    )
    result = register_prepared_calculation_input_handoff(
        package,
        project_id="corr-dft-v4-1",
        project_run_id="corr-dft-v4-1-run",
        target_id="cu20",
        data_analysis_api=api,
        data_analysis_project_root=data_analysis_root,
    )
    assert result["status"] == "REGISTERED"
    assert result["object_refs"]["input"]["object_type"] == "DataAnalysisArtifact"
    for relative, artifact in result["artifacts"].items():
        record = api.read_artifact_record(data_analysis_root, artifact["object_ref"]["object_id"])
        resolved = api.resolve_artifact_path(data_analysis_root, artifact["object_ref"]["object_id"])
        assert record["sha256"] == artifact["sha256"]
        assert resolved.read_bytes() == (Path(package["handoff_dir"]) / relative).read_bytes()
        assert _sha(resolved) == artifact["sha256"]
    assert result["execution_authorized"] is False
    assert result["scientifically_approved"] is False
