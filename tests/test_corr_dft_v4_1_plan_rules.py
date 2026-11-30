from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from pipeline_contracts.cli import main as cli_main
from projects.corr_dft_v4_1.plan_rules import (
    apply_v41_audit,
    audit_v41_plan,
    confirm_v41_resolutions,
    load_v41_profile,
)

ROOT = Path(__file__).resolve().parents[1]
PROFILE_SOURCE = "projects/corr_dft_v4_1/project_profile.json"
CANDIDATES = [
    "Cu13:M2",
    "Cu13:M4",
    "Cu13:M6",
    "Cu20_support:M1",
    "Cu20_support:M3",
    "SnCu20_support:M2",
]
RATIONALE = (
    "SYNTHETIC_TEST: 2026-11-30 owner-approved orientation_scope=per_catalyst; "
    "Cu-20 15 and SnCu-20 15, 30 total ASE + MACE-MP-0 initial-screening orientations only; "
    "retain all six exact isolated-fragment spin points: Cu13 M2/M4/M6 "
    "(shared across Cu-20 and SnCu-20, counted once as 3), "
    "Cu20_support M1/M3, SnCu20_support M2."
)


def unresolved_manifest():
    profile = load_v41_profile()
    evidence = [{
        "evidence_id": "SYNTHETIC_TEST-evidence-1",
        "source": {"fixture": "SYNTHETIC_TEST"},
        "block_kind": "paragraph",
        "text": "SYNTHETIC_TEST source excerpt; not a real CORR document.",
    }]
    return {
        "schema_version": "1.0.0",
        "project": {
            "project_id": "corr_dft_v4_1",
            "plan_version": "SYNTHETIC_TEST",
            "profile_version": profile["schema_version"],
            "source_format": "docx",
        },
        "systems": [],
        "models": [],
        "method": {},
        "tasks": [],
        "claims": [{
            "claim_id": "SYNTHETIC_TEST-claim-1",
            "field": "synthetic.review_only",
            "value": "NOT_APPROVED",
            "evidence_ids": ["SYNTHETIC_TEST-evidence-1"],
        }],
        "evidence": evidence,
        "diagnostics": [{
            "code": "SYNTHETIC_TEST_REVIEW_REQUIRED",
            "severity": "warning",
            "blocks_execution": False,
        }],
        "compilation_status": "BLOCKED",
        "source_document": {
            "file_name": "SYNTHETIC_TEST.docx",
            "size_bytes": 1,
            "sha256": "0" * 64,
            "parser": "SYNTHETIC_TEST",
        },
        "field_provenance": {
            "synthetic.review_only": {
                "status": "docx_evidence",
                "source_kind": "docx_evidence",
                "evidence_ids": ["SYNTHETIC_TEST-evidence-1"],
            },
        },
        "profile_overlay": {
            "source_kind": "profile",
            "profile_source": PROFILE_SOURCE,
            "profile_version": profile["schema_version"],
            "values": profile,
        },
        "profile_field_provenance": {},
        "profile_reconciliation": [],
        "unresolved_structured_fields": [{
            "field": "synthetic.review_only",
            "source_text": "SYNTHETIC_TEST deliberately remains unresolved",
            "evidence_ids": ["SYNTHETIC_TEST-evidence-1"],
        }],
        "unresolved_definitions": [{
            "field": "synthetic.review_only",
            "label": "SYNTHETIC_TEST review-only field",
            "value": "NOT_APPROVED",
            "evidence_id": "SYNTHETIC_TEST-evidence-1",
            "evidence_ids": ["SYNTHETIC_TEST-evidence-1"],
            "source": {"fixture": "SYNTHETIC_TEST"},
            "source_text": "SYNTHETIC_TEST deliberately remains unresolved.",
        }],
        "project_decision_records": [],
        "synthetic_test_fixture": "SYNTHETIC_TEST",
    }


