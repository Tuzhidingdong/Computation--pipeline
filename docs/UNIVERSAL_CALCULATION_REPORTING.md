# Universal Calculation Reporting Framework

Version: 1.0.0

## Contract

The framework separates engine-independent report contracts/renderers from registered engine adapters. The v1.0.0 model is implemented with standard-library dataclasses; report_json_schema() and export_json_schema(path) export Draft 2020-12 JSON Schema without requiring Pydantic at runtime.

- ReportEnvelope: trigger, job/scheduler identity, Pipeline commit, input and continuation SHA-256 lineage, watchdog state, correction budget, gate and next action.
- PhysicsCoreSection: common electronic/physical and geometry quality fields.
- Eight composable family sections: single point, optimization, transition state, vibration/thermochemistry, MD, enhanced sampling, spectroscopy/response, and multi-replica/batch.
- MetricValue: exactly one of MEASURED, NOT_PRINTED, NOT_APPLICABLE, or PENDING_INCOMPLETE. Non-measured states must have JSON value=null. They must never be converted to zero, an empty string, or a guessed value.
- ReportAlert: stable machine-readable code, severity, priority and optional source line.

A composite run can contain multiple family sections; the parser does not force a single task category. converged remains false until a terminal marker exists and the engine-specific convergence criteria are observed. A completed process is not automatically a scientifically converged calculation.

## CP2K adapter coverage

The CP2K adapter detects ENERGY/ENERGY_FORCE, GEO_OPT/CELL_OPT, BAND/NEB, Dimer/TS, IRC, VIBRATIONAL_ANALYSIS, MD and METADYN. Real CP2K 2025 output forms are covered for the self-consistent (second) S**2 value, integrated absolute spin density, the terminal warning-count summary, GEO_OPT max/RMS step sizes and RMS gradient, VIB| frequency rows and unit-bearing thermochemistry. Native METADYN WW/SCALE/NT_HILLS/DELTA_T declarations are extracted separately from deposited-hill counts.

The existing cp2k_runtime_watchdog.inspect_cp2k_runtime_health() remains the source for runtime pathology status and charge/SCF diagnostics. The report adapter records its findings rather than implementing a second watchdog. reporting_integrations.attach_job_analysis_response() validates the existing job_analysis.validate_job_analysis_response() receipt before mapping Job/Artifact lineage. attach_subtask_postprocess_brief() projects the existing SubtaskPostprocessBrief without replacing its Artifact read-back/QC authority.

SpectroscopyResponseSection and MultiReplicaBatchSection are complete extensible contracts with basic completion extraction hooks. VASP/LAMMPS/ORCA/MLMD support is added by registering another parser; no engine-specific fields belong in the common envelope or Physics Core.

## CLI

Generate one job report:

    python -m pipeline_contracts.cli render-report --input-file run.out --input-deck run.inp --engine CP2K --trigger-mode TERMINAL_SUMMARY --output-dir reports/run

Generate a horizontal multi-job inspection table:

    python -m pipeline_contracts.cli render-report --input-file job-a.out --input-deck job-a.inp --job-id 12345 --input-file job-b.out --input-deck job-b.inp --job-id 12346 --engine CP2K --trigger-mode MONITORING_SNAPSHOT --output-dir reports/batch

Export the JSON Schema:

    python -m pipeline_contracts.cli export-report-schema --output schemas/universal_calculation_report.schema.json

In batch mode, repeat --input-deck and --job-id in the same order as --input-file (or provide each once to share it across all jobs); each report then retains its own deck hash and scheduler identity. The CLI auto-discovers sibling *-COLVAR.metadynLog and *-HILLS.metadynLog files; use repeatable --metadyn-log to supply companion files explicitly. Use --metadata-json for a JSON object containing trusted job identity and scheduler metadata. --scheduler-json may supply the scheduler object directly. --pipeline-commit-sha and --parent-continuation-sha256 pin provenance. If the input deck is supplied, the CLI hashes it; every log is hashed independently and appears in the report's input artifact inventory. report.json and report.md are written together; the CLI returns absolute paths and SHA-256 receipts.

Trigger mode controls view selection:

- MONITORING_SNAPSHOT: compact core values, family names and active alerts.
- MANUAL_INSPECTION: complete physics core and family details.
- TERMINAL_SUMMARY: complete final report and provenance.
- INCIDENT_GATE_REPORT: incident-facing gate/action, relevant measurements and alerts.

No report command submits, cancels, resumes or modifies a calculation.

## Reproducible rendered examples

The following are synthetic CP2K stdout/deck pairs committed as parser fixtures. They exercise real parser and renderer code, but are not represented as results from a physical calculation or a live HPC job. Run the commands below to create the actual report.json and report.md locally.

### GEO_OPT

    python -m pipeline_contracts.cli render-report --input-file examples/reporting/geo_opt.out --input-deck examples/reporting/geo_opt.inp --trigger-mode TERMINAL_SUMMARY --output-dir reports/geo-opt

Representative rendered fields:

    Status: COMPLETED_CONVERGED
    OPTIMIZATION task types: GEO_OPT
    force_convergence_matrix: step 2, max_force = 0.00002 hartree/bohr
    displacement_convergence_matrix: step 2, max_displacement = 0.00010 bohr
    EPS_SCF: 1.0e-6
    converged: true

The completion result requires all three pieces of evidence: final program marker, SCF convergence and an explicit optimizer-completion marker.

### VIBRATIONAL_ANALYSIS

    python -m pipeline_contracts.cli render-report --input-file examples/reporting/vibrational.out --input-deck examples/reporting/vibrational.inp --trigger-mode TERMINAL_SUMMARY --output-dir reports/vibrational

Representative rendered fields:

    VIBRATIONAL_ANALYSIS:
      imaginary_frequency_count = 1
      imaginary_frequencies = [-412.5] cm^-1
      minimum_real_frequency = 125.0 cm^-1
      ZPE = 0.123 hartree
      delta_H = 0.014 hartree
      T_delta_S = 0.006 hartree
      G_corr = 0.131 hartree

These values are fixture data for extraction/regression only, not a thermochemical recommendation.

### MD + METADYN

    python -m pipeline_contracts.cli render-report --input-file examples/reporting/md_metadyn.out --input-deck examples/reporting/md_metadyn.inp --trigger-mode INCIDENT_GATE_REPORT --output-dir reports/md-metadyn

Representative rendered fields:

    MOLECULAR_DYNAMICS:
      ensemble = NVT
      timestep = 0.5
      simulated_duration = 5.0 time
      mean_temperature = 305 K
    ENHANCED_SAMPLING:
      hill_count = 2
      CV_coverage = [0.0, 1.0]
      recrossing_count = 0
    Alert: METADYN_ZERO_RECROSSING (HIGH)
    Gate: incident review; do not claim reversible sampling

The combined input mounts both sections in one report. A zero-recrossing warning is emitted even though the program terminates normally.

## Agent protocol

Every monitoring snapshot, manual inspection, terminal recovery and incident-gate report must call the official renderer with the matching trigger mode. Agents must not freehand tables or omit empty fields. The report's four-state values, gate state and alert codes are the shared machine-readable interface; prose may interpret them but must not replace or override them.


### Dispersion consistency check

The CP2K adapter checks both directions when an input deck is supplied: a declared dispersion method without a measured dispersion-energy line raises D3_DISPERSION_ENERGY_NOT_PRINTED; a measured dispersion contribution without a matching declaration raises D3_DISPERSION_DECLARATION_MISSING. Both are high-priority alerts. Without the source input deck, declaration consistency remains unassessed rather than being guessed.
