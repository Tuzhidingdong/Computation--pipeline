from __future__ import annotations

from pipeline_contracts.cp2k_electronic_workflows import (
    ELECTRONIC_PROPERTIES_HANDOFF_SCHEMA_VERSION,
    build_electronic_properties_handoff_manifest,
    validate_electronic_properties_handoff_manifest,
)
from pipeline_contracts.integrations.data_analysis import (
    EXPECTED_DATA_ANALYSIS_COMMIT as EXPECTED_ADAPTER_COMMIT,
    EXPECTED_DATA_ANALYSIS_TREE as EXPECTED_ADAPTER_TREE,
)
from pipeline_contracts.project_result_intake import (
    EXPECTED_DATA_ANALYSIS_COMMIT as EXPECTED_INTAKE_COMMIT,
    EXPECTED_DATA_ANALYSIS_TREE as EXPECTED_INTAKE_TREE,
)
from pipeline_contracts.manuscript_and_viz_delivery import DefaultDataAnalysisVisualizationExecutor

_DATA_ANALYSIS_OPERATIONS = {
    "cdd": "dft.cube.cdd",
    "d_band_center": "dft.pdos.d_band_center",
    "bader": "dft.charge.bader",
    "fukui": "dft.fukui.analysis",
    "bond_order": "dft.multiwfn.bond_order",
}

_PUBLICATION_PLOT_OPERATIONS = {
    "reaction_pathway": "dft.plot.reaction_pathway",
    "group_comparison": "dft.plot.group_comparison",
    "pdos_dband": "dft.plot.pdos_dband",
    "cdd_planar": "dft.plot.cdd_planar",
}
_VISUAL_QA_REPORT_SCHEMA = "visual_qa_report.v1.0.0"
_VISUAL_QA_REPORT_FIELDS = {
    "schema", "schema_version", "passed", "status", "strict",
    "thresholds", "summary", "checks",
}
_VISUAL_QA_THRESHOLD_FIELDS = {
    "minimum_dpi", "minimum_font_size_pt", "canvas_tolerance_px",
    "text_overlap_iou", "text_overlap_area_px2",
}
_VISUAL_QA_SUMMARY_FIELDS = {
    "check_count", "pass_count", "warning_count", "failure_count",
    "collision_count", "clipping_count", "failure_ids",
}
_VISUAL_QA_CHECK_FIELDS = {"id", "status", "message"}

_SYNTHETIC_SHA256 = "a" * 64
_SYNTHETIC_PROJECT_ROOT = "synthetic-project-root"


def _synthetic_handoff() -> dict:
    manifest = build_electronic_properties_handoff_manifest(
        system_label="synthetic-electronic-handoff",
        charge=0,
        multiplicity=1,
        expected_valence_electrons=2,
        cell_angstrom=(
            (30.0, 0.0, 0.0),
            (0.0, 30.0, 0.0),
            (0.0, 0.0, 30.0),
        ),
        effective_core_charges={"H": 1},
        cp2k_out_path="calculation.out",
        wfn_restart_path="restart.wfn",
        e_density_cube_path="electron-density.cube",
        molden_path="orbitals.molden",
        pdos=[
            {
                "path": "projected-density-of-states.pdos",
                "sha256": _SYNTHETIC_SHA256,
                "scope": "kind",
                "group_label": "synthetic-kind",
                "atom_indices_1based": [1, 2],
                "spin": "unpolarized",
            }
        ],
        cdd_fragments={
            "complex_ab": {
                "e_density_cube": "complex-density.cube",
                "sha256": _SYNTHETIC_SHA256,
                "charge": 0,
                "multiplicity": 1,
            },
            "fragment_a": {
                "e_density_cube": "fragment-a-density.cube",
                "sha256": _SYNTHETIC_SHA256,
                "atom_indices_0based": [0],
                "charge": 0,
                "multiplicity": 2,
            },
            "fragment_b": {
                "e_density_cube": "fragment-b-density.cube",
                "sha256": _SYNTHETIC_SHA256,
                "atom_indices_0based": [1],
                "charge": 0,
                "multiplicity": 2,
            },
        },
        fukui_states={
            "neutral_n": {
                "e_density_cube": "neutral-density.cube",
                "charge": 0,
                "multiplicity": 1,
            },
            "cation_n_minus_1": {
                "e_density_cube": "cation-density.cube",
                "charge": 1,
                "multiplicity": 2,
            },
            "anion_n_plus_1": {
                "e_density_cube": "anion-density.cube",
                "charge": -1,
                "multiplicity": 2,
            },
        },
    )
    artifacts = manifest["artifacts"]
    artifacts["cubes"]["e_density"]["sha256"] = _SYNTHETIC_SHA256
    artifacts["molden"]["sha256"] = _SYNTHETIC_SHA256
    validate_electronic_properties_handoff_manifest(manifest)
    return manifest