class CorrV41WP1ResolverTests(unittest.TestCase):
    def _resolve(self, manifest=None, **overrides):
        args = {
            "orientation_scope": "per_catalyst",
            "fragment_spin_resolution": "retain_all_six",
            "confirmed_by": "Tuzhidingdong",
            "rationale": RATIONALE,
        }
        args.update(overrides)
        return confirm_v41_resolutions(manifest or unresolved_manifest(), **args)

    def test_profile_has_consistent_six_point_counts_and_unresolved_orientation_scope(self):
        profile = load_v41_profile()
        wp1 = profile["tasks"]["WP1"]
        self.assertIsNone(wp1["orientation_scope"])
        self.assertEqual(wp1["support_cluster_docking_orientation_count"], 15)
        self.assertEqual(wp1["isolated_fragment_spin_candidate_count"], 6)
        self.assertEqual(wp1["summary_fragment_single_point_count"], 6)
        self.assertEqual(
            [f"{fragment}:M{spin}" for fragment, values in wp1["isolated_fragment_spin_candidates"].items() for spin in values],
            CANDIDATES,
        )
        self.assertEqual(wp1["retained_structurally_distinct_candidates_per_catalyst"], {"min": 3, "max": 4})

    def test_unresolved_manifest_blocks_and_resolver_removes_only_the_two_wp1_blockers(self):
        parent = unresolved_manifest()
        source_evidence = copy.deepcopy(parent["evidence"])
        source_claims = copy.deepcopy(parent["claims"])
        source_provenance = copy.deepcopy(parent["field_provenance"])
        original_unresolved = copy.deepcopy(parent["unresolved_definitions"])

        before = audit_v41_plan(parent)
        self.assertEqual({item["code"] for item in before}, {
            "WP1_ORIENTATION_SCOPE_UNRESOLVED",
            "WP1_FRAGMENT_SPIN_COUNT_MISMATCH",
        })
        resolved = self._resolve(parent)
        self.assertEqual(resolved["diagnostics"], parent["diagnostics"])
        self.assertEqual(resolved["compilation_status"], "NEEDS_REVIEW")
        self.assertEqual(resolved["evidence"], source_evidence)
        self.assertEqual(resolved["claims"], source_claims)
        self.assertEqual(resolved["field_provenance"], source_provenance)
        self.assertEqual(resolved["unresolved_definitions"], original_unresolved)
        self.assertEqual(resolved["unresolved_structured_fields"], parent["unresolved_structured_fields"])
        self.assertEqual(audit_v41_plan(resolved), [])
        self.assertEqual(len(resolved["project_decision_records"]), 1)

    def test_resolved_machine_plan_has_15_each_30_total_and_exact_spin_mapping(self):
        resolved = self._resolve()
        orientation = resolved["wp1_plan"]["orientation"]
        self.assertEqual(orientation["orientations_by_catalyst"], {"Cu-20": 15, "SnCu-20": 15})
        self.assertEqual(orientation["total_orientations"], 30)
        self.assertEqual(orientation["prescreen"]["engines"], ["ASE", "MACE-MP-0"])
        self.assertEqual(orientation["prescreen"]["stage"], "initial_screening_only")
        self.assertFalse(orientation["prescreen"]["cp2k_runs_during_prescreen"])
        self.assertEqual(orientation["cp2k_retained_candidates_per_catalyst"], {"min": 3, "max": 4})
        spins = resolved["wp1_plan"]["isolated_fragment_single_points"]
        self.assertEqual(spins["total_single_points"], 6)
        self.assertEqual(spins["candidates_by_fragment"], {
            "Cu13": ["Cu13:M2", "Cu13:M4", "Cu13:M6"],
            "Cu20_support": ["Cu20_support:M1", "Cu20_support:M3"],
            "SnCu20_support": ["SnCu20_support:M2"],
        })
        self.assertEqual(spins["shared_fragment"]["systems"], ["Cu-20", "SnCu-20"])
        self.assertEqual(spins["shared_fragment"]["single_point_count"], 3)
        self.assertTrue(spins["shared_fragment"]["counted_once"])

    def test_decision_record_retains_approver_rationale_selected_value_and_six_ids(self):
        resolved = self._resolve()
        self.assertEqual(resolved["confirmed_resolutions"]["wp1_orientation_scope"], "per_catalyst")
        self.assertEqual(resolved["confirmed_resolutions"]["wp1_fragment_spin_count_resolution"], "retain_all_six")
        self.assertEqual(resolved["confirmed_resolutions"]["wp1_selected_fragment_spin_candidates"], CANDIDATES)
        self.assertEqual(resolved["project_decision_records"], [{
            "confirmed_by": "Tuzhidingdong",
            "rationale": RATIONALE,
            "resolutions": resolved["confirmed_resolutions"],
        }])
        self.assertIn("2026-11-30", resolved["project_decision_records"][0]["rationale"])
        self.assertNotIn("evidence", resolved["project_decision_records"][0])

    def test_resolver_is_idempotent_and_does_not_duplicate_decision_records(self):
        first = self._resolve()
        second = self._resolve(first)
        self.assertEqual(second, first)
        self.assertEqual(len(second["project_decision_records"]), 1)

    def test_missing_approver_or_rationale_fails_closed(self):
        for field, value in (("confirmed_by", ""), ("rationale", "  ")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self._resolve(**{field: value})

    def test_wrong_orientation_scope_or_unapproved_spin_mode_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "orientation_scope is per_catalyst"):
            self._resolve(orientation_scope="across_both_systems")
        with self.assertRaisesRegex(ValueError, "fragment_spin_resolution is retain_all_six"):
            self._resolve(fragment_spin_resolution="select_four_explicitly")

    def test_missing_duplicate_reordered_or_forged_spin_candidate_ids_fail_closed(self):
        bad_selections = [
            CANDIDATES[:-1],
            CANDIDATES[:-1] + [CANDIDATES[0]],
            list(reversed(CANDIDATES)),
            CANDIDATES[:-1] + ["FakeFragment:M2"],
        ]
        for selection in bad_selections:
            with self.subTest(selection=selection), self.assertRaises(ValueError):
                self._resolve(selected_fragment_spin_candidates=selection)

    def test_preexisting_unrecorded_or_conflicting_decision_data_fails_closed(self):
        manifest = unresolved_manifest()
        manifest["confirmed_resolutions"] = {"wp1_orientation_scope": "per_catalyst"}
        with self.assertRaisesRegex(ValueError, "unrecorded WP1"):
            self._resolve(manifest)
        manifest = unresolved_manifest()
        manifest["confirmed_resolutions"] = {"wp1_orientation_scope": "across_both_systems"}
        with self.assertRaisesRegex(ValueError, "conflicting WP1"):
            self._resolve(manifest)

    def test_old_profile_manifest_and_wrong_project_fail_closed(self):
        old_manifest = unresolved_manifest()
        old_manifest["profile_overlay"]["values"]["tasks"]["WP1"]["summary_fragment_single_point_count"] = 4
        with self.assertRaisesRegex(ValueError, "stale"):
            self._resolve(old_manifest)
        wrong_project = unresolved_manifest()
        wrong_project["project"]["project_id"] = "another_project"
        with self.assertRaisesRegex(ValueError, "wrong-project"):
            self._resolve(wrong_project)

    def test_old_or_unprofiled_manifest_audit_stays_blocked_but_resolver_rejects_it(self):
        manifest = unresolved_manifest()
        manifest.pop("profile_overlay")
        result = apply_v41_audit(manifest)
        self.assertEqual(result["compilation_status"], "BLOCKED")
        self.assertEqual({item["code"] for item in result["diagnostics"] if item.get("code", "").startswith("WP1_")}, {
            "WP1_ORIENTATION_SCOPE_UNRESOLVED",
            "WP1_FRAGMENT_SPIN_COUNT_MISMATCH",
        })
        with self.assertRaises(ValueError):
            self._resolve(manifest)

    def test_handwritten_confirmed_values_without_owner_record_do_not_clear_blockers(self):
        manifest = unresolved_manifest()
        manifest["confirmed_resolutions"] = {
            "wp1_orientation_scope": "per_catalyst",
            "wp1_fragment_spin_count_resolution": "retain_all_six",
            "wp1_selected_fragment_spin_candidates": CANDIDATES,
        }
        result = apply_v41_audit(manifest)
        self.assertEqual({item["code"] for item in result["diagnostics"] if item.get("code", "").startswith("WP1_")}, {
            "WP1_ORIENTATION_SCOPE_UNRESOLVED",
            "WP1_FRAGMENT_SPIN_COUNT_MISMATCH",
        })

    def test_official_cli_runs_existing_resolver_and_writes_machine_readable_manifest(self):
        parent = unresolved_manifest()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            input_path = root / "parent.synthetic.json"
            output_path = root / "resolved.synthetic.json"
            input_path.write_text(json.dumps(parent, ensure_ascii=False), encoding="utf-8")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = cli_main([
                    "resolve-v41-planning", str(input_path),
                    "--orientation-scope", "per_catalyst",
                    "--fragment-spin-resolution", "retain_all_six",
                    "--confirmed-by", "Tuzhidingdong",
                    "--rationale", RATIONALE,
                    "--output", str(output_path),
                ])
            payload = json.loads(stdout.getvalue())
            self.assertEqual(code, 0)
            self.assertEqual(payload["compilation_status"], "NEEDS_REVIEW")
            self.assertTrue(output_path.is_file())
            resolved = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(resolved["wp1_plan"]["orientation"]["total_orientations"], 30)
            self.assertEqual(resolved["confirmed_resolutions"]["wp1_selected_fragment_spin_candidates"], CANDIDATES)

    def test_synthetic_json_contract_example_matches_resolver_output(self):
        example_path = ROOT / "projects" / "corr_dft_v4_1" / "examples" / "wp1_owner_resolution.synthetic.json"
        example = json.loads(example_path.read_text(encoding="utf-8"))
        self.assertEqual(example["fixture_kind"], "SYNTHETIC_TEST")
        self.assertIn("not a real", example["notice"])
        resolved = self._resolve(
            confirmed_by=example["project_decision_records"][0]["confirmed_by"],
            rationale=example["project_decision_records"][0]["rationale"],
        )
        self.assertEqual(resolved["confirmed_resolutions"], example["confirmed_resolutions"])
        self.assertEqual(resolved["wp1_plan"], example["wp1_plan"])
        self.assertEqual(resolved["project_decision_records"], example["project_decision_records"])


if __name__ == "__main__":
    unittest.main()
