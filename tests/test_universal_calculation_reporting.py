from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import time
import unittest

from pipeline_contracts.cp2k_reporting import parse_cp2k_report
from pipeline_contracts.reporting import (
    CalculationReport, EnhancedSamplingSection, MetricState, MetricValue,
    MolecularDynamicsSection, MultiReplicaBatchSection, OptimizationSection,
    ReportEnvelope, SpectroscopyResponseSection, StaticSinglePointSection,
    TransitionStateSection, TriggerMode, VibrationalSection, export_json_schema,
    render_batch_markdown, render_markdown, write_report_artifacts,
)
from pipeline_contracts.reporting_integrations import attach_subtask_postprocess_brief
from pipeline_contracts.reporting_registry import ParserRegistry, parse_calculation_report


def terminal_log(extra: str = "") -> str:
    return "\n".join([
        "SCF run converged",
        "ENERGY| Total FORCE_EVAL ( QS ) energy [a.u.]: -123.456",
        "PROGRAM ENDED AT 2026-12-10 10:00:00",
        extra,
    ])


class UniversalCalculationReportingTests(unittest.TestCase):
    def test_report_envelope_normalizes_trigger_and_validates_lineage_hashes(self):
        envelope = ReportEnvelope(
            trigger_mode="MANUAL_INSPECTION",
            pipeline_commit_sha="A" * 40,
            input_sha256="B" * 64,
            parent_continuation_sha256="C" * 64,
        )
        self.assertEqual(envelope.trigger_mode, TriggerMode.MANUAL_INSPECTION)
        self.assertEqual(envelope.pipeline_commit_sha, "a" * 40)
        self.assertEqual(envelope.input_sha256, "b" * 64)
        with self.assertRaises(ValueError):
            ReportEnvelope(input_sha256="not-a-sha256")
        with self.assertRaises(ValueError):
            ReportEnvelope(pipeline_commit_sha="bad")

    def test_metric_value_four_states_rejects_placeholder_values(self):
        self.assertEqual(MetricValue.measured(0.0, "hartree").state, MetricState.MEASURED)
        self.assertIsNone(MetricValue.not_printed().value)
        self.assertIsNone(MetricValue.not_applicable().value)
        self.assertIsNone(MetricValue.pending().value)
        for state in (MetricState.NOT_PRINTED, MetricState.NOT_APPLICABLE, MetricState.PENDING_INCOMPLETE):
            with self.assertRaises(ValueError):
                MetricValue(state, value=0)
        with self.assertRaises(ValueError):
            MetricValue(MetricState.MEASURED)

    def test_missing_s2_is_not_printed_not_zero(self):
        report = parse_cp2k_report(terminal_log(), "RUN_TYPE ENERGY")
        self.assertEqual(report.physics_core.measured_s2.state, MetricState.NOT_PRINTED)
        self.assertIsNone(report.physics_core.measured_s2.value)

    def test_declared_dispersion_without_measured_energy_is_high_priority_alert(self):
        deck = "RUN_TYPE ENERGY\n&DFT\n &VDW_POTENTIAL\n  POTENTIAL_TYPE PAIR_POTENTIAL\n  &PAIR_POTENTIAL\n   TYPE DFTD3(BJ)\n  &END PAIR_POTENTIAL\n &END VDW_POTENTIAL\n&END DFT"
        report = parse_cp2k_report(terminal_log(), deck)
        self.assertTrue(report.physics_core.dispersion_declared)
        self.assertEqual(report.physics_core.dispersion_energy.state, MetricState.NOT_PRINTED)
        alert = next(item for item in report.alerts if item.code == "D3_DISPERSION_ENERGY_NOT_PRINTED")
        self.assertEqual(alert.priority, 10)

    def test_measured_dispersion_without_input_declaration_is_flagged(self):
        report = parse_cp2k_report(
            terminal_log("Dispersion energy: -0.0123"),
            "RUN_TYPE ENERGY",
        )
        self.assertEqual(report.physics_core.dispersion_energy.state, MetricState.MEASURED)
        self.assertIn("D3_DISPERSION_DECLARATION_MISSING", {item.code for item in report.alerts})

    def test_unfinished_and_unconverged_jobs_never_become_converged(self):
        incomplete = parse_cp2k_report("SCF run converged\nENERGY| Total FORCE_EVAL energy [a.u.]: -1.0", "RUN_TYPE ENERGY")
        self.assertFalse(incomplete.converged)
        self.assertEqual(incomplete.status, "INCOMPLETE")
        ended_but_unconverged = parse_cp2k_report(
            "PROGRAM ENDED AT 2026-12-10\nSCF run NOT converged",
            "RUN_TYPE ENERGY",
        )
        self.assertFalse(ended_but_unconverged.converged)
        self.assertEqual(ended_but_unconverged.status, "COMPLETED_NOT_CONVERGED")

    def test_latest_scf_failure_overrides_an_earlier_success_marker(self):
        report = parse_cp2k_report(
            terminal_log("SCF run NOT converged"),
            "RUN_TYPE ENERGY",
        )
        self.assertFalse(report.converged)
        self.assertEqual(report.status, "COMPLETED_NOT_CONVERGED")

    def test_geo_opt_requires_explicit_optimizer_completion_marker(self):
        report = parse_cp2k_report(
            terminal_log("OPTIMIZATION STEP: 3\nMax. force: 0.00002"),
            "RUN_TYPE GEO_OPT",
        )
        optimization = next(item for item in report.sections if isinstance(item, OptimizationSection))
        self.assertFalse(optimization.converged)
        self.assertFalse(report.converged)

    def test_band_without_vibrational_confirmation_is_flagged(self):
        report = parse_cp2k_report(terminal_log("BAND| Image 1 energy: -1.0"), "RUN_TYPE BAND\n&BAND\n&END BAND")
        section = next(item for item in report.sections if isinstance(item, TransitionStateSection))
        self.assertEqual(section.imaginary_frequency_confirmed.state, MetricState.NOT_PRINTED)
        self.assertIn("BAND_TS_IMAGINARY_FREQUENCY_UNCONFIRMED", {item.code for item in report.alerts})

    def test_vibrational_analysis_extracts_imaginary_and_thermochemistry(self):
        log = terminal_log(
            "Frequency: -420.5 120.0 245.5\nZPE: 0.123\nDelta H: 0.014\nT delta S: 0.006\nG correction: 0.131"
        )
        report = parse_cp2k_report(log, "RUN_TYPE VIBRATIONAL_ANALYSIS")
        section = next(item for item in report.sections if isinstance(item, VibrationalSection))
        self.assertEqual(section.imaginary_frequency_count.value, 1)
        self.assertEqual(section.imaginary_frequencies.value, [-420.5])
        self.assertEqual(section.minimum_real_frequency.value, 120.0)
        self.assertEqual(section.zpe.value, 0.123)
        self.assertEqual(section.g_corr.value, 0.131)

    def test_md_plus_metadyn_is_a_composable_report(self):
        deck = """RUN_TYPE MD
&MD
 ENSEMBLE NVT
 TIMESTEP 0.5
 STEPS 10
&END MD
&FREE_ENERGY
 &METADYN
  HEIGHT 0.001
  WIDTH 0.2
 &END METADYN
 &COLVAR
  &DISTANCE
   ATOMS 1 2
  &END DISTANCE
 &END COLVAR
&END FREE_ENERGY"""
        log = terminal_log(
            "TEMPERATURE [K]: 300\nTEMPERATURE [K]: 310\n"
            "COLVAR| 0.0\nCOLVAR| 1.0\nCOLVAR| 2.0\nCOLVAR| 1.0\nCOLVAR| 0.0\nCOLVAR| 1.0\n"
            "Hill added\nHill added"
        )
        report = parse_cp2k_report(log, deck)
        md = next(item for item in report.sections if isinstance(item, MolecularDynamicsSection))
        metadyn = next(item for item in report.sections if isinstance(item, EnhancedSamplingSection))
        self.assertEqual(md.ensemble.value, "NVT")
        self.assertEqual(md.timestep.value, 0.5)
        self.assertEqual(md.simulated_duration.value, 5.0)
        self.assertEqual(metadyn.hill_count.value, 2)
        self.assertEqual(metadyn.recrossing_count.value, 2)
        self.assertIn("MOLECULAR_DYNAMICS", report.family_names)
        self.assertIn("ENHANCED_SAMPLING", report.family_names)

    def test_md_conserved_quantity_drift_requires_explicit_total_energy_rows(self):
        deck = "RUN_TYPE MD\n&MD\n ENSEMBLE NVE\n TIMESTEP 0.5\n STEPS 10\n&END MD"
        log = terminal_log(
            "ENERGY| Total FORCE_EVAL ( QS ) energy [a.u.]: -123.4\n"
            "ENERGY| Total FORCE_EVAL ( QS ) energy [a.u.]: -123.3"
        )
        report = parse_cp2k_report(log, deck)
        section = next(item for item in report.sections if isinstance(item, MolecularDynamicsSection))
        self.assertEqual(section.conserved_quantity_drift.state, MetricState.NOT_PRINTED)
        measured = parse_cp2k_report(
            terminal_log("MD| Total energy [hartree]: -10.0\nMD| Total energy [hartree]: -9.9"),
            deck,
        )
        measured_section = next(item for item in measured.sections if isinstance(item, MolecularDynamicsSection))
        self.assertAlmostEqual(measured_section.conserved_quantity_drift.value, 0.1)

    def test_metadyn_zero_recrossing_warning(self):
        deck = "RUN_TYPE MD\n&FREE_ENERGY\n &METADYN\n  HEIGHT 0.001\n &END METADYN\n&END FREE_ENERGY"
        log = terminal_log("COLVAR| 0.0\nCOLVAR| 0.5\nCOLVAR| 1.0")
        report = parse_cp2k_report(log, deck)
        metadyn = next(item for item in report.sections if isinstance(item, EnhancedSamplingSection))
        self.assertEqual(metadyn.recrossing_count.value, 0)
        self.assertIn("METADYN_ZERO_RECROSSING", {item.code for item in report.alerts})

    def test_all_eight_family_sections_have_schema_and_are_composable(self):
        deck = """RUN_TYPE ENERGY_FORCE
RUN_TYPE GEO_OPT
RUN_TYPE BAND
RUN_TYPE VIBRATIONAL_ANALYSIS
RUN_TYPE MD
RUN_TYPE METADYN
TDDFPT
FARMING
&DIMER
&END DIMER
"""
        report = parse_cp2k_report(terminal_log(), deck)
        required = {
            "STATIC_SINGLE_POINT", "OPTIMIZATION", "TRANSITION_STATE",
            "VIBRATIONAL_ANALYSIS", "MOLECULAR_DYNAMICS", "ENHANCED_SAMPLING",
            "SPECTROSCOPY_RESPONSE", "MULTI_REPLICA_BATCH",
        }
        self.assertTrue(required.issubset(set(report.family_names)))
        for section_type in (
            StaticSinglePointSection, OptimizationSection, TransitionStateSection,
            VibrationalSection, MolecularDynamicsSection, EnhancedSamplingSection,
            SpectroscopyResponseSection, MultiReplicaBatchSection,
        ):
            self.assertTrue(any(isinstance(section, section_type) for section in report.sections))

    def test_trigger_modes_select_deterministic_report_views(self):
        for mode in TriggerMode:
            report = parse_cp2k_report(
                terminal_log(),
                "RUN_TYPE ENERGY",
                envelope=ReportEnvelope(trigger_mode=mode),
            )
            markdown = render_markdown(report)
            self.assertIn(mode.value, markdown)
            self.assertIn("Physics core", markdown)
        snapshot = parse_cp2k_report(
            terminal_log(), "RUN_TYPE ENERGY",
            envelope=ReportEnvelope(trigger_mode=TriggerMode.MONITORING_SNAPSHOT),
        )
        self.assertNotIn("energy_components", render_markdown(snapshot))

    def test_multi_job_horizontal_summary_and_artifact_hashes(self):
        first = parse_cp2k_report(terminal_log(), "RUN_TYPE ENERGY", envelope=ReportEnvelope(job_id="job-002"))
        second = parse_cp2k_report(terminal_log(), "RUN_TYPE GEO_OPT", envelope=ReportEnvelope(job_id="job-001"))
        table = render_batch_markdown([first, second])
        self.assertLess(table.index("job-001"), table.index("job-002"))
        self.assertIn("| JobID | Job | Family | Status | Step | Energy (Ha) | Dispersion (Ha) | Max grad | RMS grad | Alerts | Gate |", table)
        with tempfile.TemporaryDirectory() as temp:
            result = write_report_artifacts([first, second], temp)
            self.assertTrue(Path(result["report_json"]).is_file())
            self.assertTrue(Path(result["report_markdown"]).is_file())
            self.assertEqual(len(result["report_json_sha256"]), 64)
            self.assertEqual(len(result["report_markdown_sha256"]), 64)
            manifest = json.loads(Path(result["sha256_manifest"]).read_text(encoding="utf-8"))
            self.assertEqual(manifest["artifacts"][0]["sha256"], result["report_json_sha256"])
            self.assertEqual(manifest["artifacts"][1]["sha256"], result["report_markdown_sha256"])
            self.assertEqual(json.loads(Path(result["report_json"]).read_text())["schema_version"], "1.0.0")

    def test_schema_export_has_eight_family_definitions_and_four_metric_states(self):
        with tempfile.TemporaryDirectory() as temp:
            path = export_json_schema(Path(temp) / "report.schema.json")
            schema = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("MetricValue", schema["$defs"])
        self.assertEqual(
            schema["$defs"]["MetricValue"]["properties"]["state"]["enum"],
            ["MEASURED", "NOT_PRINTED", "NOT_APPLICABLE", "PENDING_INCOMPLETE"],
        )
        for name in (
            "StaticSinglePointSection", "OptimizationSection", "TransitionStateSection",
            "VibrationalSection", "MolecularDynamicsSection", "EnhancedSamplingSection",
            "SpectroscopyResponseSection", "MultiReplicaBatchSection",
        ):
            self.assertIn(name, schema["$defs"])

    def test_parser_registry_is_extendable_without_engine_specific_core_changes(self):
        class TestParser:
            engine_id = "TEST"

            def parse(self, output_text, input_text="", **kwargs):
                return CalculationReport(source_engine="TEST")

        registry = ParserRegistry()
        registry.register("TEST", TestParser())
        self.assertEqual(registry.parse("test", "synthetic").source_engine, "TEST")
        self.assertEqual(parse_calculation_report("CP2K", terminal_log(), "RUN_TYPE ENERGY").source_engine, "CP2K")


    def test_cli_renders_report_and_exports_schema(self):
        from pipeline_contracts.cli import main

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            log = root / "engine.out"
            deck = root / "engine.inp"
            output = root / "rendered"
            schema = root / "schema.json"
            log.write_text(terminal_log(), encoding="utf-8")
            deck.write_text("RUN_TYPE ENERGY\n&DFT\n EPS_SCF 1.0E-6\n&END DFT\n", encoding="utf-8")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(main([
                    "render-report", "--input-file", str(log), "--input-deck", str(deck),
                    "--trigger-mode", "MANUAL_INSPECTION", "--output-dir", str(output),
                ]), 0)
            result = json.loads(stdout.getvalue())
            self.assertTrue(Path(result["report_json"]).is_file())
            self.assertTrue(Path(result["report_markdown"]).is_file())
            rendered_payload = json.loads(Path(result["report_json"]).read_text(encoding="utf-8"))
            self.assertRegex(rendered_payload["envelope"]["pipeline_commit_sha"], r"^[0-9a-f]{40,64}$")
            self.assertIn("MANUAL_INSPECTION", Path(result["report_markdown"]).read_text(encoding="utf-8"))
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(main(["export-report-schema", "--output", str(schema)]), 0)
            self.assertIn("CalculationReport", json.loads(schema.read_text(encoding="utf-8"))["$defs"])

    def test_real_cp2k_2025_spin_s2_and_zero_warning_summary(self):
        log = terminal_log(
            "Integrated absolute spin density : 1.234567\n"
            "Ideal and Self consistent S**2 : 3.750000 3.764723\n"
            "The number of warnings for this run is : 0"
        )
        report = parse_cp2k_report(log, "RUN_TYPE ENERGY\nUKS TRUE\nMULTIPLICITY 3")
        self.assertAlmostEqual(report.physics_core.measured_s2.value, 3.764723)
        self.assertAlmostEqual(report.physics_core.integrated_spin_density.value, 1.234567)
        self.assertEqual(report.physics_core.engine_warning_count.value, 0)
        for marker in ("S^2 : 3.764723", "<S^2> : 3.764723"):
            compatible = parse_cp2k_report(terminal_log(marker), "RUN_TYPE ENERGY")
            self.assertAlmostEqual(compatible.physics_core.measured_s2.value, 3.764723)
        spin_variant = parse_cp2k_report(terminal_log("Spin density : 0.875"), "RUN_TYPE ENERGY")
        self.assertAlmostEqual(spin_variant.physics_core.integrated_spin_density.value, 0.875)

    def test_real_cp2k_geo_opt_step_sizes_and_rms_gradient_are_reported(self):
        log = terminal_log(
            "Informations at step = 4\n"
            "Max. step size = 0.012345\n"
            "RMS step size = 0.006789\n"
            "RMS gradient = 0.000123"
        )
        report = parse_cp2k_report(log, "RUN_TYPE GEO_OPT")
        section = next(item for item in report.sections if isinstance(item, OptimizationSection))
        self.assertAlmostEqual(section.displacement_convergence_matrix[0]["max_displacement"].value, 0.012345)
        self.assertAlmostEqual(section.displacement_convergence_matrix[1]["rms_displacement"].value, 0.006789)
        self.assertAlmostEqual(section.rms_force.value, 0.000123)
        self.assertEqual(section.rms_force_convergence_matrix[0]["step"], 4)
        self.assertIn("rms_force", render_markdown(report))

    def test_cp2k_2025_2_opt_pipe_format_energy_dispersion_and_truncated_snapshot(self):
        fixture_path = Path(__file__).parent / "fixtures" / "cp2k_2025_2_geo_opt.out"
        source = fixture_path.read_text(encoding="utf-8")
        replacements = {
            "Informations at step = 19": "OPT| Step number 19",
            "Max. gradient = 1.234000E-04": "OPT| Maximum gradient 1.234000E-04",
            "RMS gradient = 5.678000E-05": "OPT| RMS gradient 5.678000E-05",
            "Max. step size = 1.234000E-03": "OPT| Maximum step size 1.234000E-03",
            "RMS step size = 5.678000E-04": "OPT| RMS step size 5.678000E-04",
        }
        for old, new in replacements.items():
            self.assertIn(old, source)
            source = source.replace(old, new)
        decorations = "\n".join("*" * 80 for _ in range(20))
        complete_log = decorations + "\n" + source
        deck = (
            "RUN_TYPE GEO_OPT\n&DFT\n &VDW_POTENTIAL\n"
            "  &PAIR_POTENTIAL\n    TYPE DFTD3(BJ)\n"
            "  &END PAIR_POTENTIAL\n &END VDW_POTENTIAL\n&END DFT\n"
        )

        report = parse_cp2k_report(complete_log, deck)
        self.assertEqual(report.status, "COMPLETED_CONVERGED")
        self.assertTrue(report.completion_marker_seen)
        self.assertEqual(report.physics_core.total_energy.state, MetricState.MEASURED)
        self.assertAlmostEqual(report.physics_core.total_energy.value, -123.4567890123)
        self.assertEqual(report.physics_core.dispersion_energy.state, MetricState.MEASURED)
        self.assertAlmostEqual(report.physics_core.dispersion_energy.value, -0.004321)
        self.assertNotIn("D3_DISPERSION_ENERGY_NOT_PRINTED", {item.code for item in report.alerts})

        optimization = next(item for item in report.sections if isinstance(item, OptimizationSection))
        self.assertEqual(optimization.force_convergence_matrix[-1]["step"], 19)
        self.assertAlmostEqual(optimization.force_convergence_matrix[-1]["max_force"].value, 1.234e-4)
        self.assertEqual(optimization.rms_force_convergence_matrix[-1]["step"], 19)
        self.assertAlmostEqual(optimization.rms_force.value, 5.678e-5)
        self.assertAlmostEqual(optimization.displacement_convergence_matrix[-2]["max_displacement"].value, 1.234e-3)
        self.assertAlmostEqual(optimization.displacement_convergence_matrix[-1]["rms_displacement"].value, 5.678e-4)
        self.assertTrue(render_markdown(report).isascii())

        # A tail-truncated snapshot retains measured values but is pending, not blocked.
        truncated_log = complete_log.split("PROGRAM ENDED AT", 1)[0]
        truncated = parse_cp2k_report(truncated_log, deck)
        self.assertEqual(truncated.status, "INCOMPLETE")
        self.assertEqual(truncated.envelope.gating_status, "PENDING")
        self.assertEqual(truncated.physics_core.total_energy.state, MetricState.MEASURED)
        self.assertEqual(truncated.physics_core.dispersion_energy.state, MetricState.MEASURED)
        self.assertAlmostEqual(truncated.physics_core.total_energy.value, -123.4567890123)
        self.assertAlmostEqual(truncated.physics_core.dispersion_energy.value, -0.004321)
        self.assertNotIn("D3_DISPERSION_ENERGY_NOT_PRINTED", {item.code for item in truncated.alerts})

        with tempfile.TemporaryDirectory() as temp:
            artifacts = write_report_artifacts([report], temp)
            markdown = Path(artifacts["report_markdown"]).read_text(encoding="utf-8")
            self.assertTrue(markdown.isascii())
            self.assertNotIn("—", markdown)
            self.assertNotIn("–", markdown)

    def test_cp2k_parser_handles_one_megabyte_star_decorated_log_in_under_half_second(self):
        decoration_lines = ["*" * 80 for _ in range(20)]
        simulated_lines = [
            f"CP2K simulated output record {index:04d} " + ("x" * 500)
            for index in range(2000)
        ]
        log = "\n".join(decoration_lines + simulated_lines + ["PROGRAM ENDED AT 2026-12-10"])
        self.assertGreaterEqual(len(log.encode("ascii")), 1_000_000)

        started = time.perf_counter()
        report = parse_cp2k_report(log, "RUN_TYPE ENERGY")
        elapsed = time.perf_counter() - started

        self.assertTrue(report.completion_marker_seen)
        self.assertLess(elapsed, 0.5, f"1 MB CP2K parse took {elapsed:.3f}s")

    def test_cp2k_2025_2_geo_opt_log_regression_fixture(self):
        fixture_path = Path(__file__).parent / "fixtures" / "cp2k_2025_2_geo_opt.out"
        log = fixture_path.read_text(encoding="utf-8")
        deck = """RUN_TYPE GEO_OPT
&GLOBAL
  PROJECT cp2k_2025_2_geo_opt
&END GLOBAL
&DFT
  EPS_SCF 1.0E-6
  &VDW_POTENTIAL
    POTENTIAL_TYPE PAIR_POTENTIAL
    &PAIR_POTENTIAL
      TYPE DFTD3(BJ)
    &END PAIR_POTENTIAL
  &END VDW_POTENTIAL
&END DFT
&MOTION
  &GEO_OPT
    MAX_FORCE 4.5E-4
  &END GEO_OPT
&END MOTION
"""
        report = parse_cp2k_report(log, deck, envelope=ReportEnvelope(job_id="12597006", job_name="cp2k_2025_2_geo_opt"))
        self.assertEqual(report.status, "COMPLETED_CONVERGED")
        self.assertTrue(report.completion_marker_seen)
        self.assertTrue(report.converged)
        self.assertEqual(report.family_names, ["OPTIMIZATION"])
        self.assertFalse(any(isinstance(item, MolecularDynamicsSection) for item in report.sections))
        self.assertFalse(any(alert.code == "NUMERICAL_FAILURE" for alert in report.alerts))
        self.assertAlmostEqual(report.physics_core.measured_s2.value, 2.009277)
        self.assertAlmostEqual(report.physics_core.last_scf_residual.value, 7.9e-7)
        self.assertNotAlmostEqual(report.physics_core.last_scf_residual.value, 11.6)
        self.assertEqual(report.physics_core.engine_warning_count.value, 0)
        optimization = next(item for item in report.sections if isinstance(item, OptimizationSection))
        self.assertAlmostEqual(optimization.force_convergence_matrix[-1]["max_force"].value, 1.234e-4)
        self.assertAlmostEqual(optimization.rms_force.value, 5.678e-5)
        self.assertAlmostEqual(optimization.displacement_convergence_matrix[-2]["max_displacement"].value, 1.234e-3)
        self.assertAlmostEqual(optimization.displacement_convergence_matrix[-1]["rms_displacement"].value, 5.678e-4)
        markdown = render_markdown(report)
        self.assertIn("Completed optimization steps: 1", markdown)
        self.assertIn("Final max gradient", markdown)
        self.assertIn("Final RMS gradient", markdown)
        self.assertIn("Final max step size", markdown)
        self.assertIn("Final RMS step size", markdown)
        self.assertIn("Convergence target met: YES", markdown)
        self.assertNotIn("force_convergence_matrix", markdown)
        self.assertNotIn("rms_force_convergence_matrix", markdown)
        self.assertNotIn("displacement_convergence_matrix", markdown)
        with tempfile.TemporaryDirectory() as temp:
            artifacts = write_report_artifacts([report], temp)
            payload = json.loads(Path(artifacts["report_json"]).read_text(encoding="utf-8"))
            section_payload = next(item for item in payload["sections"] if item["family"] == "OPTIMIZATION")
            self.assertEqual(len(section_payload["force_convergence_matrix"]), 1)
            self.assertEqual(len(section_payload["rms_force_convergence_matrix"]), 1)
            self.assertEqual(len(section_payload["displacement_convergence_matrix"]), 2)
            self.assertNotIn("force_convergence_matrix", Path(artifacts["report_markdown"]).read_text(encoding="utf-8"))
        batch = render_batch_markdown([report])
        self.assertIn("| JobID | Job | Family | Status | Step | Energy (Ha) | Dispersion (Ha) | Max grad | RMS grad | Alerts | Gate |", batch)
        self.assertIn("| 12597006 | cp2k_2025_2_geo_opt |", batch)
        self.assertIn("| 19 |", batch)

    def test_numerical_failure_markers_use_complete_word_boundaries(self):
        safe = parse_cp2k_report(terminal_log("Ideal and single determinant S**2 : 2.000000 2.009277"), "RUN_TYPE ENERGY")
        self.assertNotIn("NUMERICAL_FAILURE", {alert.code for alert in safe.alerts})
        for marker in ("NaN", "Infinity"):
            failed = parse_cp2k_report(terminal_log(f"Numerical value: {marker}"), "RUN_TYPE ENERGY")
            self.assertIn("NUMERICAL_FAILURE", {alert.code for alert in failed.alerts})

    def test_real_cp2k_vibrational_frequency_and_unit_bearing_thermochemistry(self):
        log = terminal_log(
            "VIB|Frequency (cm^-1)   -412.50   125.00   238.00\n"
            "VIB| Zero point energy [Hartree]: 0.123456\n"
            "VIB| Thermal enthalpy correction [kJ/mol]: 12.50"
        )
        report = parse_cp2k_report(log, "RUN_TYPE VIBRATIONAL_ANALYSIS")
        section = next(item for item in report.sections if isinstance(item, VibrationalSection))
        self.assertEqual(section.imaginary_frequencies.value, [-412.5])
        self.assertEqual(section.minimum_real_frequency.value, 125.0)
        self.assertAlmostEqual(section.zpe.value, 0.123456)
        self.assertAlmostEqual(section.delta_h.value, 12.50)
        self.assertEqual(section.zpe.unit, "Hartree")
        self.assertEqual(section.delta_h.unit, "kJ/mol")

    def test_real_cp2k_metadyn_keywords_and_companion_logs(self):
        deck = """RUN_TYPE MD
&FREE_ENERGY
 &METADYN
  WW 0.002
  SCALE 0.30
  NT_HILLS 250
  DELTA_T 1200
 &END METADYN
&END FREE_ENERGY"""
        colvar = """# __SOURCE_NAME__=COLVAR
#! FIELDS time cv1
0.0 0.0
1.0 1.0
2.0 0.0
3.0 1.0
"""
        hills = """# __SOURCE_NAME__=HILLS
#! FIELDS time cv1 sigma_cv1 height biasf
0.0 0.0 0.1 0.002 10
1.0 1.0 0.1 0.002 10
2.0 0.5 0.1 0.002 10
"""
        report = parse_cp2k_report(terminal_log(), deck, metadyn_log_texts=[colvar, hills])
        section = next(item for item in report.sections if isinstance(item, EnhancedSamplingSection))
        self.assertAlmostEqual(section.hill_height.value, 0.002)
        self.assertAlmostEqual(section.hill_width.value, 0.30)
        self.assertEqual(section.configured_hill_count.value, 250)
        self.assertEqual(section.well_tempered_delta_t.value, 1200.0)
        self.assertEqual(section.hill_count.value, 3)
        self.assertEqual(section.cv_coverage_min.value, 0.0)
        self.assertEqual(section.cv_coverage_max.value, 1.0)
        self.assertEqual(section.recrossing_count.value, 2)

        from pipeline_contracts.cli import main
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "metadyn-COLVAR.metadynLog").write_text(colvar.split("\n", 1)[1], encoding="utf-8")
            (root / "metadyn-HILLS.metadynLog").write_text(hills.split("\n", 1)[1], encoding="utf-8")
            log_path, deck_path, output = root / "metadyn.out", root / "metadyn.inp", root / "rendered"
            log_path.write_text(terminal_log(), encoding="utf-8")
            deck_path.write_text(deck, encoding="utf-8")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(main(["render-report", "--input-file", str(log_path),
                                       "--input-deck", str(deck_path), "--output-dir", str(output)]), 0)
            payload = json.loads(Path(json.loads(stdout.getvalue())["report_json"]).read_text(encoding="utf-8"))
            rendered = next(item for item in payload["sections"] if item["family"] == "ENHANCED_SAMPLING")
            self.assertEqual(rendered["hill_count"]["value"], 3)
            self.assertEqual(rendered["recrossing_count"]["value"], 2)

    def test_batch_metadyn_companions_are_directory_scoped_but_single_job_can_use_external_path(self):
        from pipeline_contracts.cli import main

        deck_text = """RUN_TYPE MD
&FREE_ENERGY
 &METADYN
  WW 0.002
  SCALE 0.30
  NT_HILLS 50
 &END METADYN
&END FREE_ENERGY
"""
        colvar_text = """#! FIELDS time cv1
0.0 0.0
1.0 1.0
2.0 0.0
"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first_dir, second_dir = root / "job-a", root / "job-b"
            first_dir.mkdir()
            second_dir.mkdir()
            logs, decks = [], []
            for folder in (first_dir, second_dir):
                log_path = folder / "cp2k.out"
                deck_path = folder / "cp2k.inp"
                log_path.write_text(terminal_log(), encoding="utf-8")
                deck_path.write_text(deck_text, encoding="utf-8")
                logs.append(log_path)
                decks.append(deck_path)
            companion = first_dir / "cp2k-COLVAR.metadynLog"
            companion.write_text(colvar_text, encoding="utf-8")

            batch_argv = ["render-report"]
            for log_path in logs:
                batch_argv.extend(["--input-file", str(log_path)])
            for deck_path in decks:
                batch_argv.extend(["--input-deck", str(deck_path)])
            batch_argv.extend(["--metadyn-log", str(companion), "--output-dir", str(root / "batch")])
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(main(batch_argv), 0)
            batch_result = json.loads(stdout.getvalue())
            payload = json.loads(Path(batch_result["report_json"]).read_text(encoding="utf-8"))
            reports = payload["reports"]
            first_section = next(item for item in reports[0]["sections"] if item["family"] == "ENHANCED_SAMPLING")
            second_section = next(item for item in reports[1]["sections"] if item["family"] == "ENHANCED_SAMPLING")
            self.assertEqual(first_section["recrossing_count"]["state"], "MEASURED")
            self.assertEqual(first_section["recrossing_count"]["value"], 1)
            self.assertEqual(second_section["recrossing_count"]["state"], "NOT_PRINTED")
            self.assertFalse(any(
                item.get("role") == "metadynamics_companion"
                for item in reports[1]["envelope"]["input_artifacts"]
            ))

            outside = root / "external" / "cp2k-HILLS.metadynLog"
            outside.parent.mkdir()
            outside.write_text("#! FIELDS time cv1 height\\n0.0 0.0 0.002\\n", encoding="utf-8")
            invalid_batch_argv = batch_argv[:-2] + ["--metadyn-log", str(outside)] + batch_argv[-2:]
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(ValueError, "Batch --metadyn-log files must be in the matching job log directory"):
                    main(invalid_batch_argv)

            # The exact same external path remains legal for an explicitly single-job inspection.
            single_stdout = io.StringIO()
            with contextlib.redirect_stdout(single_stdout):
                self.assertEqual(main([
                    "render-report", "--input-file", str(logs[1]), "--input-deck", str(decks[1]),
                    "--metadyn-log", str(companion), "--output-dir", str(root / "single"),
                ]), 0)
            single_payload = json.loads(Path(json.loads(single_stdout.getvalue())["report_json"]).read_text(encoding="utf-8"))
            single_section = next(item for item in single_payload["sections"] if item["family"] == "ENHANCED_SAMPLING")
            self.assertEqual(single_section["recrossing_count"]["state"], "MEASURED")
            self.assertEqual(single_section["recrossing_count"]["value"], 1)

    def test_cli_batch_binds_three_job_ids_and_input_decks_positionally(self):
        from pipeline_contracts.cli import main

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            logs, decks = [], []
            for index, task in enumerate(("ENERGY", "GEO_OPT", "VIBRATIONAL_ANALYSIS"), 1):
                log = root / f"job{index}.out"
                deck = root / f"job{index}.inp"
                log.write_text(terminal_log(), encoding="utf-8")
                deck.write_text(f"RUN_TYPE {task}\n# deck-{index}\n", encoding="utf-8")
                logs.append(log)
                decks.append(deck)
            output = root / "batch"
            argv = ["render-report"]
            for log in logs:
                argv.extend(["--input-file", str(log)])
            for deck in decks:
                argv.extend(["--input-deck", str(deck)])
            for job_id in ("JOB-A", "JOB-B", "JOB-C"):
                argv.extend(["--job-id", job_id])
            argv.extend(["--output-dir", str(output)])
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(main(argv), 0)
            payload = json.loads(Path(json.loads(stdout.getvalue())["report_json"]).read_text(encoding="utf-8"))
            reports = payload["reports"]
            self.assertEqual([item["envelope"]["job_id"] for item in reports], ["JOB-A", "JOB-B", "JOB-C"])
            self.assertEqual([item["source_input_path"] for item in reports], [str(item.resolve()) for item in decks])
            self.assertEqual([item["sections"][0]["task_types"][0] for item in reports], ["ENERGY", "GEO_OPT", "VIBRATIONAL_ANALYSIS"])

    def test_existing_subtask_brief_can_be_projected_into_universal_report(self):
        report = CalculationReport()
        brief = {
            "task_id": "task-1",
            "qc_verdict": "COMPLETED_NOT_CONVERGED",
            "program_normal_termination": True,
            "scf_converged": False,
            "metrics": {"total_energy": -3.25, "max_force": 0.4},
            "warnings": ["existing Data_analysis summary omitted a vibration field"],
        }
        result = attach_subtask_postprocess_brief(report, brief)
        self.assertEqual(result.physics_core.total_energy.value, -3.25)
        self.assertEqual(result.physics_core.geometry_health["max_force"].value, 0.4)
        self.assertFalse(result.converged)
        self.assertEqual(result.envelope.gating_status, "COMPLETED_NOT_CONVERGED")


if __name__ == "__main__":
    unittest.main()
