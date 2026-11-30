from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from pipeline_contracts.calculation_plan import CalculationPlan, compile_initial_tasks
from pipeline_contracts.job_records import (
    JobRecordError,
    build_job_artifact_manifest,
    canonical_sha256,
    missing_lineage_fields,
)
from pipeline_contracts.workflow import WorkflowStore
from pipeline_contracts.models import AnalysisRequest, ArtifactRef, ContractError
from pipeline_contracts.real_workflow import RealCP2KWorkflowAdapter
from pipeline_contracts.project_lifecycle import ProjectLifecycle


def example_plan() -> CalculationPlan:
    return CalculationPlan.load(
        Path(__file__).parents[1] / "examples" / "cp2k_geo_opt_energy_plan.json"
    )


def source_context(plan: CalculationPlan) -> dict:
    return {
        "project_run_id": "project-run-source-001",
        "manifest_id": "manifest-source-001",
        "manifest_sha256": "c" * 64,
        "source_document_sha256": "d" * 64,
        "calculation_plan_id": plan.plan_id,
        "calculation_plan_sha256": plan.sha256,
        "model_artifact_id": "ART-STRUCTURE-001",
        "model_artifact_sha256": "a" * 64,
    }


def complete_members():
    return [
        {
            "artifact_id": "ART-STRUCTURE-001",
            "sha256": "a" * 64,
            "format_id": "xyz",
            "role": "structure",
            "size_bytes": 120,
            "parent_artifact_ids": [],
            "direction": "input",
        },
        {
            "artifact_id": "ART-CP2K-INPUT-001",
            "sha256": "b" * 64,
            "format_id": "cp2k_input",
            "role": "cp2k_input",
            "size_bytes": 4200,
            "parent_artifact_ids": ["ART-STRUCTURE-001"],
            "direction": "input",
        },
        {
            "artifact_id": "ART-CP2K-OUTPUT-001",
            "sha256": "e" * 64,
            "format_id": "cp2k_output",
            "role": "cp2k_output",
            "size_bytes": 8400,
            "parent_artifact_ids": ["ART-CP2K-INPUT-001"],
            "direction": "output",
        },
        {
            "artifact_id": "ART-OPTIMIZED-001",
            "sha256": "f" * 64,
            "format_id": "extxyz",
            "role": "optimized_structure",
            "size_bytes": 130,
            "parent_artifact_ids": ["ART-STRUCTURE-001", "ART-CP2K-INPUT-001"],
            "direction": "output",
        },
    ]


