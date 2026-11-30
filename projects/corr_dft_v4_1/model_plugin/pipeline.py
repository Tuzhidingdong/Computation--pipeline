"""v4.1 model-generation, validation, review and approval orchestration."""
from __future__ import annotations
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
import json

from .spec import ModelSpec
from .builder import build_candidates
from .stk_builder import STKAssemblySpec, build_stk_candidates
from .validation import validate_candidate
from .artifacts import register_candidate_package
from .review import build_review_package
from .approval import create_approval_record


def generate_validate_review(
    model_specs: Sequence[Mapping[str, Any]], output_dir: str | Path, *,
    lifecycle, project_run_id: str, data_analysis_api,
    format_ids: Mapping[str, str], parent_artifact_ids: list[str],
    pseudopotential_valence_by_model: Mapping[str, Mapping[str, int]],
    structure_writer=None, validator: Callable = validate_candidate,
    preview_renderer=None, data_analysis_project_root: str | Path | None = None,
) -> dict:
    """Run project candidates through generate -> validate -> review -> approval gate.

    The legacy coordinate-transform backend remains unchanged. A recipe which explicitly
    selects builder_backend="stk" is parsed by STKAssemblySpec and dispatched to
    the separate real-STK provider. Synthetic-only recipes are prohibited from entering
    the project registration/review route.
    """
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    lifecycle.transition(project_run_id, "MODEL_GENERATE", "RUNNING")
    generated = []
    try:
        global_candidate_ids = set()
        for raw_spec in model_specs:
            backend = raw_spec.get("builder_backend") if isinstance(raw_spec, Mapping) else None
            if backend == "stk":
                spec = STKAssemblySpec.from_mapping(raw_spec)
                if spec.synthetic_test_only:
                    raise ValueError(
                        f"{spec.model_id}: SYNTHETIC_TEST_ONLY recipes may call build_stk_candidates "
                        "for isolated API acceptance but cannot enter Project Artifact registration or review"
                    )
                candidates = build_stk_candidates(spec, root / spec.model_id)
            elif backend in (None, "coordinate_transform", "legacy"):
                spec = ModelSpec.from_mapping(raw_spec)
                candidates = build_candidates(
                    spec, root / spec.model_id, writer=structure_writer,
                )
            else:
                raise ValueError(
                    f"unsupported builder_backend={backend!r}; refusing silent fallback to coordinate-transform Builder"
                )
            for candidate in candidates:
                if candidate.candidate_id in global_candidate_ids:
                    raise ValueError(f"candidate_id must be globally unique across all v4.1 model specs: {candidate.candidate_id}")
                global_candidate_ids.add(candidate.candidate_id)
                generated.append((spec, candidate))
        lifecycle.transition(project_run_id, "MODEL_GENERATE", "COMPLETED",
                             outputs={"candidate_ids": [c.candidate_id for _, c in generated]})
    except Exception as exc:
        lifecycle.transition(project_run_id, "MODEL_GENERATE", "FAILED", error=str(exc))
        raise

    lifecycle.transition(project_run_id, "MODEL_VALIDATE", "RUNNING")
    review_entries = []
    registrations = {}
    try:
        for spec, candidate in generated:
            valence = pseudopotential_valence_by_model.get(spec.model_id)
            if not valence:
                raise ValueError(f"{spec.model_id}: explicit CP2K pseudopotential valence map is required")
            report = validator(candidate.structure_path, candidate.topology_path, spec.expected,
                               pseudopotential_valence=valence)
            if report.get("status") != "PASS":
                lifecycle.transition(project_run_id, "MODEL_VALIDATE", "BLOCKED",
                                     outputs={"candidate_id": candidate.candidate_id,
                                              "validation_report": dict(report)},
                                     error="candidate validation failed")
                return {"status": "BLOCKED", "candidate_results": review_entries}
            package = register_candidate_package(
                candidate, report, project_root=root, artifact_project_root=data_analysis_project_root or root,
                data_analysis_api=data_analysis_api, format_ids=format_ids,
                parent_artifact_ids=parent_artifact_ids, project_run_id=project_run_id,
            )
            registrations[candidate.candidate_id] = package
            if isinstance(spec, STKAssemblySpec):
                topology = json.loads(candidate.topology_path.read_text(encoding="utf-8"))
                coordination = [dict(edge) for edge in topology.get("coordination_edges", [])]
            else:
                coordination = [dict(bond) for bond in spec.bonds if bond.get("kind") == "coordination"]
            review_entries.append({
                "candidate_id": candidate.candidate_id,
                "validation_report": dict(report),
                "artifact": package["structure_artifact"],
                "coordination": coordination, "differences": [],
                "structure_path": str(candidate.structure_path),
                "topology_path": str(candidate.topology_path),
                "metadata_path": str(candidate.metadata_path),
            })
        lifecycle.transition(project_run_id, "MODEL_VALIDATE", "COMPLETED",
                             outputs={"registered_candidate_ids": list(registrations)})
    except Exception as exc:
        lifecycle.transition(project_run_id, "MODEL_VALIDATE", "FAILED", error=str(exc))
        raise

    lifecycle.transition(project_run_id, "MODEL_REVIEW", "RUNNING")
    review_path = build_review_package(review_entries, root / "review",
                                       preview_renderer=preview_renderer)
    review_package = json.loads(review_path.read_text(encoding="utf-8"))
    if review_package["review_status"] != "AWAITING_USER_REVIEW":
        lifecycle.transition(project_run_id, "MODEL_REVIEW", "BLOCKED",
                             outputs={"review_package": str(review_path),
                                      "review_status": review_package["review_status"]},
                             error="3D preview missing for one or more candidates")
        return {"status": "BLOCKED", "review_package": str(review_path),
                "candidate_results": review_entries, "registrations": registrations}
    lifecycle.transition(project_run_id, "MODEL_REVIEW", "COMPLETED",
                         outputs={"review_package": str(review_path),
                                  "candidate_count": len(review_entries)})
    lifecycle.transition(project_run_id, "MODEL_APPROVAL", "AWAITING_APPROVAL",
                         outputs={"candidate_ids": list(registrations)})
    return {"status": "AWAITING_APPROVAL", "review_package": str(review_path),
            "candidate_results": review_entries, "registrations": registrations}


def approve_candidate(
    pipeline_result: Mapping[str, Any], candidate_id: str, *, approver: str,
    approval_record_path: str | Path, lifecycle, project_run_id: str,
    approved: bool,
) -> dict:
    if pipeline_result.get("status") != "AWAITING_APPROVAL":
        raise ValueError("candidate review package is not ready for user approval")
    candidate = next((item for item in pipeline_result["candidate_results"]
                      if item["candidate_id"] == candidate_id), None)
    if candidate is None:
        raise KeyError(f"unknown candidate_id: {candidate_id}")
    artifact_ref = pipeline_result["registrations"][candidate_id]["structure_artifact"]
    record = create_approval_record(
        approval_record_path, approver=approver, candidate_id=candidate_id,
        artifact_ref=artifact_ref, structure_path=candidate["structure_path"],
        validation_report=candidate["validation_report"], approved=approved,
    )
    lifecycle.freeze_approval(project_run_id, record)
    return record
