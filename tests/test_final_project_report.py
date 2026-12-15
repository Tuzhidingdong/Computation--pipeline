from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

import pytest

from openpyxl import load_workbook

from pipeline_contracts.final_project_report import (
    FinalProjectReportError,
    _build_methods_markdown,
    BLOCKED_WAITING_FOR_SUBTASKS,
    PARTIAL_INTERIM_REPORT,
    evaluate_final_report_gate,
    generate_final_project_report,
)
from pipeline_contracts.project_result_delivery import VisualizationRequest


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class SyntheticDataAnalysisAPI:
    """Contract test double for the public Data_analysis Artifact API."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.artifact_dir = self.root / "registry" / "artifacts"
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        (self.root / "data" / "original_received").mkdir(parents=True, exist_ok=True)
        (self.root / "data" / "derived").mkdir(parents=True, exist_ok=True)
        self.register_calls: list[dict[str, Any]] = []

    def add_artifact(
        self,
        artifact_id: str,
        payload: bytes,
        *,
        format_id: str,
        role: str,
        parents: tuple[str, ...] = (),
        project_id: str = "PROJECT-FINAL-REPORT",
        project_run_id: str = "RUN-FINAL-REPORT",
    ) -> dict[str, Any]:
        path = self.root / "data" / "original_received" / f"{artifact_id}.dat"
        path.write_bytes(payload)
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "custody_class": "original_as_received",
            "source_class": "computational_output",
            "size_bytes": len(payload),
            "sha256": _sha(payload),
            "format_id": format_id,
            "stored_relative_path": path.relative_to(self.root).as_posix(),
            "parent_artifact_ids": list(parents),
            "provenance": {
                "project_id": project_id,
                "project_run_id": project_run_id,
            },
            "parse_status": "parsed",
            "parse_assurance": "verified",
            "quality_status": "passed",
            "analysis_eligibility": "eligible",
            "use_status": "approved_for_analysis",
            "warnings": [],
            "limitations": [],
        }
        self._write_record(record)
        return {
            "object_ref": {
                "object_type": "DataAnalysisArtifact",
                "object_id": artifact_id,
                "schema_version": "1.0.0",
                "sha256": _sha(payload),
            },
            "format_id": format_id,
            "size_bytes": len(payload),
            "parent_artifact_ids": list(parents),
            "role": role,
        }

    def _write_record(self, record: Mapping[str, Any]) -> None:
        record_path = self.artifact_dir / f"{record['artifact_id']}.json"
        record_path.write_text(
            json.dumps(dict(record), ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )

    def read_artifact_record(self, project_root: str | Path, artifact_id: str) -> dict[str, Any]:
        assert Path(project_root).resolve() == self.root
        return json.loads((self.artifact_dir / f"{artifact_id}.json").read_text(encoding="utf-8"))

    def resolve_artifact_path(self, project_root: str | Path, artifact_id: str) -> Path:
        assert Path(project_root).resolve() == self.root
        record = self.read_artifact_record(project_root, artifact_id)
        return self.root / record["stored_relative_path"]

    def register_derived_artifact(
        self,
        project_root: str | Path,
        file_path: str | Path,
        *,
        source_artifact_ids: list[str],
        format_id: str,
        source_class: str = "computational_output",
        provenance: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        assert Path(project_root).resolve() == self.root
        path = Path(file_path).resolve()
        path.relative_to((self.root / "data" / "derived").resolve())
        payload = path.read_bytes()
        artifact_id = f"DERIVED-{len(self.register_calls) + 1:03d}"
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "custody_class": "generated",
            "source_class": source_class,
            "size_bytes": len(payload),
            "sha256": _sha(payload),
            "format_id": format_id,
            "stored_relative_path": path.relative_to(self.root).as_posix(),
            "parent_artifact_ids": list(source_artifact_ids),
            "derived_from_artifact_ids": list(source_artifact_ids),
            "provenance": dict(provenance or {}),
            "parse_status": "not_attempted",
            "parse_assurance": "not_applicable",
            "quality_status": "not_assessed",
            "analysis_eligibility": "not_assessed",
            "use_status": "undecided",
            "warnings": list(kwargs.get("warnings") or []),
            "limitations": list(kwargs.get("limitations") or []),
        }
        self._write_record(record)
        self.register_calls.append({
            "artifact_id": artifact_id,
            "path": str(path),
            "parents": list(source_artifact_ids),
            "format_id": format_id,
        })
        return {"artifact_id": artifact_id, "sha256": _sha(payload), "artifact": record}


class SyntheticRegisteredRenderer:
    def __init__(self):
        self.calls = 0

    def list_registered_operations(self):
        return [{
            "operation_id": "fixture.scf-convergence",
            "operation_version": "1.0.0",
            "status": "implemented",
            "delivery_kind": "visualization",
        }]

    def execute(self, operation, *, input_paths, output_dir, parameters):
        self.calls += 1
        assert operation["operation_id"] == "fixture.scf-convergence"
        assert input_paths and input_paths[0].is_file()
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / "scf-convergence.png"
        path.write_bytes(bytes.fromhex(
            "89504e470d0a1a0a0000000d494844520000000100000001"
            "08060000001f15c4890000000b49444154789c636000020000"
            "050001a5f645400000000049454e44ae426082"
        ))
        return {
            "source_artifact_ids": ["RESULT-001"],
            "outputs": [{"path": str(path), "format_id": "png", "role": "scf_convergence"}],
            "warnings": [],
        }


def _fixture(tmp_path: Path, *, partial: bool = False):
    root = tmp_path / "data-analysis"
    root.mkdir()
    api = SyntheticDataAnalysisAPI(root)
    input_ref = api.add_artifact(
        "INPUT-001",
        b"&GLOBAL\n  PROJECT Cu20\n&END GLOBAL\n",
        format_id="cp2k_input",
        role="input",
    )
    output_ref = api.add_artifact(
        "RESULT-001",
        b"verified parsed result artifact\n",
        format_id="cp2k_parsed_result",
        role="output",
        parents=("INPUT-001",),
    )
    receipt = {
        "status": "completed",
        "analysis_run_id": "ANALYSIS-RUN-001",
        "analysis_run_locator": "registry/analysis_runs/ANALYSIS-RUN-001.json",
        "operation": {
            "operation_id": "cp2k.result.parse",
            "operation_version": "1.0.0",
            "effective_parameters": {"parser": "cp2k-output-reader"},
        },
        "reader_receipts": [{"reader_id": "cp2k-reader", "reader_version": "1.0.0"}],
        "consumed_input_artifacts": [input_ref],
        "derived_artifacts": [output_ref],
        "qc": {"status": "passed", "checks": [{"check_id": "energy-finite", "status": "passed"}]},
        "warnings": [],
        "blocking_reasons": [],
        "provenance": {
            "project_id": "PROJECT-FINAL-REPORT",
            "project_run_id": "RUN-FINAL-REPORT",
        },
    }
    completed = {
        "task_id": "TASK-CU20-S1",
        "system": "Cu20",
        "spin_multiplicity": 1,
        "calculation_type": "geometry_optimization",
        "status": "COMPLETED",
        "slurm_terminal_state": "COMPLETED",
        "qc": {"status": "PASSED", "grade": "A"},
        "result_artifact_ids": ["RESULT-001"],
        "parsed_results": {
            "total_energy_ha": -123.456,
            "cp2k_version": "2025.2",
            "scf_steps": 23,
            "optimization_steps": 8,
            "converged": True,
        },
    }
    subtasks = [completed]
    if partial:
        subtasks.append({
            "task_id": "TASK-CU20-S3",
            "system": "Cu20",
            "spin_multiplicity": 3,
            "calculation_type": "single_point",
            "status": "PENDING",
            "slurm_terminal_state": "RUNNING",
            "qc": {"status": "NOT_ASSESSED"},
        })
    plan = {
        "schema_version": "1.0",
        "plan_id": "PLAN-CU20",
        "title": "Cu20 spin comparison",
        "method": {
            "functional": "PBE",
            "dispersion_correction": "D3(BJ)",
            "basis_set": "DZVP-MOLOPT-SR-GTH",
            "pseudopotential": "GTH-PBE",
        },
        "structure": {"periodicity": "NONE", "poisson_solver": "MT"},
        "calculations": [{"id": "relax", "operation": "geometry_optimization"}],
        "metadata": {"frozen": True},
    }
    request = {
        "project_id": "PROJECT-FINAL-REPORT",
        "project_run_id": "RUN-FINAL-REPORT",
        "all_tasks_completed": not partial,
        "explicit_user_request": partial,
        "subtasks": subtasks,
        "calculation_plan": plan,
        "calculation_plan_frozen": True,
        "input_deck_parameters": {
            "CUTOFF": 600,
            "REL_CUTOFF": 60,
            "EPS_SCF": 1.0e-6,
            "SCF": {"mixing": 0.4},
        },
        "analysis_receipt": receipt,
    }
    return root, api, request


def _read_deliverable(root: Path, api: SyntheticDataAnalysisAPI, result, name: str) -> tuple[dict[str, Any], bytes]:
    descriptor = result.deliverables[name]
    record = api.read_artifact_record(root, descriptor["artifact_id"])
    path = root / record["stored_relative_path"]
    payload = path.read_bytes()
    assert _sha(payload) == record["sha256"] == descriptor["sha256"]
    assert len(payload) == record["size_bytes"] == descriptor["size_bytes"]
    assert record["parent_artifact_ids"] == descriptor["parent_artifact_ids"]
    return record, payload


def test_gate_blocks_incomplete_tasks_without_explicit_user_request():
    decision = evaluate_final_report_gate(
        all_tasks_completed=False,
        explicit_user_request=False,
        subtasks=[{
            "task_id": "TASK-PENDING",
            "status": "RUNNING",
            "qc": {"status": "NOT_ASSESSED"},
        }],
    )
    assert decision.allowed is False
    assert decision.status == BLOCKED_WAITING_FOR_SUBTASKS
    assert decision.report_mode is None
    assert decision.missing_subtasks[0]["task_id"] == "TASK-PENDING"


def test_explicit_user_request_generates_marked_partial_four_piece_report(tmp_path: Path):
    root, api, request = _fixture(tmp_path, partial=True)
    request["requested_visualizations"] = [{
        "operation_id": "missing.renderer",
        "operation_version": "1.0.0",
        "input_artifact_ids": ["RESULT-001"],
        "parameters": {},
    }]
    result = generate_final_project_report(
        request,
        data_analysis_api=api,
        project_root=root,
    )
    assert result.status == PARTIAL_INTERIM_REPORT
    assert result.report_mode == PARTIAL_INTERIM_REPORT
    assert result.gate.missing_subtasks[0]["task_id"] == "TASK-CU20-S3"
    assert set(result.deliverables) == {
        "computational_methods.md",
        "project_results_summary.xlsx",
        "visualization_bundle",
        "scientific_conclusions.md",
    }
    _, methods = _read_deliverable(root, api, result, "computational_methods.md")
    _, conclusions = _read_deliverable(root, api, result, "scientific_conclusions.md")
    _, manifest_bytes = _read_deliverable(root, api, result, "visualization_bundle")
    assert PARTIAL_INTERIM_REPORT.encode() in methods
    assert b"TASK-CU20-S3" in methods
    assert PARTIAL_INTERIM_REPORT.encode() in conclusions
    assert b"scientific_review: NOT_ASSESSED" in conclusions
    manifest = json.loads(manifest_bytes)
    assert manifest["report_mode"] == PARTIAL_INTERIM_REPORT
    assert manifest["requests"][0]["status"] == "VISUALIZATION_CAPABILITY_UNAVAILABLE"
    assert len(api.register_calls) == 4


def test_all_completed_registers_and_reads_back_four_pieces_and_excel(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    request["requested_visualizations"] = [VisualizationRequest(
        operation_id="fixture.scf-convergence",
        operation_version="1.0.0",
        input_artifact_ids=("RESULT-001",),
        parameters={"series": "scf_energy"},
    )]
    renderer = SyntheticRegisteredRenderer()
    result = generate_final_project_report(
        request,
        data_analysis_api=api,
        project_root=root,
        visualization_executor=renderer,
    )
    assert result.status == "COMPLETED"
    assert result.report_mode == "FULL_REPORT"
    assert renderer.calls == 1
    assert len(result.visualization_artifacts) == 1
    assert len(result.deliverables) == 4
    assert len(api.register_calls) == 5
    assert all(call["parents"] for call in api.register_calls)

    methods_record, methods = _read_deliverable(root, api, result, "computational_methods.md")
    assert b"PBE" in methods
    assert b"D3(BJ)" in methods
    assert b"DZVP-MOLOPT-SR-GTH" in methods
    assert b"600" in methods
    assert "[未在已验证输入中声明]".encode("utf-8") in methods

    workbook_record, _ = _read_deliverable(root, api, result, "project_results_summary.xlsx")
    workbook_path = root / workbook_record["stored_relative_path"]
    workbook = load_workbook(workbook_path, data_only=True)
    assert workbook.sheetnames == ["Overview", "Subtask_Results", "Artifact_Provenance"]
    overview = list(workbook["Overview"].values)
    overview_map = {row[0]: row[1] for row in overview[1:]}
    assert overview_map["Project ID"] == "PROJECT-FINAL-REPORT"
    assert overview_map["Run ID"] == "RUN-FINAL-REPORT"
    assert overview_map["Plan Completion"] == "1/1"
    assert overview_map["Report Mode"] == "FULL_REPORT"
    assert overview_map["Scientific Review"] == "NOT_ASSESSED"

    subtask_sheet = workbook["Subtask_Results"]
    headers = [cell.value for cell in subtask_sheet[1]]
    values = [cell.value for cell in subtask_sheet[2]]
    assert headers == [
        "task_id", "system", "spin_multiplicity", "calculation_type",
        "slurm_terminal_state", "quality_grade", "cp2k_version",
        "total_energy_ha", "total_energy_ev", "scf_steps",
        "optimization_steps", "convergence_status",
    ]
    result_row = dict(zip(headers, values))
    assert result_row["task_id"] == "TASK-CU20-S1"
    assert result_row["cp2k_version"] == "2025.2"
    assert result_row["total_energy_ha"] == -123.456
    assert result_row["total_energy_ev"] < 0
    assert result_row["scf_steps"] == 23
    assert result_row["optimization_steps"] == 8
    assert result_row["convergence_status"] == "CONVERGED"

    provenance_sheet = workbook["Artifact_Provenance"]
    provenance_headers = [cell.value for cell in provenance_sheet[1]]
    assert provenance_headers == [
        "artifact_id", "role", "format_id", "size_bytes", "sha256", "parent_artifact_ids",
    ]
    provenance_rows = list(provenance_sheet.iter_rows(min_row=2, values_only=True))
    provenance_map = {row[0]: row for row in provenance_rows}
    assert "INPUT-001" in provenance_map
    assert "RESULT-001" in provenance_map
    assert provenance_map["RESULT-001"][4] == api.read_artifact_record(root, "RESULT-001")["sha256"]
    assert json.loads(provenance_map["RESULT-001"][5]) == ["INPUT-001"]
    workbook.close()

    _, manifest_bytes = _read_deliverable(root, api, result, "visualization_bundle")
    manifest = json.loads(manifest_bytes)
    assert manifest["status"] == "COMPLETED_WITH_WARNINGS"
    assert len(manifest["registered_visualization_artifacts"]) == 1
    assert manifest["requests"][0]["status"] == "COMPLETED_WITH_WARNINGS"
    assert any(
        warning.get("code") == "MISSING_PLOT_SOURCE_DATA"
        for warning in manifest["requests"][0]["warnings"]
    )
    assert manifest["registered_visualization_artifacts"][0]["verified_readback"] is True

    _, conclusions = _read_deliverable(root, api, result, "scientific_conclusions.md")
    assert b"NOT_ASSESSED" in conclusions
    assert b"does not replace" not in conclusions.lower() or "人工科学审稿".encode("utf-8") in conclusions

    # Every returned deliverable has a canonical registry record and matching bytes.
    for name in result.deliverables:
        _read_deliverable(root, api, result, name)
    assert methods_record["quality_status"] == "not_assessed"


@pytest.mark.parametrize("engine", ["orca", "lammps"])
def test_final_report_uses_only_the_selected_engine_method_fields_and_citations(tmp_path: Path, engine: str):
    root, api, request = _fixture(tmp_path)
    request["calculation_plan"]["execution"] = {"engine_name": engine, "backend": engine}
    request["calculation_plan"]["metadata"]["engine_name"] = engine
    if engine == "orca":
        request["calculation_plan"]["method"] = {
            "engine_name": "orca", "software": "ORCA", "software_version": "6.0.1",
            "functional": "PBE0", "basis_set": "def2-TZVP",
            "dispersion_correction": "D4", "solvation_model": "CPCM(water)",
            "task_type": "OPT", "charge": 0, "multiplicity": 1,
            "ri_approximation": "RIJCOSX", "aux_basis": "def2/J",
        }
    else:
        request["calculation_plan"]["method"] = {
            "engine_name": "lammps", "software": "LAMMPS", "software_version": "2022",
            "force_field_family": "EAM/alloy", "required_packages": ["MANYBODY"],
            "ensemble": {"kind": "minimize"},
            "potential_files": [{"input_name": "Cu.eam.alloy", "sha256": "e" * 64}],
            "units": "metal", "boundary": "p p p", "run_steps": 1000,
        }

    result = generate_final_project_report(
        request, data_analysis_api=api, project_root=root,
    )
    _, methods = _read_deliverable(root, api, result, "computational_methods.md")
    text = methods.decode("utf-8")
    assert "## References" in text
    assert engine.upper() in text
    assert "CUTOFF" not in text and "REL_CUTOFF" not in text
    assert "Poisson 求解器" not in text
    if engine == "orca":
        assert "RI/RIJCOSX" in text
        assert "def2/J" in text
    else:
        assert "力场家族" in text and "EAM/alloy" in text
        assert "模拟总步数" in text


def test_final_report_refuses_unknown_explicit_engine_instead_of_cp2k_field_table():
    with pytest.raises(FinalProjectReportError, match="unsupported engine_name"):
        _build_methods_markdown(
            report_mode="FULL_REPORT",
            plan={"engine_name": "vasp"},
            sources=[],
            missing_subtasks=[],
        )
