"""Stage-gated project post-processing.

The orchestrator is intentionally policy-free about scientific operations: it
only dispatches stages explicitly selected by the caller.  Handlers own the
actual collection, QC, analysis, plotting and report contracts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

POSTPROCESS_STAGES = ("collect", "qc", "analyze", "plot", "report")
DEFAULT_POSTPROCESS_STAGES = ("collect", "qc")


class PostprocessRequestError(ValueError):
    """Invalid stage selection or a missing explicit operation request."""


@dataclass(frozen=True)
class PostprocessRequest:
    stages: tuple[str, ...] | None = None
    requested_analyses: tuple[str, ...] = ()
    requested_plots: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.stages is not None:
            invalid = [item for item in self.stages if item not in POSTPROCESS_STAGES]
            if invalid:
                raise PostprocessRequestError(
                    "unsupported postprocess stage(s): " + ", ".join(map(str, invalid))
                )
            if len(set(self.stages)) != len(self.stages):
                raise PostprocessRequestError("postprocess stages must be unique")
        for label, values in (
            ("requested_analyses", self.requested_analyses),
            ("requested_plots", self.requested_plots),
        ):
            if any(not isinstance(item, str) or not item.strip() for item in values):
                raise PostprocessRequestError(f"{label} entries must be non-empty strings")
            if len(set(values)) != len(values):
                raise PostprocessRequestError(f"{label} entries must be unique")

    @property
    def selected_stages(self) -> tuple[str, ...]:
        selected = DEFAULT_POSTPROCESS_STAGES if self.stages is None else self.stages
        # Keep a deterministic dependency-safe order even when CLI flags are
        # supplied in a different order.
        return tuple(stage for stage in POSTPROCESS_STAGES if stage in selected)


@dataclass(frozen=True)
class PostprocessResult:
    status: str
    stages: tuple[Mapping[str, Any], ...] = ()
    selected_stages: tuple[str, ...] = ()
    requested_analyses: tuple[str, ...] = ()
    requested_plots: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_id": "pipeline-stage-gated-postprocess",
            "contract_version": "1.0.0",
            "status": self.status,
            "selected_stages": list(self.selected_stages),
            "requested_analyses": list(self.requested_analyses),
            "requested_plots": list(self.requested_plots),
            "stages": [dict(item) for item in self.stages],
            "warnings": list(self.warnings),
        }


def run_postprocess(
    request: PostprocessRequest | None = None,
    *,
    handlers: Mapping[str, Callable[..., Mapping[str, Any]]],
    context: Mapping[str, Any] | None = None,
) -> PostprocessResult:
    """Run only selected stages and only explicitly named analysis/plot items.

    A caller may provide all stage handlers, but an unselected handler is never
    looked up or invoked.  Empty analyze/plot request lists are represented as
    skipped stages instead of being interpreted as "run everything".
    """
    selected = request or PostprocessRequest()
    payload = dict(context or {})
    records: list[dict[str, Any]] = []
    warnings: list[str] = []
    for stage in selected.selected_stages:
        operations: tuple[str, ...] = ()
        if stage == "analyze":
            operations = selected.requested_analyses
            if not operations:
                records.append({"stage": stage, "status": "SKIPPED_NO_EXPLICIT_ANALYSES"})
                continue
        elif stage == "plot":
            operations = selected.requested_plots
            if not operations:
                records.append({"stage": stage, "status": "SKIPPED_NO_EXPLICIT_PLOTS"})
                continue
        handler = handlers.get(stage)
        if not callable(handler):
            records.append({
                "stage": stage,
                "status": "BLOCKED_HANDLER_UNAVAILABLE",
                "reason": f"no handler is configured for selected stage {stage}",
            })
            warnings.append(f"{stage}: handler unavailable")
            continue
        result = handler(
            context=payload,
            requested_operations=operations,
            request=selected,
        )
        if not isinstance(result, Mapping):
            raise PostprocessRequestError(f"{stage} handler must return a mapping")
        stage_result = dict(result)
        status = str(stage_result.get("status") or "COMPLETED").upper()
        records.append({"stage": stage, **stage_result, "status": status})
        warnings.extend(str(item) for item in stage_result.get("warnings") or ())
        if status.startswith("BLOCKED") or status.endswith("_FAILED"):
            # Do not run dependent later stages after a failed prerequisite.
            break
    statuses = [str(item.get("status") or "").upper() for item in records]
    if any(status.startswith("BLOCKED") or status.endswith("_FAILED") for status in statuses):
        status = "BLOCKED"
    elif any(status.startswith("WARNING") or status == "COMPLETED_WITH_WARNINGS" for status in statuses):
        status = "COMPLETED_WITH_WARNINGS"
    else:
        status = "COMPLETED"
    return PostprocessResult(
        status=status,
        stages=tuple(records),
        selected_stages=selected.selected_stages,
        requested_analyses=selected.requested_analyses,
        requested_plots=selected.requested_plots,
        warnings=tuple(warnings),
    )


__all__ = [
    "DEFAULT_POSTPROCESS_STAGES",
    "POSTPROCESS_STAGES",
    "PostprocessRequest",
    "PostprocessRequestError",
    "PostprocessResult",
    "run_postprocess",
]
