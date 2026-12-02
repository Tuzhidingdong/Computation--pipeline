from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from pathlib import Path

from pipeline_contracts.scientific_context import (
    ContextSchemaError,
    ContextValidationError,
    CorruptContextRecordError,
    ScientificContextStore,
    StaleDependencyError,
)
from pipeline_contracts.workflow import WorkflowStore
from pipeline_contracts.project_lifecycle import ProjectLifecycle


class ScientificContextStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="context space ")
        self.addCleanup(self.temp.cleanup)
        self.database_path = Path(self.temp.name) / "项目 state store.sqlite"
        self.workflow = WorkflowStore(self.database_path)
        self.addCleanup(self.workflow.close)
        self.context = ScientificContextStore(self.workflow)

    def add_fact(
        self, *, project="project-a", run="run-a", target=None, field="method.setting",
        value="PBE", source="manifest:synthetic", dependencies=None, source_kind="MANIFEST_EVIDENCE",
    ):
        return self.context.add_record(
            project_id=project,
            project_run_id=run,
            target_id=target,
            field_path=field,
            value=value,
            source_kind=source_kind,
            source_ref=source,
            source_sha256="a" * 64,
            dependencies=dependencies or {},
        )

    def test_uses_same_workflowstore_connection_and_survives_reopen(self):
        record = self.add_fact()
        self.assertIs(self.context.connection, self.workflow._db)
        database_list = self.workflow._db.execute("PRAGMA database_list").fetchone()
        self.assertEqual(Path(database_list[2]), self.database_path)
        tables = {
            row[0] for row in self.workflow._db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        self.assertTrue({
            "workflow_runs", "scientific_context_records", "scientific_context_events"
        }.issubset(tables))

        self.workflow.close()
        reopened = WorkflowStore(self.database_path)
        try:
            context = ScientificContextStore(reopened)
            read_back = context.get_records(
                project_id="project-a", project_run_id="run-a", target_id=None
            )
            self.assertEqual(len(read_back), 1)
            self.assertEqual(read_back[0]["record_id"], record["record_id"])
            self.assertEqual(read_back[0]["record_sha256"], record["record_sha256"])
            self.assertEqual(read_back[0]["value"], "PBE")
        finally:
            reopened.close()

        files = list(self.database_path.parent.iterdir())
        self.assertTrue(any(path == self.database_path for path in files))
        self.assertFalse(any(
            path != self.database_path and path.suffix.lower() in {".sqlite", ".db", ".json"}
            for path in files
        ))

    def test_schema_migration_is_idempotent_and_does_not_reset_data(self):
        record = self.add_fact()
        ScientificContextStore(self.workflow)
        ScientificContextStore(self.workflow)
        again = self.context.get_records(
            project_id="project-a", project_run_id="run-a", target_id=None
        )
        self.assertEqual([item["record_id"] for item in again], [record["record_id"]])

    def test_exact_project_run_and_target_scope_never_wildcards(self):
        self.add_fact(target="target-a", value="A", source="src-a")
        self.add_fact(target="target-b", value="B", source="src-b")
        self.add_fact(run="run-b", target="target-a", value="C", source="src-c")
        self.add_fact(target=None, value="project-run-wide", source="src-wide")

        exact = self.context.get_records(
            project_id="project-a", project_run_id="run-a", target_id="target-a"
        )
        self.assertEqual([item["value"] for item in exact], ["A"])
        self.assertEqual(
            self.context.resolve_field(
                project_id="project-a", project_run_id="run-a",
                target_id="target-a", field_path="method.setting",
            )["status"],
            "FOUND",
        )
        run_scope = self.context.get_records(
            project_id="project-a", project_run_id="run-a", target_id=None
        )
        self.assertEqual([item["value"] for item in run_scope], ["project-run-wide"])
        project_scope = self.context.get_records(
            project_id="project-a", project_run_id=None, target_id=None
        )
        self.assertEqual(project_scope, ())
        with self.assertRaises(ContextValidationError):
            self.context.get_records(
                project_id="project-a", project_run_id=None, target_id="target-a"
            )

    def test_distinct_values_resolve_conflict_with_complete_provenance(self):
        first = self.add_fact(value={"setting": "A"}, source="source:one")
        second = self.add_fact(value={"setting": "B"}, source="source:two")
        result = self.context.resolve_field(
            project_id="project-a", project_run_id="run-a",
            target_id=None, field_path="method.setting",
        )
        self.assertEqual(result["status"], "CONFLICT")
        self.assertEqual(
            {item["record_id"] for item in result["candidates"]},
            {first["record_id"], second["record_id"]},
        )
        refs = {item["source_ref"] for item in result["candidates"]}
        self.assertEqual(refs, {"source:one", "source:two"})
        self.assertTrue(all(item["record_sha256"] for item in result["candidates"]))

    def test_identical_value_from_multiple_sources_is_found_without_losing_sources(self):
        self.add_fact(value="same", source="source:one")
        self.add_fact(value="same", source="source:two")
        result = self.context.resolve_field(
            project_id="project-a", project_run_id="run-a",
            target_id=None, field_path="method.setting",
        )
        self.assertEqual(result["status"], "FOUND")
        self.assertEqual(result["value"], "same")
        self.assertEqual({r["source_ref"] for r in result["candidates"]}, {
            "source:one", "source:two"
        })

    def test_idempotency_is_content_provenance_and_scope_aware(self):
        first = self.add_fact(value="same", source="same-source")
        duplicate = self.add_fact(value="same", source="same-source")
        other_run = self.add_fact(
            run="run-b", value="same", source="same-source"
        )
        self.assertEqual(first["record_id"], duplicate["record_id"])
        self.assertNotEqual(first["record_id"], other_run["record_id"])
        events = self.context.get_events(
            project_id="project-a", project_run_id="run-a", target_id=None,
            record_id=first["record_id"],
        )
        self.assertEqual([event["event_type"] for event in events], ["RECORD_CREATED"])

    def test_only_records_depending_on_changed_input_become_stale(self):
        affected = self.add_fact(
            field="method.depends_on_manifest", value="old",
            source="source:manifest", dependencies={"manifest_sha256": "a" * 64},
        )
        unrelated = self.add_fact(
            field="method.depends_on_plan", value="keep",
            source="source:plan", dependencies={"planning_sha256": "b" * 64},
        )
        no_dependency = self.add_fact(
            field="method.independent", value="keep", source="source:independent",
        )
        invalidated = self.context.invalidate_dependents(
            "manifest_sha256", "c" * 64,
            project_id="project-a", project_run_id="run-a", target_id=None,
        )
        self.assertEqual(invalidated, (affected["record_id"],))
        self.assertEqual(
            self.context.resolve_field(
                project_id="project-a", project_run_id="run-a", target_id=None,
                field_path="method.depends_on_manifest",
            )["status"],
            "STALE",
        )
        for field in ("method.depends_on_plan", "method.independent"):
            self.assertEqual(
                self.context.resolve_field(
                    project_id="project-a", project_run_id="run-a",
                    target_id=None, field_path=field,
                )["status"],
                "FOUND",
            )
        with self.assertRaises(StaleDependencyError):
            self.context.revalidate(affected["record_id"], {})
        restored = self.context.revalidate(
            affected["record_id"], {
                "manifest_sha256": "c" * 64,
                "source_sha256:source:manifest": "a" * 64,
            }
        )
        self.assertEqual(restored["lifecycle_state"], "ACTIVE")
        self.context.invalidate_dependents(
            "manifest_sha256", "d" * 64,
            project_id="project-a", project_run_id="run-a", target_id=None,
        )
        self.assertEqual(
            self.context.get_records(
                project_id="project-a", project_run_id="run-a", target_id=None,
                field_paths=["method.depends_on_manifest"],
            )[0]["lifecycle_state"],
            "STALE",
        )
        self.assertNotEqual(unrelated["record_id"], no_dependency["record_id"])

    def _create_owner_decision(self, *, expires_at=None):
        lifecycle = ProjectLifecycle(self.workflow)
        run_id = lifecycle.create("owner-project", {})
        decision = lifecycle.create_owner_scientific_decision_record(
            project_run_id=run_id,
            target_id="owner-target",
            decision_key="model_recipe.construction_steps.parameters.smiles",
            decision_value="CCO",
            owner_identity="SYNTHETIC_TEST_OWNER",
            owner_authority="PROJECT_OWNER",
            rationale="Synthetic test decision only.",
            source_refs=[],
            context_refs=[{"kind": "SYNTHETIC_TEST_CONTEXT", "ref": "context-1"}],
            authorization_ref={
                "authorization_id": "synthetic-authorization-1",
                "provider": "synthetic-test-provider",
                "project_id": "owner-project",
                "project_run_id": run_id,
                "target_id": "owner-target",
                "principal": "SYNTHETIC_TEST_OWNER",
                "authority": "PROJECT_OWNER",
                "decision_key": "model_recipe.construction_steps.parameters.smiles",
                "verified_at": datetime.now(timezone.utc).isoformat(),
                "request_ref": "synthetic-request-1",
            },
            expires_at=expires_at,
        )
        return lifecycle, run_id, decision

    def test_user_answer_adapter_is_unverified_without_host_principal(self):
        # Mapping input is no longer an identity or trust capability.
        with self.assertRaises(TypeError):
            ScientificContextStore(
                self.workflow,
                actor_context={"actor_id": "synthetic-user", "trust_level": "AUTHENTICATED"},
            )

        answer = self.context.record_user_answer(
            project_id="project-a",
            project_run_id="run-a",
            target_id="target-a",
            field_path="owner.provided_setting",
            original_answer="Use the value stated in the project note",
            normalized_value={"value": 42},
            unit="unit-x",
            parent_manifest_sha256="a" * 64,
            parent_planning_input_sha256="b" * 64,
            source_refs=[{"kind": "chat_question", "ref": "question-7"}],
            dependencies={"question_session": "session-7"},
            question_id="question-7",
        )
        self.assertEqual(answer["source_kind"], "USER_ANSWER")
        self.assertEqual(answer["value"], {"value": 42})
        self.assertEqual(answer["original_answer"], "Use the value stated in the project note")
        self.assertIsNone(answer["created_by"])
        self.assertEqual(answer["trust_level"], "UNVERIFIED")
        self.assertEqual(answer["confirmation_status"], "UNCONFIRMED")
        self.assertEqual(answer["dependencies"]["parent_manifest_sha256"], "a" * 64)
        self.assertEqual(answer["dependencies"]["parent_planning_input_sha256"], "b" * 64)
        self.assertEqual(answer["source_metadata"]["question_id"], "question-7")

        stored = self.context.get_records(
            project_id="project-a", project_run_id="run-a", target_id="target-a",
            source_kind="USER_ANSWER", field_paths=["owner.provided_setting"],
        )
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["record_id"], answer["record_id"])
        self.assertEqual(stored[0]["trust_level"], "UNVERIFIED")

    def test_ordinary_add_record_cannot_self_assert_trust_or_owner_authority(self):
        with self.assertRaises(TypeError):
            self.context.add_record(
                project_id="project-a", project_run_id="run-a",
                field_path="field.trust", value="x",
                source_kind="MANIFEST_EVIDENCE", trust_level="SOURCE_BACKED",
            )
        with self.assertRaises(TypeError):
            self.context.add_record(
                project_id="project-a", project_run_id="run-a",
                field_path="field.confirmation", value="x",
                source_kind="MANIFEST_EVIDENCE", confirmation_status="CONFIRMED",
            )
        with self.assertRaises(ContextValidationError):
            self.context.add_record(
                project_id="project-a", project_run_id="run-a",
                target_id="target-a", field_path="owner.decision", value={"approved": True},
                source_kind="OWNER_DECISION_RECORD",
            )
        record = self.context.add_record(
            project_id="project-a", project_run_id="run-a",
            field_path="field.unverified", value="claimed manifest fact",
            source_kind="MANIFEST_EVIDENCE", source_ref="caller-claimed-manifest",
        )
        self.assertEqual(record["trust_level"], "UNVERIFIED")
        self.assertEqual(record["confirmation_status"], "UNCONFIRMED")
        self.assertIsNone(record["created_by"])

    def test_revision_cannot_relabel_user_answer_or_change_provenance(self):
        answer = self.context.record_user_answer(
            project_id="project-a", project_run_id="run-a", target_id="target-a",
            field_path="owner.setting", original_answer="answer one",
            normalized_value="answer one",
            source_refs=[{"kind": "chat_question", "ref": "question-1"}],
        )
        protected_changes = {
            "source_kind": "MANIFEST_EVIDENCE",
            "source_ref": "manifest://other",
            "source_refs": [{"kind": "manifest", "ref": "other"}],
            "source_sha256": "b" * 64,
            "locator": {"path": "forged"},
            "source_metadata": {"verified": True},
            "trust_level": "OWNER",
            "confirmation_status": "CONFIRMED",
            "dependencies": {"manifest_sha256": "c" * 64},
            "dependency_summary": "forged dependency summary",
            "generated_by": "trusted-importer",
            "stage": "MANIFEST_INGEST",
        }
        for field, value in protected_changes.items():
            with self.subTest(field=field):
                with self.assertRaises(ContextValidationError):
                    self.context.revise_record(answer["record_id"], **{field: value})

        revised = self.context.revise_record(
            answer["record_id"], original_answer="answer two", value="answer two"
        )
        self.assertEqual(revised["source_kind"], "USER_ANSWER")
        self.assertEqual(revised["source_refs"], answer["source_refs"])
        self.assertEqual(revised["source_sha256"], answer["source_sha256"])
        self.assertEqual(revised["trust_level"], "UNVERIFIED")
        self.assertEqual(revised["confirmation_status"], "UNCONFIRMED")

    def test_add_record_revision_cannot_change_source_identity(self):
        original = self.add_fact()
        with self.assertRaises(ContextValidationError):
            self.context.add_record(
                project_id=original["project_id"],
                project_run_id=original["project_run_id"],
                target_id=original["target_id"],
                field_path=original["field_path"],
                value="replacement",
                source_kind="DOCUMENT_EXTRACTION",
                source_ref="forged-document",
                supersedes_record_id=original["record_id"],
            )
        current = self.context.get_records(
            project_id="project-a", project_run_id="run-a", target_id=None,
        )
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0]["record_id"], original["record_id"])

    def test_owner_decision_reference_requires_canonical_project_lifecycle_record(self):
        lifecycle, run_id, decision = self._create_owner_decision()
        with self.assertRaises(ContextValidationError):
            self.context.record_owner_decision_reference(
                project_id="owner-project", project_run_id=run_id,
                target_id="owner-target",
                decision_record_id=decision["decision_record_id"],
            )
        with self.assertRaises(TypeError):
            ScientificContextStore(
                self.workflow, owner_decision_resolver={"resolve": "not trusted"}
            )

        context = ScientificContextStore(
            self.workflow, owner_decision_resolver=lifecycle
        )
        with self.assertRaises(ContextValidationError):
            context.add_record(
                project_id="owner-project", project_run_id=run_id,
                target_id="owner-target", field_path="owner.fake",
                value={"decision_record_id": "fake", "record_sha256": "0" * 64},
                source_kind="OWNER_DECISION_RECORD",
            )
        # Even the private append path cannot turn a claimed trust string into
        # authority: it must resolve and verify the canonical DecisionRecord
        # before it writes anything.
        with self.assertRaises(ContextValidationError):
            context._add_record(
                project_id="owner-project", project_run_id=run_id,
                target_id="owner-target", field_path="owner.fake",
                value={"decision_record_id": "fake", "record_sha256": "0" * 64},
                source_kind="OWNER_DECISION_RECORD",
                source_ref="ProjectLifecycle.OwnerDecisionRecord:fake",
                source_refs=[{"decision_record_id": "fake", "record_sha256": "0" * 64}],
                source_sha256="0" * 64,
                dependencies={"owner_decision_record_sha256": "0" * 64},
                trust_level="OWNER_DECISION_VERIFIED",
                confirmation_status="CONFIRMED",
            )
        reference = context.record_owner_decision_reference(
            project_id="owner-project", project_run_id=run_id,
            target_id="owner-target",
            decision_record_id=decision["decision_record_id"],
        )
        self.assertEqual(reference["source_kind"], "OWNER_DECISION_RECORD")
        self.assertEqual(reference["trust_level"], "OWNER_DECISION_VERIFIED")
        self.assertEqual(reference["confirmation_status"], "CONFIRMED")
        self.assertIsNone(reference["created_by"])
        self.assertEqual(
            reference["value"],
            {
                "decision_record_id": decision["decision_record_id"],
                "record_sha256": decision["record_sha256"],
            },
        )
        self.assertNotIn("owner_identity", reference["value"])
        self.assertNotIn("decision_value", reference["value"])
        self.assertEqual(reference["source_refs"], [reference["value"]])
        self.assertEqual(reference["source_sha256"], decision["record_sha256"])
        read_back = context.get_records(
            project_id="owner-project", project_run_id=run_id,
            target_id="owner-target", source_kind="OWNER_DECISION_RECORD",
        )
        self.assertEqual([item["record_id"] for item in read_back], [reference["record_id"]])

    def test_owner_decision_reference_rejects_scope_digest_revocation_and_expiry(self):
        lifecycle, run_id, decision = self._create_owner_decision()
        context = ScientificContextStore(
            self.workflow, owner_decision_resolver=lifecycle
        )
        for project, run, target in (
            ("another-project", run_id, "owner-target"),
            ("owner-project", run_id, "another-target"),
            ("owner-project", "another-run", "owner-target"),
        ):
            with self.subTest(scope=(project, run, target)):
                with self.assertRaises(ContextValidationError):
                    context.record_owner_decision_reference(
                        project_id=project, project_run_id=run, target_id=target,
                        decision_record_id=decision["decision_record_id"],
                    )

        lifecycle.db.execute(
            "UPDATE scientific_decision_records SET record_sha256=? WHERE decision_record_id=?",
            ("0" * 64, decision["decision_record_id"]),
        )
        with self.assertRaises(ContextValidationError):
            context.record_owner_decision_reference(
                project_id="owner-project", project_run_id=run_id,
                target_id="owner-target",
                decision_record_id=decision["decision_record_id"],
            )

        revoked_lifecycle, revoked_run, revoked = self._create_owner_decision()
        revoked_context = ScientificContextStore(
            self.workflow, owner_decision_resolver=revoked_lifecycle
        )
        revoked_reference = revoked_context.record_owner_decision_reference(
            project_id="owner-project", project_run_id=revoked_run,
            target_id="owner-target",
            decision_record_id=revoked["decision_record_id"],
        )
        revoked_lifecycle.db.execute(
            "UPDATE scientific_decision_records SET status='REVOKED' WHERE decision_record_id=?",
            (revoked["decision_record_id"],),
        )
        with self.assertRaises(ContextValidationError):
            revoked_context.record_owner_decision_reference(
                project_id="owner-project", project_run_id=revoked_run,
                target_id="owner-target",
                decision_record_id=revoked["decision_record_id"],
            )
        with self.assertRaises(ContextValidationError):
            revoked_context.get_records(
                project_id="owner-project", project_run_id=revoked_run,
                target_id="owner-target", source_kind="OWNER_DECISION_RECORD",
            )

        expiry = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
        expired_lifecycle, expired_run, expired = self._create_owner_decision(
            expires_at=expiry
        )
        expired_context = ScientificContextStore(
            self.workflow, owner_decision_resolver=expired_lifecycle
        )
        expired_context.record_owner_decision_reference(
            project_id="owner-project", project_run_id=expired_run,
            target_id="owner-target",
            decision_record_id=expired["decision_record_id"],
        )
        future_now = datetime.now(timezone.utc).timestamp() + 3600
        with patch("pipeline_contracts.project_lifecycle.time.time", return_value=future_now):
            with self.assertRaises(ContextValidationError):
                expired_context.record_owner_decision_reference(
                    project_id="owner-project", project_run_id=expired_run,
                    target_id="owner-target",
                    decision_record_id=expired["decision_record_id"],
                )
            with self.assertRaises(ContextValidationError):
                expired_context.get_records(
                    project_id="owner-project", project_run_id=expired_run,
                    target_id="owner-target", source_kind="OWNER_DECISION_RECORD",
                )
        self.assertEqual(
            expired_lifecycle.owner_scientific_decision_record(
                expired["decision_record_id"]
            )["status"],
            "EXPIRED",
        )

    def test_revision_appends_new_version_and_preserves_old_digest(self):
        original = self.add_fact(value={"revision": 1}, source="source:profile")
        revised = self.context.revise_record(
            original["record_id"], value={"revision": 2}
        )
        self.assertEqual(revised["version"], 2)
        self.assertEqual(revised["supersedes_record_id"], original["record_id"])
        self.assertEqual(revised["value"], {"revision": 2})
        self.assertNotEqual(revised["record_sha256"], original["record_sha256"])
        history = self.context.get_records(
            project_id="project-a", project_run_id="run-a", target_id=None,
            field_paths=["method.setting"],
        )
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["record_sha256"], original["record_sha256"])
        self.assertEqual(history[0]["lifecycle_state"], "SUPERSEDED")
        self.assertEqual(history[1]["lifecycle_state"], "ACTIVE")
        events = self.context.get_events(
            project_id="project-a", project_run_id="run-a", target_id=None,
            record_id=original["record_id"],
        )
        self.assertEqual(
            [event["event_type"] for event in events],
            ["RECORD_CREATED", "RECORD_SUPERSEDED"],
        )
        self.assertTrue(all(event["event_sha256"] for event in events))

    def test_context_snapshot_is_versioned_and_digest_verified(self):
        self.add_fact(field="field.one", value=1)
        self.add_fact(field="field.two", value=2, source="source:two")
        snapshot = self.context.get_context(
            project_id="project-a", project_run_id="run-a", target_id=None
        )
        supplied = snapshot.pop("snapshot_sha256")
        import hashlib
        actual = hashlib.sha256(json.dumps(
            snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")).hexdigest()
        self.assertEqual(supplied, actual)
        self.assertEqual(snapshot["schema_version"], "1.0.0")
        self.assertEqual(snapshot["fields"]["field.one"]["status"], "FOUND")

    def test_caller_transaction_rollback_removes_record_and_creation_event(self):
        self.workflow._db.execute("BEGIN")
        record = self.add_fact(value="rolled-back", source="source:rollback")
        self.assertTrue(self.workflow._db.in_transaction)
        self.workflow._db.rollback()
        self.assertEqual(
            self.context.get_records(
                project_id="project-a", project_run_id="run-a", target_id=None,
                field_paths=["method.setting"],
            ),
            (),
        )
        self.assertIsNotNone(record["record_id"])

    def test_damaged_schema_and_record_fail_closed(self):
        record = self.add_fact()
        row = self.workflow._db.execute(
            "SELECT record_json FROM scientific_context_records WHERE record_id=?",
            (record["record_id"],),
        ).fetchone()
        tampered = json.loads(row["record_json"])
        tampered["value"] = "tampered without recomputing record digest"
        self.workflow._db.execute(
            "UPDATE scientific_context_records SET record_json=? WHERE record_id=?",
            (json.dumps(tampered, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
             record["record_id"]),
        )
        with self.assertRaises(CorruptContextRecordError):
            self.context.get_records(
                project_id="project-a", project_run_id="run-a", target_id=None
            )

        bad_path = Path(self.temp.name) / "partial-schema.sqlite"
        import sqlite3
        connection = sqlite3.connect(bad_path)
        try:
            connection.execute(
                "CREATE TABLE scientific_context_meta "
                "(singleton INTEGER PRIMARY KEY, schema_version TEXT NOT NULL)"
            )
            connection.commit()
        finally:
            connection.close()
        partial = WorkflowStore(bad_path)
        try:
            with self.assertRaises(ContextSchemaError):
                ScientificContextStore(partial)
        finally:
            partial.close()

    def test_validation_rejects_bad_digest_and_implicit_target_wildcard(self):
        with self.assertRaises(ContextValidationError):
            self.add_fact(dependencies={"source_sha256": "not-a-digest"})
        with self.assertRaises(ContextValidationError):
            self.context.add_record(
                project_id="project-a", target_id="target-a",
                field_path="field", value=1, source_kind="USER_ANSWER",
            )

    def test_multiple_processes_can_write_through_separate_workflow_connections(self):
        self.add_fact(field="bootstrap.field", value="initialized")
        processes = []
        for index in range(4):
            processes.append(subprocess.Popen(
                [sys.executable, "-c", _parallel_writer_code(), str(self.database_path), str(index)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ))
        output = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=90)
            self.assertEqual(process.returncode, 0, stderr)
            output.append(stdout.strip())
        self.assertEqual(len(set(output)), 4)
        for index in range(4):
            records = ScientificContextStore(self.workflow).get_records(
                project_id="project-parallel", project_run_id="run-parallel",
                target_id=f"target-{index}", field_paths=["context.concurrent"],
            )
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["value"], {"writer": index})


def _parallel_writer_code() -> str:
    return r'''
import sys
from pathlib import Path
from pipeline_contracts.workflow import WorkflowStore
from pipeline_contracts.scientific_context import ScientificContextStore
path = Path(sys.argv[1])
index = int(sys.argv[2])
workflow = WorkflowStore(path)
try:
    context = ScientificContextStore(workflow)
    record = context.add_record(
        project_id="project-parallel",
        project_run_id="run-parallel",
        target_id="target-" + str(index),
        field_path="context.concurrent",
        value={"writer": index},
        source_kind="RUNTIME_OBSERVATION",
        source_ref="synthetic-process-" + str(index),
    )
    print(record["record_id"])
finally:
    workflow.close()
'''


if __name__ == "__main__":
    unittest.main()