def _synthetic_artifact_registry(manifest: dict) -> dict[str, dict]:
    artifacts = manifest["artifacts"]
    sources = []

    density = artifacts["cubes"]["e_density"]
    sources.append((
        density["path"],
        "gaussian_cube",
        density["sha256"],
        {
            "field_quantity": density["field_quantity"],
            "field_unit": "e/angstrom^3",
            "bader_eligible": density["bader_eligible"],
        },
    ))
    for item in artifacts["pdos"]:
        sources.append((
            item["path"],
            "cp2k_pdos",
            item["sha256"],
            {
                "scope": item["scope"],
                "group_label": item["group_label"],
                "atom_indices_1based": item["atom_indices_1based"],
                "spin": item["spin"],
            },
        ))
    for role in ("complex_ab", "fragment_a", "fragment_b"):
        item = artifacts["cdd_fragments"][role]
        sources.append((
            item["e_density_cube"],
            "gaussian_cube",
            item["sha256"],
            {
                "field_quantity": "electron_density",
                "field_unit": "e/angstrom^3",
            },
        ))
    for item in artifacts["fukui_states"].values():
        sources.append((
            item["e_density_cube"],
            "gaussian_cube",
            _SYNTHETIC_SHA256,
            {
                "field_quantity": "electron_density",
                "field_unit": "e/angstrom^3",
            },
        ))
    molden = artifacts["molden"]
    sources.append((
        molden["path"],
        "molden",
        molden["sha256"],
        {
            "pseudopotential_family": molden["pseudopotential_family"],
            "effective_core_charges": molden["effective_core_charges"],
        },
    ))

    paths = [item[0] for item in sources]
    assert len(paths) == len(set(paths))
    return {
        path: {
            "artifact_id": f"ART-{index:016X}",
            "format_id": format_id,
            "sha256": sha256,
            "provenance": provenance,
        }
        for index, (path, format_id, sha256, provenance) in enumerate(sources, start=1)
    }


