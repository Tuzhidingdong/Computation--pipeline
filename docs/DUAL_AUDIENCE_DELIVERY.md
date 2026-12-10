# Dual-audience delivery packages

The dual-audience delivery layer packages the existing verified Final Project
Report into two independent directories. It does not replace the report
contract, scientific parser, Data_analysis registry, or visualization renderer.

## Build both packages

    from pipeline_contracts.dual_audience_delivery import build_dual_audience_delivery

    result = build_dual_audience_delivery(
        request,
        data_analysis_api=data_analysis_api,
        project_root=project_root,
        delivery_root=delivery_root,
        visualization_executor=renderer,
    )

The output root contains:

- `owner_audit_bundle/`: internal conclusions, the complete existing report
  workbook, an Owner workbook with task/QC/JobID and artifact provenance,
  manifests, warnings, and copied verified visualizations.
- `journal_submission_package/`: clean academic methods, a three-sheet SI
  workbook, a multi-frame optimized-coordinate XYZ file, and publication
  figures under `figures_for_manuscript/`.

The existing final-report gate still applies. The wrapper does not mark an
incomplete task set as complete, bypass artifact verification, or invent
missing science. Unreported method settings are included only in Owner-side
warnings. The journal package is scanned for operational metadata and local
filesystem paths before the call returns.

## Collect task records from multiple execution locations

The collector is read-only and accepts JSON task-result manifests or folders
containing those manifests. The project-level frozen plan and completed
analysis receipt must be supplied in `request_template`; the collector only
adds task records that it can actually read.

    from pipeline_contracts.dual_audience_delivery import (
        collect_subtask_results_from_dirs,
        build_dual_audience_delivery,
    )

    request = collect_subtask_results_from_dirs(
        [
            ("session-a", "/path/to/session-a"),
            ("session-b", "/path/to/session-b/result.json"),
        ],
        request_template=project_request_template,
    )

    result = build_dual_audience_delivery(
        request,
        data_analysis_api=data_analysis_api,
        project_root=project_root,
        delivery_root=delivery_root,
    )

A task contributes scientific values only when its completion/QC state and
Artifact links satisfy the existing report trust rules. Optimized coordinate
frames additionally require an explicit convergence indication and complete
system/formula/charge/multiplicity/energy metadata. Missing values remain empty;
no parser output or coordinates are synthesized by the collector.
