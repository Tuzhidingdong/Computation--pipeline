from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pytest

from pipeline_contracts.subtask_postprocess_brief import (
    QCVerdict,
    evaluate_recovered_subtask,
)


class FakeDataAnalysis:
    supports_dft_analysis = True

    def __init__(self, root: Path):
        self.root = root
        self.files = {}
        self.records = {}
        self.output = {
            "result": {
                "total_energy_hartree": -123.456,
                "scf_steps": 18,
                "optimization_steps": 27,
                "max_force": 0.0004,
            }
        }

    def add(self, artifact_id: str, name: str, data: bytes) -> str:
        path = self.root / name
        path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        self.files[artifact_id] = path
        self.records[artifact_id] = {
            "artifact_id": artifact_id,
            "schema_version": "1.0",
            "sha256": digest,
            "size_bytes": len(data),
            "format_id": "cp2k_output" if name.endswith(".out") else "xyz",
            "source_class": "original_as_received",
            "parent_artifact_ids": [],
            "stored_relative_path": name,
        }
        return artifact_id

    def load_artifact_record(self, project_root: str, artifact_id: str):
        return self.records[artifact_id]

    def resolve_artifact_path(self, project_root: str, artifact_id: str):
        return self.files[artifact_id]

    def open_artifact(self, project_root: str, artifact_id: str):
        return io.BytesIO(self.files[artifact_id].read_bytes())

    def run_dft_operation(self, project_root: str, operation_id: str, request: dict):
        assert operation_id == "dft.artifact.read"
        assert request["artifact_id"] in self.files
        return self.output


@pytest.fixture
def provider(tmp_path):
    api = FakeDataAnalysis(tmp_path)
    api.add("ART-OUTPUT", "job.out", b"CP2K| PROGRAM ENDED AT 2026-12-04")
    api.add("ART-STRUCT", "optimized.xyz", b"2\noptimized\nH 0 0 0\nH 0 0 0.74\n")
    return api


def test_geo_opt_converged_extracts_metrics_and_unlocks_energy(provider, tmp_path):
    brief = evaluate_recovered_subtask(
        {"task_id": "geo-1", "case_id": "case-A", "run_type": "GEO_OPT",
         "system_label": "Cu-20", "spin_label": "triplet"},
        {"cp2k_output": "ART-OUTPUT", "optimized_structure": "ART-STRUCT"},
        data_analysis_api=provider, project_root=tmp_path,
        cst_qc={"cp2k_version": "2026.1", "program_normal_termination": True,
                "scf_converged": True, "geometry_optimization_completed": True},
        downstream_tasks=[{"task_id": "energy-1", "run_type": "ENERGY"}],
    )
    assert brief.qc_verdict == QCVerdict.PASSED_CONVERGED.value
    assert brief.metrics["total_energy"] == -123.456
    assert brief.metrics["optimization_steps"] == 27
    action = brief.next_actions[0]
    assert action["task_id"] == "energy-1"
    assert action["required_artifact_ids"] == ["ART-STRUCT"]
    assert action["submission_authorized"] is False
    assert brief.scientific_review == "NOT_ASSESSED"
    assert "不跨自旋排序" in brief.to_markdown()
    assert brief.to_dict()["qc_verdict"] == QCVerdict.PASSED_CONVERGED.value


def test_normal_exit_at_geometry_step_limit_blocks_downstream(provider, tmp_path):
    brief = evaluate_recovered_subtask(
        {"task_id": "geo-2", "run_type": "GEO_OPT"},
        {"cp2k_output": "ART-OUTPUT", "optimized_structure": "ART-STRUCT"},
        data_analysis_api=provider, project_root=tmp_path,
        cst_qc={"cp2k_version": "2026.1", "program_normal_termination": True,
                "scf_converged": True, "geometry_optimization_completed": False},
        downstream_tasks=[{"task_id": "energy-2", "run_type": "ENERGY"}],
    )
    assert brief.qc_verdict == QCVerdict.COMPLETED_NOT_CONVERGED.value
    assert brief.next_actions[0]["action"] == "BLOCK_DOWNSTREAM"
    assert "MAX_ITER" in brief.next_actions[0]["detail"]
    assert "energy-2" not in str(brief.next_actions)


