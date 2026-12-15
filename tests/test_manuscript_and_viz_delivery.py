from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

import pytest
from openpyxl import load_workbook

from pipeline_contracts.manuscript_and_viz_delivery import (
    DefaultDataAnalysisVisualizationExecutor,
    _strip_delivery_metadata,
    build_manuscript_grade_deliverables,
)
from pipeline_contracts.project_result_delivery import VisualizationRequest
from pipeline_contracts.collection_and_parser_adapter import (
    extract_standardized_cp2k_summary,
    plan_output_collection,
)
from pipeline_contracts.project_task_integration import (
    coordinate_workflow_task_reuse,
    evaluate_workflow_recovery,
)
from pipeline_contracts.workflow import WorkflowStore


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class SyntheticDataAnalysisAPI:
    """Small contract double; the production module still owns verification logic."""

    supports_dft_analysis = True

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.checkout_root = None
        self.artifact_dir = self.root / "registry" / "artifacts"
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        (self.root / "data" / "original_received").mkdir(parents=True, exist_ok=True)
        (self.root / "data" / "derived").mkdir(parents=True, exist_ok=True)
        self.register_calls: list[dict[str, Any]] = []
        self.dft_operations: list[dict[str, Any]] = []
        self.dft_operation_calls: list[dict[str, Any]] = []

    def add_artifact(
        self,
        artifact_id: str,
        payload: bytes,
        *,
        format_id: str,
        role: str,
        parents: tuple[str, ...] = (),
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
            "role": role,
            "original_name": path.name,
            "stored_relative_path": path.relative_to(self.root).as_posix(),
            "parent_artifact_ids": list(parents),
            "provenance": {
                "project_id": "PROJECT-MANUSCRIPT",
                "project_run_id": "RUN-MANUSCRIPT",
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
        (self.artifact_dir / f"{record['artifact_id']}.json").write_text(
            json.dumps(dict(record), ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )

    def read_artifact_record(self, project_root: str | Path, artifact_id: str) -> dict[str, Any]:
        assert Path(project_root).resolve() == self.root
        return json.loads(
            (self.artifact_dir / f"{artifact_id}.json").read_text(encoding="utf-8")
        )

    def load_artifact_record(self, project_root: str | Path, artifact_id: str) -> dict[str, Any]:
        return self.read_artifact_record(project_root, artifact_id)

    def list_artifact_records(self, project_root: str | Path) -> list[dict[str, Any]]:
        assert Path(project_root).resolve() == self.root
        return [
            json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(self.artifact_dir.glob("*.json"))
        ]

    @contextmanager
    def open_artifact(self, project_root: str | Path, artifact_id: str):
        path = self.resolve_artifact_path(project_root, artifact_id)
        with path.open("rb") as stream:
            yield stream

    def list_dft_operations(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self.dft_operations]

    def _register_synthetic_dft_visual(self, operation_id: str, name: str, *,
                                       format_id: str, parents: list[str]) -> dict[str, Any]:
        path = self.root / "data" / "derived" / "synthetic-dft-visuals" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("synthetic rendered " + operation_id + " " + name).encode("utf-8"))
        return self.register_derived_artifact(
            self.root,
            path,
            source_artifact_ids=list(parents),
            format_id=format_id,
            provenance={
                "role": "figure" if format_id in {"png_image", "svg_image", "tiff_image"} else "supporting",
                "operation": {"operation_id": operation_id, "operation_version": "1.0.0"},
            },
        )

    def _register_synthetic_source_data(self, operation_id: str, *, parents: list[str]) -> dict[str, Any]:
        path = self.root / "data" / "derived" / "synthetic-dft-visuals" / f"{operation_id.replace('.', '-')}-source-data.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Energy_minus_EF_eV [eV],dos [states/eV]\\n0.0,1.0\\n", encoding="utf-8")
        return self.register_derived_artifact(
            self.root,
            path,
            source_artifact_ids=list(parents),
            format_id="csv",
            provenance={
                "role": "source_data",
                "operation": {"operation_id": operation_id, "operation_version": "1.0.0"},
            },
        )

    def run_dft_operation(self, operation_id: str, **parameters: Any) -> dict[str, Any]:
        self.dft_operation_calls.append({"operation_id": operation_id, "parameters": dict(parameters)})
        if operation_id == "dft.artifact.read":
            assert parameters.get("artifact_id")
            return {"result": {"total_energy_hartree": -123.456, "optimization_steps": 8}}
        project_root = Path(parameters.get("project_root", self.root)).resolve()
        assert project_root == self.root
        if operation_id == "dft.scf.convergence.plot":
            source_id = parameters["source_artifact_id"]
            image = self._register_synthetic_dft_visual(
                operation_id, "scf-convergence.png", format_id="png_image", parents=[source_id],
            )
            source_data = self._register_synthetic_source_data(operation_id, parents=[source_id])
            source_id_value = source_data["artifact_id"]
            source_sha = source_data["sha256"]
            return {
                "status": "completed",
                "derived_artifacts": [image],
                "evidence": {"source_data_artifact_id": source_id_value, "source_data_sha256": source_sha},
                "source_data_artifacts": [{
                    "source_data_artifact_id": source_id_value,
                    "source_data_sha256": source_sha,
                    "source_data_format": "csv",
                }],
                "warnings": [],
            }
        if operation_id == "dft.pdos.plot":
            source_ids = list(parameters["artifact_ids"])
            png = self._register_synthetic_dft_visual(
                operation_id, "pdos.png", format_id="png_image", parents=source_ids,
            )
            svg = self._register_synthetic_dft_visual(
                operation_id, "pdos.svg", format_id="svg_image", parents=source_ids,
            )
            source_data = self._register_synthetic_source_data(operation_id, parents=source_ids)
            source_id_value = source_data["artifact_id"]
            source_sha = source_data["sha256"]
            return {
                "status": "completed",
                "result": {
                    "figure_outputs": [
                        {"artifact_id": png["artifact_id"], "sha256": png["sha256"]},
                        {"artifact_id": svg["artifact_id"], "sha256": svg["sha256"]},
                    ],
                    "source_data_artifact_id": source_id_value,
                    "source_data_sha256": source_sha,
                    "warnings": [],
                },
                "evidence": {"source_data_artifact_id": source_id_value, "source_data_sha256": source_sha},
                "source_data_artifacts": [{
                    "source_data_artifact_id": source_id_value,
                    "source_data_sha256": source_sha,
                    "source_data_format": "csv",
                }],
                # Matches the real Data_analysis contract: figure output rows
                # carry both their own Artifact ID and the Source Data reference.
                "outputs": [
                    {
                        "role": "figure",
                        "artifact_id": png["artifact_id"],
                        "source_data_artifact_id": source_id_value,
                        "source_data_sha256": source_sha,
                    },
                    {
                        "role": "figure",
                        "artifact_id": svg["artifact_id"],
                        "source_data_artifact_id": source_id_value,
                        "source_data_sha256": source_sha,
                    },
                ],
            }
        if operation_id == "dft.cube.read":
            source_id = parameters["source_artifact_id"]
            volume = self._register_synthetic_dft_visual(
                operation_id, "cube-volume.npy", format_id="dft_cube_volume_npy", parents=[source_id],
            )
            metadata = self._register_synthetic_dft_visual(
                operation_id, "cube-volume.metadata.json", format_id="dft_cube_volume_metadata",
                parents=[source_id, volume["artifact_id"]],
            )
            return {
                "status": "parsed",
                "data": {
                    "shape": [4, 4, 4],
                    "volume_artifact_id": volume["artifact_id"],
                    "metadata_artifact_id": metadata["artifact_id"],
                },
                "warnings": [],
            }
        if operation_id == "dft.cube.slice.plot":
            parents = [
                parameters["volume_artifact_id"],
                parameters["metadata_artifact_id"],
            ]
            volume_record = self.read_artifact_record(self.root, parameters["volume_artifact_id"])
            parents = list(dict.fromkeys(list(volume_record["parent_artifact_ids"]) + parents))
            generated = {}
            for key, fmt, name in (
                ("png", "png_image", "cube-slice.png"),
                ("tiff", "tiff_image", "cube-slice.tiff"),
                ("svg", "svg_image", "cube-slice.svg"),
            ):
                generated[key] = self._register_synthetic_dft_visual(
                    operation_id, name, format_id=fmt, parents=parents,
                )
            source_data = self._register_synthetic_source_data(operation_id, parents=parents)
            source_id_value = source_data["artifact_id"]
            source_sha = source_data["sha256"]
            generated["source_data"] = {
                "artifact_id": source_id_value,
                "sha256": source_sha,
                "format_id": "csv",
            }
            return {
                "status": "completed",
                "output_artifacts": generated,
                "evidence": {"source_data_artifact_id": source_id_value, "source_data_sha256": source_sha},
                "source_data_artifacts": [{
                    "source_data_artifact_id": source_id_value,
                    "source_data_sha256": source_sha,
                    "source_data_format": "csv",
                }],
                "warnings": [],
            }
        raise AssertionError(f"unexpected synthetic Data_analysis operation: {operation_id}")

    def resolve_artifact_path(self, project_root: str | Path, artifact_id: str) -> Path:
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
            "role": (provenance or {}).get("role"),
            "original_name": path.name,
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
        call = {
            "artifact_id": artifact_id,
            "path": str(path),
            "parents": list(source_artifact_ids),
            "format_id": format_id,
            "role": (provenance or {}).get("role"),
            "operation": dict((provenance or {}).get("operation") or {}),
        }
        self.register_calls.append(call)
        return {"artifact_id": artifact_id, "sha256": _sha(payload), "artifact": record}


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
            "project_id": "PROJECT-MANUSCRIPT",
            "project_run_id": "RUN-MANUSCRIPT",
        },
    }
    completed = {
        "task_id": "TASK-CU20-S1",
        "system": "Cu20",
        "structure_id": "CU20-GEOMETRY-A",
        "charge": 0,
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
            "maximum_force_ha_per_bohr": 0.0123,
            "dipole_debye": 1.7,
            "nested_metric": {"x": 3.0},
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
        "project_id": "PROJECT-MANUSCRIPT",
        "project_run_id": "RUN-MANUSCRIPT",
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


def _fake_data_analysis_checkout(root: Path, *, operation_status: str = "implemented") -> Path:
    checkout = root / "data-analysis-checkout"
    registries = checkout / "registries"
    registries.mkdir(parents=True)
    operations = {
        "registry_version": "1.0.0",
        "operations": [
            {
                "operation_id": "eis.plot",
                "operation_version": "1.0.0",
                "status": operation_status,
                "outputs": ["nyquist_and_bode_assets", "figure_manifests", "preflight_reports"],
            },
            {
                "operation_id": "visualization.condition_response",
                "operation_version": "1.0.0",
                "status": "implemented_pending_validation",
                "outputs": ["condition_response_figures", "plot_data_tables", "plot_manifest"],
            },
        ],
    }
    capabilities = {
        "registry_version": "1.0.0",
        "capabilities": [{
            "capability_id": "figure.academic.manifest_preflight",
            "status": "implemented",
        }],
    }
    (registries / "operations.json").write_text(json.dumps(operations), encoding="utf-8")
    (registries / "capabilities.json").write_text(json.dumps(capabilities), encoding="utf-8")
    return checkout


def _fake_plot_renderer(calls: list[dict[str, Any]]):
    def render(source: str, output_dir: str, **kwargs: Any) -> dict[str, Any]:
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        calls.append({"source": source, "kwargs": dict(kwargs)})
        tiff = output / "nyquist.tiff"
        svg = output / "nyquist.svg"
        manifest = output / "figure_manifest.json"
        preflight = output / "preflight_report.json"
        report = output / "eis_plot_report.json"
        tiff.write_bytes(b"not-a-real-image-but-a-renderer-output")
        svg.write_text("<svg/>", encoding="utf-8")
        manifest.write_text('{"figure_id":"fixture"}', encoding="utf-8")
        preflight.write_text('{"status":"PASS"}', encoding="utf-8")
        report.write_text('{"status":"PASS"}', encoding="utf-8")
        return {
            "operation_id": "eis.plot",
            "status": "PASS",
            "plot_files": [str(tiff), str(svg)],
            "figure_summaries": [{
                "manifest_path": str(manifest),
                "preflight_report_path": str(preflight),
            }],
            "report_path": str(report),
            "warnings": [],
        }
    return render


def _read_deliverable(root: Path, api: SyntheticDataAnalysisAPI, result, name: str):
    descriptor = result.deliverables[name]
    record = api.read_artifact_record(root, descriptor["artifact_id"])
    path = root / record["stored_relative_path"]
    payload = path.read_bytes()
    assert _sha(payload) == record["sha256"] == descriptor["sha256"]
    assert len(payload) == record["size_bytes"] == descriptor["size_bytes"]
    assert record["parent_artifact_ids"] == descriptor["parent_artifact_ids"]
    return record, payload, path


def test_terminal_gate_blocks_incomplete_tasks_without_explicit_request(tmp_path: Path):
    root, api, request = _fixture(tmp_path, partial=True)
    request["explicit_user_request"] = False

    result = build_manuscript_grade_deliverables(
        request,
        data_analysis_api=api,
        project_root=root,
    )

    assert result.status == "BLOCKED_WAITING_FOR_SUBTASKS"
    assert result.report_mode is None
    assert result.deliverables == {}
    assert api.register_calls == []
    assert result.gate.missing_subtasks[0]["task_id"] == "TASK-CU20-S3"


def test_explicit_partial_report_marks_all_four_deliverables(tmp_path: Path):
    root, api, request = _fixture(tmp_path, partial=True)

    result = build_manuscript_grade_deliverables(
        request,
        data_analysis_api=api,
        project_root=root,
    )

    assert result.status == "PARTIAL_INTERIM_REPORT"
    assert result.report_mode == "PARTIAL_INTERIM_REPORT"
    assert set(result.deliverables) == {
        "computational_methods.md",
        "project_results_summary.xlsx",
        "visualization_bundle",
        "scientific_conclusions.md",
    }
    _, methods, _ = _read_deliverable(root, api, result, "computational_methods.md")
    _, workbook_bytes, workbook_path = _read_deliverable(
        root, api, result, "project_results_summary.xlsx"
    )
    _, manifest_bytes, _ = _read_deliverable(root, api, result, "visualization_bundle")
    _, conclusions, _ = _read_deliverable(root, api, result, "scientific_conclusions.md")
    assert b"PARTIAL_INTERIM_REPORT" in methods
    assert "学术方法叙述草稿".encode("utf-8") in methods
    assert b"TASK-CU20-S3" in methods
    assert b"PARTIAL_INTERIM_REPORT" in conclusions
    assert b"scientific_review: NOT_ASSESSED" in conclusions
    manifest = json.loads(manifest_bytes)
    assert manifest["report_mode"] == "PARTIAL_INTERIM_REPORT"
    assert manifest["status"] == "NOT_REQUESTED"
    workbook = load_workbook(workbook_path, data_only=True)
    assert workbook.sheetnames == ["Overview", "Subtask_Results", "Artifact_Provenance"]
    workbook.close()
    assert workbook_bytes[:2] == b"PK"
    assert len(api.register_calls) == 4


def test_full_report_contains_narrative_parameter_table_three_sheets_and_review_status(
    tmp_path: Path,
):
    root, api, request = _fixture(tmp_path)
    second = dict(request["subtasks"][0])
    second["task_id"] = "TASK-CU20-S1-REPEAT"
    second["parsed_results"] = {
        **dict(second["parsed_results"]),
        "total_energy_ha": -123.556,
    }
    request["subtasks"].append(second)

    result = build_manuscript_grade_deliverables(
        request,
        data_analysis_api=api,
        project_root=root,
    )

    assert result.status == "COMPLETED"
    assert result.report_mode == "FULL_REPORT"
    _, methods, _ = _read_deliverable(root, api, result, "computational_methods.md")
    assert "本研究的计算任务依据".encode("utf-8") in methods
    assert b"PBE" in methods and b"D3(BJ)" in methods
    assert b"DZVP-MOLOPT-SR-GTH" in methods and b"600" in methods
    assert "[未在已验证输入中声明]".encode() in methods

    _, _, workbook_path = _read_deliverable(root, api, result, "project_results_summary.xlsx")
    workbook = load_workbook(workbook_path, data_only=True)
    assert workbook.sheetnames == ["Overview", "Subtask_Results", "Artifact_Provenance"]
    overview = {row[0]: row[1] for row in list(workbook["Overview"].values)[1:]}
    assert overview["Report Mode"] == "FULL_REPORT"
    assert overview["Scientific Review"] == "NOT_ASSESSED"
    headers = [cell.value for cell in workbook["Subtask_Results"][1]]
    values = [cell.value for cell in workbook["Subtask_Results"][2]]
    row = dict(zip(headers, values))
    assert row["task_id"] == "TASK-CU20-S1"
    assert row["cp2k_version"] == "2025.2"
    assert row["total_energy_ha"] == -123.456
    assert row["metric.maximum_force_ha_per_bohr"] == 0.0123
    assert row["metric.dipole_debye"] == 1.7
    assert row["metric.nested_metric.x"] == 3.0
    verified_metrics = json.loads(row["verified_metrics_json"])
    assert verified_metrics["nested_metric"]["x"] == 3.0
    provenance_rows = list(workbook["Artifact_Provenance"].iter_rows(min_row=2, values_only=True))
    assert {row[0] for row in provenance_rows} >= {"INPUT-001", "RESULT-001"}
    workbook.close()

    _, manifest_bytes, _ = _read_deliverable(root, api, result, "visualization_bundle")
    manifest = json.loads(manifest_bytes)
    assert manifest["report_mode"] == "FULL_REPORT"
    _, conclusions, _ = _read_deliverable(root, api, result, "scientific_conclusions.md")
    assert b"scientific_review: NOT_ASSESSED" in conclusions
    assert "同条件数值对照".encode("utf-8") in conclusions
    assert b"0.1" in conclusions


def test_default_executor_dispatches_registered_renderer_and_registers_derived_artifacts(
    tmp_path: Path,
):
    root, api, request = _fixture(tmp_path)
    checkout = _fake_data_analysis_checkout(tmp_path)
    calls: list[dict[str, Any]] = []
    executor = DefaultDataAnalysisVisualizationExecutor(api, source_root=checkout)
    executor._load_eis_plot_function = lambda: _fake_plot_renderer(calls)
    request["requested_visualizations"] = [{
        "operation_id": "eis.plot",
        "operation_version": "1.0.0",
        "input_artifact_ids": ["RESULT-001"],
        "parameters": {"export_mode": "publication"},
    }]

    result = build_manuscript_grade_deliverables(
        request,
        data_analysis_api=api,
        project_root=root,
        visualization_executor=executor,
    )

    assert result.status == "COMPLETED"
    assert len(calls) == 1
    assert calls[0]["kwargs"]["export_mode"] == "publication"
    assert len(result.visualization_artifacts) >= 2
    parents = [call["parents"] for call in api.register_calls]
    assert ["RESULT-001"] in parents
    manifest = result.visualization_bundle
    assert manifest["requests"][0]["status"] == "COMPLETED_WITH_WARNINGS"
    assert any(
        item.get("code") == "MISSING_PLOT_SOURCE_DATA"
        for item in manifest["requests"][0]["warnings"]
    )
    assert len(manifest["registered_visualization_artifacts"]) >= 2
    assert all(item["verified_readback"] is True for item in manifest["registered_visualization_artifacts"])


def test_default_executor_records_missing_inputs_and_unregistered_plot_operation(
    tmp_path: Path,
):
    root, api, request = _fixture(tmp_path)
    checkout = _fake_data_analysis_checkout(tmp_path)
    executor = DefaultDataAnalysisVisualizationExecutor(api, source_root=checkout)
    executor._load_eis_plot_function = lambda: _fake_plot_renderer([])
    request["requested_visualizations"] = [
        {
            "operation_id": "eis.plot",
            "operation_version": "1.0.0",
            "input_artifact_ids": ["NO-SUCH-ARTIFACT"],
            "parameters": {},
        },
        {
            "operation_id": "missing.renderer.plot",
            "operation_version": "1.0.0",
            "input_artifact_ids": ["RESULT-001"],
            "parameters": {},
        },
    ]

    result = build_manuscript_grade_deliverables(
        request,
        data_analysis_api=api,
        project_root=root,
        visualization_executor=executor,
    )

    records = result.visualization_bundle["requests"]
    assert records[0]["status"] == "VISUALIZATION_CAPABILITY_UNAVAILABLE"
    assert "verified report scope" in records[0]["reason"]
    assert records[1]["status"] == "VISUALIZATION_CAPABILITY_UNAVAILABLE"
    assert "not registered" in records[1]["reason"]
    assert result.visualization_artifacts == ()


def _enable_synthetic_dft_visualizations(api: SyntheticDataAnalysisAPI, *,
                                         include_cube: bool = True) -> None:
    api.dft_operations = [
        {
            "operation_id": "dft.scf.convergence.plot",
            "operation_version": "1.0.0",
            "status": "implemented",
            "inputs": ["registered_cp2k_output_artifact_id", "project_root"],
            "outputs": ["scf_energy_convergence_plot_png"],
        },
        {
            "operation_id": "dft.pdos.plot",
            "operation_version": "1.0.0",
            "status": "implemented",
            "inputs": ["registered_cp2k_pdos_artifact_ids", "project_root"],
            "outputs": ["PNG_and_editable_SVG_figure_artifacts"],
        },
    ]
    if include_cube:
        api.dft_operations.extend([
            {
                "operation_id": "dft.cube.read",
                "operation_version": "1.0.0",
                "status": "implemented",
                "inputs": ["registered_gaussian_cube_artifact_id", "project_root"],
                "outputs": ["file_backed_volume_npy_artifact", "compact_volume_metadata_json_artifact"],
            },
            {
                "operation_id": "dft.cube.slice.plot",
                "operation_version": "1.0.0",
                "status": "implemented",
                "inputs": ["file_backed_volume_npy_artifact_id", "volume_metadata_artifact_id"],
                "outputs": ["cube_slice_png", "cube_slice_tiff", "cube_slice_svg"],
            },
        ])


def _add_verified_dft_source(api: SyntheticDataAnalysisAPI, request: dict[str, Any],
                             artifact_id: str, format_id: str) -> None:
    reference = api.add_artifact(
        artifact_id,
        f"synthetic source bytes for {format_id}".encode("utf-8"),
        format_id=format_id,
        role="output",
        parents=("INPUT-001",),
    )
    request["analysis_receipt"]["derived_artifacts"].append(reference)
    request["subtasks"][0]["result_artifact_ids"].append(artifact_id)


def test_report_stage_does_not_auto_discover_or_render_plots(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    _enable_synthetic_dft_visualizations(api)
    _add_verified_dft_source(api, request, "SOURCE-SCF-REPORT-ONLY", "cp2k_output")
    _add_verified_dft_source(api, request, "SOURCE-PDOS-REPORT-ONLY", "cp2k_pdos")
    executor = DefaultDataAnalysisVisualizationExecutor(api)

    result = build_manuscript_grade_deliverables(
        request,
        data_analysis_api=api,
        project_root=root,
        visualization_executor=executor,
        auto_discover_visualizations=False,
    )

    assert result.status == "COMPLETED"
    assert result.visualization_bundle["status"] == "NOT_REQUESTED"
    assert result.visualization_bundle["requests"] == []
    assert api.dft_operation_calls == []


def test_default_executor_auto_discovers_dft_plots_and_preserves_registered_lineage(
    tmp_path: Path,
):
    root, api, request = _fixture(tmp_path)
    _enable_synthetic_dft_visualizations(api)
    _add_verified_dft_source(api, request, "SOURCE-SCF-001", "cp2k_output")
    _add_verified_dft_source(api, request, "SOURCE-PDOS-001", "cp2k_pdos")
    _add_verified_dft_source(api, request, "SOURCE-CUBE-001", "gaussian_cube")
    checkout = _fake_data_analysis_checkout(tmp_path)
    executor = DefaultDataAnalysisVisualizationExecutor(api, source_root=checkout)

    # The checkout deliberately omits DFT operation entries in operations.json:
    # discovery must come from the public list_dft_operations() API.
    public_operations = {
        item["operation_id"]: item for item in api.list_dft_operations()
    }
    required_dft_operations = {
        "dft.cube.read",
        "dft.cube.slice.plot",
        "dft.pdos.plot",
        "dft.scf.convergence.plot",
    }
    assert required_dft_operations <= public_operations.keys()
    assert all(
        public_operations[operation_id]["status"] == "implemented"
        for operation_id in required_dft_operations
    )
    discovered_visualizations = {
        item["operation_id"]: item
        for item in executor.list_registered_operations()
    }
    required_plot_operations = required_dft_operations - {"dft.cube.read"}
    assert required_plot_operations <= discovered_visualizations.keys()
    assert all(
        discovered_visualizations[operation_id]["status"] == "implemented"
        for operation_id in required_plot_operations
    )

    result = build_manuscript_grade_deliverables(
        request,
        data_analysis_api=api,
        project_root=root,
        visualization_executor=executor,
        auto_discover_visualizations=True,
    )

    assert result.status == "COMPLETED"
    calls = [item["operation_id"] for item in api.dft_operation_calls]
    assert calls == [
        "dft.scf.convergence.plot",
        "dft.cube.read",
        "dft.cube.slice.plot",
        "dft.pdos.plot",
    ]
    records = {
        item["operation_id"]: item
        for item in result.visualization_bundle["requests"]
    }
    assert records["dft.scf.convergence.plot"]["status"] == "COMPLETED"
    assert records["dft.pdos.plot"]["status"] == "COMPLETED"
    assert records["dft.cube.slice.plot"]["status"] == "COMPLETED"
    pdos_source_data = records["dft.pdos.plot"]["source_data_artifacts"]
    assert pdos_source_data
    assert all(item["verified_readback"] is True for item in pdos_source_data)
    assert len(result.visualization_artifacts) == 6
    assert all(item["verified_readback"] is True for item in result.visualization_artifacts)
    assert all(item["readback"]["verified"] is True for item in result.visualization_artifacts)

    parents_by_id = {
        item["artifact_id"]: item["parent_artifact_ids"]
        for item in result.visualization_artifacts
    }
    scf = records["dft.scf.convergence.plot"]["artifacts"][0]
    pdos = records["dft.pdos.plot"]["artifacts"][0]
    cube = records["dft.cube.slice.plot"]["artifacts"][0]
    assert "SOURCE-SCF-001" in parents_by_id[scf["artifact_id"]]
    assert "SOURCE-PDOS-001" in parents_by_id[pdos["artifact_id"]]
    assert "SOURCE-CUBE-001" in parents_by_id[cube["artifact_id"]]
    assert len(parents_by_id[cube["artifact_id"]]) >= 3

    _, manifest_bytes, _ = _read_deliverable(root, api, result, "visualization_bundle")
    manifest = json.loads(manifest_bytes)
    assert manifest["status"] == "COMPLETED"
    assert len(manifest["registered_visualization_artifacts"]) == 6
    assert all(item["readback"]["bytes_sha256"] == item["sha256"]
               for item in manifest["registered_visualization_artifacts"])


def test_explicit_pdos_plot_groups_projection_files_and_binds_source_data(tmp_path: Path):
    root, api, _ = _fixture(tmp_path)
    _enable_synthetic_dft_visualizations(api)
    source_specs = [
        ("PDOS-K-001", "calc-k1-1.pdos", "cp2k_pdos"),
        ("PDOS-LIST-001", "calc-list-1.pdos", "cp2k_pdos"),
        ("SCF-001", "calc.out", "cp2k_output"),
        ("CUBE-001", "density.cube", "gaussian_cube"),
    ]
    verified = {}
    task_ids = {}
    for artifact_id, filename, format_id in source_specs:
        api.add_artifact(
            artifact_id,
            f"verified bytes for {filename}".encode("utf-8"),
            format_id=format_id,
            role="output",
            parents=("INPUT-001",),
        )
        record = api.read_artifact_record(root, artifact_id)
        record["original_name"] = filename
        api._write_record(record)
        verified[artifact_id] = SimpleNamespace(
            reference=SimpleNamespace(format_id=format_id),
            path=api.resolve_artifact_path(root, artifact_id),
            project_root=root,
        )
        task_ids[artifact_id] = "subtask-A"

    executor = DefaultDataAnalysisVisualizationExecutor(api)
    requests = executor.build_default_requests(
        verified,
        requested_plots=("pdos",),
        task_ids_by_artifact=task_ids,
        project_root=root,
    )

    assert len(requests) == 2
    assert all(item.operation_id == "dft.pdos.plot" for item in requests)
    grouped = {item.parameters["plot_group"]: item.input_artifact_ids for item in requests}
    assert grouped == {
        "pdos_by_kind": ("PDOS-K-001",),
        "pdos_by_list": ("PDOS-LIST-001",),
    }

    descriptor = next(
        item for item in executor.list_registered_operations()
        if item["operation_id"] == "dft.pdos.plot"
    )
    output_dir = root / "data" / "derived" / "requested-pdos"
    output_dir.mkdir(parents=True)
    for item in requests:
        result = executor.execute(
            descriptor,
            input_paths=[verified[artifact_id].path for artifact_id in item.input_artifact_ids],
            output_dir=output_dir,
            parameters={
                **dict(item.parameters),
                "source_artifact_ids": list(item.input_artifact_ids),
                "_project_root": str(root),
            },
        )
        assert len(result["registered_artifacts"]) == 2
        assert len(result["source_data_artifacts"]) == 1
        source_data = result["source_data_artifacts"][0]
        assert source_data["source_data_artifact_id"]
        assert len(source_data["source_data_sha256"]) == 64
        assert source_data["source_data_format"] == "csv"
        assert source_data["verified_readback"] is True

    assert [item["operation_id"] for item in api.dft_operation_calls] == [
        "dft.pdos.plot", "dft.pdos.plot",
    ]


def test_unregistered_dft_plot_is_reported_unavailable_without_placeholder(
    tmp_path: Path,
):
    root, api, request = _fixture(tmp_path)
    _add_verified_dft_source(api, request, "SOURCE-SCF-UNREGISTERED", "cp2k_output")
    checkout = _fake_data_analysis_checkout(tmp_path)
    executor = DefaultDataAnalysisVisualizationExecutor(api, source_root=checkout)

    result = build_manuscript_grade_deliverables(
        request,
        data_analysis_api=api,
        project_root=root,
        visualization_executor=executor,
        auto_discover_visualizations=True,
    )

    records = result.visualization_bundle["requests"]
    unavailable = next(item for item in records if item["operation_id"] == "dft.scf.convergence.plot")
    assert unavailable["status"] == "VISUALIZATION_CAPABILITY_UNAVAILABLE"
    assert result.visualization_artifacts == ()
    assert api.dft_operation_calls == []
    assert not list((root / "data" / "derived" / "synthetic-dft-visuals").glob("*.png"))


def test_registered_but_unavailable_operation_is_not_promoted_to_renderer(tmp_path: Path):
    root, api, _ = _fixture(tmp_path)
    checkout = _fake_data_analysis_checkout(root, operation_status="implemented_pending_validation")
    executor = DefaultDataAnalysisVisualizationExecutor(api, source_root=checkout)

    catalog = executor.list_registered_operations()

    operations = {item["operation_id"]: item for item in catalog}
    assert set(operations) == {"eis.plot", "visualization.condition_response"}
    assert operations["visualization.condition_response"]["status"] == "implemented_pending_validation"
    assert "not implemented" in operations["visualization.condition_response"]["runtime_unavailable_reason"]

def test_end_to_end_postprocess_recovery_reuse_visualization_and_four_deliverables(
    tmp_path: Path,
):
    root, api, report_request = _fixture(tmp_path)
    project_id = "PROJECT-MANUSCRIPT"
    project_run_id = "RUN-MANUSCRIPT"
    method = {
        "functional": "PBE",
        "basis": "DZVP-MOLOPT-SR-GTH",
        "pseudopotential": "GTH-PBE",
        "cutoff_ry": 500,
    }
    input_bytes = b"synthetic structure identity fixture"
    input_sha = _sha(input_bytes)

    # Stage synthetic files and run the same bounded collection + canonical summary
    # contracts used by the real CP2K workflow adapter.
    staged_root = tmp_path / "retrieved"
    staged_root.mkdir()
    output_path = staged_root / "cp2k.out"
    structure_path = staged_root / "optimized.extxyz"
    output_path.write_bytes(b"synthetic CP2K output fixture")
    structure_path.write_bytes(b"synthetic optimized structure fixture")
    collected = plan_output_collection(
        "GEO_OPT",
        available_files=[
            {"role": "cp2k_output", "path": output_path.name, "sha256": _sha(output_path.read_bytes())},
            {"role": "optimized_structure", "path": structure_path.name, "sha256": _sha(structure_path.read_bytes())},
        ],
        output_root=staged_root,
    )
    assert collected["blockers"] == []
    assert {item["role"] for item in collected["files_to_collect"]} == {
        "cp2k_output", "optimized_structure",
    }
    summary = extract_standardized_cp2k_summary(
        output_path=output_path,
        allowed_root=staged_root,
        structured_result={
            "cp2k_version": "2025.2",
            "program_normal_termination": True,
            "scf_converged": True,
            "geometry_optimization_completed": True,
        },
    )
    assert summary["program_normal_termination"] is True
    assert summary["total_energy_ha"] is None
    assert "total_energy_ha" in summary["unreported_fields"]

    class PlanFixture:
        def __init__(self, data: dict[str, Any]):
            self.data = data
            self.plan_id = str(data["plan_id"])
            self.sha256 = _sha(json.dumps(data, sort_keys=True).encode("utf-8"))
            self.metadata = {"project_run_id": project_run_id}

        def as_dict(self) -> dict[str, Any]:
            return dict(self.data)

    plan_data = {
        "plan_id": "PLAN-POSTPROCESS-E2E",
        "project_id": project_id,
        "structure": {"sha256": input_sha, "artifact_id": "INPUT-STRUCTURE"},
        "method": method,
        "calculations": [{
            "id": "geo-task",
            "task_id": "geo-task",
            "operation": "cp2k.geo_opt",
            "outputs": [{"kind": "cp2k_output"}, {"kind": "optimized_structure"}],
        }],
    }
    plan = PlanFixture(plan_data)
    store = WorkflowStore(tmp_path / "postprocess.sqlite")

    try:
        workflow_run_id = store.create_run(plan, "real")
        artifact_payloads = {
            "E2E-CP2K-OUTPUT": (output_path.read_bytes(), "cp2k_output", "cp2k_output"),
            "E2E-OPTIMIZED-STRUCTURE": (structure_path.read_bytes(), "xyz", "optimized_structure"),
        }
        output_refs = []
        for artifact_id, (payload, format_id, kind) in artifact_payloads.items():
            api.add_artifact(artifact_id, payload, format_id=format_id, role="output")
            record = api.read_artifact_record(root, artifact_id)
            record["output_kind"] = kind
            record["project_id"] = project_id
            record["provenance"].update({
                "project_id": project_id,
                "project_run_id": project_run_id,
                "workflow_run_id": workflow_run_id,
                "task_id": "geo-task",
                "subtask_result_id": "postprocess-e2e-result",
                "operation": "cp2k.geo_opt",
                "input_structure_sha256": input_sha,
                "charge": 0,
                "multiplicity": 1,
                "method_parameters": method,
                "qc_passed": True,
                "converged": True,
                "output_kind": kind,
            })
            api._write_record(record)
            output_refs.append({
                "artifact_id": artifact_id,
                "sha256": _sha(payload),
                "kind": kind,
                "verified": True,
            })

        task = {
            "task_id": "geo-task",
            "stage_id": "geo-task",
            "name": "Synthetic geometry optimization",
            "operation": "cp2k.geo_opt",
            "parameters": {"run_type": "GEO_OPT", "charge": 0, "multiplicity": 1},
            "input": {"artifact_id": "INPUT-STRUCTURE", "sha256": input_sha},
            "expected_outputs": [{"kind": "cp2k_output"}, {"kind": "optimized_structure"}],
        }
        result_payload = {
            "status": "COMPLETED",
            "execution_mode": "real",
            "converged": True,
            "output_artifacts": output_refs,
            "qc": {"cst": summary, "scientific_qc": "not_assessed"},
        }
        store.add_task(workflow_run_id, task)
        store.update_task(workflow_run_id, "geo-task", "COMPLETED", result=result_payload)
        store.set_run_status(workflow_run_id, "COMPLETED")

        # Recovery creates the artifact-integrity/QC brief and persists the plan snapshot.
        recovery = evaluate_workflow_recovery(
            store, workflow_run_id, plan, api, root, project_id=project_id,
        )
        assert recovery["subtask_briefs"][0]["qc_verdict"] == "PASSED_CONVERGED"
        assert recovery["plan_progress"]["all_tasks_completed"] is True
        assert any(
            event["event"] == "PLAN_PROGRESS_SNAPSHOT_UPDATED"
            for event in store.events(workflow_run_id)
        )

        # A new batch with the same scientific fingerprint receives only byte-verified
        # canonical references; missing fields are not upgraded into scientific claims.
        reuse = coordinate_workflow_task_reuse(
            plan,
            project_id,
            {
                "task_id": "next-batch-geo-task",
                "stage_id": "next-batch-geo-task",
                "operation": "cp2k.geo_opt",
                "input": {"artifact_id": "INPUT-STRUCTURE", "sha256": input_sha},
                "parameters": {"charge": 0, "multiplicity": 1},
            },
            api,
            root,
            store,
        )
        assert reuse["reusable"] is True, reuse["decision"]
        assert reuse["result"]["converged"] is True
        assert reuse["result"]["scientific_qc"] == "NOT_ASSESSED"
        assert {item["kind"] for item in reuse["result"]["output_artifacts"]} == {
            "cp2k_output", "optimized_structure",
        }

        # Complete the same flow with the default registered visualization executor
        # and all four provenance-registered manuscript deliverables.
        report_request["subtasks"][0]["result_artifact_ids"].extend([
            "E2E-CP2K-OUTPUT", "E2E-OPTIMIZED-STRUCTURE",
        ])
        # The recovered CP2K output joins the verified report scope and is
        # routed automatically to the upstream-registered SCF convergence plot.
        cp2k_record = api.read_artifact_record(root, "E2E-CP2K-OUTPUT")
        report_request["analysis_receipt"]["derived_artifacts"].append({
            "object_ref": {
                "object_type": "DataAnalysisArtifact",
                "object_id": "E2E-CP2K-OUTPUT",
                "schema_version": cp2k_record["schema_version"],
                "sha256": cp2k_record["sha256"],
            },
            "format_id": cp2k_record["format_id"],
            "size_bytes": cp2k_record["size_bytes"],
            "parent_artifact_ids": cp2k_record["parent_artifact_ids"],
            "role": "output",
        })
        api.dft_operations = [{
            "operation_id": "dft.scf.convergence.plot",
            "operation_version": "1.0.0",
            "status": "implemented",
            "inputs": ["registered_cp2k_output_artifact_id", "project_root"],
            "outputs": ["scf_energy_convergence_plot_png"],
        }]
        checkout = _fake_data_analysis_checkout(tmp_path)
        plot_calls: list[dict[str, Any]] = []
        executor = DefaultDataAnalysisVisualizationExecutor(api, source_root=checkout)
        executor._load_eis_plot_function = lambda: _fake_plot_renderer(plot_calls)
        report_request["requested_visualizations"] = [{
            "operation_id": "eis.plot",
            "operation_version": "1.0.0",
            "input_artifact_ids": ["RESULT-001"],
            "parameters": {"export_mode": "publication"},
        }]
        report = build_manuscript_grade_deliverables(
            report_request,
            data_analysis_api=api,
            project_root=root,
            visualization_executor=executor,
            auto_discover_visualizations=True,
        )
        assert report.status == "COMPLETED"
        assert set(report.deliverables) == {
            "computational_methods.md",
            "project_results_summary.xlsx",
            "visualization_bundle",
            "scientific_conclusions.md",
        }
        assert plot_calls
        e2e_visual_requests = {
            item["operation_id"]: item["status"]
            for item in report.visualization_bundle["requests"]
        }
        assert e2e_visual_requests["dft.scf.convergence.plot"] == "COMPLETED"
        assert any(
            item["format_id"] == "png_image" and item["verified_readback"] is True
            for item in report.visualization_artifacts
        )
        _, conclusions, _ = _read_deliverable(
            root, api, report, "scientific_conclusions.md",
        )
        assert b"scientific_review: NOT_ASSESSED" in conclusions
    finally:
        store.close()




def test_visualization_request_delivery_metadata_is_removed_before_dft_kwargs():
    request = VisualizationRequest.from_mapping({
        "operation_id": "dft.plot.group_comparison",
        "operation_version": "1.0.0",
        "input_artifact_ids": ["SYNTHETIC-SOURCE"],
        "parameters": {
            "chart_type": "grouped_bar",
            "table_ids": ["S1", "S3"],
            "figure_caption": "Synthetic comparison caption.",
            "figure_number": 2,
            "related_structures": ["synthetic-structure-label"],
        },
    })
    forwarded = _strip_delivery_metadata(request.parameters)
    assert forwarded == {"chart_type": "grouped_bar"}
    assert not ({"table_ids", "figure_caption", "figure_number", "related_structures"} & set(forwarded))


@pytest.mark.parametrize("engine", ["orca", "lammps"])
def test_manuscript_method_narrative_excludes_cp2k_fields_for_other_engines(tmp_path: Path, engine: str):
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
            "potential_files": [{"input_name": "Cu.eam.alloy", "sha256": "f" * 64}],
            "units": "metal", "boundary": "p p p", "run_steps": 1000,
        }
    result = build_manuscript_grade_deliverables(
        request, data_analysis_api=api, project_root=root,
    )
    _, methods, _ = _read_deliverable(root, api, result, "computational_methods.md")
    text = methods.decode("utf-8")
    assert "## References" in text
    assert "CUTOFF" not in text and "REL_CUTOFF" not in text
    assert "Poisson 求解器" not in text
    if engine == "orca":
        assert "ORCA" in text and "RIJCOSX" in text
    else:
        assert "LAMMPS" in text and "EAM/alloy" in text
