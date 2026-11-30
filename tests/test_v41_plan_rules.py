from __future__ import annotations

import unittest

from projects.corr_dft_v4_1.plan_rules import (
    apply_v41_audit, audit_v41_plan, confirm_v41_resolutions, load_v41_profile,
)


def _manifest():
    profile = load_v41_profile()
    return {
        "project": {
            "project_id": "corr_dft_v4_1",
            "profile_version": profile["schema_version"],
            "source_format": "docx",
        },
        "profile_overlay": {
            "source_kind": "profile",
            "profile_source": "projects/corr_dft_v4_1/project_profile.json",
            "profile_version": profile["schema_version"],
            "values": profile,
        },
        "diagnostics": [],
        "unresolved_definitions": [],
        "unresolved_structured_fields": [],
        "project_decision_records": [],
    }


class V41PlanRulesTests(unittest.TestCase):
    def test_unresolved_owner_choices_block_without_inferred_orientation_or_spin_scope(self):
        result = audit_v41_plan(_manifest())
        self.assertEqual({item["code"] for item in result}, {
            "WP1_ORIENTATION_SCOPE_UNRESOLVED", "WP1_FRAGMENT_SPIN_COUNT_MISMATCH"
        })
        spin = next(item for item in result if item["code"] == "WP1_FRAGMENT_SPIN_COUNT_MISMATCH")
        self.assertEqual((spin["detailed_list_count"], spin["summary_count"]), (6, 6))
        self.assertIn("not a count mismatch", spin["message"])
        self.assertTrue(all(item["blocks_execution"] for item in result))

    def test_partial_or_unrecorded_resolutions_do_not_clear_owner_blockers(self):
        manifest = _manifest()
        manifest["confirmed_resolutions"] = {"wp1_orientation_scope": "per_catalyst"}
        result = audit_v41_plan(manifest)
        self.assertEqual({item["code"] for item in result}, {
            "WP1_ORIENTATION_SCOPE_UNRESOLVED", "WP1_FRAGMENT_SPIN_COUNT_MISMATCH"
        })

    def test_owner_resolver_records_exact_six_and_is_idempotent(self):
        args = {
            "orientation_scope": "per_catalyst",
            "fragment_spin_resolution": "retain_all_six",
            "confirmed_by": "SYNTHETIC_TEST owner",
            "rationale": "SYNTHETIC_TEST: 2026-11-30 approved 15 orientations per catalyst, 30 total, and all six Cu13/Cu20_support/SnCu20_support spin points.",
        }
        first = confirm_v41_resolutions(_manifest(), **args)
        second = confirm_v41_resolutions(first, **args)
        self.assertEqual(first, second)
        self.assertEqual(first["diagnostics"], [])
        self.assertEqual(first["compilation_status"], "READY_FOR_APPROVAL")
        self.assertEqual(len(first["confirmed_resolutions"]["wp1_selected_fragment_spin_candidates"]), 6)
        self.assertEqual(len(first["project_decision_records"]), 1)

    def test_incorrect_scope_and_incomplete_spin_selection_fail_closed(self):
        with self.assertRaises(ValueError):
            confirm_v41_resolutions(
                _manifest(), orientation_scope="across_both_systems",
                fragment_spin_resolution="retain_all_six",
                confirmed_by="owner", rationale="invalid orientation",
            )
        with self.assertRaises(ValueError):
            confirm_v41_resolutions(
                _manifest(), orientation_scope="per_catalyst",
                fragment_spin_resolution="retain_all_six",
                selected_fragment_spin_candidates=["Cu13:M2"],
                confirmed_by="owner", rationale="incomplete selection",
            )

    def test_audit_preserves_unrelated_diagnostics(self):
        manifest = _manifest()
        manifest["diagnostics"] = [{"code": "SOURCE_CONFLICT", "blocks_execution": True}]
        result = apply_v41_audit(manifest)
        self.assertEqual(result["diagnostics"][0]["code"], "SOURCE_CONFLICT")
        self.assertEqual(len(result["diagnostics"]), 3)
        self.assertEqual(result["compilation_status"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