def test_handoff_projects_all_five_data_analysis_operation_contracts():
    manifest = _synthetic_handoff()
    assert manifest["schema_version"] == ELECTRONIC_PROPERTIES_HANDOFF_SCHEMA_VERSION
    assert manifest["schema_version"] == "electronic_properties_handoff.v1.0.0"

    artifacts = manifest["artifacts"]
    registered_records = _synthetic_artifact_registry(manifest)
    registered = {
        path: record["artifact_id"] for path, record in registered_records.items()
    }

    # CDD consumes three registered Cube Artifact IDs in AB, fragment-A, fragment-B order.
    cdd_roles = ("complex_ab", "fragment_a", "fragment_b")
    cdd_parameters = {
        "project_root": _SYNTHETIC_PROJECT_ROOT,
        "artifact_ids": [
            registered[artifacts["cdd_fragments"][role]["e_density_cube"]]
            for role in cdd_roles
        ],
    }
    assert _DATA_ANALYSIS_OPERATIONS["cdd"] == "dft.cube.cdd"
    assert len(cdd_parameters["artifact_ids"]) == 3
    assert len(set(cdd_parameters["artifact_ids"])) == 3
    for role in cdd_roles:
        source = artifacts["cdd_fragments"][role]
        record = registered_records[source["e_density_cube"]]
        assert record["format_id"] == "gaussian_cube"
        assert record["sha256"] == source["sha256"] == _SYNTHETIC_SHA256
        assert record["provenance"]["field_quantity"] == "electron_density"
        assert record["provenance"]["field_unit"] == "e/angstrom^3"

    # d-band center consumes registered CP2K PDOS IDs. The artifact must retain
    # scope/group/atom/spin metadata; Data_analysis independently verifies the
    # ground-state task family and Fermi reference.
    pdos_rows = artifacts["pdos"]
    pdos_parameters = {
        "project_root": _SYNTHETIC_PROJECT_ROOT,
        "artifact_ids": [registered[item["path"]] for item in pdos_rows],
        "group_label": pdos_rows[0]["group_label"],
    }
    pdos_record = registered_records[pdos_rows[0]["path"]]
    pdos_registration_provenance = pdos_record["provenance"]
    assert _DATA_ANALYSIS_OPERATIONS["d_band_center"] == "dft.pdos.d_band_center"
    assert pdos_record["format_id"] == "cp2k_pdos"
    assert pdos_record["sha256"] == pdos_rows[0]["sha256"]
    assert pdos_parameters["artifact_ids"]
    assert pdos_parameters["group_label"] == "synthetic-kind"
    assert pdos_registration_provenance == {
        "scope": "kind",
        "group_label": "synthetic-kind",
        "atom_indices_1based": [1, 2],
        "spin": "unpolarized",
    }

    # Bader consumes the E_DENSITY Artifact and the expected valence-electron
    # count. Its explicit density unit is Artifact-registration provenance,
    # not a field in the frozen v1.0.0 handoff schema.
    density = artifacts["cubes"]["e_density"]
    bader_parameters = {
        "project_root": _SYNTHETIC_PROJECT_ROOT,
        "artifact_id": registered[density["path"]],
        "expected_valence_electrons": manifest["expected_valence_electrons"],
    }
    bader_registration_provenance = registered_records[density["path"]]["provenance"]
    assert _DATA_ANALYSIS_OPERATIONS["bader"] == "dft.charge.bader"
    assert registered_records[density["path"]]["format_id"] == "gaussian_cube"
    assert density["bader_eligible"] is True
    assert density["field_quantity"] == "electron_density"
    assert bader_parameters["expected_valence_electrons"] == 2
    assert bader_registration_provenance == {
        "field_quantity": "electron_density",
        "bader_eligible": True,
        "field_unit": "e/angstrom^3",
    }

    # Fukui state records retain N/N-1/N+1 charge and spin data and gain the
    # registered Cube Artifact ID required by the downstream executor.
    fukui_states = artifacts["fukui_states"]
    fukui_parameters = {
        "project_root": _SYNTHETIC_PROJECT_ROOT,
        "fukui_states": {
            state: {
                **entry,
                "artifact_id": registered[entry["e_density_cube"]],
            }
            for state, entry in fukui_states.items()
        },
    }
    assert _DATA_ANALYSIS_OPERATIONS["fukui"] == "dft.fukui.analysis"
    assert set(fukui_parameters["fukui_states"]) == {
        "neutral_n", "cation_n_minus_1", "anion_n_plus_1"
    }
    for state, entry in fukui_states.items():
        mapped = fukui_parameters["fukui_states"][state]
        assert mapped["artifact_id"] == registered[entry["e_density_cube"]]
        assert mapped["charge"] == entry["charge"]
        assert mapped["multiplicity"] == entry["multiplicity"]
        source_record = registered_records[entry["e_density_cube"]]
        assert source_record["format_id"] == "gaussian_cube"
        assert source_record["provenance"] == {
            "field_quantity": "electron_density",
            "field_unit": "e/angstrom^3",
        }

    # The GTH Molden payload is passed as a structured mapping with path, SHA,
    # family and element-to-effective-core-charge data.
    molden = artifacts["molden"]
    molden_parameters = {
        "project_root": _SYNTHETIC_PROJECT_ROOT,
        "molden": molden,
        "expected_total_valence_electrons": manifest["expected_valence_electrons"],
        "molecular_charge": manifest["charge"],
    }
    assert _DATA_ANALYSIS_OPERATIONS["bond_order"] == "dft.multiwfn.bond_order"
    assert set(molden_parameters["molden"]) == {
        "path", "sha256", "pseudopotential_family", "effective_core_charges"
    }
    molden_record = registered_records[molden["path"]]
    assert molden_record["format_id"] == "molden"
    assert molden_record["sha256"] == molden["sha256"]
    assert molden_record["provenance"] == {
        "pseudopotential_family": "GTH",
        "effective_core_charges": {"H": 1},
    }
    assert molden["sha256"] == _SYNTHETIC_SHA256
    assert molden["pseudopotential_family"] == "GTH"
    assert molden["effective_core_charges"] == {"H": 1}

