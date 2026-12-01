"""Project stages persisted in the existing WorkflowStore SQLite ledger."""
from __future__ import annotations
from pathlib import Path
from typing import Any, Mapping
import json
import time
import uuid

from .workflow import WorkflowStore
from .calculation_plan import CalculationPlan
from projects.corr_dft_v4_1.model_plugin.approval import verify_approval_record, verify_approval_record_integrity

PROJECT_STAGES = (
    "DOCX_INGEST", "PLAN_COMPILE", "EVIDENCE_REVIEW", "MODEL_GENERATE",
    "MODEL_VALIDATE", "MODEL_REVIEW", "MODEL_APPROVAL", "MODEL_ARTIFACT_FREEZE",
    "CALCULATION_PLAN", "WORKFLOW_EXECUTION", "RESULT_DELIVERY",
)
PROJECT_STATES = {"PENDING", "RUNNING", "BLOCKED", "FAILED", "COMPLETED", "AWAITING_APPROVAL"}


class ProjectLifecycle:
    """Project-stage records share the WorkflowStore database; no second ledger is created."""
    def __init__(self, workflow_store: WorkflowStore):
        self.store = workflow_store
        self.db = workflow_store._db
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS project_lifecycle_runs(
          project_run_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, manifest_json TEXT,
          status TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS project_lifecycle_tasks(
          project_run_id TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL,
          input_json TEXT NOT NULL, output_json TEXT, error TEXT, updated_at REAL NOT NULL,
          PRIMARY KEY(project_run_id, stage),
          FOREIGN KEY(project_run_id) REFERENCES project_lifecycle_runs(project_run_id)
        );
        CREATE TABLE IF NOT EXISTS model_approval_records(
          project_run_id TEXT NOT NULL, candidate_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
          structure_sha256 TEXT NOT NULL, record_json TEXT NOT NULL, created_at REAL NOT NULL,
          PRIMARY KEY(project_run_id, candidate_id),
          FOREIGN KEY(project_run_id) REFERENCES project_lifecycle_runs(project_run_id)
        );
        CREATE TABLE IF NOT EXISTS scientific_research_dossiers(
          project_run_id TEXT NOT NULL, dossier_id TEXT NOT NULL, dossier_sha256 TEXT NOT NULL,
          json_path TEXT NOT NULL, markdown_path TEXT NOT NULL, metadata_json TEXT NOT NULL,
          created_at REAL NOT NULL, PRIMARY KEY(project_run_id, dossier_id),
          FOREIGN KEY(project_run_id) REFERENCES project_lifecycle_runs(project_run_id)
        );
        CREATE TABLE IF NOT EXISTS scientific_decision_records(
          decision_record_id TEXT PRIMARY KEY, project_run_id TEXT NOT NULL, decision_id TEXT NOT NULL,
          issue_id TEXT NOT NULL, field_path TEXT NOT NULL, option_id TEXT NOT NULL,
          selected_value_json TEXT NOT NULL, approved_by TEXT NOT NULL, approved_at REAL NOT NULL,
          rationale TEXT NOT NULL, dossier_id TEXT NOT NULL, dossier_sha256 TEXT NOT NULL,
          evidence_ids_json TEXT NOT NULL, new_project_run_id TEXT,
          status TEXT NOT NULL,
          UNIQUE(project_run_id, decision_id),
          FOREIGN KEY(project_run_id) REFERENCES project_lifecycle_runs(project_run_id)
        );
        """)
        # Additive migration: extend the existing WorkflowStore decision ledger.
        existing_columns = {
            str(row["name"]) for row in self.db.execute(
                "PRAGMA table_info(scientific_decision_records)"
            ).fetchall()
        }
        owner_columns = {
            "record_kind": "TEXT", "target_id": "TEXT",
            "owner_identity": "TEXT", "owner_authority": "TEXT",
            "source_refs_json": "TEXT", "context_refs_json": "TEXT",
            "record_sha256": "TEXT", "record_json": "TEXT",
            "created_at": "REAL", "revoked_at": "REAL",
            "revoked_by": "TEXT", "revocation_reason": "TEXT",
        }
        for column, column_type in owner_columns.items():
            if column not in existing_columns:
                self.db.execute(
                    f"ALTER TABLE scientific_decision_records ADD COLUMN {column} {column_type}"
                )
        self.db.execute(
            "UPDATE scientific_decision_records SET record_kind='DOSSIER' WHERE record_kind IS NULL"
        )
        self.db.execute(
            "UPDATE scientific_decision_records SET created_at=approved_at WHERE created_at IS NULL"
        )
        # The application-level duplicate check gives a useful error; this
        # partial unique index also closes the concurrent-submit race.
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_owner_decision_active_scope "
            "ON scientific_decision_records(project_run_id, target_id, field_path) "
            "WHERE record_kind='OWNER' AND status='APPROVED'"
        )

        # Cross-Run prebuilt candidate handoffs are a separate append-only
        # ledger. They must not masquerade as MODEL_GENERATE/MODEL_VALIDATE
        # stage completion or as model approval records.
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS prebuilt_candidate_import_records(
          project_run_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
          record_sha256 TEXT NOT NULL, record_json TEXT NOT NULL,
          created_at REAL NOT NULL,
          PRIMARY KEY(project_run_id, candidate_id),
          FOREIGN KEY(project_run_id) REFERENCES project_lifecycle_runs(project_run_id)
        );
        CREATE TABLE IF NOT EXISTS prebuilt_candidate_review_records(
          project_run_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
          record_sha256 TEXT NOT NULL, record_json TEXT NOT NULL,
          created_at REAL NOT NULL,
          PRIMARY KEY(project_run_id, candidate_id),
          FOREIGN KEY(project_run_id) REFERENCES project_lifecycle_runs(project_run_id)
        );
        """)

    def discard_created_run(self, run_id: str) -> None:
        """Rollback a partially-created Project Run before it becomes externally usable."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            exists = self.db.execute(
                "SELECT 1 FROM project_lifecycle_runs WHERE project_run_id=?",
                (run_id,),
            ).fetchone()
            if exists is None:
                self.db.execute("COMMIT")
                return
            protected_tables = (
                ("model_approval_records", "project_run_id"),
                ("scientific_research_dossiers", "project_run_id"),
                ("scientific_decision_records", "project_run_id"),
            )
            for table, column in protected_tables:
                row = self.db.execute(
                    f"SELECT 1 FROM {table} WHERE {column}=? LIMIT 1",
                    (run_id,),
                ).fetchone()
                if row is not None:
                    raise RuntimeError(
                        f"refusing creation rollback for {run_id}: {table} already contains durable records"
                    )
            self.db.execute(
                "DELETE FROM project_lifecycle_tasks WHERE project_run_id=?",
                (run_id,),
            )
            self.db.execute(
                "DELETE FROM workflow_events WHERE run_id=?",
                (run_id,),
            )
            self.db.execute(
                "DELETE FROM project_lifecycle_runs WHERE project_run_id=?",
                (run_id,),
            )
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def create(self, project_id: str, manifest: Mapping[str, Any]) -> str:
        run_id = "project-" + uuid.uuid4().hex[:16]
        now = time.time()
        payload = json.dumps(dict(manifest), ensure_ascii=False, sort_keys=True)
        self.db.execute("INSERT INTO project_lifecycle_runs VALUES(?,?,?,?,?,?)",
                        (run_id, project_id, payload, "PENDING", now, now))
        for stage in PROJECT_STAGES:
            self.db.execute("INSERT INTO project_lifecycle_tasks VALUES(?,?,?,?,?,?,?)",
                            (run_id, stage, "PENDING", "{}", None, None, now))
        self.store.event(run_id, None, "PROJECT_LIFECYCLE_CREATED",
                         {"project_id": project_id, "stages": list(PROJECT_STAGES)})
        return run_id

    def run_info(self, run_id: str) -> dict:
        row = self.db.execute(
            "SELECT * FROM project_lifecycle_runs WHERE project_run_id=?", (run_id,)
        ).fetchone()
        if row is None:
            raise KeyError(run_id)
        result = dict(row)
        result["manifest"] = json.loads(result.pop("manifest_json") or "{}")
        return result

    def manifest(self, run_id: str) -> dict:
        return self.run_info(run_id)["manifest"]

    def update_manifest(self, run_id: str, manifest: Mapping[str, Any]) -> None:
        self.db.execute(
            "UPDATE project_lifecycle_runs SET manifest_json=?,updated_at=? WHERE project_run_id=?",
            (json.dumps(dict(manifest), ensure_ascii=False, sort_keys=True), time.time(), run_id),
        )
        self.store.event(run_id, None, "PROJECT_MANIFEST_UPDATED",
                         {"manifest_keys": sorted(manifest.keys())})

    def stages(self, run_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM project_lifecycle_tasks WHERE project_run_id=? ORDER BY rowid",
            (run_id,),
        ).fetchall()
        if not rows:
            raise KeyError(run_id)
        result = []
        for raw in rows:
            item = dict(raw)
            item["inputs"] = json.loads(item.pop("input_json") or "{}")
            item["outputs"] = json.loads(item.pop("output_json") or "{}")
            result.append(item)
        return result

    def stage(self, run_id: str, name: str) -> dict:
        for item in self.stages(run_id):
            if item["stage"] == name:
                return item
        raise KeyError(f"{run_id}:{name}")

    def transition(self, run_id: str, stage: str, status: str, *,
                   inputs: Mapping[str, Any] | None = None,
                   outputs: Mapping[str, Any] | None = None, error: str | None = None):
        if stage not in PROJECT_STAGES or status not in PROJECT_STATES:
            raise ValueError("unknown project stage or status")
        row = self.db.execute(
            "SELECT stage FROM project_lifecycle_tasks WHERE project_run_id=? AND stage=?",
            (run_id, stage),
        ).fetchone()
        if row is None:
            raise KeyError(f"{run_id}:{stage}")
        stage_index = PROJECT_STAGES.index(stage)
        if stage_index:
            previous = self.db.execute(
                "SELECT status FROM project_lifecycle_tasks WHERE project_run_id=? AND stage=?",
                (run_id, PROJECT_STAGES[stage_index - 1]),
            ).fetchone()
            if previous is None or (previous["status"] != "COMPLETED" and status != "BLOCKED"):
                raise RuntimeError(f"{stage} is blocked until {PROJECT_STAGES[stage_index - 1]} completes")
        self.db.execute(
            "UPDATE project_lifecycle_tasks SET status=?,input_json=?,output_json=?,error=?,updated_at=? "
            "WHERE project_run_id=? AND stage=?",
            (status, json.dumps(dict(inputs or {}), ensure_ascii=False),
             json.dumps(dict(outputs or {}), ensure_ascii=False) if outputs is not None else None,
             error, time.time(), run_id, stage),
        )
        run_status = "AWAITING_APPROVAL" if status == "AWAITING_APPROVAL" else (
            "BLOCKED" if status == "BLOCKED" else "FAILED" if status == "FAILED"
            else "COMPLETED" if stage == PROJECT_STAGES[-1] and status == "COMPLETED"
            else "RUNNING"
        )
        self.db.execute("UPDATE project_lifecycle_runs SET status=?,updated_at=? WHERE project_run_id=?",
                        (run_status, time.time(), run_id))
        self.store.event(run_id, stage, status, {"inputs": dict(inputs or {}),
                                                "outputs": dict(outputs or {}), "error": error})

    def freeze_approval(
        self, run_id: str, record: Mapping[str, Any], *,
        additional_outputs: Mapping[str, Any] | None = None,
    ):
        if not verify_approval_record_integrity(record):
            raise ValueError("model approval record or Data_analysis ArtifactRef integrity is invalid")
        approval_stage = self.db.execute(
            "SELECT status FROM project_lifecycle_tasks WHERE project_run_id=? AND stage='MODEL_APPROVAL'",
            (run_id,),
        ).fetchone()
        if approval_stage is None or approval_stage["status"] != "AWAITING_APPROVAL":
            raise RuntimeError("model approval can only be frozen from AWAITING_APPROVAL")
        self.db.execute(
            "INSERT INTO model_approval_records VALUES(?,?,?,?,?,?)",
            (run_id, record["candidate_id"], record["artifact_id"], record["structure_sha256"],
             json.dumps(dict(record), sort_keys=True, ensure_ascii=False), time.time()),
        )
        approval_outputs = self.stage(run_id, "MODEL_APPROVAL")["outputs"]
        approval_outputs.update(dict(record))
        self.transition(run_id, "MODEL_APPROVAL", "COMPLETED", outputs=approval_outputs)
        freeze_outputs = self.stage(run_id, "MODEL_ARTIFACT_FREEZE")["outputs"]
        freeze_outputs.update({"artifact_id": record["artifact_id"],
                               "sha256": record["structure_sha256"]})
        freeze_outputs.update(dict(additional_outputs or {}))
        self.transition(run_id, "MODEL_ARTIFACT_FREEZE", "COMPLETED", outputs=freeze_outputs)

    def approval(self, run_id: str, candidate_id: str) -> dict:
        row = self.db.execute(
            "SELECT record_json FROM model_approval_records WHERE project_run_id=? AND candidate_id=?",
            (run_id, candidate_id),
        ).fetchone()
        if row is None:
            raise KeyError(f"no frozen approval for candidate {candidate_id}")
        return json.loads(row["record_json"])

    def persist_research_dossier(self, run_id: str, dossier_id: str, dossier_sha256: str,
                                json_path: str, markdown_path: str,
                                metadata: Mapping[str, Any]) -> None:
        existing = self.db.execute(
            "SELECT dossier_sha256 FROM scientific_research_dossiers WHERE project_run_id=? AND dossier_id=?",
            (run_id, dossier_id),
        ).fetchone()
        if existing and existing["dossier_sha256"] != dossier_sha256:
            raise FileExistsError("scientific Decision Dossier identity already exists with another SHA-256")
        self.db.execute(
            "INSERT OR IGNORE INTO scientific_research_dossiers VALUES(?,?,?,?,?,?,?)",
            (run_id, dossier_id, dossier_sha256, json_path, markdown_path,
             json.dumps(dict(metadata), ensure_ascii=False, sort_keys=True), time.time()),
        )
        self.store.event(run_id, None, "SCIENTIFIC_DECISION_DOSSIER_CREATED",
                         {"dossier_id": dossier_id, "dossier_sha256": dossier_sha256,
                          "json_path": json_path, "markdown_path": markdown_path})

    def research_dossiers(self, run_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM scientific_research_dossiers WHERE project_run_id=? ORDER BY created_at",
            (run_id,),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
            result.append(item)
        return result

    def latest_research_dossier(self, run_id: str) -> dict | None:
        rows = self.research_dossiers(run_id)
        return rows[-1] if rows else None

    def approved_scientific_decisions(self, run_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM scientific_decision_records WHERE project_run_id=? AND status='APPROVED' "
            "AND COALESCE(record_kind,'DOSSIER')='DOSSIER' ORDER BY approved_at",
            (run_id,),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["selected_value"] = json.loads(item.pop("selected_value_json"))
            item["evidence_ids"] = json.loads(item.pop("evidence_ids_json") or "[]")
            result.append(item)
        return result

    def create_scientific_decision_record(self, *, project_run_id: str, decision_id: str,
                                          issue_id: str, field_path: str, option_id: str,
                                          selected_value: Any, approved_by: str, rationale: str,
                                          dossier_id: str, dossier_sha256: str,
                                          evidence_ids: list[str],
                                          decision_record_id: str | None = None) -> dict:
        if not all(str(x).strip() for x in
                   (decision_id, issue_id, field_path, option_id, approved_by, rationale, dossier_id)):
            raise ValueError("approval requires decision, issue, field, option, approver, rationale and dossier IDs")
        record_id = decision_record_id or ("decision-record-" + uuid.uuid4().hex[:16])
        now = time.time()
        self.db.execute(
            "INSERT INTO scientific_decision_records (decision_record_id, project_run_id, decision_id, "
            "issue_id, field_path, option_id, selected_value_json, approved_by, approved_at, rationale, "
            "dossier_id, dossier_sha256, evidence_ids_json, new_project_run_id, status, record_kind, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (record_id, project_run_id, decision_id, issue_id, field_path, option_id,
             json.dumps(selected_value, ensure_ascii=False, sort_keys=True), approved_by, now,
             rationale, dossier_id, dossier_sha256,
             json.dumps(sorted(set(evidence_ids)), ensure_ascii=False), None, "APPROVED", "DOSSIER", now),
        )
        self.store.event(project_run_id, None, "SCIENTIFIC_DECISION_APPROVED",
                         {"decision_record_id": record_id, "decision_id": decision_id,
                          "issue_id": issue_id, "field_path": field_path, "option_id": option_id,
                          "approved_by": approved_by, "dossier_id": dossier_id,
                          "dossier_sha256": dossier_sha256, "evidence_ids": sorted(set(evidence_ids))})
        return {"decision_record_id": record_id, "approved_at": now, "status": "APPROVED"}

    def approved_scientific_decisions_for_revision(self, run_id: str) -> list[dict]:
        """Return only approvals explicitly attached to this exact child revision."""
        rows = self.db.execute(
            "SELECT * FROM scientific_decision_records "
            "WHERE new_project_run_id=? AND status='APPROVED' "
            "AND COALESCE(record_kind,'DOSSIER')='DOSSIER' ORDER BY approved_at",
            (run_id,),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["selected_value"] = json.loads(item.pop("selected_value_json"))
            item["evidence_ids"] = json.loads(item.pop("evidence_ids_json") or "[]")
            result.append(item)
        return result

    @staticmethod
    def _owner_record_payload(record: Mapping[str, Any]) -> dict:
        return {key: value for key, value in record.items()
                if key not in {"record_sha256", "decision_record"}}

    def create_owner_scientific_decision_record(
        self, *, project_run_id: str, target_id: str, decision_key: str,
        decision_value: Any, owner_identity: str, owner_authority: str,
        rationale: str, source_refs: list[Mapping[str, Any]],
        context_refs: list[Mapping[str, Any]], authorization_ref: Mapping[str, Any],
        expires_at: str | None = None,
    ) -> dict:
        """Persist one explicitly authorized immutable Owner decision in this Run."""
        from datetime import datetime, timezone
        import hashlib

        run = self.run_info(project_run_id)
        project_id = str(run["project_id"])
        if not all(str(value or "").strip() for value in (
            target_id, decision_key, owner_identity, owner_authority, rationale,
        )):
            raise ValueError("Owner DecisionRecord requires target, key, owner, authority and rationale")
        if decision_value is None:
            raise ValueError("Owner decision value must be explicit and non-null")
        if not source_refs:
            raise ValueError("Owner DecisionRecord requires at least one same-Run source EvidenceRef")
        if not context_refs:
            raise ValueError("Owner DecisionRecord requires same-Run context references")
        if not isinstance(authorization_ref, Mapping) or not authorization_ref.get("authorization_id"):
            raise ValueError("Owner DecisionRecord requires a verified owner authorization reference")

        active = self.db.execute(
            "SELECT decision_record_id FROM scientific_decision_records "
            "WHERE project_run_id=? AND target_id=? AND field_path=? "
            "AND record_kind='OWNER' AND status='APPROVED'",
            (project_run_id, target_id, decision_key),
        ).fetchall()
        if active:
            raise RuntimeError(
                f"an active Owner DecisionRecord already exists for {decision_key!r} and target {target_id!r}; "
                "revoke it explicitly before submitting a replacement"
            )

        decision_record_id = "decision-record-" + uuid.uuid4().hex[:20]
        decision_id = "owner-decision-" + uuid.uuid4().hex[:20]
        created_at = time.time()
        created_at_iso = datetime.fromtimestamp(created_at, timezone.utc).isoformat()
        expires_at_iso = None
        if expires_at is not None:
            try:
                parsed_expiry = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("expires_at must be an ISO-8601 datetime with timezone") from exc
            if parsed_expiry.tzinfo is None:
                raise ValueError("expires_at must include an explicit timezone")
            if parsed_expiry.timestamp() <= created_at:
                raise ValueError("expires_at must be later than DecisionRecord creation time")
            expires_at_iso = parsed_expiry.astimezone(timezone.utc).isoformat()
        evidence_ids = sorted({
            str(item.get("evidence_id")) for item in source_refs
            if isinstance(item, Mapping) and item.get("evidence_id")
        })
        if len(evidence_ids) != len(source_refs):
            raise ValueError("each Owner source reference must be an identified EvidenceRef")
        payload = {
            "schema_version": "owner-decision-record/v1",
            "decision_record_id": decision_record_id,
            "decision_id": decision_id,
            "project_id": project_id,
            "project_run_id": project_run_id,
            "target_id": target_id,
            "decision_key": decision_key,
            "decision_value": decision_value,
            "owner_identity": owner_identity,
            "owner_authority": owner_authority,
            "rationale": rationale,
            "source_refs": [dict(item) for item in source_refs],
            "context_refs": [dict(item) for item in context_refs],
            "authorization_ref": dict(authorization_ref),
            "created_at": created_at_iso,
            "expires_at": expires_at_iso,
            "status": "APPROVED",
        }
        canonical = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        record_sha256 = hashlib.sha256(canonical).hexdigest()
        approval_ref = {
            "object_type": "LifecycleOwnerDecisionRecord",
            "object_id": decision_record_id,
            "schema_version": "1.0.0",
            "sha256": record_sha256,
        }
        task2_record = {
            "decision_id": decision_id,
            "subject": decision_key,
            "selection_mode": "C_MISSING_DECISIVE_INFORMATION",
            "status": "APPROVED_BY_USER",
            "selected_value": decision_value,
            "source_evidence_refs": [dict(item) for item in source_refs],
            "applicable_scope": f"Project {project_id}; Run {project_run_id}; target {target_id}",
            "target_id": target_id,
            "candidates": [{
                "candidate_id": "owner-selected-" + decision_id,
                "value": decision_value,
                "evidence_refs": [dict(item) for item in source_refs],
                "compatibility_status": "OWNER_EXPLICIT",
            }],
            "excluded_candidates": [],
            "assumptions": [],
            "uncertainties": [],
            "requires_user_approval": False,
            "approval_ref": approval_ref,
            "missing_information": [],
            "minimum_questions": [],
            "owner_identity": owner_identity,
            "owner_authority": owner_authority,
        }
        from .scientific_planning.contracts import validate_object
        validate_object(task2_record, "DecisionRecord")
        record = {**payload, "record_sha256": record_sha256, "decision_record": task2_record}
        record_json = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.db.execute(
            "INSERT INTO scientific_decision_records (decision_record_id, project_run_id, decision_id, "
            "issue_id, field_path, option_id, selected_value_json, approved_by, approved_at, rationale, "
            "dossier_id, dossier_sha256, evidence_ids_json, new_project_run_id, status, record_kind, "
            "target_id, owner_identity, owner_authority, source_refs_json, context_refs_json, record_sha256, "
            "record_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                decision_record_id, project_run_id, decision_id, "OWNER_SUBMITTED",
                decision_key, "OWNER_EXPLICIT_VALUE",
                json.dumps(decision_value, ensure_ascii=False, sort_keys=True),
                owner_identity, created_at, rationale, "", "",
                json.dumps(evidence_ids, ensure_ascii=False), None, "APPROVED", "OWNER",
                target_id, owner_identity, owner_authority,
                json.dumps([dict(item) for item in source_refs], ensure_ascii=False, sort_keys=True),
                json.dumps([dict(item) for item in context_refs], ensure_ascii=False, sort_keys=True),
                record_sha256, record_json, created_at,
            ),
        )
        self.store.event(project_run_id, None, "OWNER_SCIENTIFIC_DECISION_RECORDED", {
            "decision_record_id": decision_record_id, "decision_id": decision_id,
            "decision_key": decision_key, "target_id": target_id,
            "owner_identity": owner_identity, "owner_authority": owner_authority,
            "record_sha256": record_sha256,
        })
        return self.owner_scientific_decision_record(decision_record_id)

    def owner_scientific_decision_record(self, decision_record_id: str) -> dict:
        """Read back an Owner decision and verify its immutable canonical digest."""
        from datetime import datetime
        import hashlib
        row = self.db.execute(
            "SELECT * FROM scientific_decision_records "
            "WHERE decision_record_id=? AND record_kind='OWNER'",
            (decision_record_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown Owner DecisionRecord: {decision_record_id}")
        item = dict(row)
        raw = item.get("record_json")
        if not isinstance(raw, str) or not raw:
            raise ValueError("Owner DecisionRecord immutable payload is missing")
        record = json.loads(raw)
        if not isinstance(record, Mapping):
            raise ValueError("Owner DecisionRecord payload is malformed")
        payload = self._owner_record_payload(record)
        canonical = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        digest = hashlib.sha256(canonical).hexdigest()
        if digest != str(item.get("record_sha256") or "").lower() or digest != str(record.get("record_sha256") or "").lower():
            raise ValueError("Owner DecisionRecord SHA-256 read-back verification failed")
        run_info = self.run_info(str(item["project_run_id"]))
        decision = record.get("decision_record")
        source_refs = json.loads(item.get("source_refs_json") or "[]")
        context_refs = json.loads(item.get("context_refs_json") or "[]")
        selected_value = json.loads(item.get("selected_value_json") or "null")
        evidence_ids = json.loads(item.get("evidence_ids_json") or "[]")
        canonical_json = lambda value: json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        record_source_ids = sorted({
            str(ref.get("evidence_id")) for ref in record.get("source_refs", [])
            if isinstance(ref, Mapping) and ref.get("evidence_id")
        }) if isinstance(record.get("source_refs"), list) else []
        decision_source_refs = decision.get("source_evidence_refs") if isinstance(decision, Mapping) else None
        if isinstance(decision, Mapping):
            from .scientific_planning.contracts import validate_object
            validate_object(decision, "DecisionRecord")
        expected_scope = (
            f"Project {run_info['project_id']}; Run {item['project_run_id']}; "
            f"target {item['target_id']}"
        )
        candidates = decision.get("candidates") if isinstance(decision, Mapping) else None
        expected_candidate = candidates[0] if isinstance(candidates, list) and len(candidates) == 1 else None
        if (
            str(record.get("decision_record_id") or "") != decision_record_id
            or str(record.get("decision_id") or "") != str(item.get("decision_id") or "")
            or str(record.get("project_run_id") or "") != str(item.get("project_run_id") or "")
            or str(record.get("project_id") or "") != str(run_info["project_id"])
            or str(record.get("target_id") or "") != str(item.get("target_id") or "")
            or str(record.get("decision_key") or "") != str(item.get("field_path") or "")
            or str(record.get("owner_identity") or "") != str(item.get("owner_identity") or "")
            or str(record.get("owner_authority") or "") != str(item.get("owner_authority") or "")
            or canonical_json(record.get("decision_value")) != canonical_json(selected_value)
            or canonical_json(record.get("source_refs")) != canonical_json(source_refs)
            or canonical_json(record.get("context_refs")) != canonical_json(context_refs)
            or canonical_json(record_source_ids) != canonical_json(evidence_ids)
            or not isinstance(decision, Mapping)
            or str(decision.get("decision_id") or "") != str(item.get("decision_id") or "")
            or str(decision.get("subject") or "") != str(item.get("field_path") or "")
            or decision.get("status") != "APPROVED_BY_USER"
            or str(decision.get("target_id") or "") != str(item.get("target_id") or "")
            or str(decision.get("owner_identity") or "") != str(record.get("owner_identity") or "")
            or str(decision.get("owner_authority") or "") != str(record.get("owner_authority") or "")
            or str(decision.get("applicable_scope") or "") != expected_scope
            or decision.get("requires_user_approval") is not False
            or canonical_json(decision_source_refs) != canonical_json(source_refs)
            or canonical_json(decision.get("selected_value")) != canonical_json(record.get("decision_value"))
            or not isinstance(expected_candidate, Mapping)
            or str(expected_candidate.get("candidate_id") or "") != "owner-selected-" + str(item.get("decision_id") or "")
            or canonical_json(expected_candidate.get("value")) != canonical_json(record.get("decision_value"))
            or canonical_json(expected_candidate.get("evidence_refs")) != canonical_json(source_refs)
            or expected_candidate.get("compatibility_status") != "OWNER_EXPLICIT"
        ):
            raise ValueError("Owner DecisionRecord read-back identity or column integrity mismatch")
        expires_at = record.get("expires_at")
        if expires_at is not None:
            try:
                parsed_expiry = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("Owner DecisionRecord expires_at is malformed") from exc
            if parsed_expiry.tzinfo is None:
                raise ValueError("Owner DecisionRecord expires_at has no timezone")
            if item.get("status") == "APPROVED" and parsed_expiry.timestamp() <= time.time():
                changed = self.db.execute(
                    "UPDATE scientific_decision_records SET status='EXPIRED' "
                    "WHERE decision_record_id=? AND record_kind='OWNER' AND status='APPROVED'",
                    (decision_record_id,),
                )
                if changed.rowcount == 1:
                    self.store.event(str(item["project_run_id"]), None, "OWNER_SCIENTIFIC_DECISION_EXPIRED", {
                        "decision_record_id": decision_record_id,
                        "record_sha256": digest,
                        "expires_at": expires_at,
                    })
                item["status"] = "EXPIRED"
        item["expires_at"] = expires_at
        approval_ref = decision.get("approval_ref")
        if (
            not isinstance(approval_ref, Mapping)
            or approval_ref.get("object_type") != "LifecycleOwnerDecisionRecord"
            or approval_ref.get("object_id") != decision_record_id
            or str(approval_ref.get("sha256") or "").lower() != digest
        ):
            raise ValueError("Owner DecisionRecord Planner approval_ref does not pin its immutable record")
        item["record"] = dict(record)
        item["decision_record"] = dict(decision)
        item["selected_value"] = selected_value
        item["source_refs"] = source_refs
        item["context_refs"] = context_refs
        item["evidence_ids"] = evidence_ids
        return item

    def owner_scientific_decision_records_for_run(self, project_run_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT decision_record_id FROM scientific_decision_records "
            "WHERE project_run_id=? AND record_kind='OWNER' ORDER BY created_at",
            (project_run_id,),
        ).fetchall()
        return [self.owner_scientific_decision_record(str(row["decision_record_id"])) for row in rows]

    def revoke_owner_scientific_decision_record(
        self, project_run_id: str, decision_record_id: str, *, revoked_by: str, owner_authority: str,
        authorization_ref: str, reason: str, owner_authorizer,
    ) -> dict:
        if not str(revoked_by or "").strip() or not str(reason or "").strip():
            raise ValueError("revocation requires revoked_by and a non-empty reason")
        if owner_authority not in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"} or not str(authorization_ref or "").strip():
            raise ValueError("revocation requires a registered Owner authority and authorization reference")
        if not callable(owner_authorizer):
            raise PermissionError("OWNER_AUTHORIZATION_PROVIDER_UNAVAILABLE; no revocation was written")
        item = self.owner_scientific_decision_record(decision_record_id)
        if str(item.get("project_run_id") or "") != str(project_run_id):
            raise ValueError("Owner DecisionRecord does not belong to the requested Project Run")
        if item.get("status") != "APPROVED":
            raise RuntimeError("only an active Owner DecisionRecord can be revoked")
        run = self.run_info(str(item["project_run_id"]))
        authorization = owner_authorizer(
            project_id=str(run["project_id"]),
            project_run_id=str(item["project_run_id"]),
            target_id=str(item["target_id"]),
            decision_key=str(item["field_path"]),
            owner_identity=str(revoked_by).strip(),
            owner_authority=str(owner_authority).strip(),
            authorization_ref=str(authorization_ref).strip(),
        )
        if (
            not isinstance(authorization, Mapping)
            or authorization.get("authorized") is not True
            or str(authorization.get("project_id") or "") != str(run["project_id"])
            or str(authorization.get("project_run_id") or "") != str(item["project_run_id"])
            or str(authorization.get("target_id") or "") != str(item["target_id"])
            or str(authorization.get("principal") or "") != str(revoked_by).strip()
            or str(authorization.get("authority") or "") != str(owner_authority).strip()
            or str(authorization.get("decision_key") or "") != str(item["field_path"])
            or not str(authorization.get("authorization_id") or "").strip()
            or not str(authorization.get("provider") or "").strip()
            or not str(authorization.get("verified_at") or "").strip()
        ):
            raise PermissionError("OWNER_AUTHORIZATION_DENIED: principal cannot revoke this exact Project/Run/target")
        revoked_at = time.time()
        updated = self.db.execute(
            "UPDATE scientific_decision_records SET status='REVOKED', revoked_at=?, "
            "revoked_by=?, revocation_reason=? WHERE decision_record_id=? "
            "AND record_kind='OWNER' AND status='APPROVED'",
            (revoked_at, revoked_by, reason, decision_record_id),
        )
        if updated.rowcount != 1:
            raise RuntimeError("Owner DecisionRecord revocation did not persist")
        self.store.event(str(item["project_run_id"]), None, "OWNER_SCIENTIFIC_DECISION_REVOKED", {
            "decision_record_id": decision_record_id,
            "record_sha256": item["record_sha256"],
            "revoked_by": revoked_by,
            "reason": reason,
        })
        return {
            "decision_record_id": decision_record_id,
            "record_sha256": item["record_sha256"],
            "status": "REVOKED",
            "revoked_at": revoked_at,
        }

    def attach_decision_revision(self, decision_record_id: str, new_project_run_id: str) -> None:
        row = self.db.execute(
            "SELECT project_run_id, new_project_run_id, status FROM scientific_decision_records "
            "WHERE decision_record_id=?",
            (decision_record_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown scientific decision record: {decision_record_id}")
        parent_run_id = str(row["project_run_id"])
        if row["status"] != "APPROVED":
            raise RuntimeError("only an approved scientific decision can be attached to a revision")
        existing_child = row["new_project_run_id"]
        if existing_child and str(existing_child) != new_project_run_id:
            raise RuntimeError("scientific decision is already attached to a different child revision")
        parent = self.run_info(parent_run_id)
        child = self.run_info(new_project_run_id)
        if str(parent["project_id"]) != str(child["project_id"]):
            raise ValueError("scientific decision cannot be attached across projects")
        child_docx_stage = self.stage(new_project_run_id, "DOCX_INGEST")
        declared_parent = str((child_docx_stage.get("outputs") or {}).get("parent_project_run_id") or "")
        if declared_parent != parent_run_id:
            raise ValueError("scientific decision can only be attached to a direct child of its parent Project Run")
        if existing_child == new_project_run_id:
            return
        self.db.execute(
            "UPDATE scientific_decision_records SET new_project_run_id=? "
            "WHERE decision_record_id=? AND new_project_run_id IS NULL",
            (new_project_run_id, decision_record_id),
        )
        updated = self.db.execute(
            "SELECT new_project_run_id FROM scientific_decision_records WHERE decision_record_id=?",
            (decision_record_id,),
        ).fetchone()
        if updated is None or str(updated["new_project_run_id"] or "") != new_project_run_id:
            raise RuntimeError("scientific decision revision attachment did not persist")


    @staticmethod
    def _prebuilt_record_digest(record: Mapping[str, Any]) -> str:
        from .scientific_planning.bundle import canonical_sha256
        return canonical_sha256({
            key: value for key, value in record.items()
            if key not in {"record_sha256", "review_record_sha256"}
        })

    def record_prebuilt_candidate_import(
        self, run_id: str, candidate_id: str, record: Mapping[str, Any],
    ) -> dict:
        """Persist an immutable consumer-side reference to a producer Run artifact."""
        from .scientific_planning.prebuilt_candidate_import import IMPORT_SCHEMA_VERSION

        if record.get("schema_version") != IMPORT_SCHEMA_VERSION:
            raise ValueError("unsupported prebuilt candidate import schema")
        consumer = record.get("consumer")
        if (not isinstance(consumer, Mapping)
                or consumer.get("project_run_id") != run_id
                or consumer.get("candidate_id") != candidate_id
                or record.get("status") != "IMPORTED_PENDING_UNAPPROVED"):
            raise ValueError("prebuilt candidate import must be pending and bound to this consumer Run/candidate")
        actual = self._prebuilt_record_digest(record)
        supplied = str(record.get("record_sha256") or "").lower()
        if supplied != actual:
            raise ValueError("prebuilt candidate import record SHA-256 is invalid")
        encoded = json.dumps(dict(record), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        existing = self.db.execute(
            "SELECT record_sha256, record_json FROM prebuilt_candidate_import_records "
            "WHERE project_run_id=? AND candidate_id=?",
            (run_id, candidate_id),
        ).fetchone()
        if existing is not None:
            if existing["record_sha256"] != actual or existing["record_json"] != encoded:
                raise FileExistsError("a different immutable prebuilt import already exists for this Run/candidate")
            return json.loads(existing["record_json"])
        self.db.execute(
            "INSERT INTO prebuilt_candidate_import_records VALUES(?,?,?,?,?)",
            (run_id, candidate_id, actual, encoded, time.time()),
        )
        self.store.event(run_id, None, "PREBUILT_CANDIDATE_IMPORT", {
            "stage": "PREBUILT_CANDIDATE_IMPORT",
            "status": "IMPORTED_PENDING_UNAPPROVED",
            "import_id": record.get("import_id"),
            "candidate_id": candidate_id,
            "producer_project_run_id": (record.get("producer") or {}).get("project_run_id"),
            "consumer_project_run_id": run_id,
            "record_sha256": actual,
            "builder_invoked": False,
            "model_generate_completed": False,
            "scientific_approval": False,
            "artifact_approval": False,
            "freeze": False,
        })
        return dict(record)

    def prebuilt_candidate_import(self, run_id: str, candidate_id: str) -> dict | None:
        row = self.db.execute(
            "SELECT record_json, record_sha256 FROM prebuilt_candidate_import_records "
            "WHERE project_run_id=? AND candidate_id=?",
            (run_id, candidate_id),
        ).fetchone()
        if row is None:
            return None
        value = json.loads(row["record_json"])
        if self._prebuilt_record_digest(value) != row["record_sha256"]:
            raise ValueError("persisted prebuilt candidate import record has been tampered with")
        return value

    def prebuilt_candidate_imports(self, run_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT candidate_id FROM prebuilt_candidate_import_records "
            "WHERE project_run_id=? ORDER BY created_at, candidate_id",
            (run_id,),
        ).fetchall()
        return [
            record for row in rows
            if (record := self.prebuilt_candidate_import(run_id, str(row["candidate_id"]))) is not None
        ]

    def record_prebuilt_candidate_review(
        self, run_id: str, candidate_id: str, record: Mapping[str, Any],
    ) -> dict:
        from .scientific_planning.prebuilt_candidate_import import REVIEW_SCHEMA_VERSION

        if record.get("schema_version") != REVIEW_SCHEMA_VERSION:
            raise ValueError("unsupported prebuilt candidate Review schema")
        if (record.get("consumer_project_run_id") != run_id
                or record.get("candidate_id") != candidate_id
                or record.get("candidate_status") != "PENDING_UNAPPROVED"
                or record.get("review_status") != "AWAITING_USER_REVIEW"
                or record.get("consumer_run_validation_status") != "NOT_PERFORMED"
                or record.get("scientific_approval") is not False
                or record.get("artifact_approval") is not False
                or record.get("freeze") is not False):
            raise ValueError("prebuilt candidate Review must remain pending and bound to this consumer Run")
        imported = self.prebuilt_candidate_import(run_id, candidate_id)
        if imported is None or imported.get("import_id") != record.get("import_id"):
            raise ValueError("prebuilt Review must reference an already-persisted consumer import")
        actual = self._prebuilt_record_digest(record)
        supplied = str(record.get("review_record_sha256") or "").lower()
        if supplied != actual:
            raise ValueError("prebuilt candidate Review record SHA-256 is invalid")
        encoded = json.dumps(dict(record), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        existing = self.db.execute(
            "SELECT record_sha256, record_json FROM prebuilt_candidate_review_records "
            "WHERE project_run_id=? AND candidate_id=?",
            (run_id, candidate_id),
        ).fetchone()
        if existing is not None:
            if existing["record_sha256"] != actual or existing["record_json"] != encoded:
                raise FileExistsError("a different immutable prebuilt Review already exists for this Run/candidate")
            return json.loads(existing["record_json"])
        self.db.execute(
            "INSERT INTO prebuilt_candidate_review_records VALUES(?,?,?,?,?)",
            (run_id, candidate_id, actual, encoded, time.time()),
        )
        self.store.event(run_id, None, "PREBUILT_CANDIDATE_REVIEW", {
            "stage": "PREBUILT_CANDIDATE_REVIEW",
            "status": "AWAITING_USER_REVIEW",
            "review_id": record.get("review_id"),
            "candidate_id": candidate_id,
            "review_record_sha256": actual,
            "producer_validator_status": "PASS_SOURCE_RUN_ONLY",
            "consumer_run_validation_status": "NOT_PERFORMED",
            "scientific_approval": False,
            "artifact_approval": False,
            "freeze": False,
        })
        return dict(record)

    def prebuilt_candidate_reviews(self, run_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT candidate_id, record_json, record_sha256 FROM prebuilt_candidate_review_records "
            "WHERE project_run_id=? ORDER BY created_at, candidate_id",
            (run_id,),
        ).fetchall()
        records = []
        for row in rows:
            value = json.loads(row["record_json"])
            if self._prebuilt_record_digest(value) != row["record_sha256"]:
                raise ValueError("persisted prebuilt candidate Review record has been tampered with")
            records.append(value)
        return records

    def create_calculation_run(self, run_id: str, candidate_id: str, structure_path: str | Path,
                               plan: CalculationPlan, controller) -> str:
        """Enter the existing CalculationPlan DAG only with the frozen approved model."""
        record = self.approval(run_id, candidate_id)
        if not verify_approval_record(record, structure_path):
            raise ValueError("approved model bytes changed or approval record integrity failed")
        if (plan.structure.get("artifact_id") != record.get("artifact_id")
                or plan.structure.get("sha256") != record.get("structure_sha256")):
            raise ValueError("CalculationPlan must reference the exact approved Artifact ID and SHA-256")
        plan.require_valid()
        workflow_run_id = controller.create(plan)
        self.transition(run_id, "CALCULATION_PLAN", "COMPLETED", outputs={
            "workflow_run_id": workflow_run_id, "plan_id": plan.plan_id,
            "plan_sha256": plan.sha256,
            "model_artifact_id": record["artifact_id"],
            "model_sha256": record["structure_sha256"],
        })
        return workflow_run_id
