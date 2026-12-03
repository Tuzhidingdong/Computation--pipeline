from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from pipeline_contracts.project_profile_resolution import (
    canonical_profile_sha256,
    resolve_project_profile_for_run,
)


def write_json(path: Path, value) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def profile(project_id="project-a", **fields):
    return {"schema_version": "1.0.0", "project_id": project_id, **fields}


class FakeAdapter:
    def __init__(self, *, profile_value=None, context_authorized=True, invalid_schema=False):
        self.profile_value = profile_value
        self.context_authorized = context_authorized
        self.invalid_schema = invalid_schema

    def resolve_project_profile(self, *, project_id, project_root):
        if self.profile_value is None:
            return None
        return {
            "profile": self.profile_value,
            "source_ref": "project-registry:profile-a",
            "locator": {"kind": "FAKE_PROJECT_REGISTRY", "key": project_id},
            "canonical_sha256": canonical_profile_sha256(self.profile_value),
        }

    def validate_project_profile(self, profile_value, *, project_id):
        if self.invalid_schema:
            return {"valid": False, "errors": ["synthetic schema rejection"]}
        return {"valid": profile_value.get("project_id") == project_id}

    def verify_context_record(self, record, *, project_id):
        return self.context_authorized and record.get("project_id") == project_id

    def verify_project_run_profile_binding(
        self, *, project_id, project_run_id, manifest_sha256,
        source_lineage_sha256, profile_sha256,
    ):
        return (
            project_id == "project-a" and project_run_id == "run-1"
            and len(manifest_sha256) == 64 and len(profile_sha256) == 64
        )


class FakeContextStore:
    def __init__(self, records):
        self.records = records
        self.calls = []

    def get_records(self, **kwargs):
        self.calls.append(kwargs)
        return self.records


def context_record(value, *, lifecycle_state="ACTIVE", project_id="project-a"):
    payload = {
        "record_id": "ctx-profile-1",
        "schema_version": "1.0.0",
        "project_id": project_id,
        "project_run_id": None,
        "target_id": None,
        "field_path": "project_profile",
        "value": value,
        "original_answer": None,
        "unit": None,
        "data_type": None,
        "source_kind": "PROJECT_PROFILE",
        "source_ref": "registry://project-a/profile/1",
        "source_refs": ["registry://project-a/profile/1"],
        "source_sha256": "a" * 64,
        "locator": {"record": "profile-1"},
        "source_metadata": {},
        "trust_level": "PROJECT_OWNER",
        "confirmation_status": "APPROVED",
        "generated_by": "project-profile-service",
        "stage": "PROJECT_PROFILE_REGISTERED",
        "created_at": "2026-12-02T00:00:00Z",
        "created_by": "project-owner",
        "dependencies": {},
        "dependency_summary": None,
        "version": 1,
        "supersedes_record_id": None,
    }
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    return {**payload, "record_sha256": digest, "lifecycle_state": lifecycle_state}


class ProjectProfileResolutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project_root = self.root / "project"
        self.run_root = self.root / "runs" / "run-1"
        self.project_root.mkdir(parents=True)
        self.run_root.mkdir(parents=True)

    def tearDown(self):
        self.temp.cleanup()

    def resolve(self, **kwargs):
        return resolve_project_profile_for_run(
            project_id="project-a", project_run_id="run-1",
            project_root=self.project_root, run_root=self.run_root,
            **kwargs,
        )

    def test_explicit_profile_resolves_with_canonical_identity_and_digest(self):
        supplied = profile(required_setting="present")
        result = self.resolve(supplied_profile=supplied, required_fields=["required_setting"],
                              project_profile_adapter=FakeAdapter())
        self.assertEqual(result["status"], "FOUND")
        self.assertEqual(result["profile"], supplied)
        self.assertEqual(result["profile_ref"]["canonical_sha256"], canonical_profile_sha256(supplied))
        self.assertEqual(result["profile_ref"]["source_kind"], "EXPLICIT_SUPPLIED_PROFILE")
        self.assertEqual(result["missing_required_fields"], [])

    def test_text_run_without_profile_returns_structured_missing_and_exact_fields(self):
        result = self.resolve(required_fields=["method.engine", "resources.memory", "tasks.count"])
        self.assertEqual(result["status"], "MISSING")
        self.assertEqual(result["missing_required_fields"], ["method.engine", "resources.memory", "tasks.count"])
        self.assertEqual(result["clarification_request"]["scope"], "PROJECT_PROFILE")
        self.assertEqual(result["clarification_request"]["field_paths"], ["method.engine", "resources.memory", "tasks.count"])
        self.assertFalse(result["clarification_request"]["ordinary_answer_authorizes_profile_change"])

    def test_partial_profile_reports_only_next_capability_missing_fields(self):
        result = self.resolve(
            supplied_profile=profile(method={"engine": "declared"}, unrelated={"value": 1}),
            required_fields=["method.engine", "resources.memory", "method.basis"],
            project_profile_adapter=FakeAdapter(),
        )
        self.assertEqual(result["status"], "FOUND")
        self.assertEqual(result["missing_required_fields"], ["resources.memory", "method.basis"])

    def test_cross_project_profile_is_invalid_and_never_rebound(self):
        result = self.resolve(supplied_profile=profile(project_id="another-project"))
        self.assertEqual(result["status"], "INVALID")
        self.assertIsNone(result["profile"])
        self.assertIn("PROJECT_PROFILE_SCHEMA_OR_IDENTITY_INVALID", [x.get("code") for x in result["blockers"]])

    def test_two_active_sources_with_different_digests_are_conflict(self):
        registry_profile = profile(registry_value="one")
        explicit = profile(explicit_value="two")
        write_json(self.project_root / "project_profile.json", registry_profile)
        result = self.resolve(supplied_profile=explicit, project_profile_adapter=FakeAdapter())
        self.assertEqual(result["status"], "CONFLICT")
        self.assertEqual({x["canonical_sha256"] for x in result["blockers"][0]["candidate_sources"]}, {
            canonical_profile_sha256(registry_profile), canonical_profile_sha256(explicit),
        })

    def test_project_root_owned_profile_resolves_without_run_copy(self):
        source = profile(method={"engine": "declared"})
        write_json(self.project_root / "project_profile.json", source)
        result = self.resolve(
            required_fields=["method.engine"],
            project_profile_adapter=FakeAdapter(),
        )
        self.assertEqual(result["status"], "FOUND")
        self.assertEqual(result["profile"], source)
        self.assertEqual(result["profile_ref"]["source_kind"], "PROJECT_REGISTRY_PROFILE_FILE")

    def test_manifest_overlay_is_accepted_only_when_backed_by_matching_source_bytes(self):
        source = profile(method={"engine": "declared"})
        source_sha = write_json(self.project_root / "project_profile.json", source)
        manifest = {
            "project": {"project_id": "project-a"},
            "profile_overlay": {
                "source_kind": "profile",
                "profile_source": "project_profile.json",
                "profile_version": "1.0.0",
                "values": source,
            },
        }
        write_json(self.run_root / "manifest.json", manifest)
        result = self.resolve(
            required_fields=["method.engine"],
            project_profile_adapter=FakeAdapter(),
        )
        self.assertEqual(result["status"], "FOUND")
        self.assertIn(result["profile_ref"]["source_kind"], {
            "PROJECT_REGISTRY_PROFILE_FILE", "MANIFEST_PROFILE_OVERLAY",
        })
        self.assertEqual(result["profile_ref"]["canonical_sha256"], canonical_profile_sha256(source))
        self.assertEqual(result["candidate_sources"][0]["source_sha256"], source_sha)

    def test_run_owned_copy_requires_verifiable_lifecycle_binding(self):
        source = profile(method={"engine": "declared"})
        source_sha = write_json(self.project_root / "project_profile.json", source)
        write_json(self.run_root / "source" / "project_profile.json", source)
        manifest = {
            "project": {"project_id": "project-a"},
            "profile_overlay": {
                "source_kind": "profile",
                "profile_source": "project_profile.json",
                "profile_version": "1.0.0",
                "values": source,
            },
        }
        write_json(self.run_root / "manifest.json", manifest)
        write_json(self.run_root / "source_lineage.json", {
            "project_id": "project-a", "project_run_id": "run-1",
            "created_from": {"project_profile": {
                "sha256": source_sha, "profile_source": "project_profile.json",
                "version": "1.0.0",
            }},
        })
        result = self.resolve(project_profile_adapter=FakeAdapter())
        self.assertEqual(result["status"], "FOUND")
        self.assertTrue(any(x["source_kind"] == "RUN_OWNED_PROFILE_COPY" for x in result["candidate_sources"]))

    def test_manifest_overlay_without_lifecycle_binding_is_stale(self):
        source = profile(method={"engine": "declared"})
        write_json(self.project_root / "overlay" / "project_profile.json", source)
        write_json(self.run_root / "manifest.json", {
            "project": {"project_id": "project-a"},
            "profile_overlay": {
                "source_kind": "profile", "profile_source": "overlay/project_profile.json",
                "profile_version": "1.0.0", "values": source,
            },
        })
        result = self.resolve()
        self.assertEqual(result["status"], "STALE")
        self.assertIsNone(result["profile"])

    def test_changed_run_copy_digest_is_stale_not_silently_used(self):
        expected = profile(value="source")
        changed = profile(value="changed")
        write_json(self.run_root / "source" / "project_profile.json", changed)
        write_json(self.run_root / "source_lineage.json", {
            "project_id": "project-a",
            "project_run_id": "run-1",
            "created_from": {"project_profile": {
                "sha256": "b" * 64,
                "profile_source": "registry://project-a/profile/1",
                "version": expected["schema_version"],
            }},
        })
        result = self.resolve()
        self.assertEqual(result["status"], "STALE")
        self.assertIsNone(result["profile"])

    def test_project_adapter_profile_requires_digest_matching_its_registry_record(self):
        value = profile(registry="value")
        adapter = FakeAdapter(profile_value=value)
        original = adapter.resolve_project_profile
        def mismatched(*, project_id, project_root):
            result = original(project_id=project_id, project_root=project_root)
            result["canonical_sha256"] = "d" * 64
            return result
        adapter.resolve_project_profile = mismatched
        result = self.resolve(project_profile_adapter=adapter)
        self.assertEqual(result["status"], "STALE")

    def test_adapter_schema_rejection_is_invalid(self):
        adapter = FakeAdapter(invalid_schema=True)
        result = self.resolve(supplied_profile=profile(), project_profile_adapter=adapter)
        self.assertEqual(result["status"], "INVALID")

    def test_context_record_requires_exact_project_scope_and_adapter_authority(self):
        value = profile(method={"engine": "declared"})
        store = FakeContextStore([context_record(value)])
        adapter = FakeAdapter(context_authorized=True)
        result = self.resolve(context_store=store, project_profile_adapter=adapter, required_fields=["method.engine"])
        self.assertEqual(result["status"], "FOUND")
        self.assertEqual(result["profile"], value)
        self.assertEqual(store.calls[0]["project_run_id"], None)
        self.assertEqual(store.calls[0]["target_id"], None)
        self.assertEqual(store.calls[0]["source_kind"], "PROJECT_PROFILE")
        self.assertEqual(store.calls[0]["field_paths"], ["project_profile"])

    def test_context_record_preserves_typed_source_reference_objects(self):
        value = profile(method={"engine": "declared"})
        record = context_record(value)
        record["source_refs"] = [{"object_id": "profile-artifact-1", "sha256": "c" * 64}]
        record["source_ref"] = None
        payload = {key: val for key, val in record.items() if key not in {"record_sha256", "lifecycle_state"}}
        record["record_sha256"] = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        store = FakeContextStore([record])
        result = self.resolve(context_store=store, project_profile_adapter=FakeAdapter())
        self.assertEqual(result["status"], "FOUND")
        ref = result["profile_ref"]
        self.assertEqual(ref["source_refs"], [{"object_id": "profile-artifact-1", "sha256": "c" * 64}])
        self.assertTrue(ref["source_ref"].startswith("context-source:"))

    def test_context_record_self_asserted_authority_is_not_enough(self):
        store = FakeContextStore([context_record(profile())])
        result = self.resolve(context_store=store, project_profile_adapter=FakeAdapter(context_authorized=False))
        self.assertEqual(result["status"], "INVALID")

    def test_stale_context_record_is_reported_distinctly(self):
        store = FakeContextStore([context_record(profile(), lifecycle_state="STALE")])
        result = self.resolve(context_store=store, project_profile_adapter=FakeAdapter())
        self.assertEqual(result["status"], "STALE")

    def test_ordinary_user_answers_are_never_queried_as_profiles(self):
        store = FakeContextStore([])
        self.resolve(context_store=store, project_profile_adapter=FakeAdapter())
        self.assertEqual(store.calls[0]["source_kind"], "PROJECT_PROFILE")

    def test_profile_without_adapter_schema_validator_is_invalid(self):
        result = self.resolve(supplied_profile=profile())
        self.assertEqual(result["status"], "INVALID")
        self.assertIn("PROJECT_PROFILE_SCHEMA_OR_IDENTITY_INVALID",
                      [item.get("code") for item in result["blockers"]])

    def test_stale_higher_precedence_profile_blocks_lower_precedence_fallback(self):
        registered = profile(registered="valid")
        write_json(self.project_root / "project_profile.json", registered)
        run_profile = profile(run="stale")
        write_json(self.run_root / "source" / "project_profile.json", run_profile)
        write_json(self.run_root / "source_lineage.json", {
            "project_id": "project-a", "project_run_id": "run-1",
            "created_from": {"project_profile": {"sha256": "f" * 64}},
        })
        result = self.resolve(project_profile_adapter=FakeAdapter())
        self.assertEqual(result["status"], "STALE")
        self.assertIsNone(result["profile"])

    def test_explicit_file_with_duplicate_json_keys_is_invalid(self):
        path = self.project_root / "explicit.json"
        path.write_text('{"schema_version":"1.0.0","project_id":"project-a","project_id":"other"}', encoding="utf-8")
        result = self.resolve(explicit_profile_path=path)
        self.assertEqual(result["status"], "INVALID")

    def test_required_field_paths_are_validated(self):
        with self.assertRaises(ValueError):
            self.resolve(supplied_profile=profile(), required_fields=["method..engine"])


if __name__ == "__main__":
    unittest.main()