def test_provider_revision_lock_and_publication_plot_contracts_are_aligned():
    # Both Pipeline entry points must verify the same immutable Data_analysis release.
    assert EXPECTED_ADAPTER_COMMIT == EXPECTED_INTAKE_COMMIT == (
        "b8118be37bf80274932c43dffc4710e0fb531ed8"
    )
    assert EXPECTED_ADAPTER_TREE == EXPECTED_INTAKE_TREE == (
        "1dafdedf3c19201c9cb054e2c08bf8a45d80c5ca"
    )

    expected_operations = {
        "dft.plot.reaction_pathway",
        "dft.plot.group_comparison",
        "dft.plot.pdos_dband",
        "dft.plot.cdd_planar",
    }
    operation_ids = set(_PUBLICATION_PLOT_OPERATIONS.values())
    assert operation_ids == expected_operations
    assert len(operation_ids) == 4
    assert all(operation_id.startswith("dft.plot.") for operation_id in operation_ids)

    class CatalogOnlyDataAnalysisAPI:
        def list_dft_operations(self):
            return [
                {
                    "operation_id": operation_id,
                    "operation_version": "1.0.0",
                    "status": "implemented",
                    "outputs": ["png", "pdf", "source_data_csv", "visual_qa_report"],
                }
                for operation_id in sorted(operation_ids)
            ]

        def run_dft_operation(self, operation_id, **parameters):
            raise AssertionError("catalog discovery must not execute publication plotting")

    executor = DefaultDataAnalysisVisualizationExecutor(CatalogOnlyDataAnalysisAPI())
    descriptors = {item["operation_id"]: item for item in executor.list_registered_operations()}
    assert operation_ids.issubset(descriptors)
    assert all(descriptors[item]["status"] == "implemented" for item in operation_ids)
    assert all(callable(executor._runner_for(item)) for item in operation_ids)
    assert executor.build_default_requests({}, requested_plots=sorted(operation_ids)) == ()

    # Mirror the stable report envelope emitted by Data_analysis figure_preflight.
    report = {
        "schema": _VISUAL_QA_REPORT_SCHEMA,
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
            "check_count": 1,
            "pass_count": 1,
            "warning_count": 0,
            "failure_count": 0,
            "collision_count": 0,
            "clipping_count": 0,
            "failure_ids": [],
        },
        "checks": [{"id": "min_dpi", "status": "PASS", "message": "Figure meets the minimum DPI."}],
    }
    assert report["schema"] == "visual_qa_report.v1.0.0"
    assert _VISUAL_QA_REPORT_FIELDS <= set(report)
    assert _VISUAL_QA_THRESHOLD_FIELDS <= set(report["thresholds"])
    assert _VISUAL_QA_SUMMARY_FIELDS <= set(report["summary"])
    assert all(_VISUAL_QA_CHECK_FIELDS <= set(check) for check in report["checks"])
    assert report["passed"] is True
    assert report["status"] == "PASS"
    assert report["summary"]["failure_count"] == 0
    assert report["summary"]["collision_count"] == 0
    assert report["summary"]["clipping_count"] == 0
