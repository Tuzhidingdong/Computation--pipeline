from __future__ import annotations

from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from pipeline_contracts.postprocess import PostprocessRequest, run_postprocess


def _handlers(calls):
    return {
        name: (lambda *, context, requested_operations, request, stage=name: (
            calls.append((stage, tuple(requested_operations))) or {"status": "COMPLETED"}
        ))
        for name in ("collect", "qc", "analyze", "plot", "report")
    }


def test_collect_only_never_calls_qc_analysis_plot_or_report():
    calls = []
    result = run_postprocess(
        PostprocessRequest(stages=("collect",)),
        handlers=_handlers(calls),
    )

    assert result.status == "COMPLETED"
    assert result.selected_stages == ("collect",)
    assert calls == [("collect", ())]


def test_qc_only_never_calls_plot_or_report():
    calls = []
    result = run_postprocess(
        PostprocessRequest(stages=("qc",)),
        handlers=_handlers(calls),
    )

    assert result.status == "COMPLETED"
    assert result.selected_stages == ("qc",)
    assert calls == [("qc", ())]


def test_analyze_and_plot_without_explicit_operation_lists_are_skipped():
    calls = []
    result = run_postprocess(
        PostprocessRequest(stages=("analyze", "plot")),
        handlers=_handlers(calls),
    )

    assert calls == []
    assert [item["status"] for item in result.stages] == [
        "SKIPPED_NO_EXPLICIT_ANALYSES",
        "SKIPPED_NO_EXPLICIT_PLOTS",
    ]


def test_plot_stage_receives_only_explicit_pdos_request():
    calls = []
    result = run_postprocess(
        PostprocessRequest(stages=("plot",), requested_plots=("pdos",)),
        handlers=_handlers(calls),
    )

    assert result.selected_stages == ("plot",)
    assert calls == [("plot", ("pdos",))]


def test_report_stage_is_not_implicitly_appended_to_other_stages():
    calls = []
    result = run_postprocess(
        PostprocessRequest(stages=("collect", "plot"), requested_plots=("pdos",)),
        handlers=_handlers(calls),
    )

    assert result.selected_stages == ("collect", "plot")
    assert calls == [("collect", ()), ("plot", ("pdos",))]
    assert all(name != "report" for name, _ in calls)
