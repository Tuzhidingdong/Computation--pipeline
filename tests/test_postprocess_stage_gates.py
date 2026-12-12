from __future__ import annotations

from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline_contracts.postprocess import PostprocessRequest, PostprocessRequestError, run_postprocess


def _handlers(calls):
    return {
        name: (lambda *, context, requested_operations, request, engine_name, stage=name: (
            calls.append((stage, tuple(requested_operations))) or {"status": "COMPLETED"}
        ))
        for name in ("collect", "qc", "analyze", "plot", "report")
    }


def test_collect_only_never_calls_qc_analysis_plot_or_report():
    calls = []
    result = run_postprocess(
        PostprocessRequest(stages=("collect",)),
        engine_name="cp2k",
        handlers=_handlers(calls),
    )

    assert result.status == "COMPLETED"
    assert result.selected_stages == ("collect",)
    assert calls == [("collect", ())]


def test_qc_only_never_calls_plot_or_report():
    calls = []
    result = run_postprocess(
        PostprocessRequest(stages=("qc",)),
        engine_name="cp2k",
        handlers=_handlers(calls),
    )

    assert result.status == "COMPLETED"
    assert result.selected_stages == ("qc",)
    assert calls == [("qc", ())]


def test_analyze_and_plot_without_explicit_operation_lists_are_skipped():
    calls = []
    result = run_postprocess(
        PostprocessRequest(stages=("analyze", "plot")),
        engine_name="cp2k",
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
        engine_name="cp2k",
        handlers=_handlers(calls),
    )

    assert result.selected_stages == ("plot",)
    assert calls == [("plot", ("pdos",))]


def test_report_stage_is_not_implicitly_appended_to_other_stages():
    calls = []
    result = run_postprocess(
        PostprocessRequest(stages=("collect", "plot"), requested_plots=("pdos",)),
        engine_name="cp2k",
        handlers=_handlers(calls),
    )

    assert result.selected_stages == ("collect", "plot")
    assert calls == [("collect", ()), ("plot", ("pdos",))]
    assert all(name != "report" for name, _ in calls)


def test_run_postprocess_fails_closed_without_or_with_unknown_engine():
    with pytest.raises(PostprocessRequestError, match="engine_name is required"):
        run_postprocess(PostprocessRequest(stages=("collect",)), handlers=_handlers([]))
    with pytest.raises(PostprocessRequestError, match="unsupported engine_name"):
        run_postprocess(
            PostprocessRequest(stages=("collect",)),
            engine_name="vasp",
            handlers=_handlers([]),
        )
    with pytest.raises(PostprocessRequestError, match="engine-scoped handlers are required"):
        run_postprocess(
            PostprocessRequest(stages=("collect",)),
            engine_name="orca",
            handlers=_handlers([]),
        )


@pytest.mark.parametrize("engine", ["cp2k", "orca", "lammps"])
def test_run_postprocess_selects_engine_scoped_handlers_for_all_five_stages(engine):
    calls = []
    stages = ("collect", "qc", "analyze", "plot", "report")
    handler_map = {
        engine_name: {
            stage: (
                lambda *, context, requested_operations, request, engine_name, stage=stage: (
                    calls.append((engine_name, stage)) or {"status": "COMPLETED"}
                )
            )
            for stage in stages
        }
        for engine_name in ("cp2k", "orca", "lammps")
    }
    result = run_postprocess(
        PostprocessRequest(
            stages=stages,
            requested_analyses=("engine-analysis",),
            requested_plots=("engine-plot",),
        ),
        engine_name=engine,
        handlers=handler_map,
    )
    assert result.engine_name == engine
    assert calls == [(engine, stage) for stage in stages]