def test_scf_failure_is_fail_closed(provider, tmp_path):
    brief = evaluate_recovered_subtask(
        {"task_id": "geo-3", "run_type": "GEO_OPT"},
        {"cp2k_output": "ART-OUTPUT", "optimized_structure": "ART-STRUCT"},
        data_analysis_api=provider, project_root=tmp_path,
        cst_qc={"program_normal_termination": True, "scf_converged": False,
                "geometry_optimization_completed": False},
        downstream_tasks=[{"task_id": "energy-3", "run_type": "ENERGY"}],
    )
    assert brief.qc_verdict == QCVerdict.SCF_OR_RUNTIME_FAILED.value
    assert brief.next_actions[0]["action"] == "BLOCK_DOWNSTREAM"


def test_sha_mismatch_is_integrity_blocked(provider, tmp_path):
    (tmp_path / "job.out").write_bytes(b"tampered after registration")
    brief = evaluate_recovered_subtask(
        {"task_id": "geo-4", "run_type": "GEO_OPT"},
        {"cp2k_output": "ART-OUTPUT", "optimized_structure": "ART-STRUCT"},
        data_analysis_api=provider, project_root=tmp_path,
        cst_qc={"program_normal_termination": True, "scf_converged": True,
                "geometry_optimization_completed": True},
        downstream_tasks=[{"task_id": "energy-4", "run_type": "ENERGY"}],
    )
    assert brief.qc_verdict == QCVerdict.INTEGRITY_BLOCKED.value
    assert brief.next_actions[0]["action"] == "BLOCK_ALL"
    assert brief.metrics == {}


def test_real_data_analysis_facade_keyword_signature_extracts_metrics(provider, tmp_path):
    class KeywordSignatureDataAnalysis(FakeDataAnalysis):
        def run_dft_operation(self, operation_id: str, **parameters):
            assert operation_id == "dft.artifact.read"
            assert parameters == {
                "project_root": str(tmp_path),
                "artifact_id": "ART-OUTPUT",
            }
            return self.output

    api = KeywordSignatureDataAnalysis(tmp_path)
    api.add("ART-OUTPUT", "job.out", b"CP2K| PROGRAM ENDED AT 2026-12-04")
    api.add("ART-STRUCT", "optimized.xyz", b"2\noptimized\nH 0 0 0\nH 0 0 0.74\n")
    brief = evaluate_recovered_subtask(
        {"task_id": "geo-keyword", "run_type": "GEO_OPT"},
        {"cp2k_output": "ART-OUTPUT", "optimized_structure": "ART-STRUCT"},
        data_analysis_api=api, project_root=tmp_path,
        cst_qc={"program_normal_termination": True, "scf_converged": True,
                "geometry_optimization_completed": True},
    )
    assert brief.qc_verdict == QCVerdict.PASSED_CONVERGED.value
    assert brief.metrics["total_energy"] == -123.456


def test_missing_dft_fields_remain_none(provider, tmp_path):
    provider.output = {"parsed": {"total_energy": -5.0}}
    brief = evaluate_recovered_subtask(
        {"task_id": "energy-5", "run_type": "ENERGY"},
        {"cp2k_output": "ART-OUTPUT"},
        data_analysis_api=provider, project_root=tmp_path,
        cst_qc={"program_normal_termination": True, "scf_converged": True},
    )
    assert brief.metrics["total_energy"] is None
    assert any("total_energy_ha" in warning for warning in brief.warnings)
    assert brief.metrics["scf_steps"] is None
    assert any("不进行估算" in warning for warning in brief.warnings)
