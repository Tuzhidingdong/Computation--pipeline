"""CORR DFT v4.1 implementation of the neutral ProjectAdapter contract."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence


class CorrDftV41ProjectAdapter:
    adapter_id = "corr_dft_v4_1"
    version = "4.1.0"
    api_version = "1.0.0"
    capabilities = {
        "document_compiler": "1.0.0",
        "owner_intake_compiler": "1.0.0",
        "manifest_resolution_confirmation": "1.0.0",
        "resolved_profile_validation": "1.0.0",
        "model_spec_validation": "1.0.0",
        "model_generation_review": "1.0.0",
        "review_package_builder": "1.0.0",
        "approval_record_creation": "1.0.0",
        "legacy_candidate_approval": "1.0.0",
        "approval_record_integrity": "1.0.0",
        "approved_structure_verification": "1.0.0",
    }

    def compile_document(self, source_path: str | Path, *, plan_version: str | None = None):
        from .plan_compiler import compile_v41_docx
        return compile_v41_docx(source_path, plan_version=plan_version)

    def compile_owner_intake(self, source_path: str | Path, *, plan_version: str | None = None):
        from .intake_compiler import compile_v41_intake
        return compile_v41_intake(source_path, plan_version=plan_version)

    def confirm_manifest_resolutions(self, *args, **kwargs):
        from .plan_rules import confirm_v41_resolutions
        return confirm_v41_resolutions(*args, **kwargs)

    def validate_project_profile(
        self, profile: Mapping[str, Any], *, project_id: str,
    ) -> dict:
        """Authorize only the exact canonical Profile registered for this project."""
        from .plan_rules import load_v41_profile

        if project_id != self.adapter_id:
            return {"valid": False, "errors": ["Project Profile project_id is not owned by this adapter"]}
        if not isinstance(profile, Mapping) or dict(profile) != load_v41_profile():
            return {
                "valid": False,
                "errors": ["Project Profile content differs from the canonical registered v4.1 Profile"],
            }
        return {"valid": True}

    def validate_resolved_profile(
        self, parent: Mapping[str, Any], resolved: Mapping[str, Any], profile: Mapping[str, Any],
    ) -> dict:
        """Verify the v4.1 profile overlay and exact, explicitly recorded WP1 resolutions."""
        from .plan_rules import confirm_v41_resolutions, load_v41_profile

        canonical_profile = load_v41_profile()
        if dict(profile) != canonical_profile:
            raise ValueError("Project Profile content/version differs from the registered v4.1 project Profile")
        overlay = resolved.get("profile_overlay") or {}
        adapter_ref = profile.get("project_adapter") or {}
        if overlay.get("source_kind") != "profile":
            raise ValueError("resolved Manifest is missing its profile overlay provenance")
        if overlay.get("profile_source") != "projects/corr_dft_v4_1/project_profile.json":
            raise ValueError("resolved Manifest profile_source is not the registered v4.1 project Profile")
        if overlay.get("profile_version") != profile.get("schema_version"):
            raise ValueError("resolved Manifest profile_version differs from supplied Project Profile")
        if overlay.get("values") != dict(profile):
            raise ValueError("resolved Manifest profile_overlay.values differ from supplied Project Profile")
        if resolved.get("project", {}).get("profile_version") != profile.get("schema_version"):
            raise ValueError("resolved Manifest project.profile_version differs from supplied Project Profile")
        if adapter_ref.get("id") != self.adapter_id or adapter_ref.get("version") != self.version:
            raise ValueError("Project Profile does not declare this exact ProjectAdapter ID/version")
        if adapter_ref.get("api_version") != self.api_version:
            raise ValueError("Project Profile ProjectAdapter API version is incompatible")

        required_parent_blockers = {
            "WP1_ORIENTATION_SCOPE_UNRESOLVED",
            "WP1_FRAGMENT_SPIN_COUNT_MISMATCH",
        }
        parent_blockers = {
            str(item.get("code")) for item in parent.get("diagnostics", [])
            if isinstance(item, Mapping)
        }
        if not required_parent_blockers.issubset(parent_blockers):
            raise ValueError("parent Manifest is not the unresolved WP1 parent required for this resolution")
        resolutions = resolved.get("confirmed_resolutions") or {}
        if resolutions.get("wp1_orientation_scope") != "per_catalyst":
            raise ValueError("resolved Manifest does not retain the approved orientation_scope=per_catalyst")
        if resolutions.get("wp1_fragment_spin_count_resolution") != "retain_all_six":
            raise ValueError("resolved Manifest does not retain the approved fragment_spin_resolution=retain_all_six")

        spins = profile.get("tasks", {}).get("WP1", {}).get("isolated_fragment_spin_candidates", {})
        expected_candidates = [
            f"{fragment}:M{int(multiplicity)}"
            for fragment, values in spins.items()
            for multiplicity in values
        ]
        selected_candidates = resolutions.get("wp1_selected_fragment_spin_candidates")
        if (
            len(expected_candidates) != 6
            or len(set(expected_candidates)) != 6
            or selected_candidates != expected_candidates
            or len(selected_candidates or []) != 6
            or len(set(selected_candidates or [])) != 6
        ):
            raise ValueError(
                "resolved Manifest must preserve all six unique Profile fragment-spin candidates in Profile order"
            )

        parent_decisions = list(parent.get("project_decision_records") or [])
        resolved_decisions = list(resolved.get("project_decision_records") or [])
        matching_records = [
            item for item in resolved_decisions
            if isinstance(item, Mapping) and item.get("resolutions") == resolutions
        ]
        if len(matching_records) != 1:
            raise ValueError("resolved Manifest must contain exactly one auditable WP1 confirmation record")
        confirmation = matching_records[0]
        if confirmation in parent_decisions:
            raise ValueError("WP1 confirmation record is not new relative to the original Manifest")
        confirmer = str(confirmation.get("confirmed_by") or "").strip()
        rationale = str(confirmation.get("rationale") or "").strip()
        if not confirmer or not rationale:
            raise ValueError("WP1 confirmation record must retain confirmed_by and rationale")
        reconstructed = confirm_v41_resolutions(
            deepcopy(dict(parent)),
            orientation_scope=str(resolutions["wp1_orientation_scope"]),
            fragment_spin_resolution=str(resolutions["wp1_fragment_spin_count_resolution"]),
            selected_fragment_spin_candidates=list(selected_candidates),
            confirmed_by=confirmer,
            rationale=rationale,
        )
        if reconstructed != dict(resolved):
            raise ValueError(
                "resolved Manifest is not the exact result of the recorded WP1 decisions applied to the parent Manifest"
            )

        parent_evidence_ids = [str(item.get("evidence_id")) for item in parent.get("evidence", [])]
        resolved_evidence_ids = [str(item.get("evidence_id")) for item in resolved.get("evidence", [])]
        if (
            len(parent_evidence_ids) != len(set(parent_evidence_ids))
            or parent_evidence_ids != resolved_evidence_ids
        ):
            raise ValueError("resolved Manifest lost, reordered or duplicated original Evidence IDs")
        compilation_status = str(resolved.get("compilation_status") or "")
        if compilation_status not in {"BLOCKED", "NEEDS_REVIEW", "READY_FOR_APPROVAL"}:
            raise ValueError(f"unsupported resolved Manifest compilation_status: {compilation_status}")
        return {
            "verification": "RECONSTRUCTED_CONFIRM_V41_RESOLUTIONS_EXACT_MATCH",
            "lineage": {
                "wp1_confirmations": [
                    {
                        "field": "orientation_scope",
                        "value": resolutions["wp1_orientation_scope"],
                        "confirmed_by": confirmer,
                        "rationale": rationale,
                    },
                    {
                        "field": "fragment_spin_resolution",
                        "value": resolutions["wp1_fragment_spin_count_resolution"],
                        "candidate_ids": list(selected_candidates),
                        "confirmed_by": confirmer,
                        "rationale": rationale,
                    },
                ],
                "wp1_original_project_decision_record": dict(confirmation),
                "evidence_ids": parent_evidence_ids,
            },
            "compilation_status": compilation_status,
            "remaining_diagnostics": [dict(item) for item in resolved.get("diagnostics", [])],
        }

    def validate_model_spec(self, raw_spec: Mapping[str, Any]):
        from .model_plugin.spec import ModelSpec
        return ModelSpec.from_mapping(raw_spec)

    def generate_validate_review(self, *args, **kwargs):
        from .model_plugin.pipeline import generate_validate_review
        return generate_validate_review(*args, **kwargs)

    def build_review_package(
        self, candidates: Sequence[Mapping[str, Any]], output_dir: str | Path, *, preview_renderer=None,
    ):
        from .model_plugin.review import build_review_package
        return build_review_package(candidates, output_dir, preview_renderer=preview_renderer)

    def create_approval_record(self, *args, **kwargs):
        from .model_plugin.approval import create_approval_record
        return create_approval_record(*args, **kwargs)

    def approve_candidate(self, *args, **kwargs):
        from .model_plugin.pipeline import approve_candidate
        return approve_candidate(*args, **kwargs)

    def verify_approval_record_integrity(self, record: Mapping[str, Any]) -> bool:
        from .model_plugin.approval import verify_approval_record_integrity
        return verify_approval_record_integrity(record)

    def verify_approval_record(self, record: Mapping[str, Any], structure_path: str | Path) -> bool:
        from .model_plugin.approval import verify_approval_record
        return verify_approval_record(record, structure_path)


def create_project_adapter() -> CorrDftV41ProjectAdapter:
    return CorrDftV41ProjectAdapter()