class JobArtifactManifestTests(unittest.TestCase):
    def _new_store_with_task(self, path: Path):
        plan = example_plan()
        store = WorkflowStore(path)
        run_id = store.create_run(plan, "real", job_context=source_context(plan))
        task = compile_initial_tasks(plan)[0]
        store.add_task(run_id, task)
        return plan, store, run_id, task

    def _bind_job(self, store: WorkflowStore, run_id: str, task: dict, job_id: str = "98765"):
        record_id = store.persist_submission_intent(
            run_id, task["task_id"],
            {"backend_id": "beilong", "remote_workdir": "/work/job-98765"},
        )
        store.persist_job_id(
            run_id, task["task_id"], job_id,
            {"backend_id": "beilong", "remote_workdir": "/work/job-98765"},
        )
        return record_id

    def test_mock_execution_cannot_persist_or_bind_real_job_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = example_plan()
            store = WorkflowStore(Path(tmp) / "mock.sqlite")
            self.addCleanup(store.close)
            run_id = store.create_run(plan, "mock", job_context=source_context(plan))
            task = compile_initial_tasks(plan)[0]
            store.add_task(run_id, task)
            with self.assertRaises(JobRecordError):
                store.persist_submission_intent(
                    run_id, task["task_id"], {"backend_id": "beilong"},
                )
            with self.assertRaises(JobRecordError):
                store.persist_job_id(
                    run_id, task["task_id"], "mock-job-1", {"backend_id": "beilong"},
                )
            self.assertEqual(store.job_records_for_task(run_id, task["task_id"]), [])

    def test_stable_record_and_complete_manifest_survive_sqlite_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "workflow.sqlite"
            plan = example_plan()
            store = WorkflowStore(db_path)
            run_id = store.create_run(plan, "real", job_context=source_context(plan))
            task = compile_initial_tasks(plan)[0]
            store.add_task(run_id, task)
            record_id = self._bind_job(store, run_id, task)
            self.assertTrue(record_id.startswith("jobrec-"))
            runtime = json.loads(store.task(run_id, task["task_id"])["result_json"])
            self.assertEqual(runtime["job_record_id"], record_id)
            self.assertEqual(runtime["workflow_run_id"], run_id)
            self.assertEqual(runtime["project_run_id"], "project-run-source-001")
            self.assertNotIn("new_job_submission", runtime)

            frozen = store.freeze_job_artifact_manifest(
                record_id,
                complete_members(),
                expected_output_roles=("cp2k_output", "optimized_structure"),
                selected_input_artifact_ids=("ART-CP2K-OUTPUT-001",),
            )
            self.assertTrue(frozen["manifest_ready"])
            self.assertTrue(frozen["provenance_complete"])
            self.assertTrue(frozen["job_record_ready"])
            self.assertEqual(len(frozen["job_artifacts"]), 4)
            self.assertEqual(frozen["job_artifact_manifest_sha256"], canonical_sha256(frozen["manifest"]))
            self.assertEqual(frozen["project_run_id"], "project-run-source-001")
            self.assertEqual(frozen["manifest_id"], "manifest-source-001")
            store.close()

            reopened = WorkflowStore(db_path)
            self.addCleanup(reopened.close)
            persisted = reopened.get_job_record(record_id)
            self.assertTrue(persisted["manifest_ready"])
            self.assertEqual(persisted["scheduler_job_id"], "98765")
            self.assertEqual(persisted["job_artifact_manifest_sha256"], frozen["job_artifact_manifest_sha256"])
            self.assertEqual(
                {item["artifact_id"] for item in persisted["job_artifacts"]},
                {"ART-STRUCTURE-001", "ART-CP2K-INPUT-001", "ART-CP2K-OUTPUT-001", "ART-OPTIMIZED-001"},
            )

    def test_invalid_source_lineage_hash_is_not_provenance_complete(self):
        plan = example_plan()
        context = source_context(plan)
        context["manifest_sha256"] = "bad-hash"
        missing = missing_lineage_fields(context)
        self.assertIn("manifest_sha256 (missing or invalid SHA-256)", missing)

    def test_missing_manifest_identity_is_allowed_with_content_addressed_lineage(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = example_plan()
            context = source_context(plan)
            context.pop("manifest_id", None)
            store = WorkflowStore(Path(tmp) / "state.sqlite")
            self.addCleanup(store.close)
            run_id = store.create_run(plan, "real", job_context=context)
            task = compile_initial_tasks(plan)[0]
            store.add_task(run_id, task)
            record_id = self._bind_job(store, run_id, task, "989")
            record = store.freeze_job_artifact_manifest(
                record_id, complete_members(),
                expected_output_roles=("cp2k_output", "optimized_structure"),
            )
            self.assertTrue(record["manifest_ready"])
            self.assertTrue(record["provenance_complete"])
            self.assertTrue(record["job_record_ready"])
            self.assertIsNone(record["manifest_id"])
            self.assertEqual(record["manifest_sha256"], "c" * 64)
            self.assertEqual(record["source_document_sha256"], "d" * 64)

    def test_frozen_manifest_is_immutable_and_digest_changes_with_membership(self):
        with tempfile.TemporaryDirectory() as tmp:
            _plan, store, run_id, task = self._new_store_with_task(Path(tmp) / "state.sqlite")
            self.addCleanup(store.close)
            record_id = self._bind_job(store, run_id, task)
            frozen = store.freeze_job_artifact_manifest(
                record_id, complete_members(),
                expected_output_roles=("cp2k_output", "optimized_structure"),
            )
            mutated = complete_members()
            mutated[-1]["sha256"] = "9" * 64
            with self.assertRaises(JobRecordError):
                store.freeze_job_artifact_manifest(
                    record_id, mutated,
                    expected_output_roles=("cp2k_output", "optimized_structure"),
                )
            self.assertEqual(
                store.get_job_record(record_id)["job_artifact_manifest_sha256"],
                frozen["job_artifact_manifest_sha256"],
            )

    def test_same_task_can_keep_distinct_scheduler_jobs_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            _plan, store, run_id, task = self._new_store_with_task(Path(tmp) / "state.sqlite")
            self.addCleanup(store.close)
            first_id = self._bind_job(store, run_id, task, "111")
            store.update_job_record_status(first_id, "FAILED_PERMANENT", "terminal scheduler failure")

            second_id = store.persist_submission_intent(
                run_id, task["task_id"],
                {"backend_id": "beilong", "remote_workdir": "/work/job-222"},
                new_submission=True,
            )
            self.assertNotEqual(first_id, second_id)
            store.persist_job_id(
                run_id, task["task_id"], "222",
                {"backend_id": "beilong", "remote_workdir": "/work/job-222"},
            )
            records = store.job_records_for_task(run_id, task["task_id"])
            self.assertEqual({item["scheduler_job_id"] for item in records}, {"111", "222"})
            self.assertEqual({item["job_record_id"] for item in records}, {first_id, second_id})

    def test_explicit_new_job_authorization_preserves_history_and_prepared_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            _plan, store, run_id, task = self._new_store_with_task(Path(tmp) / "state.sqlite")
            self.addCleanup(store.close)
            first_id = self._bind_job(store, run_id, task, "501")
            store.update_job_record_status(first_id, "FAILED_PERMANENT", "terminal application failure")
            store.update_task(
                run_id, task["task_id"], "FAILED_PERMANENT",
                result={
                    "job_record_id": first_id,
                    "job_id": "501",
                    "execution_mode": "real",
                    "prepared_input_handoff": {"input_artifact_id": "ART-INPUT"},
                },
                merge_result=False,
            )

            records = store.authorize_new_job_submission(run_id, task["task_id"])
            self.assertEqual(len(records), 1)
            row = store.task(run_id, task["task_id"])
            self.assertEqual(row["status"], "READY")
            self.assertIsNone(row["job_id"])
            runtime = json.loads(row["result_json"])
            self.assertTrue(runtime["new_job_submission"])
            self.assertEqual(runtime["previous_job_record_id"], first_id)
            self.assertEqual(runtime["prepared_input_handoff"]["input_artifact_id"], "ART-INPUT")

            second_id = store.persist_submission_intent(
                run_id, task["task_id"],
                {"backend_id": "beilong", "remote_workdir": "/work/job-502"},
                new_submission=runtime.pop("new_job_submission"),
            )
            retry_runtime = json.loads(store.task(run_id, task["task_id"])["result_json"])
            self.assertNotIn("new_job_submission", retry_runtime)
            self.assertEqual(retry_runtime["workflow_run_id"], run_id)
            store.persist_job_id(
                run_id, task["task_id"], "502",
                {"backend_id": "beilong", "remote_workdir": "/work/job-502"},
            )
            self.assertNotEqual(first_id, second_id)
            all_records = store.job_records_for_task(run_id, task["task_id"])
            self.assertEqual({item["scheduler_job_id"] for item in all_records}, {"501", "502"})
            self.assertEqual(store.job_record_for_task(run_id, task["task_id"])["job_record_id"], second_id)

    def test_new_job_authorization_rejects_unresolved_or_successful_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            _plan, store, run_id, task = self._new_store_with_task(Path(tmp) / "state.sqlite")
            self.addCleanup(store.close)
            record_id = self._bind_job(store, run_id, task, "601")
            with self.assertRaises(JobRecordError):
                store.authorize_new_job_submission(run_id, task["task_id"])
            store.freeze_job_artifact_manifest(
                record_id, complete_members(),
                expected_output_roles=("cp2k_output", "optimized_structure"),
            )
            with self.assertRaises(JobRecordError):
                store.authorize_new_job_submission(run_id, task["task_id"])

    def test_new_submission_is_blocked_while_previous_job_is_unresolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            _plan, store, run_id, task = self._new_store_with_task(Path(tmp) / "state.sqlite")
            self.addCleanup(store.close)
            self._bind_job(store, run_id, task, "333")
            with self.assertRaises(JobRecordError):
                store.persist_submission_intent(
                    run_id, task["task_id"],
                    {"backend_id": "beilong"}, new_submission=True,
                )

    def test_missing_or_invalid_registry_members_fail_closed(self):
        ref = {
            "job_record_id": "jobrec-1",
            "scheduler_job_id": "123",
            "workflow_run_id": "wf-1",
            "project_run_id": "project-1",
            "task_id": "task-1",
            "stage_id": "GEO_OPT",
            "backend_id": "beilong",
        }
        good = complete_members()
        first, _digest = build_job_artifact_manifest(ref, good)
        reversed_manifest, reversed_digest = build_job_artifact_manifest(ref, list(reversed(good)))
        self.assertEqual(first, reversed_manifest)
        self.assertEqual(_digest, reversed_digest)

        duplicate = good + [dict(good[0])]
        with self.assertRaises(JobRecordError):
            build_job_artifact_manifest(ref, duplicate)

        cross_job = [dict(item) for item in good]
        cross_job[0]["job_reference"] = {**ref, "scheduler_job_id": "other-job"}
        with self.assertRaises(JobRecordError):
            build_job_artifact_manifest(ref, cross_job)

        missing_size = [dict(item) for item in good]
        missing_size[0]["size_bytes"] = None
        with self.assertRaises(JobRecordError):
            build_job_artifact_manifest(ref, missing_size)

        unknown_role = [dict(item) for item in good]
        unknown_role[0]["role"] = "guessed_from_filename"
        with self.assertRaises(JobRecordError):
            build_job_artifact_manifest(ref, unknown_role)

        missing_format = [dict(item) for item in good]
        missing_format[0]["format_id"] = ""
        with self.assertRaises(JobRecordError):
            build_job_artifact_manifest(ref, missing_format)

        invalid_hash = [dict(item) for item in good]
        invalid_hash[0]["sha256"] = "not-a-sha"
        with self.assertRaises(JobRecordError):
            build_job_artifact_manifest(ref, invalid_hash)

        missing_identity = dict(ref)
        missing_identity.pop("workflow_run_id")
        with self.assertRaises(JobRecordError):
            build_job_artifact_manifest(missing_identity, good)

        wrong_selected_input = ["ART-NOT-IN-THIS-JOB"]
        with self.assertRaises(JobRecordError):
            build_job_artifact_manifest(ref, good, selected_input_artifact_ids=wrong_selected_input)

    def test_legacy_sqlite_schema_migration_preserves_run_task_attempt_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "old-workflow.sqlite"
            plan = example_plan()
            now = 1_800_000_000.0
            connection = sqlite3.connect(db_path)
            connection.executescript("""
                CREATE TABLE workflow_runs(
                  run_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, plan_hash TEXT NOT NULL,
                  plan_json TEXT NOT NULL, status TEXT NOT NULL, execution_mode TEXT NOT NULL,
                  created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE workflow_tasks(
                  run_id TEXT NOT NULL, task_id TEXT NOT NULL, stage_id TEXT NOT NULL,
                  operation TEXT NOT NULL, dependencies_json TEXT NOT NULL, task_json TEXT NOT NULL,
                  status TEXT NOT NULL, job_id TEXT, result_json TEXT, error TEXT,
                  updated_at REAL NOT NULL, PRIMARY KEY(run_id,task_id),
                  FOREIGN KEY(run_id) REFERENCES workflow_runs(run_id)
                );
                CREATE TABLE workflow_attempts(
                  run_id TEXT NOT NULL, task_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
                  started_at REAL NOT NULL, finished_at REAL, status TEXT NOT NULL,
                  job_id TEXT, diagnostics_json TEXT NOT NULL,
                  PRIMARY KEY(run_id,task_id,attempt_id),
                  FOREIGN KEY(run_id,task_id) REFERENCES workflow_tasks(run_id,task_id)
                );
                CREATE TABLE workflow_events(
                  event_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                  task_id TEXT, event TEXT NOT NULL, payload_json TEXT NOT NULL,
                  created_at REAL NOT NULL
                );
                CREATE TABLE workflow_locks(
                  run_id TEXT PRIMARY KEY, owner_token TEXT NOT NULL, owner_pid INTEGER NOT NULL,
                  acquired_at REAL NOT NULL, FOREIGN KEY(run_id) REFERENCES workflow_runs(run_id)
                );
            """)
            run_id = "wf-legacy-001"
            task = compile_initial_tasks(plan)[0]
            connection.execute(
                "INSERT INTO workflow_runs VALUES(?,?,?,?,?,?,?,?)",
                (run_id,plan.plan_id,plan.sha256,json.dumps(plan.as_dict()),"RUNNING","real",now,now),
            )
            connection.execute(
                "INSERT INTO workflow_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (run_id,task["task_id"],task["stage_id"],task["operation"],
                 json.dumps(task.get("dependencies",[])),json.dumps(task),"RUNNING",
                 "legacy-777",json.dumps({"submission_intent":True}),None,now),
            )
            connection.execute(
                "INSERT INTO workflow_attempts VALUES(?,?,?,?,?,?,?,?)",
                (run_id,task["task_id"],"attempt-1",now,None,"RUNNING","legacy-777","[]"),
            )
            connection.execute(
                "INSERT INTO workflow_events(run_id,task_id,event,payload_json,created_at) VALUES(?,?,?,?,?)",
                (run_id,task["task_id"],"SUBMITTED",json.dumps({"job_id":"legacy-777"}),now),
            )
            connection.commit()
            connection.close()

            store = WorkflowStore(db_path)
            self.addCleanup(store.close)
            self.assertEqual(store.run_info(run_id)["status"], "RUNNING")
            loaded_task = store.task(run_id, task["task_id"])
            self.assertEqual(loaded_task["job_id"], "legacy-777")
            legacy_attempt = store._db.execute(
                "SELECT job_id FROM workflow_attempts WHERE run_id=? AND task_id=?",
                (run_id,task["task_id"]),
            ).fetchone()
            self.assertEqual(legacy_attempt["job_id"], "legacy-777")
            self.assertEqual(store.events(run_id)[0]["event"], "SUBMITTED")
            self.assertTrue(store.run_job_context(run_id)["missing_lineage"])
            attempt_id = store.attempt_start(run_id, task["task_id"], "legacy-777")
            self.assertTrue(attempt_id)
            store.event(run_id, task["task_id"], "MIGRATION_READ_WRITE_CHECK", {})
            self.assertEqual(store.events(run_id)[-1]["event"], "MIGRATION_READ_WRITE_CHECK")

    def test_registry_descriptor_uses_only_official_artifact_id_lookup_and_verifies_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifact = root / "managed-object.bin"
            content = b"registered bytes only"
            artifact.write_bytes(content)
            digest = hashlib.sha256(content).hexdigest()
            record = {
                "artifact_id": "ART-REGISTRY-001",
                "sha256": digest,
                "format_id": "cp2k_input",
                "size_bytes": len(content),
                "parent_artifact_ids": ["ART-PARENT-001"],
            }
            calls = []
            adapter = object.__new__(RealCP2KWorkflowAdapter)
            adapter.da_project_root = root
            adapter.da_api = SimpleNamespace(
                load_artifact_record=lambda project_root, artifact_id: (
                    calls.append((project_root, artifact_id)) or dict(record)
                )
            )
            adapter.da = SimpleNamespace(
                resolve_artifact_path=lambda artifact_ref: artifact
            )
            member = adapter._registered_job_artifact(
                {"artifact_id": "ART-REGISTRY-001", "sha256": digest},
                role="cp2k_input",
                direction="input",
            )
            self.assertEqual(calls, [(str(root), "ART-REGISTRY-001")])
            self.assertEqual(member["format_id"], "cp2k_input")
            self.assertEqual(member["size_bytes"], len(content))
            self.assertEqual(member["parent_artifact_ids"], ["ART-PARENT-001"])

            with self.assertRaises(Exception):
                adapter._registered_job_artifact(
                    {"artifact_id": "ART-REGISTRY-001", "sha256": "0" * 64},
                    role="cp2k_input",
                    direction="input",
                )
            artifact.write_bytes(b"registered bytes onlY")
            with self.assertRaises(Exception):
                adapter._registered_job_artifact(
                    {"artifact_id": "ART-REGISTRY-001", "sha256": digest},
                    role="cp2k_input",
                    direction="input",
                )

    def test_project_lifecycle_maps_only_persisted_source_lineage(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkflowStore(Path(tmp) / "state.sqlite")
            self.addCleanup(store.close)
            lifecycle = ProjectLifecycle(store)
            plan = example_plan()
            manifest_sha = "c" * 64
            source_sha = "d" * 64
            model_sha = "a" * 64
            run_id = lifecycle.create(
                "project-contract-test",
                {
                    "manifest_id": "manifest-from-persisted-source",
                    "source_document": {"sha256": source_sha},
                },
            )
            lifecycle.transition(run_id, "DOCX_INGEST", "COMPLETED", outputs={
                "source_sha256": source_sha,
            })
            lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED", outputs={
                "manifest_sha256": manifest_sha,
            })
            for stage in ("EVIDENCE_REVIEW", "MODEL_GENERATE", "MODEL_VALIDATE", "MODEL_REVIEW"):
                lifecycle.transition(run_id, stage, "COMPLETED", outputs={})
            lifecycle.transition(run_id, "MODEL_APPROVAL", "COMPLETED", outputs={
                "artifact_id": "ART-MODEL-SOURCE",
                "structure_sha256": model_sha,
            })
            lifecycle.transition(run_id, "MODEL_ARTIFACT_FREEZE", "COMPLETED", outputs={
                "artifact_id": "ART-MODEL-SOURCE",
                "sha256": model_sha,
            })

            context = lifecycle.job_record_context(run_id, plan)
            self.assertEqual(context["project_run_id"], run_id)
            self.assertEqual(context["manifest_id"], "manifest-from-persisted-source")
            self.assertEqual(context["manifest_sha256"], manifest_sha)
            self.assertEqual(context["source_document_sha256"], source_sha)
            self.assertEqual(context["calculation_plan_id"], plan.plan_id)
            self.assertEqual(context["calculation_plan_sha256"], plan.sha256)
            self.assertEqual(context["model_artifact_id"], "ART-MODEL-SOURCE")
            self.assertEqual(context["model_artifact_sha256"], model_sha)

            missing_id_run = lifecycle.create(
                "project-contract-test",
                {"source_document": {"sha256": source_sha}},
            )
            self.assertIsNone(lifecycle.job_record_context(missing_id_run, plan)["manifest_id"])

    def test_project_lifecycle_blocks_conflicting_original_docx_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkflowStore(Path(tmp) / "state.sqlite")
            self.addCleanup(store.close)
            lifecycle = ProjectLifecycle(store)
            plan = example_plan()
            run_id = lifecycle.create(
                "project-contract-conflict",
                {"source_document": {"sha256": "d" * 64}},
            )
            lifecycle.transition(run_id, "DOCX_INGEST", "COMPLETED", outputs={
                "source_sha256": "e" * 64,
            })
            context = lifecycle.job_record_context(run_id, plan)
            self.assertIsNone(context["source_document_sha256"])
            self.assertTrue(context["lineage_conflicts"])
            missing = missing_lineage_fields(context)
            self.assertTrue(any(item.startswith("lineage conflict:") for item in missing))

    def test_create_run_joins_existing_transaction_without_nested_begin(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkflowStore(Path(tmp) / "state.sqlite")
            self.addCleanup(store.close)
            plan = example_plan()
            store._db.execute("BEGIN IMMEDIATE")
            run_id = store.create_run(plan, "real", job_context=source_context(plan))
            self.assertTrue(store._db.in_transaction)
            store.add_task(run_id, compile_initial_tasks(plan)[0])
            store._db.execute("COMMIT")
            self.assertEqual(store.run_info(run_id)["plan_id"], plan.plan_id)
            self.assertEqual(len(store.tasks(run_id)), 1)

    def test_legacy_run_context_is_backfilled_without_fabricated_lineage(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.sqlite"
            plan = example_plan()
            store = WorkflowStore(db_path)
            run_id = store.create_run(plan, "real")
            store._db.execute(
                "DELETE FROM workflow_run_job_contexts WHERE workflow_run_id=?",
                (run_id,),
            )
            store.close()

            reopened = WorkflowStore(db_path)
            self.addCleanup(reopened.close)
            context = reopened.run_job_context(run_id)
            self.assertEqual(context["context"]["calculation_plan_id"], plan.plan_id)
            self.assertEqual(context["context"]["calculation_plan_sha256"], plan.sha256)
            self.assertIsNone(context["context"]["project_run_id"])
            self.assertIn("project_run_id", context["missing_lineage"])

    def test_analysis_request_carries_same_job_manifest_and_checks_selected_inputs(self):
        reference = {
            "job_record_id": "jobrec-analysis-1",
            "scheduler_job_id": "4242",
            "workflow_run_id": "wf-analysis-1",
            "project_run_id": "project-analysis-1",
            "task_id": "geo-opt-task",
            "stage_id": "GEO_OPT",
            "backend_id": "beilong",
        }
        members, digest = build_job_artifact_manifest(
            reference, complete_members(),
            selected_input_artifact_ids=("ART-CP2K-OUTPUT-001",),
        )
        request = AnalysisRequest(
            task_id="energy-analysis",
            operation="dft.artifact.read",
            input_artifacts=(
                ArtifactRef(
                    artifact_id="ART-CP2K-OUTPUT-001",
                    sha256="e" * 64,
                    format_id="cp2k_output",
                    size_bytes=8400,
                    parent_artifact_ids=("ART-CP2K-INPUT-001",),
                ),
            ),
            analysis_task={"operation_id": "dft.artifact.read"},
            upstream_job_reference="4242",
            job_record_id=reference["job_record_id"],
            job_artifacts=tuple(members["artifacts"]),
            job_artifact_manifest_sha256=digest,
            job_reference=reference,
            operation_version="1.0.0",
            producer_provenance={
                "project_run_id": "project-analysis-1",
                "manifest_id": "manifest-analysis-1",
                "manifest_sha256": "c" * 64,
                "source_document_sha256": "d" * 64,
                "calculation_plan_id": "plan-analysis-1",
                "calculation_plan_sha256": "e" * 64,
                "model_artifact_id": "ART-MODEL-1",
                "model_artifact_sha256": "a" * 64,
            },
        )
        self.assertEqual(request.job_record_id, reference["job_record_id"])
        self.assertEqual(request.job_artifact_manifest_sha256, digest)

        with self.assertRaises(ContractError):
            AnalysisRequest(
                task_id="energy-analysis",
                operation="dft.artifact.read",
                input_artifacts=(
                    ArtifactRef(
                        artifact_id="ART-CP2K-OUTPUT-001",
                        sha256="e" * 64,
                        format_id="cp2k_output",
                    size_bytes=8400,
                    parent_artifact_ids=("ART-CP2K-INPUT-001",),
                    ),
                ),
                analysis_task={"operation_id": "dft.artifact.read"},
                upstream_job_reference="4242",
                job_record_id=reference["job_record_id"],
                job_artifacts=tuple(members["artifacts"]),
                job_artifact_manifest_sha256="0" * 64,
                job_reference=reference,
                operation_version="1.0.0",
                producer_provenance={
                    "project_run_id": "project-analysis-1",
                    "manifest_id": "manifest-analysis-1",
                    "manifest_sha256": "c" * 64,
                    "source_document_sha256": "d" * 64,
                    "calculation_plan_id": "plan-analysis-1",
                    "calculation_plan_sha256": "e" * 64,
                    "model_artifact_id": "ART-MODEL-1",
                    "model_artifact_sha256": "a" * 64,
                },
            )

        with self.assertRaises(ContractError):
            AnalysisRequest(
                task_id="energy-analysis",
                operation="dft.artifact.read",
                input_artifacts=(
                    ArtifactRef(
                        artifact_id="ART-CP2K-OUTPUT-001",
                        sha256="e" * 64,
                        format_id="cp2k_output",
                    size_bytes=8400,
                    parent_artifact_ids=("ART-CP2K-INPUT-001",),
                    ),
                ),
                analysis_task={"operation_id": "dft.artifact.read"},
                upstream_job_reference="4242",
                job_record_id=reference["job_record_id"],
                job_artifacts=tuple(members["artifacts"]),
                job_artifact_manifest_sha256=digest,
                job_reference=reference,
                operation_version="1.0.0",
                producer_provenance={"project_run_id": "project-analysis-1"},
            )

        with self.assertRaises(ContractError):
            AnalysisRequest(
                task_id="energy-analysis",
                operation="dft.artifact.read",
                input_artifacts=(ArtifactRef(artifact_id="ART-OTHER-JOB"),),
                analysis_task={"operation_id": "dft.artifact.read"},
                job_record_id=reference["job_record_id"],
                job_artifacts=tuple(members["artifacts"]),
                job_artifact_manifest_sha256=digest,
                job_reference=reference,
                operation_version="1.0.0",
                producer_provenance={
                    "project_run_id": "project-analysis-1",
                    "manifest_id": "manifest-analysis-1",
                    "manifest_sha256": "c" * 64,
                    "source_document_sha256": "d" * 64,
                    "calculation_plan_id": "plan-analysis-1",
                    "calculation_plan_sha256": "e" * 64,
                    "model_artifact_id": "ART-MODEL-1",
                    "model_artifact_sha256": "a" * 64,
                },
            )

    def test_legacy_submission_recovery_is_never_marked_manifest_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            _plan, store, run_id, task = self._new_store_with_task(Path(tmp) / "legacy.sqlite")
            self.addCleanup(store.close)
            store.update_task(
                run_id, task["task_id"], "SUBMITTING",
                result={"submission_intent": True, "execution_mode": "real"},
            )
            record_id = store.persist_job_id(
                run_id, task["task_id"], "legacy-123", {"backend_id": "beilong"},
            )
            record = store.get_job_record(record_id)
            self.assertEqual(record["status"], "LEGACY_SUBMISSION_RECOVERED")
            with self.assertRaises(JobRecordError):
                store.freeze_job_artifact_manifest(record_id, complete_members())


if __name__ == "__main__":
    unittest.main()
