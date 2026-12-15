from __future__ import annotations

import csv
import gzip
import hashlib
import json
import struct
import zlib
from types import SimpleNamespace
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping

import pytest
from ase.io import read as ase_read

from openpyxl import load_workbook

from pipeline_contracts.dual_audience_delivery import (
    DualAudienceDeliveryError,
    _normalise_academic_typography,
    _scan_for_leaks,
    _copy_figures,
    _build_figure_captions,
    _build_delivery_index,
    _format_descriptor_values,
    _key_atom_indices,
    _task_coordinate_frame,
    _write_coordinates,
    _assert_journal_package_whitelist,
    _validate_academic_typography,
    build_dual_audience_delivery,
    collect_subtask_results_from_dirs,
    _build_methods_manuscript_bundle,
)
from pipeline_contracts.project_result_delivery import VisualizationRequest
from pipeline_contracts.final_project_report import FinalProjectReportRequest
from pipeline_contracts.manuscript_and_viz_delivery import DefaultDataAnalysisVisualizationExecutor
from pipeline_contracts.academic_methods_renderer import ComputationalMethodsSpec, render_computational_methods


class SyntheticArtifactAPI:
    """Minimal Data_analysis-compatible API backed by local synthetic records."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.records: dict[str, dict[str, Any]] = {}
        self.paths: dict[str, Path] = {}
        self.registered: list[dict[str, Any]] = []
        (self.root / "data" / "original_received").mkdir(parents=True)
        (self.root / "data" / "derived").mkdir(parents=True)

    @staticmethod
    def _digest(payload: bytes) -> str:
        return hashlib.sha256(payload).hexdigest()

    def add_artifact(
        self,
        artifact_id: str,
        payload: bytes,
        *,
        format_id: str,
        role: str,
        original_name: str,
        parents: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        path = self.root / "data" / "original_received" / original_name
        path.write_bytes(payload)
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "custody_class": "original_as_received",
            "source_class": "computational_output",
            "size_bytes": len(payload),
            "sha256": self._digest(payload),
            "format_id": format_id,
            "role": role,
            "original_name": original_name,
            "stored_relative_path": path.relative_to(self.root).as_posix(),
            "parent_artifact_ids": list(parents),
            "provenance": {
                "project_id": "PROJECT-SYNTHETIC",
                "project_run_id": "RUN-SYNTHETIC",
            },
            "parse_status": "parsed",
            "parse_assurance": "verified",
            "quality_status": "passed",
            "analysis_eligibility": "eligible",
            "use_status": "approved",
            "warnings": [],
            "limitations": [],
        }
        self.records[artifact_id] = record
        self.paths[artifact_id] = path
        return {
            "object_ref": {
                "object_type": "DataAnalysisArtifact",
                "object_id": artifact_id,
                "schema_version": "1.0.0",
                "sha256": record["sha256"],
            },
            "format_id": format_id,
            "size_bytes": len(payload),
            "parent_artifact_ids": list(parents),
            "role": role,
        }

    def read_artifact_record(self, project_root: str | Path, artifact_id: str) -> dict[str, Any]:
        assert Path(project_root).resolve() == self.root
        return dict(self.records[artifact_id])

    def resolve_artifact_path(self, project_root: str | Path, artifact_id: str) -> Path:
        assert Path(project_root).resolve() == self.root
        return self.paths[artifact_id]

    @contextmanager
    def open_artifact(self, project_root: str | Path, artifact_id: str) -> Iterator[Any]:
        assert Path(project_root).resolve() == self.root
        with self.paths[artifact_id].open("rb") as stream:
            yield stream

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
        artifact_id = f"DERIVED-{len(self.registered) + 1:03d}"
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "custody_class": "generated",
            "source_class": source_class,
            "size_bytes": len(payload),
            "sha256": self._digest(payload),
            "format_id": format_id,
            "role": kwargs.get("role"),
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
        self.records[artifact_id] = record
        self.paths[artifact_id] = path
        self.registered.append({
            "artifact_id": artifact_id,
            "path": str(path),
            "parents": list(source_artifact_ids),
            "format_id": format_id,
        })
        return {"artifact_id": artifact_id, "sha256": record["sha256"], "artifact": record}


class SyntheticFigureRenderer:
    def __init__(self, api: SyntheticArtifactAPI):
        self.api = api

    def list_registered_operations(self):
        return [{
            "operation_id": "synthetic.figure.plot",
            "operation_version": "1.0.0",
            "status": "implemented",
            "delivery_kind": "visualization",
        }]

    def execute(self, operation, *, input_paths, output_dir, parameters):
        assert operation["operation_id"] == "synthetic.figure.plot"
        assert input_paths
        path = output_dir / "pathway.png"
        path.write_bytes(_synthetic_png_bytes(b"synthetic figure pixels"))
        source_path = output_dir / "pathway.csv"
        source_path.write_text(
            "Energy (eV),Free energy (eV)\n0.250,0.180\n",
            encoding="utf-8",
        )
        source = self.api.register_derived_artifact(
            self.api.root,
            source_path,
            source_artifact_ids=list(parameters["source_artifact_ids"]),
            format_id="csv",
            role="source_data",
        )
        return {
            "operation_id": operation["operation_id"],
            "operation_version": operation["operation_version"],
            "source_artifact_ids": list(parameters["source_artifact_ids"]),
            "outputs": [{"path": str(path), "format_id": "png", "role": "figure"}],
            "source_data_artifacts": [{
                "source_data_artifact_id": source["artifact_id"],
                "source_data_sha256": source["sha256"],
                "source_data_format": "csv",
            }],
            "warnings": [],
        }


class PublicationPlotArtifactAPI(SyntheticArtifactAPI):
    PLOT_OPERATIONS = (
        "dft.plot.reaction_pathway",
        "dft.plot.pdos_dband",
        "dft.plot.cdd_planar",
        "dft.plot.group_comparison",
    )

    def __init__(self, root: Path):
        super().__init__(root)
        self.plot_calls: list[tuple[str, dict[str, Any]]] = []

    def list_dft_operations(self):
        return [
            {
                "operation_id": operation_id,
                "operation_version": "1.0.0",
                "status": "implemented",
                "outputs": ["png", "pdf", "source_data_csv", "visual_qa_report"],
            }
            for operation_id in self.PLOT_OPERATIONS
        ]

    def run_dft_operation(self, operation_id: str, **parameters):
        assert operation_id in self.PLOT_OPERATIONS
        self.plot_calls.append((operation_id, dict(parameters)))
        output_dir = Path(parameters["output_dir"])
        stem = operation_id.rsplit(".", 1)[-1]
        png = output_dir / f"{stem}.png"
        pdf = output_dir / f"{stem}.pdf"
        source_data = output_dir / f"{stem}_source_data.csv"
        qa_path = output_dir / f"{stem}_visual_qa_report.json"
        png.write_bytes(_synthetic_png_bytes(b"synthetic publication plot pixels"))
        pdf.write_bytes(_synthetic_pdf_bytes(b"synthetic vector plot content"))
        source_data.write_text("x,y\\n0,1\\n", encoding="utf-8")
        qa = {
            "schema": "visual_qa_report.v1.0.0",
            "schema_version": "1.0.0",
            "passed": True,
            "status": "PASS",
            "strict": True,
            "thresholds": {
                "minimum_dpi": 300.0,
                "minimum_font_size_pt": 7.0,
                "canvas_tolerance_px": 1.0,
                "text_overlap_iou": 0.0,
                "text_overlap_area_px2": 2.0,
            },
            "summary": {
                "check_count": 1, "pass_count": 1, "warning_count": 0,
                "failure_count": 0, "collision_count": 0, "clipping_count": 0,
                "failure_ids": [],
            },
            "checks": [{"id": "min_dpi", "status": "PASS", "message": "300 DPI verified"}],
        }
        qa_path.write_text(json.dumps(qa, sort_keys=True), encoding="utf-8")
        return {
            "status": "completed",
            "operation_id": operation_id,
            "operation_version": "1.0.0",
            "outputs": {
                "png": str(png), "pdf": str(pdf),
                "source_data_csv": str(source_data), "visual_qa_report": str(qa_path),
            },
            "visual_qa_report": qa,
            "warnings": [],
        }


class EmptyFigureRenderer(SyntheticFigureRenderer):
    def execute(self, operation, *, input_paths, output_dir, parameters):
        assert input_paths
        return {
            "operation_id": operation["operation_id"],
            "operation_version": operation["operation_version"],
            "source_artifact_ids": list(parameters["source_artifact_ids"]),
            "registered_artifacts": [],
            "warnings": [],
        }


class MissingSourceDataRenderer(SyntheticFigureRenderer):
    def execute(self, operation, *, input_paths, output_dir, parameters):
        result = dict(super().execute(
            operation, input_paths=input_paths, output_dir=output_dir, parameters=parameters,
        ))
        result.pop("source_data_artifacts", None)
        return result


def _task(
    *,
    task_id: str,
    job_id: str,
    system: str,
    formula: str,
    energy: float,
    result_id: str,
    coordinate_id: str,
    xyz: str,
) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "job_id": job_id,
        "system": system,
        "formula": formula,
        "charge": 0,
        "multiplicity": 1,
        "calculation_type": "geometry_optimization",
        "task_family": "geo_opt",
        "energy_role": "geo_opt_baseline",
        "status": "COMPLETED",
        "slurm_terminal_state": "COMPLETED",
        "qc": {"status": "PASSED", "grade": "A"},
        "result_artifact_ids": [result_id, coordinate_id],
        "parsed_results": {
            "total_energy_ha": energy,
            "zpe_ev": 0.12,
            "g_corr_ev": 0.08,
            "total_free_energy_ha": energy + 0.005,
            "relative_energy_ev": 0.0 if system == "mol_a" else 0.25,
            "reaction_energy_ev": 0.25,
            "vibrational_frequencies_cm1": [100.0, 200.0, -35.0],
            "key_bond_lengths": {"A-B": 1.25},
            "coordination_numbers": {"A": 4},
            "spin_moments": {"A": 0.5},
            "charge_transfer": {"A": 0.1},
            "delta_g_ev": 0.18,
            "selectivity_delta_delta_g_ev": 0.07,
            "d_band_center_ev": -1.25,
            "charge_density_difference": [0.02, -0.01, 0.03],
            "fukui_plus": {"C1": 0.22},
            "fukui_minus": {"C1": 0.16},
            "mayer_bond_orders": {"C1-H1": 0.84},
            "converged": True,
            "convergence_status": "CONVERGED",
            "optimized_coordinates": xyz,
        },
    }


def _fixture(tmp_path: Path):
    root = tmp_path / "analysis_project"
    root.mkdir()
    api = SyntheticArtifactAPI(root)

    input_ref = api.add_artifact(
        "SOURCE-001",
        b"synthetic source structure\n",
        format_id="structure",
        role="input",
        original_name="source.structure",
    )
    result_a_ref = api.add_artifact(
        "RESULT-001",
        b"verified parsed result for mol_a\n",
        format_id="parsed_result",
        role="output",
        original_name="mol_a.result.json",
        parents=("SOURCE-001",),
    )
    result_b_ref = api.add_artifact(
        "RESULT-002",
        b"verified parsed result for cat_1\n",
        format_id="parsed_result",
        role="output",
        original_name="cat_1.result.json",
        parents=("SOURCE-001",),
    )
    xyz_a = (
        "3\nsource frame is deliberately rewritten by the packager\n"
        "C 0.000000 0.000000 0.000000\n"
        "H 0.000000 0.000000 1.000000\n"
        "H 1.000000 0.000000 0.000000\n"
    )
    xyz_b = (
        "2\nsecond source frame comment is not retained\n"
        "H 0.000000 0.000000 0.000000\n"
        "He 0.000000 1.000000 0.000000\n"
    )
    coordinate_a_ref = api.add_artifact(
        "COORD-001", xyz_a.encode(), format_id="xyz", role="optimized_structure",
        original_name="mol_a_optimized.xyz", parents=("RESULT-001",),
    )
    coordinate_b_ref = api.add_artifact(
        "COORD-002", xyz_b.encode(), format_id="xyz", role="optimized_structure",
        original_name="cat_1_optimized.xyz", parents=("RESULT-002",),
    )

    task_a = _task(
        task_id="task-a", job_id="J-001", system="mol_a", formula="CH2",
        energy=-10.0, result_id="RESULT-001", coordinate_id="COORD-001", xyz=xyz_a,
    )
    task_a["key_atoms"] = [1]
    task_b = _task(
        task_id="task-b", job_id="J-002", system="cat_1", formula="HHe",
        energy=-20.0, result_id="RESULT-002", coordinate_id="COORD-002", xyz=xyz_b,
    )
    receipt = {
        "status": "completed",
        "analysis_run_id": "ANALYSIS-RUN-SYNTHETIC",
        "analysis_run_locator": "registry/analysis_runs/synthetic.json",
        "operation": {
            "operation_id": "synthetic.result.parse",
            "operation_version": "1.0.0",
            "effective_parameters": {"reader": "synthetic-reader"},
        },
        "reader_receipts": [{"reader_id": "synthetic-reader", "reader_version": "1.0.0"}],
        "consumed_input_artifacts": [input_ref],
        "derived_artifacts": [result_a_ref, result_b_ref, coordinate_a_ref, coordinate_b_ref],
        "qc": {"status": "passed", "checks": [{"check_id": "finite-results", "status": "passed"}]},
        "warnings": [],
        "blocking_reasons": [],
        "provenance": {"project_id": "PROJECT-SYNTHETIC", "project_run_id": "RUN-SYNTHETIC"},
    }
    request = {
        "project_id": "PROJECT-SYNTHETIC",
        "project_run_id": "RUN-SYNTHETIC",
        "all_tasks_completed": True,
        "explicit_user_request": False,
        "subtasks": [task_a, task_b],
        "calculation_plan": {
            "schema_version": "1.0",
            "plan_id": "PLAN-SYNTHETIC",
            "method": {
                "software": "CP2K",
                "software_version": "2025.2",
                "functional": "PBE",
                "dispersion_correction": "D3(BJ)",
                "basis_set": "GENERIC-BASIS",
                "pseudopotential": "GENERIC-PSEUDO",
                "cutoff_ry": 500,
                "rel_cutoff_ry": 60,
                "cell": [20, 20, 20],
                "cell_unit": "Å",
                "poisson_solver": "MT",
                "eps_scf": 1.0e-6,
                "eps_scf_unit": "Ha",
                "geometry_convergence_threshold": 0.001,
                "geometry_convergence_threshold_unit": "Ha/Bohr",
                "frequency_convergence_threshold": 1.0e-5,
                "frequency_convergence_threshold_unit": "cm^-1",
                "workflow_modules": ["vibrational_analysis", "thermochemistry"],
                "hessian_scope": "full-atom",
                "frozen_basis_strategy": "all atoms included in the Hessian",
                "finite_displacement": {"value": 0.01, "unit": "Å"},
                "temperature": {"value": 298.15, "unit": "K"},
                "pressure": {"value": 101325, "unit": "Pa"},
                "low_frequency_cutoff": {"value": 50, "unit": "cm^-1"},
            },
            "structure": {"periodicity": "NONE"},
            "metadata": {"frozen": True},
        },
        "calculation_plan_frozen": True,
        "input_deck_parameters": {},
        "analysis_receipt": receipt,
        "requested_visualizations": [{
            "operation_id": "synthetic.figure.plot",
            "operation_version": "1.0.0",
            "input_artifact_ids": ["RESULT-001"],
            "parameters": {
                "figure_family": "reaction_energetics",
                "table_ids": ["S1", "S2", "S3", "S4"],
                "figure_caption": "Composite pathway: A -> B; selectivity DDG and electronic/vibrational descriptors.",
            },
        }],
    }
    return root, api, request


def _assert_journal_has_no_internal_leaks(directory: Path):
    forbidden = ("sha256", "ART-", "project-", "wf-", "JobID", "watchdog", "[未在已验证输入中声明]")
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() == ".xlsx":
            workbook = load_workbook(path, read_only=True, data_only=True)
            try:
                values = [
                    value
                    for sheet in workbook.worksheets
                    for row in sheet.iter_rows(values_only=True)
                    for value in row
                    if isinstance(value, str)
                ]
            finally:
                workbook.close()
            text = "\n".join(values)
        else:
            text = path.read_bytes().decode("utf-8", errors="ignore")
        lowered = text.lower()
        assert not any(marker.lower() in lowered for marker in forbidden), path.name
        assert "c:\\" not in lowered and "f:\\" not in lowered
        assert "/home/" not in lowered and "/mnt/" not in lowered


def test_dual_package_separates_owner_lineage_from_clean_journal_si(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    request["subtasks"][0]["parsed_results"]["geometry_convergence_threshold"] = 0.00045
    result = build_dual_audience_delivery(
        request,
        data_analysis_api=api,
        project_root=root,
        delivery_root=tmp_path / "delivery",
        visualization_executor=SyntheticFigureRenderer(api),
        visual_qa_reports=[{
            "schema_version": "visual_qa_report.v1.0.0",
            "passed": True,
            "collision_count": 0,
            "clipping_count": 0,
            "dpi": 300,
        }],
    )

    assert result.status == "COMPLETED"
    owner = Path(result.owner_audit_directory)
    journal = Path(result.journal_submission_directory)
    assert (owner / "scientific_conclusions.md").is_file()
    assert (owner / "computational_methods_internal.md").is_file()
    assert (owner / "owner_audit_summary.xlsx").is_file()
    assert (owner / "project_results_summary_full.xlsx").is_file()
    assert (owner / "provenance_manifest.json").is_file()
    assert (owner / "visualization_inventory.json").is_file()
    assert (owner / "visualization_manifest.json").is_file()
    assert (owner / "visual_qa_audit.json").is_file()

    owner_book = load_workbook(owner / "owner_audit_summary.xlsx", data_only=True)
    assert owner_book.sheetnames == [
        "Overview", "Subtask_QC_and_Results", "Artifact_Provenance", "Visualization_Inventory",
    ]
    task_sheet = owner_book["Subtask_QC_and_Results"]
    task_headers = [cell.value for cell in task_sheet[1]]
    task_row = dict(zip(task_headers, [cell.value for cell in task_sheet[2]]))
    assert task_row["JobID"] == "J-001"
    assert task_row["QC_Status"] == "PASSED"
    assert task_row["Convergence_Status"] == "CONVERGED"
    provenance_sheet = owner_book["Artifact_Provenance"]
    provenance_headers = [cell.value for cell in provenance_sheet[1]]
    provenance_rows = [
        dict(zip(provenance_headers, row))
        for row in provenance_sheet.iter_rows(min_row=2, values_only=True)
    ]
    provenance_by_id = {row["Artifact_ID"]: row for row in provenance_rows}
    for artifact_id in ("SOURCE-001", "RESULT-001", "RESULT-002", "COORD-001", "COORD-002"):
        assert artifact_id in provenance_by_id
        assert len(provenance_by_id[artifact_id]["SHA-256"]) == 64
    assert any(str(row["Artifact_ID"]).startswith("DERIVED-") for row in provenance_rows)
    owner_book.close()

    methods = journal / "computational_methods_manuscript.md"
    si_tables = journal / "SI_tables.xlsx"
    coordinates = journal / "SI_optimized_coordinates.xyz"
    assert methods.is_file() and si_tables.is_file() and coordinates.is_file()
    assert (journal / "references.bib").is_file()
    assert (owner / "references.bib").is_file()
    method_text = methods.read_text(encoding="utf-8")
    assert "PBE" in method_text and "D3(BJ)" in method_text
    assert "[未在已验证输入中声明]" not in method_text
    expected_method_values = dict(request["calculation_plan"]["method"])
    expected_method_values["geometry_convergence_threshold"] = 0.00045
    expected_methods = render_computational_methods(ComputationalMethodsSpec.from_mapping(expected_method_values))
    assert method_text == expected_methods
    assert "0.00045 Ha/Bohr" in method_text
    assert _assert_journal_package_whitelist(journal) is None

    si_book = load_workbook(si_tables, data_only=True)
    assert "Table S5 Key_Bond_Lengths" in si_book.sheetnames
    s5 = si_book["Table S5 Key_Bond_Lengths"]
    s5_headers = [cell.value for cell in s5[1]]
    assert "Coordination Number (CN)" in s5_headers
    assert "Total Bond Count" in s5_headers
    assert s5_headers.index("Coordination Number (CN)") != s5_headers.index("Total Bond Count")
    s5_rows = [dict(zip(s5_headers, row)) for row in s5.iter_rows(min_row=2, values_only=True)]
    mol_a_carbon = next(row for row in s5_rows if row["Academic Label"] == "mol a" and row["Element"] == "C")
    assert mol_a_carbon["Coordination Number (CN)"] == 2
    assert mol_a_carbon["Total Bond Count"] == 2
    si_book.close()
    assert (journal / "figures" / "fig1_pathway.png").is_file()

    for required in (
        "README.md",
        "DELIVERY_INDEX.md",
        "Results_and_Discussion.md",
        "figure_captions.md",
        "structures/INDEX.csv",
        "structures/01_mol_a.xyz",
        "structures/02_cat_1.xyz",
        "source_data/fig1_pathway.csv",
    ):
        assert (journal / required).is_file(), required

    with (journal / "structures" / "INDEX.csv").open(encoding="utf-8-sig", newline="") as stream:
        structure_rows = list(csv.DictReader(stream))
    assert [row["Frame"] for row in structure_rows] == ["1", "2"]
    assert [row["Filename"] for row in structure_rows] == ["01_mol_a.xyz", "02_cat_1.xyz"]
    assert [row["Hill_Formula"] for row in structure_rows] == ["CH2", "HHe"]
    assert all(row["Charge"] == "0" and row["Multiplicity"] == "1" for row in structure_rows)
    assert [row["Energy_Ha"] for row in structure_rows] == ["-10.0", "-20.0"]
    for row in structure_rows:
        standalone = ase_read(str(journal / "structures" / row["Filename"]))
        assert len(standalone) == int(row["Atom_Count"])

    source_csv = journal / "source_data" / "fig1_pathway.csv"
    assert source_csv.read_text(encoding="utf-8").startswith("Energy (eV),Free energy (eV)")
    assert source_csv.stem == Path("fig1_pathway.png").stem

    delivery_index = (journal / "DELIVERY_INDEX.md").read_text(encoding="utf-8")
    assert "references.bib" in delivery_index
    assert "computational_methods_manuscript.md" in delivery_index
    assert "Figure 1" in delivery_index
    assert "figures/fig1_pathway.png" in delivery_index
    assert "source_data/fig1_pathway.csv" in delivery_index
    for table in ("Table S1", "Table S2", "Table S3", "Table S4"):
        assert table in delivery_index
    assert "structures/01_mol_a.xyz (frame 1" in delivery_index
    assert "frame 1 in SI_optimized_coordinates.xyz" in delivery_index

    results_text = (journal / "Results_and_Discussion.md").read_text(encoding="utf-8")
    for section in (
        "Reaction Energetics & Pathway Selectivity",
        "Electronic Structure & $d$-Band Center",
        "Interfacial Charge Redistribution (CDD)",
        "Local Reactivity (Condensed Fukui) & Chemical Bonding (Bond Orders)",
    ):
        assert section in results_text
    assert "ΔE = 0.250 eV" in results_text
    assert "ΔG = 0.180 eV" in results_text
    assert "ε_d = -1.250 eV" in results_text
    assert "ΔΔG = 0.070 eV" in results_text
    assert "Figure 1" in results_text and "Table S3" in results_text and "Table S4" in results_text
    assert "->" not in results_text and "DDG" not in results_text

    captions_text = (journal / "figure_captions.md").read_text(encoding="utf-8")
    assert "A → B" in captions_text and "ΔΔG" in captions_text
    assert "->" not in captions_text and "DDG" not in captions_text
    readme_text = (journal / "README.md").read_text(encoding="utf-8")
    for entry in ("figures/", "source_data/", "structures/", "DELIVERY_INDEX.md", "Results_and_Discussion.md", "references.bib"):
        assert entry in readme_text

    si = load_workbook(si_tables, data_only=True)
    assert si.sheetnames == [
        "Table S1 Reaction Energetics",
        "Table S2 Converged States",
        "Table S3 Electronic Descriptors",
        "Table S4 Vibrational Thermochem",
        "Table S5 Key_Bond_Lengths",
    ]
    s1_headers = [cell.value for cell in si["Table S1 Reaction Energetics"][1]]
    s1_row = dict(zip(s1_headers, [cell.value for cell in si["Table S1 Reaction Energetics"][2]]))
    assert s1_row["System"] == "mol a"
    assert s1_row["ΔE (eV)"] == 0.25
    s2_headers = [cell.value for cell in si["Table S2 Converged States"][1]]
    s2_row = dict(zip(s2_headers, [cell.value for cell in si["Table S2 Converged States"][2]]))
    assert s2_row["Standard Hill Formula"] == "CH2"
    assert s2_row["E_elec (Ha)"] == -10.0
    s3_headers = [cell.value for cell in si["Table S3 Electronic Descriptors"][1]]
    s3_row = dict(zip(s3_headers, [cell.value for cell in si["Table S3 Electronic Descriptors"][2]]))
    assert "A" in s3_row["Charge Transfer Δq (e)"]
    assert "1.250" in s3_row["Key Bond Lengths (Å)"]
    s4_headers = [cell.value for cell in si["Table S4 Vibrational Thermochem"][1]]
    s4_row = dict(zip(s4_headers, [cell.value for cell in si["Table S4 Vibrational Thermochem"][2]]))
    assert s4_row["E_ZPE (eV)"] == 0.12
    assert s4_row["Imaginary Freqs (cm⁻¹)"] == "-35.0"
    assert si["Table S1 Reaction Energetics"].freeze_panes == "A2"
    assert si["Table S1 Reaction Energetics"]["A1"].font.bold is True
    assert si["Table S1 Reaction Energetics"].column_dimensions["A"].width >= 12
    si.close()

    xyz_lines = coordinates.read_text(encoding="utf-8").splitlines()
    frame_count = 0
    cursor = 0
    comments = []
    while cursor < len(xyz_lines):
        atom_count = int(xyz_lines[cursor])
        comment = xyz_lines[cursor + 1]
        assert comment.startswith("System=")
        assert "Formula=" in comment and "Charge=" in comment
        assert "Multiplicity=" in comment and "Energy_Ha=" in comment
        comments.append(comment)
        cursor += atom_count + 2
        frame_count += 1
    assert frame_count == 2
    assert "mol a" in comments[0] and "cat 1" in comments[1]
    parsed_frames = ase_read(str(coordinates), index=":")
    assert len(parsed_frames) == 2
    assert parsed_frames[0].get_chemical_symbols() == ["C", "H", "H"]
    assert parsed_frames[1].get_chemical_symbols() == ["H", "He"]

    _assert_journal_has_no_internal_leaks(journal)
    manifest = json.loads((owner / "provenance_manifest.json").read_text(encoding="utf-8"))
    assert any(item["artifact_id"] == "RESULT-001" for item in manifest["source_artifacts"])


def test_collector_reads_multiple_execution_directories_and_builds_request(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    base_request = dict(request)
    task_records = list(base_request["subtasks"])
    base_request["subtasks"] = []
    base_request["all_tasks_completed"] = False

    sources = []
    originals = []
    for label, task in zip(("session-a", "session-b"), task_records):
        directory = tmp_path / label
        directory.mkdir()
        manifest_path = directory / "subtask_result.json"
        payload = {"task": task, "metadata": {"source": label}}
        manifest_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        originals.append(manifest_path.read_bytes())
        sources.append((label, directory))

    collected = collect_subtask_results_from_dirs(sources, request_template=base_request)
    assert [task["task_id"] for task in collected.subtasks] == ["task-a", "task-b"]
    assert collected.all_tasks_completed is True
    assert [Path(location, "subtask_result.json").read_bytes() for _, location in sources] == originals

    result = build_dual_audience_delivery(
        collected,
        data_analysis_api=api,
        project_root=root,
        delivery_root=tmp_path / "collected_delivery",
        visualization_executor=SyntheticFigureRenderer(api),
        visual_qa_reports=[{
            "schema_version": "visual_qa_report.v1.0.0",
            "passed": True,
            "collision_count": 0,
            "clipping_count": 0,
            "dpi": 300,
        }],
    )
    assert result.status == "COMPLETED"
    assert (Path(result.owner_audit_directory) / "owner_audit_summary.xlsx").is_file()
    assert (Path(result.journal_submission_directory) / "SI_tables.xlsx").is_file()



def test_coordinate_export_recomputes_hill_formula_and_rejects_88_vs_89(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    task = dict(request["subtasks"][0])
    parsed = dict(task["parsed_results"])
    xyz = "88\nsynthetic 88-atom frame\n" + "".join(
        f"H {index * 0.1:.6f} 0.000000 0.000000\n" for index in range(88)
    )
    parsed["optimized_coordinates"] = xyz
    task["parsed_results"] = parsed
    task["formula"] = "H89"
    task["atom_count"] = 89
    known_ids = {"RESULT-001", "COORD-001"}
    with pytest.raises(DualAudienceDeliveryError, match="does not match coordinate composition"):
        _task_coordinate_frame(task, api=api, project_root=root, known_ids=known_ids)

    task["formula"] = "H88"
    with pytest.raises(DualAudienceDeliveryError, match="atom count 89"):
        _task_coordinate_frame(task, api=api, project_root=root, known_ids=known_ids)


def test_coordinate_export_uses_geometry_baseline_and_separates_single_point_energy(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    task = dict(request["subtasks"][0])
    parsed = dict(task["parsed_results"])
    parsed["geo_opt_baseline_energy_ha"] = -10.0
    parsed["single_point_energy_ha"] = -9.5
    task["parsed_results"] = parsed
    frame = _task_coordinate_frame(
        task,
        api=api,
        project_root=root,
        known_ids={"RESULT-001", "COORD-001"},
    )
    assert frame is not None
    comment = frame[0].splitlines()[1]
    assert "Energy_Ha=-10.000000" in comment
    assert "SP_Energy_Ha=-9.500000" in comment
    assert "Formula=CH2" in comment

    single_point = dict(task)
    single_point["task_family"] = "single_point"
    single_point["calculation_type"] = "single_point"
    single_point["energy_role"] = "single_point"
    with pytest.raises(DualAudienceDeliveryError, match="non-geometry-optimization energy"):
        _task_coordinate_frame(
            single_point,
            api=api,
            project_root=root,
            known_ids={"RESULT-001", "COORD-001"},
        )


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("charge", None),
        ("charge", 0.0),
        ("multiplicity", None),
        ("multiplicity", 0),
        ("multiplicity", 1.5),
    ],
)
def test_coordinate_export_fails_closed_on_invalid_charge_or_multiplicity(
    tmp_path: Path, field: str, invalid_value: Any,
):
    root, api, request = _fixture(tmp_path)
    task = dict(request["subtasks"][0])
    task[field] = invalid_value
    with pytest.raises(DualAudienceDeliveryError, match=field.capitalize()):
        _task_coordinate_frame(
            task,
            api=api,
            project_root=root,
            known_ids={"RESULT-001", "COORD-001"},
        )




def _empty_journal_package(path: Path) -> Path:
    path.mkdir()
    for name in (
        "README.md", "computational_methods_manuscript.md", "references.bib", "figure_captions.md",
        "Results_and_Discussion.md", "DELIVERY_INDEX.md", "SI_optimized_coordinates.xyz",
    ):
        (path / name).write_text("Publication package.\n", encoding="utf-8")
    from openpyxl import Workbook
    book = Workbook()
    book.save(path / "SI_tables.xlsx")
    book.close()
    for name in ("figures", "source_data", "structures"):
        (path / name).mkdir()
    return path


def _cube_payload(first: str = "synthetic volumetric grid", second: str = "synthetic comment") -> bytes:
    return (
        first + "\n" + second + "\n"
        "2 0.0 0.0 0.0\n"
        "1 1.0 0.0 0.0\n"
        "0.0 0.0 0.0 0.0\n"
        "0.0 1.0 0.0 0.0\n"
    ).encode("utf-8")


def test_cube_assets_are_whitelisted_and_only_title_comments_are_scanned(tmp_path: Path):
    journal = _empty_journal_package(tmp_path / "cube-package")
    cubes = journal / "cubes"
    cubes.mkdir()
    (cubes / "grid.cube").write_bytes(_cube_payload())
    with gzip.open(cubes / "grid.cube.gz", "wb") as stream:
        stream.write(_cube_payload())
    (cubes / "INDEX.csv").write_text(
        "File,Academic_Label,Format,Size_Bytes\ngrid.cube,Grid,cube,100\n",
        encoding="utf-8",
    )
    _assert_journal_package_whitelist(journal)
    _scan_for_leaks(journal)


@pytest.mark.parametrize("compressed", (False, True))
@pytest.mark.parametrize("marker", (r"input=C:\private\run\grid.cube", "JobID: 12345", "ART-12345"))
def test_cube_title_comments_with_internal_identifiers_fail_closed(
    tmp_path: Path, compressed: bool, marker: str,
):
    journal = tmp_path / f"cube-leak-{int(compressed)}-{len(marker)}"
    journal.mkdir()
    cubes = journal / "cubes"
    cubes.mkdir()
    payload = _cube_payload("synthetic title", marker)
    path = cubes / ("grid.cube.gz" if compressed else "grid.cube")
    if compressed:
        with gzip.open(path, "wb") as stream:
            stream.write(payload)
    else:
        path.write_bytes(payload)
    with pytest.raises(DualAudienceDeliveryError, match="internal engineering metadata or local paths"):
        _scan_for_leaks(journal)


def test_journal_package_without_optional_cubes_directory_remains_compatible(tmp_path: Path):
    journal = _empty_journal_package(tmp_path / "legacy-journal-package")
    _assert_journal_package_whitelist(journal)
    _scan_for_leaks(journal)
    assert not (journal / "cubes").exists()


def test_cubes_whitelist_rejects_unlisted_suffixes(tmp_path: Path):
    journal = _empty_journal_package(tmp_path / "unsafe-cube-package")
    cubes = journal / "cubes"
    cubes.mkdir()
    (cubes / "unexpected.bin").write_bytes(b"not allowed")
    with pytest.raises(DualAudienceDeliveryError, match="non-whitelisted file"):
        _assert_journal_package_whitelist(journal)


def test_cubes_whitelist_rejects_symlink_entries(tmp_path: Path):
    journal = _empty_journal_package(tmp_path / "symlink-cube-package")
    cubes = journal / "cubes"
    cubes.mkdir()
    target = cubes / "target.txt"
    target.write_text("safe explanatory text", encoding="utf-8")
    link = cubes / "linked.txt"
    try:
        link.symlink_to(target.name)
    except (NotImplementedError, OSError):
        pytest.skip("symlink creation is unavailable on this platform")
    with pytest.raises(DualAudienceDeliveryError, match="unexpected nested entry"):
        _assert_journal_package_whitelist(journal)


def test_registered_cube_artifacts_are_exported_with_clean_headers_and_index(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    cube = _cube_payload(
        r"internal source C:\private\run\grid.cube",
        "JobID: 12345; internal run metadata",
    )
    compressed = gzip.compress(_cube_payload(
        r"internal source /home/agent/private/grid.cube",
        "ART-12345; internal artifact metadata",
    ))
    cube_ref = api.add_artifact(
        "GRID-CUBE-001", cube, format_id="cube", role="derived_volumetric_grid",
        original_name="raw_grid.cube", parents=("RESULT-001",),
    )
    compressed_ref = api.add_artifact(
        "GRID-CUBE-002", compressed, format_id="cube_gz", role="derived_volumetric_grid",
        original_name="raw_grid_compressed.cube.gz", parents=("RESULT-001",),
    )
    api.records["GRID-CUBE-001"]["academic_label"] = "Charge-density difference"
    api.records["GRID-CUBE-002"]["academic_label"] = "Fukui function"
    request["analysis_receipt"]["derived_artifacts"].extend((cube_ref, compressed_ref))
    request["subtasks"][0]["derived_artifacts"] = ["GRID-CUBE-001", "GRID-CUBE-002"]

    result = build_dual_audience_delivery(
        request,
        data_analysis_api=api,
        project_root=root,
        delivery_root=tmp_path / "cube-export-delivery",
        visualization_executor=SyntheticFigureRenderer(api),
        visual_qa_reports=[{
            "schema_version": "visual_qa_report.v1.0.0",
            "passed": True,
            "collision_count": 0,
            "clipping_count": 0,
            "dpi": 300,
        }],
    )
    journal = Path(result.journal_submission_directory)
    cubes_dir = journal / "cubes"
    cube_file = next(cubes_dir.glob("*.cube"))
    compressed_file = next(cubes_dir.glob("*.cube.gz"))
    assert b"Charge-density difference" in cube_file.read_bytes().splitlines()[0]
    with gzip.open(compressed_file, "rb") as compressed_stream:
        assert b"Fukui function" in compressed_stream.readline()
    for exported in (cube_file, compressed_file):
        opener = gzip.open if exported.name.endswith(".gz") else open
        with opener(exported, "rb") as stream:
            headers = (stream.readline(), stream.readline())
        assert all(b"JobID" not in line and b"ART-" not in line for line in headers)
        assert all(b"private" not in line.lower() and b"internal" not in line.lower() for line in headers)
    with (cubes_dir / "INDEX.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert {row["Academic_Label"] for row in rows} == {"Charge-density difference", "Fukui function"}
    readme = (journal / "README.md").read_text(encoding="utf-8")
    assert "cubes/" in readme and "three-dimensional volumetric grids" in readme
    _assert_journal_package_whitelist(journal)
    _scan_for_leaks(journal)



def test_academic_text_normalizes_or_rejects_ascii_arrow_and_ddg(tmp_path: Path):
    raw = "Path A -> Path B; DDG = 0.12 eV; Delta rho(z); epsilon_d; Angstrom."
    normalised = _normalise_academic_typography(raw)
    assert "A → Path B" in normalised
    assert "ΔΔG = 0.12 eV" in normalised
    assert "Δρ(z)" in normalised and "ε_d" in normalised and "Å" in normalised
    assert "->" not in normalised and "DDG" not in normalised
    with pytest.raises(DualAudienceDeliveryError, match="ASCII scientific notation"):
        _validate_academic_typography(raw, label="synthetic caption")

    journal = tmp_path / "journal"
    journal.mkdir()
    (journal / "figure_captions.md").write_text(raw, encoding="utf-8")
    with pytest.raises(DualAudienceDeliveryError, match="academic-typography"):
        _scan_for_leaks(journal)


def test_visual_qa_failure_blocks_journal_figure_packaging(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    with pytest.raises(DualAudienceDeliveryError, match="collision_count"):
        build_dual_audience_delivery(
            request,
            data_analysis_api=api,
            project_root=root,
            delivery_root=tmp_path / "blocked_delivery",
            visualization_executor=SyntheticFigureRenderer(api),
            visual_qa_reports=[{
                "schema_version": "visual_qa_report.v1.0.0",
                "passed": False,
                "collision_count": 1,
                "clipping_count": 0,
                "dpi": 300,
                "collisions": [{"type": "label_overlap"}],
            }],
        )


def test_missing_source_data_mapping_blocks_publication_package(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    with pytest.raises(DualAudienceDeliveryError, match="no independently verified Source Data CSV"):
        build_dual_audience_delivery(
            request,
            data_analysis_api=api,
            project_root=root,
            delivery_root=tmp_path / "missing_source_data_delivery",
            visualization_executor=MissingSourceDataRenderer(api),
            visual_qa_reports=[{
                "schema_version": "visual_qa_report.v1.0.0",
                "passed": True,
                "collision_count": 0,
                "clipping_count": 0,
                "dpi": 300,
            }],
        )


def test_visual_qa_missing_report_blocks_by_default(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    with pytest.raises(DualAudienceDeliveryError, match="missing visual_qa_report"):
        build_dual_audience_delivery(
            request,
            data_analysis_api=api,
            project_root=root,
            delivery_root=tmp_path / "missing_qa_delivery",
            visualization_executor=SyntheticFigureRenderer(api),
        )


def test_journal_leak_scanner_rejects_operational_markers_and_absolute_paths(tmp_path: Path):
    payloads = (
        "SHA-256: abcdef",
        "Artifact_ID: ART-001",
        "JobID: 12345",
        "project-run internal record",
        r"input=C:\Users\operator\run\result.xyz",
        r"input=F:\workspace\private\result.inp",
        "input=/opt/shared/results/final.xyz",
        "input=/home/user/private/result.xyz",
        "watchdog status",
    )
    for index, payload in enumerate(payloads):
        package = tmp_path / f"leak-{index}"
        package.mkdir()
        (package / "notes.md").write_text(payload, encoding="utf-8")
        with pytest.raises(DualAudienceDeliveryError):
            _scan_for_leaks(package)


def test_four_publication_plot_operations_execute_and_enter_full_journal_package(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    api.__class__ = PublicationPlotArtifactAPI
    api.plot_calls = []
    visual_specs = {
        "dft.plot.reaction_pathway": {
            "series": [{
                "system": "system-a",
                "nodes": [
                    {"id": "A", "label": "Initial state", "step_x": 0.0, "energy_ev": 0.0},
                    {"id": "B", "label": "Final state", "step_x": 1.0, "energy_ev": 0.25},
                ],
                "edges": [{"source": "A", "target": "B", "branch_style": "solid"}],
            }],
        },
        "dft.plot.pdos_dband": {
            "series": [{
                "system": "system-a", "fermi_energy_ev": 0.0,
                "energy_ev": [-1.0, 0.0, 1.0], "alpha": [0.0, 1.0, 0.0],
                "beta": [0.0, 0.5, 0.0],
                "d_band_centers": {"total": -0.2, "alpha": -0.1, "beta": -0.3},
            }],
        },
        "dft.plot.cdd_planar": {
            "series": [{
                "system": "system-a", "axis_unit": "angstrom", "interface_z_ref": 0.0,
                "flip_axis": False, "z": [-1.0, 0.0, 1.0],
                "delta_rho": [0.0, 0.0, 0.2], "delta_q": [0.0, 0.0, 0.1],
            }],
        },
        "dft.plot.group_comparison": {
            "records": [{"system": "system-a", "category": "metric-a", "value": 0.25}],
            "expected_systems": ["system-a"], "expected_categories": ["metric-a"],
        },
    }
    request["requested_visualizations"] = [
        {
            "operation_id": operation_id,
            "operation_version": "1.0.0",
            "input_artifact_ids": ["RESULT-001"],
            "parameters": {
                **parameters,
                "table_ids": ["S1", "S2", "S3", "S4", "S5"],
                "figure_caption": "Synthetic publication plot execution and source-data validation.",
            },
        }
        for operation_id, parameters in visual_specs.items()
    ]
    executor = DefaultDataAnalysisVisualizationExecutor(api)
    registered = {item["operation_id"] for item in executor.list_registered_operations()}
    assert set(visual_specs).issubset(registered)
    result = build_dual_audience_delivery(
        request,
        data_analysis_api=api,
        project_root=root,
        delivery_root=tmp_path / "publication_plot_delivery",
        visualization_executor=executor,
    )
    assert result.status == "COMPLETED"
    assert {operation_id for operation_id, _parameters in api.plot_calls} == set(visual_specs)
    plot_output_dirs = {parameters["output_dir"] for _operation_id, parameters in api.plot_calls}
    assert len(plot_output_dirs) == len(visual_specs)
    assert all((Path(directory) / f"{operation_id.rsplit('.', 1)[-1]}_visual_qa_report.json").is_file()
               for operation_id, parameters in api.plot_calls
               for directory in [parameters["output_dir"]])
    journal = Path(result.journal_submission_directory)
    owner = Path(result.owner_audit_directory)
    assert len(list((journal / "figures").glob("*.png"))) == 4
    assert len(list((journal / "figures").glob("*.pdf"))) == 4
    # PNG and PDF exports share one verified source-data CSV per logical figure.
    assert len(list((journal / "source_data").glob("*.csv"))) == 4
    audit = json.loads((owner / "visual_qa_audit.json").read_text(encoding="utf-8"))
    assert audit["schema_version"] == "visual_qa_audit.v1.0.0"
    assert audit["passed"] is True
    assert audit["figure_artifact_count"] == 8
    assert (journal / "figure_captions.md").read_text(encoding="utf-8").count("Figure") >= 4
    assert "source_data/" in (journal / "DELIVERY_INDEX.md").read_text(encoding="utf-8")
    assert "visual_qa_report.v1.0.0" in (journal / "figure_captions.md").read_text(encoding="utf-8")
    assert "PASS (visual_qa_report.v1.0.0)" in (journal / "DELIVERY_INDEX.md").read_text(encoding="utf-8")
    _assert_journal_package_whitelist(journal)


def test_strict_visual_qa_fails_closed_and_persists_audit_for_zero_figure_outputs(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    with pytest.raises(DualAudienceDeliveryError, match="zero figure Artifacts"):
        build_dual_audience_delivery(
            request,
            data_analysis_api=api,
            project_root=root,
            delivery_root=tmp_path / "zero_figure_delivery",
            visualization_executor=EmptyFigureRenderer(api),
            strict_visual_qa=True,
        )
    audit_path = tmp_path / "zero_figure_delivery" / "owner_audit_bundle" / "visual_qa_audit.json"
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert audit["passed"] is False
    assert audit["requested_visualization_count"] == 1
    assert audit["figure_artifact_count"] == 0


def test_structure_export_deduplicates_identical_verified_xyz_frames(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    duplicate = dict(request["subtasks"][0])
    duplicate["task_id"] = "task-a-duplicate-from-overlapping-directory"
    mapping = dict(request)
    mapping["subtasks"] = [*request["subtasks"], duplicate]
    selected = FinalProjectReportRequest.from_mapping(mapping)
    known_ids = {"SOURCE-001", "RESULT-001", "RESULT-002", "COORD-001", "COORD-002"}
    structures = tmp_path / "deduplicated_structures"
    count, warnings = _write_coordinates(
        tmp_path / "deduplicated.xyz", selected, api, root, known_ids, structures_dir=structures,
    )
    assert count == 2
    assert len(list(structures.glob("*.xyz"))) == 2
    with (structures / "INDEX.csv").open(encoding="utf-8", newline="") as stream:
        assert len(list(csv.DictReader(stream))) == 2
    assert not warnings


def test_collector_deduplicates_overlapping_parent_and_nested_directories(tmp_path: Path):
    _root, _api, request = _fixture(tmp_path)
    task = request["subtasks"][0]
    parent = tmp_path / "overlapping_source"
    nested = parent / "nested"
    nested.mkdir(parents=True)
    (parent / "result.json").write_text(json.dumps({"task": task}), encoding="utf-8")
    (nested / "duplicate_result.json").write_text(json.dumps({"task": task}), encoding="utf-8")
    template = dict(request)
    template["subtasks"] = []
    template["all_tasks_completed"] = False
    collected = collect_subtask_results_from_dirs(
        [("parent", parent), ("nested", nested)], request_template=template,
    )
    assert len(collected.subtasks) == 1
    assert collected.subtasks[0]["task_id"] == task["task_id"]




def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload)) + kind + payload
        + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    )


def _synthetic_png_bytes(pixel_payload: bytes, *, text_value: bytes | None = None) -> bytes:
    """Build a valid 300-DPI RGB PNG whose pixel stream can contain arbitrary bytes."""
    width = max(1, (len(pixel_payload) + 2) // 3)
    pixels = pixel_payload.ljust(width * 3, b"\x40")
    ihdr = struct.pack(">IIBBBBB", width, 1, 8, 2, 0, 0, 0)
    chunks = [
        _png_chunk(b"IHDR", ihdr),
        _png_chunk(b"pHYs", struct.pack(">IIB", 11811, 11811, 1)),
    ]
    if text_value is not None:
        chunks.append(_png_chunk(b"tEXt", b"Comment\x00" + text_value))
    chunks.extend([
        _png_chunk(b"IDAT", zlib.compress(b"\x00" + pixels, level=0)),
        _png_chunk(b"IEND", b""),
    ])
    return b"\x89PNG\r\n\x1a\n" + b"".join(chunks)


def _synthetic_pdf_bytes(content_payload: bytes, *, author: bytes = b"Synthetic author") -> bytes:
    """Build a vector PDF with compressed page content and a standard Info dictionary."""
    escaped_author = author.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
    page_stream = zlib.compress(
        b"BT /F1 12 Tf 12 12 Td (" + content_payload + b") Tj ET",
        level=0,
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(page_stream)).encode("ascii") + b" /Filter /FlateDecode >>\nstream\n"
        + page_stream + b"\nendstream",
        b"<< /Title (Synthetic vector figure) /Author (" + escaped_author + b") /Creator (Synthetic test) >>",
    ]
    payload = bytearray(b"%PDF-1.5\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(payload))
        payload.extend(str(index).encode("ascii") + b" 0 obj\n" + obj + b"\nendobj\n")
    xref_offset = len(payload)
    payload.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        payload.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    payload.extend(
        b"trailer\n<< /Size 6 /Root 1 0 R /Info 5 0 R >>\nstartxref\n"
        + str(xref_offset).encode("ascii") + b"\n%%EOF\n"
    )
    return bytes(payload)


def test_compressed_png_pdf_and_tiff_streams_are_not_raw_utf8_scanned(tmp_path: Path):
    synthetic_path = bytes((81, 58, 92)) + b"synthetic" + bytes((92,)) + b"private-output.txt"
    journal = tmp_path / "safe-binary-package"
    journal.mkdir()
    (journal / "figure.png").write_bytes(_synthetic_png_bytes(synthetic_path))
    (journal / "figure.pdf").write_bytes(_synthetic_pdf_bytes(synthetic_path))
    (journal / "figure.tiff").write_bytes(b"TIFF-binary-container:" + synthetic_path)
    _scan_for_leaks(journal)


def test_png_text_and_pdf_info_metadata_leaks_are_rejected(tmp_path: Path):
    synthetic_path = bytes((81, 58, 92)) + b"synthetic" + bytes((92,)) + b"private-output.txt"
    png_dir = tmp_path / "png-metadata"
    png_dir.mkdir()
    (png_dir / "figure.png").write_bytes(
        _synthetic_png_bytes(b"clean pixels", text_value=synthetic_path)
    )
    with pytest.raises(DualAudienceDeliveryError, match="internal engineering metadata or local paths"):
        _scan_for_leaks(png_dir)

    pdf_dir = tmp_path / "pdf-metadata"
    pdf_dir.mkdir()
    (pdf_dir / "figure.pdf").write_bytes(
        _synthetic_pdf_bytes(b"clean vector content", author=synthetic_path)
    )
    with pytest.raises(DualAudienceDeliveryError, match="internal engineering metadata or local paths"):
        _scan_for_leaks(pdf_dir)


def test_four_logical_figures_share_png_pdf_numbers_and_structure_mappings(tmp_path: Path):
    root = tmp_path / "project"
    root.mkdir()
    api = SyntheticArtifactAPI(root)
    figure_items = []
    visual_records = []
    qa = {"schema": "visual_qa_report.v1.0.0", "passed": True}
    for figure_number in range(1, 5):
        artifact_ids = []
        for suffix, format_id, payload in (
            (".png", "png", _synthetic_png_bytes(b"synthetic pixels")),
            (".pdf", "pdf", _synthetic_pdf_bytes(b"synthetic vector content")),
        ):
            artifact_id = f"SYNTHETIC-FIGURE-{figure_number}-{format_id.upper()}"
            api.add_artifact(
                artifact_id, payload, format_id=format_id, role="figure",
                original_name=f"plot_{figure_number}{suffix}",
                parents=("SYNTHETIC-RESULT",),
            )
            artifact_ids.append(artifact_id)
            figure_items.append({
                "artifact_id": artifact_id,
                "format_id": format_id,
                "role": "figure",
                "parent_artifact_ids": ["SYNTHETIC-RESULT"],
                "visual_qa_report": qa,
                "verified_readback": True,
            })
        visual_records.append({
            "operation_id": f"synthetic.figure.operation.{figure_number}",
            "operation_version": "1.0.0",
            "artifacts": [{"artifact_id": artifact_id} for artifact_id in artifact_ids],
        })
    result = SimpleNamespace(
        visualization_artifacts=figure_items,
        visualization_bundle={
            "requests": visual_records,
            "registered_visualization_artifacts": [],
        },
    )
    owner, journal = tmp_path / "owner", tmp_path / "journal"
    owner.mkdir()
    journal.mkdir()
    inventory = _copy_figures(result, api, root, owner, journal)
    assert [item["figure_number"] for item in inventory] == [1, 1, 2, 2, 3, 3, 4, 4]
    names = {path.name for path in (journal / "figures").iterdir()}
    for number in range(1, 5):
        assert f"fig{number}_plot_{number}.png" in names
        assert f"fig{number}_plot_{number}.pdf" in names

    contexts = []
    for number in range(1, 5):
        for item in inventory:
            if item["figure_number"] == number:
                contexts.append({
                    "figure_number": number,
                    "file_name": item["file_name"],
                    "caption": f"Synthetic comparison figure {number}.",
                    "source_data_file": f"source_data/figure_{number}.csv",
                    "visual_qa_report": qa,
                    "table_ids": ["S1", "S3"],
                    "structures": (
                        [
                            {"Filename": "structure_alpha.xyz", "Frame": 1},
                            {"Filename": "structure_beta.xyz", "Frame": 2},
                        ] if number == 1 else [
                            {"Filename": f"structure_{number}.xyz", "Frame": number},
                        ]
                    ),
                })
    captions = _build_figure_captions(contexts)
    delivery_index = _build_delivery_index(contexts)
    assert captions.count("## Figure ") == 4
    logical_rows = [
        line for line in delivery_index.splitlines()
        if line.startswith("| Figure ") and line.split("|")[1].strip() in {
            "Figure 1", "Figure 2", "Figure 3", "Figure 4",
        }
    ]
    assert len(logical_rows) == 4
    for number in range(1, 5):
        row = next(line for line in delivery_index.splitlines() if line.startswith(f"| Figure {number} |"))
        assert f"fig{number}_plot_{number}.png" in row
        assert f"fig{number}_plot_{number}.pdf" in row
        assert "PASS (visual_qa_report.v1.0.0)" in row
    assert "structures/structure_alpha.xyz" in delivery_index
    assert "structures/structure_beta.xyz" in delivery_index
    assert captions.count("PASS (visual_qa_report.v1.0.0)") == 4


def test_key_atom_selection_defaults_to_metal_centres_and_accepts_explicit_indices():
    assert _key_atom_indices(({},), ["C", "Fe", "H"]) == [1]
    assert _key_atom_indices(({"key_atoms": [3, 1]},), ["C", "Fe", "H"]) == [0, 2]


def test_bond_order_summary_caps_large_mappings_at_twelve_pairs():
    values = {f"synthetic pair {index:03d}": 1.0 / index for index in range(1, 101)}
    summary = _format_descriptor_values(values, max_items=12, note_overflow=True)
    assert summary is not None
    assert summary.count("synthetic pair") == 12
    assert "top 12 of 100 pairs shown" in summary
    assert "synthetic pair 100" not in summary


def test_large_bond_order_sets_are_summarised_in_results_and_table_s3(tmp_path: Path):
    root, api, request = _fixture(tmp_path)
    request["subtasks"][0]["parsed_results"]["mayer_bond_orders"] = {
        f"synthetic pair {index:03d}": 1.0 / index
        for index in range(1, 101)
    }
    result = build_dual_audience_delivery(
        request,
        data_analysis_api=api,
        project_root=root,
        delivery_root=tmp_path / "large-bond-order-delivery",
        visualization_executor=SyntheticFigureRenderer(api),
        visual_qa_reports=[{
            "schema_version": "visual_qa_report.v1.0.0",
            "passed": True,
            "collision_count": 0,
            "clipping_count": 0,
            "dpi": 300,
        }],
    )
    journal = Path(result.journal_submission_directory)
    results_text = (journal / "Results_and_Discussion.md").read_text(encoding="utf-8")
    workbook = load_workbook(journal / "SI_tables.xlsx", data_only=True)
    bond_orders_cell = workbook["Table S3 Electronic Descriptors"].cell(row=2, column=7).value
    workbook.close()
    assert "top 12 of 100 pairs shown" in results_text
    assert "top 12 of 100 pairs shown" in bond_orders_cell
    assert bond_orders_cell.count("synthetic pair") == 12
    assert "synthetic pair 013" not in results_text
    assert "synthetic pair 013" not in bond_orders_cell


@pytest.mark.parametrize("engine", ["orca", "lammps"])
def test_multiengine_dual_audience_packages_include_clean_references(tmp_path: Path, engine: str):
    root, api, request = _fixture(tmp_path)
    request["calculation_plan"]["execution"] = {"backend": engine, "engine_name": engine}
    request["calculation_plan"]["metadata"]["engine_name"] = engine
    if engine == "orca":
        request["calculation_plan"]["method"] = {
            "engine_name": "orca",
            "software": "ORCA",
            "software_version": "6.0.1",
            "functional": "PBE0",
            "basis_set": "def2-TZVP",
            "dispersion_correction": "D4",
            "solvation_model": "CPCM(water)",
            "task_type": "OPT",
            "convergence_criteria": {"SCF": "TightSCF", "geometry": "TightOpt"},
            "charge": 0,
            "multiplicity": 1,
            "grid": "Grid6",
            "ri_approximation": "RIJCOSX",
            "aux_basis": "def2/J",
        }
    else:
        request["calculation_plan"]["method"] = {
            "engine_name": "lammps",
            "software": "LAMMPS",
            "software_version": "2022",
            "force_field_family": "EAM/alloy",
            "potential_files": [{"path": "Cu.eam.alloy", "sha256": "d" * 64}],
            "required_packages": ["MANYBODY"],
            "ensemble": {"kind": "minimize"},
            "units": "metal",
            "boundary": "p p p",
            "box_dimensions": [20, 20, 20],
            "pair_cutoff": 6.5,
            "run_steps": 1000,
        }

    result = build_dual_audience_delivery(
        request,
        data_analysis_api=api,
        project_root=root,
        delivery_root=tmp_path / "delivery",
        visualization_executor=SyntheticFigureRenderer(api),
        visual_qa_reports=[{
            "schema_version": "visual_qa_report.v1.0.0",
            "passed": True,
            "collision_count": 0,
            "clipping_count": 0,
            "dpi": 300,
        }],
    )
    assert result.status == "COMPLETED"
    journal = Path(result.journal_submission_directory)
    owner = Path(result.owner_audit_directory)
    methods = (journal / "computational_methods_manuscript.md").read_text(encoding="utf-8")
    bib = (journal / "references.bib").read_text(encoding="utf-8")
    assert "## References" in methods
    assert "@article{" in bib or "@inproceedings{" in bib
    assert (owner / "references.bib").read_text(encoding="utf-8") == bib
    if engine == "orca":
        assert "ORCA 6.0.1" in methods
        assert "RIJCOSX" in methods and "def2/J" in methods
        assert "CUTOFF" not in methods and "Poisson solver" not in methods
    else:
        assert "LAMMPS 2022" in methods
        assert "Cu.eam.alloy" in methods
        assert "SHA-256" not in methods
        assert "d" * 64 not in methods
        assert "CUTOFF" not in methods and "REL_CUTOFF" not in methods
    _scan_for_leaks(journal)
    _assert_journal_package_whitelist(journal)
    _assert_journal_has_no_internal_leaks(journal)


def test_dual_audience_methods_refuse_unknown_explicit_engine_instead_of_cp2k_fallback(tmp_path: Path):
    _, _, payload = _fixture(tmp_path)
    payload["calculation_plan"]["method"]["engine_name"] = "vasp"
    selected = FinalProjectReportRequest.from_mapping(payload)
    with pytest.raises(ValueError, match="unsupported engine_name"):
        _build_methods_manuscript_bundle(selected, set())
