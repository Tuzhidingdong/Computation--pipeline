from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pipeline_contracts.scientific_context import (
    ContextSchemaError,
    ContextValidationError,
    CorruptContextRecordError,
    ScientificContextStore,
    StaleDependencyError,
)
from pipeline_contracts.workflow import WorkflowStore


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
            trust_level="SOURCE_BACKED",
            confirmation_status="UNCONFIRMED",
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

    def test_user_answer_adapter_preserves_boundary_and_authenticated_actor(self):
        context = ScientificContextStore(
            self.workflow,
            actor_context={"actor_id": "authenticated-session-user", "trust_level": "AUTHENTICATED"},
        )
        answer = context.record_user_answer(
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
        self.assertEqual(answer["created_by"], "authenticated-session-user")
        self.assertEqual(answer["trust_level"], "AUTHENTICATED")
        self.assertEqual(answer["confirmation_status"], "UNCONFIRMED")
        self.assertEqual(answer["dependencies"]["parent_manifest_sha256"], "a" * 64)
        self.assertEqual(answer["dependencies"]["parent_planning_input_sha256"], "b" * 64)
        self.assertEqual(answer["source_metadata"]["question_id"], "question-7")
        stored = context.get_records(
            project_id="project-a", project_run_id="run-a", target_id="target-a",
            source_kind="USER_ANSWER", field_paths=["owner.provided_setting"],
        )
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["record_id"], answer["record_id"])
        self.assertEqual(
            context.get_records(
                project_id="project-a", project_run_id="run-a", target_id="target-a",
                source_kind="OWNER_DECISION_RECORD",
            ),
            (),
        )

        untrusted = ScientificContextStore(self.workflow).record_user_answer(
            project_id="project-a", project_run_id="run-a", target_id="target-a",
            field_path="owner.other_answer", original_answer="ordinary answer",
            normalized_value="ordinary answer",
        )
        self.assertEqual(untrusted["created_by"], None)
        self.assertEqual(untrusted["trust_level"], "UNVERIFIED")
        self.assertEqual(untrusted["confirmation_status"], "UNCONFIRMED")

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
        self.workflow._db.execute(
            "UPDATE scientific_context_records SET record_json=? WHERE record_id=?",
            ('{"broken":true}', self.add_fact()["record_id"]),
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
