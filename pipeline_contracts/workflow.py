"""SQLite-backed resumable workflow controller with submission intent and process lock."""
from __future__ import annotations
import inspect, json, os, sqlite3, time, uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol
from .calculation_plan import CalculationPlan, compile_initial_tasks, compile_energy_task
from .hpc_runtime import SubmissionUnknown
from .job_records import build_job_artifact_manifest, missing_lineage_fields, JobRecordError

TASK_STATES={"PENDING","READY","SUBMITTING","SUBMITTED","QUEUED","RUNNING","POSTPROCESSING","QC_PASSED","COMPLETED","RETRY_WAIT","BLOCKED","FAILED_PERMANENT","FAILED_INFRASTRUCTURE","CANCELLED","INTERRUPTED_RECOVERY","SUBMISSION_UNKNOWN","UNAVAILABLE"}

@dataclass(frozen=True)
class ExecutionResult:
    status: str
    job_id: str|None=None
    scheduler_state: str="UNKNOWN"
    application_exit_code: int|None=None
    output_artifacts: tuple[Mapping[str,Any],...]=()
    converged: bool|None=None
    qc: Mapping[str,Any]=field(default_factory=dict)
    analysis_run_id: str|None=None
    evidence_package_id: str|None=None
    diagnostics: tuple[str,...]=()
    state_trace: tuple[str,...]=()
    execution_mode: str="mock"
    runtime: Mapping[str,Any]=field(default_factory=dict)
    analysis_receipt: Mapping[str,Any]=field(default_factory=dict)

class JobSubmissionInterrupted(ConnectionError):
    def __init__(self,job_id,message):
        self.job_id=job_id
        super().__init__(message)

class WorkflowAdapter(Protocol):
    def preflight(self,task:Mapping[str,Any])->Mapping[str,Any]: ...
    def execute(self,task:Mapping[str,Any],existing_job_id:str|None=None,**kwargs:Any)->ExecutionResult: ...
    def analyze(self,task:Mapping[str,Any],artifacts:tuple[Mapping[str,Any],...])->ExecutionResult: ...

class WorkflowStore:
    """SQLite control ledger; artifact/evidence data remain upstream-owned."""
    def __init__(self,path:str|Path):
        self.path=Path(path); self.path.parent.mkdir(parents=True,exist_ok=True)
        self._db=sqlite3.connect(self.path,timeout=30,isolation_level=None)
        self._db.row_factory=sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL"); self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA busy_timeout=30000")
        self._db.executescript("""
        CREATE TABLE IF NOT EXISTS workflow_runs(run_id TEXT PRIMARY KEY,plan_id TEXT NOT NULL,plan_hash TEXT NOT NULL,plan_json TEXT NOT NULL,status TEXT NOT NULL,execution_mode TEXT NOT NULL,created_at REAL NOT NULL,updated_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS workflow_tasks(run_id TEXT NOT NULL,task_id TEXT NOT NULL,stage_id TEXT NOT NULL,operation TEXT NOT NULL,dependencies_json TEXT NOT NULL,task_json TEXT NOT NULL,status TEXT NOT NULL,job_id TEXT,result_json TEXT,error TEXT,updated_at REAL NOT NULL,PRIMARY KEY(run_id,task_id),FOREIGN KEY(run_id) REFERENCES workflow_runs(run_id));
        CREATE TABLE IF NOT EXISTS workflow_attempts(run_id TEXT NOT NULL,task_id TEXT NOT NULL,attempt_id TEXT NOT NULL,started_at REAL NOT NULL,finished_at REAL,status TEXT NOT NULL,job_id TEXT,diagnostics_json TEXT NOT NULL,PRIMARY KEY(run_id,task_id,attempt_id),FOREIGN KEY(run_id,task_id) REFERENCES workflow_tasks(run_id,task_id));
        CREATE TABLE IF NOT EXISTS workflow_events(event_id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT NOT NULL,task_id TEXT,event TEXT NOT NULL,payload_json TEXT NOT NULL,created_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS workflow_locks(run_id TEXT PRIMARY KEY,owner_token TEXT NOT NULL,owner_pid INTEGER NOT NULL,acquired_at REAL NOT NULL,FOREIGN KEY(run_id) REFERENCES workflow_runs(run_id));
        """)
        self._migrate_job_record_schema()
    def _migrate_job_record_schema(self):
        """Idempotent additive migration; existing workflow tables/rows are untouched."""
        self._db.executescript("""
        CREATE TABLE IF NOT EXISTS workflow_schema_migrations(
          migration_id TEXT PRIMARY KEY, applied_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS workflow_run_job_contexts(
          workflow_run_id TEXT PRIMARY KEY, context_json TEXT NOT NULL,
          missing_lineage_json TEXT NOT NULL, created_at REAL NOT NULL,
          FOREIGN KEY(workflow_run_id) REFERENCES workflow_runs(run_id)
        );
        CREATE TABLE IF NOT EXISTS workflow_job_records(
          job_record_id TEXT PRIMARY KEY, workflow_run_id TEXT NOT NULL,
          task_id TEXT NOT NULL, stage_id TEXT NOT NULL,
          project_run_id TEXT, manifest_id TEXT, manifest_sha256 TEXT,
          source_document_sha256 TEXT, calculation_plan_id TEXT NOT NULL,
          calculation_plan_sha256 TEXT NOT NULL, model_artifact_id TEXT,
          model_artifact_sha256 TEXT, scheduler_job_id TEXT, backend_id TEXT,
          execution_mode TEXT NOT NULL, status TEXT NOT NULL,
          job_artifact_manifest_sha256 TEXT, manifest_frozen INTEGER NOT NULL DEFAULT 0,
          provenance_json TEXT NOT NULL, diagnostics_json TEXT NOT NULL DEFAULT '[]',
          created_at REAL NOT NULL, updated_at REAL NOT NULL,
          FOREIGN KEY(workflow_run_id, task_id) REFERENCES workflow_tasks(run_id, task_id)
        );
        CREATE INDEX IF NOT EXISTS workflow_job_records_task_idx
          ON workflow_job_records(workflow_run_id, task_id, created_at);
        CREATE INDEX IF NOT EXISTS workflow_job_records_scheduler_idx
          ON workflow_job_records(backend_id, scheduler_job_id);
        CREATE TABLE IF NOT EXISTS workflow_job_record_artifacts(
          job_record_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
          direction TEXT NOT NULL, role TEXT NOT NULL, sha256 TEXT NOT NULL,
          format_id TEXT NOT NULL, size_bytes INTEGER NOT NULL,
          descriptor_json TEXT NOT NULL, ordinal INTEGER NOT NULL,
          created_at REAL NOT NULL,
          PRIMARY KEY(job_record_id, artifact_id),
          FOREIGN KEY(job_record_id) REFERENCES workflow_job_records(job_record_id)
        );
        INSERT OR IGNORE INTO workflow_schema_migrations(migration_id, applied_at)
          VALUES('001_job_record_artifact_manifest_v1', strftime('%s','now'));
        """)
        # Backfill only identities already stored in old Workflow Run rows. Missing
        # Project/Manifest/Model references remain explicit gaps; none are invented.
        legacy_runs = self._db.execute(
            "SELECT run_id,plan_id,plan_hash FROM workflow_runs "
            "WHERE run_id NOT IN (SELECT workflow_run_id FROM workflow_run_job_contexts)"
        ).fetchall()
        for row in legacy_runs:
            context = {
                "workflow_run_id": row["run_id"],
                "calculation_plan_id": row["plan_id"],
                "calculation_plan_sha256": row["plan_hash"],
                "project_run_id": None,
                "manifest_id": None,
                "manifest_sha256": None,
                "source_document_sha256": None,
                "model_artifact_id": None,
                "model_artifact_sha256": None,
            }
            missing = missing_lineage_fields(context)
            self._db.execute(
                "INSERT OR IGNORE INTO workflow_run_job_contexts VALUES(?,?,?,?)",
                (row["run_id"],json.dumps(context,sort_keys=True,ensure_ascii=False),
                 json.dumps(missing,ensure_ascii=False),time.time()),
            )
    def close(self): self._db.close()
    def create_run(self,plan,mode,*,job_context=None):
        rid="wf-"+uuid.uuid4().hex[:16]; now=time.time()
        context=dict(job_context or {})
        if context.get("calculation_plan_id") not in (None, plan.plan_id):
            raise ValueError("Project Run provenance CalculationPlan ID differs from the Workflow Run")
        if context.get("calculation_plan_sha256") not in (None, plan.sha256):
            raise ValueError("Project Run provenance CalculationPlan SHA-256 differs from the Workflow Run")
        context.update({
            "workflow_run_id": rid,
            "calculation_plan_id": plan.plan_id,
            "calculation_plan_sha256": plan.sha256,
        })
        missing=missing_lineage_fields(context)
        plan_json=json.dumps(plan.as_dict(),sort_keys=True,ensure_ascii=False)
        context_json=json.dumps(context,sort_keys=True,ensure_ascii=False)
        missing_json=json.dumps(missing,ensure_ascii=False)
        owns_transaction = not self._db.in_transaction
        if owns_transaction:
            self._db.execute("BEGIN IMMEDIATE")
        try:
            self._db.execute(
                "INSERT INTO workflow_runs VALUES(?,?,?,?,?,?,?,?)",
                (rid,plan.plan_id,plan.sha256,plan_json,"PENDING",mode,now,now),
            )
            self._db.execute(
                "INSERT INTO workflow_run_job_contexts VALUES(?,?,?,?)",
                (rid,context_json,missing_json,now),
            )
            if owns_transaction:
                self._db.execute("COMMIT")
        except Exception:
            if owns_transaction and self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise
        return rid
    def run_job_context(self,rid):
        row=self._db.execute(
            "SELECT context_json,missing_lineage_json FROM workflow_run_job_contexts WHERE workflow_run_id=?",
            (rid,),
        ).fetchone()
        if row is None:
            raise KeyError(rid)
        return {
            "context": json.loads(row["context_json"]),
            "missing_lineage": json.loads(row["missing_lineage_json"]),
        }
    def persist_submission_intent(self,rid,tid,details,*,new_submission=False):
        """Persist one submission intent; explicit retries get a new Job Record ID."""
        details=dict(details)
        new_submission=bool(new_submission)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            task=self.task(rid,tid)
            runtime=json.loads(task.get("result_json") or "{}") if task.get("result_json") else {}
            if not isinstance(runtime,dict):
                runtime={}
            run_info=self.run_info(rid)
            if run_info.get("execution_mode") != "real":
                raise JobRecordError("Mock/recording executions cannot create a real Job Record")
            job_record_id=runtime.get("job_record_id")
            existing=None
            previous_job_record_id=job_record_id
            if job_record_id:
                existing=self._db.execute(
                    "SELECT * FROM workflow_job_records WHERE job_record_id=?",(job_record_id,)
                ).fetchone()
                if existing is None or existing["workflow_run_id"]!=rid or existing["task_id"]!=tid:
                    raise JobRecordError("persisted job_record_id does not resolve to this Workflow Run/Task")
            if existing is not None and details.get("backend_id") not in (None, existing["backend_id"]):
                raise JobRecordError("submission backend differs from the existing Job Record")
            if new_submission and existing is not None:
                if existing["status"] in {
                    "SUBMISSION_INTENT","SUBMITTED","QUEUED","RUNNING",
                    "SUBMISSION_UNKNOWN","INTERRUPTED_RECOVERY",
                }:
                    raise JobRecordError(
                        "cannot create a second scheduler Job while the previous Job Record is unresolved"
                    )
                job_record_id=None
                existing=None
            if existing is None:
                backend_id=details.get("backend_id")
                if not isinstance(backend_id,str) or not backend_id.strip():
                    raise JobRecordError("backend_id is required before a real scheduler submission")
                context=self.run_job_context(rid)["context"]
                job_record_id="jobrec-"+uuid.uuid4().hex
                now=time.time()
                missing=self.run_job_context(rid)["missing_lineage"]
                self._db.execute(
                    "INSERT INTO workflow_job_records("
                    "job_record_id,workflow_run_id,task_id,stage_id,project_run_id,manifest_id,"
                    "manifest_sha256,source_document_sha256,calculation_plan_id,calculation_plan_sha256,"
                    "model_artifact_id,model_artifact_sha256,scheduler_job_id,backend_id,execution_mode,"
                    "status,job_artifact_manifest_sha256,manifest_frozen,provenance_json,diagnostics_json,created_at,updated_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (job_record_id,rid,tid,task["stage_id"],context.get("project_run_id"),
                     context.get("manifest_id"),context.get("manifest_sha256"),
                     context.get("source_document_sha256"),context["calculation_plan_id"],
                     context["calculation_plan_sha256"],context.get("model_artifact_id"),
                     context.get("model_artifact_sha256"),None,backend_id,
                     "real","SUBMISSION_INTENT",None,0,
                     json.dumps(context,sort_keys=True,ensure_ascii=False),
                     json.dumps(missing,ensure_ascii=False),now,now),
                )
            if new_submission:
                runtime.pop("job_id",None)
            runtime.pop("new_job_submission",None)
            runtime.update({
                "submission_intent":True,**details,"execution_mode":"real",
                "job_record_id":job_record_id,
                "workflow_run_id":rid,
                "project_run_id":self.run_job_context(rid)["context"].get("project_run_id"),
            })
            self._db.execute(
                "UPDATE workflow_tasks SET status='SUBMITTING',job_id=?,result_json=?,error=NULL,updated_at=? WHERE run_id=? AND task_id=?",
                (None if new_submission else task.get("job_id"),
                 json.dumps(runtime,sort_keys=True,ensure_ascii=False),time.time(),rid,tid),
            )
            self.event(rid,tid,"SUBMITTING",{"job_record_id":job_record_id,"previous_job_record_id":previous_job_record_id if new_submission else None})
            self.event(rid,tid,"SUBMISSION_INTENT_DURABLE",{**details,"job_record_id":job_record_id,"previous_job_record_id":previous_job_record_id if new_submission else None})
            self._db.execute("UPDATE workflow_job_records SET status='SUBMISSION_INTENT',updated_at=? WHERE job_record_id=?",
                             (time.time(),job_record_id))
            self._db.execute("COMMIT")
            return job_record_id
        except Exception:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise
    def persist_job_id(self,rid,tid,job_id,details):
        job_id=str(job_id)
        if not job_id.strip():
            raise JobRecordError("scheduler Job ID must be a non-empty string")
        if self.run_info(rid).get("execution_mode") != "real":
            raise JobRecordError("Mock/recording executions cannot bind a real scheduler Job Record")
        details=dict(details)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            task=self.task(rid,tid)
            runtime=json.loads(task.get("result_json") or "{}") if task.get("result_json") else {}
            job_record_id=(runtime or {}).get("job_record_id")
            if not job_record_id:
                # A pre-migration Task may already have a durable legacy intent but
                # no Job Record ID. Preserve recovery without upgrading it to a
                # compliant pre-submit record or allowing a ready manifest.
                if not (runtime or {}).get("submission_intent"):
                    raise JobRecordError("scheduler Job ID cannot bind without a durable Job Record submission intent")
                context=self.run_job_context(rid)["context"]
                job_record_id="jobrec-legacy-"+uuid.uuid4().hex
                backend_value=details.get("backend_id")
                backend_id=backend_value if isinstance(backend_value,str) and backend_value.strip() else None
                now=time.time()
                diagnostic=(
                    "Legacy submission intent predates stable Job Record migration; this record was "
                    "created during recovery after the scheduler submission and can never be manifest-ready."
                )
                if backend_id is None:
                    diagnostic += " The scheduler backend identity was not present in the legacy Task record."
                self._db.execute(
                    "INSERT INTO workflow_job_records("
                    "job_record_id,workflow_run_id,task_id,stage_id,project_run_id,manifest_id,"
                    "manifest_sha256,source_document_sha256,calculation_plan_id,calculation_plan_sha256,"
                    "model_artifact_id,model_artifact_sha256,scheduler_job_id,backend_id,execution_mode,"
                    "status,job_artifact_manifest_sha256,manifest_frozen,provenance_json,diagnostics_json,created_at,updated_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (job_record_id,rid,tid,task["stage_id"],context.get("project_run_id"),
                     context.get("manifest_id"),context.get("manifest_sha256"),
                     context.get("source_document_sha256"),context["calculation_plan_id"],
                     context["calculation_plan_sha256"],context.get("model_artifact_id"),
                     context.get("model_artifact_sha256"),job_id,backend_id,"real",
                     "LEGACY_SUBMISSION_RECOVERED",None,0,
                     json.dumps(context,sort_keys=True,ensure_ascii=False),
                     json.dumps([diagnostic],ensure_ascii=False),now,now),
                )
                runtime.update({
                    "job_id":job_id,"job_record_id":job_record_id,
                    "execution_mode":"real","submission_intent":True,
                })
                self._db.execute(
                    "UPDATE workflow_tasks SET status='SUBMITTED',job_id=?,result_json=?,error=NULL,updated_at=? WHERE run_id=? AND task_id=?",
                    (job_id,json.dumps(runtime,sort_keys=True,ensure_ascii=False),now,rid,tid),
                )
                self.event(rid,tid,"LEGACY_JOB_RECORD_RECOVERED",{
                    "job_id":job_id,"job_record_id":job_record_id,"diagnostic":diagnostic,
                })
                self._db.execute("COMMIT")
                return job_record_id
            record=self._db.execute(
                "SELECT scheduler_job_id,backend_id FROM workflow_job_records WHERE job_record_id=?",
                (job_record_id,),
            ).fetchone()
            if record is None:
                raise JobRecordError("durable Job Record disappeared before scheduler Job ID binding")
            if record["scheduler_job_id"] not in (None,job_id):
                raise JobRecordError("scheduler Job ID conflicts with the existing immutable Job Record binding")
            backend_id=str(details.get("backend_id") or record["backend_id"] or "")
            if not backend_id.strip():
                raise JobRecordError("backend_id is required when binding a scheduler Job ID")
            if record["backend_id"] not in (None,backend_id):
                raise JobRecordError("scheduler backend differs from the durable Job Record")
            if record["scheduler_job_id"] == job_id:
                if backend_id != record["backend_id"]:
                    raise JobRecordError("recovered scheduler Job backend differs from its existing binding")
                self._db.execute("COMMIT")
                return job_record_id
            runtime.update({"job_id":job_id,"job_record_id":job_record_id,"submission_intent":True,"execution_mode":"real",**details})
            self._db.execute(
                "UPDATE workflow_tasks SET status='SUBMITTED',job_id=?,result_json=?,error=NULL,updated_at=? WHERE run_id=? AND task_id=?",
                (job_id,json.dumps(runtime,sort_keys=True,ensure_ascii=False),time.time(),rid,tid),
            )
            self._db.execute(
                "UPDATE workflow_job_records SET scheduler_job_id=?,backend_id=?,status='SUBMITTED',updated_at=? WHERE job_record_id=?",
                (job_id,backend_id,time.time(),job_record_id),
            )
            self.event(rid,tid,"SUBMITTED",{"job_id":job_id,"job_record_id":job_record_id})
            self.event(rid,tid,"HPC_JOB_ID_DURABLE",{"job_id":job_id,"job_record_id":job_record_id,**details})
            self._db.execute("COMMIT")
            return job_record_id
        except Exception:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise
    def update_job_record_status(self,job_record_id,status,diagnostic=None):
        row=self._db.execute(
            "SELECT diagnostics_json,manifest_frozen FROM workflow_job_records WHERE job_record_id=?",
            (job_record_id,),
        ).fetchone()
        if row is None:
            raise KeyError(job_record_id)
        if row["manifest_frozen"] and status not in {"MANIFEST_READY"}:
            raise JobRecordError("a frozen Job Artifact Manifest cannot be downgraded or rewritten")
        diagnostics=json.loads(row["diagnostics_json"] or "[]")
        if diagnostic:
            diagnostics.append(str(diagnostic))
        self._db.execute(
            "UPDATE workflow_job_records SET status=?,diagnostics_json=?,updated_at=? WHERE job_record_id=?",
            (status,json.dumps(diagnostics,ensure_ascii=False),time.time(),job_record_id),
        )
    def freeze_job_artifact_manifest(self,job_record_id,artifacts,*,expected_output_roles=(),selected_input_artifact_ids=()):
        record=self._db.execute(
            "SELECT * FROM workflow_job_records WHERE job_record_id=?",(job_record_id,)
        ).fetchone()
        if record is None:
            raise KeyError(job_record_id)
        if record["execution_mode"]!="real":
            raise JobRecordError("only a real scheduler Job can freeze an authoritative Artifact Manifest")
        if record["status"]=="LEGACY_SUBMISSION_RECOVERED":
            raise JobRecordError(
                "legacy submission intent was not bound to a stable Job Record before submit; manifest readiness is prohibited"
            )
        if not record["scheduler_job_id"] or not record["backend_id"]:
            raise JobRecordError("scheduler Job ID/backend binding is incomplete")
        reference={
            "job_record_id":record["job_record_id"],"scheduler_job_id":record["scheduler_job_id"],
            "workflow_run_id":record["workflow_run_id"],"project_run_id":record["project_run_id"],
            "task_id":record["task_id"],"stage_id":record["stage_id"],"backend_id":record["backend_id"],
        }
        manifest,digest=build_job_artifact_manifest(
            reference,artifacts,selected_input_artifact_ids=selected_input_artifact_ids,
        )
        members=manifest["artifacts"]
        directions={item["direction"] for item in members}
        if not {"input","output"}.issubset(directions):
            raise JobRecordError("authoritative Job Manifest must include registered inputs and registered outputs")
        actual_outputs={item["role"] for item in members if item["direction"]=="output"}
        missing=sorted(set(expected_output_roles)-actual_outputs)
        if missing:
            raise JobRecordError("registered output members are incomplete: "+", ".join(missing))
        existing_digest=record["job_artifact_manifest_sha256"]
        if record["manifest_frozen"]:
            if existing_digest!=digest:
                raise JobRecordError("frozen Job Artifact Manifest cannot be changed")
            return self.get_job_record(job_record_id)
        now=time.time()
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._db.execute("DELETE FROM workflow_job_record_artifacts WHERE job_record_id=?",(job_record_id,))
            for ordinal,item in enumerate(members):
                self._db.execute(
                    "INSERT INTO workflow_job_record_artifacts VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (job_record_id,item["artifact_id"],item["direction"],item["role"],
                     item["sha256"],item["format_id"],item["size_bytes"],
                     json.dumps(item,sort_keys=True,ensure_ascii=False),ordinal,now),
                )
            self._db.execute(
                "UPDATE workflow_job_records SET status='MANIFEST_READY',job_artifact_manifest_sha256=?,manifest_frozen=1,updated_at=? WHERE job_record_id=?",
                (digest,now,job_record_id),
            )
            self._db.execute("COMMIT")
        except Exception:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise
        return self.get_job_record(job_record_id)
    def get_job_record(self,job_record_id):
        row=self._db.execute(
            "SELECT * FROM workflow_job_records WHERE job_record_id=?",(job_record_id,)
        ).fetchone()
        if row is None:
            raise KeyError(job_record_id)
        result=dict(row)
        result["provenance"]=json.loads(result.pop("provenance_json") or "{}")
        result["diagnostics"]=json.loads(result.pop("diagnostics_json") or "[]")
        result["missing_lineage"]=missing_lineage_fields(result["provenance"])
        result["provenance_complete"]=not result["missing_lineage"]
        members=self._db.execute(
            "SELECT descriptor_json FROM workflow_job_record_artifacts WHERE job_record_id=? ORDER BY ordinal",
            (job_record_id,),
        ).fetchall()
        result["job_artifacts"]=[json.loads(item["descriptor_json"]) for item in members]
        result["manifest_ready"]=bool(result["manifest_frozen"] and result.get("job_artifact_manifest_sha256"))
        result["job_record_ready"]=bool(result["manifest_ready"] and result["provenance_complete"])
        if result["manifest_ready"]:
            reference={
                "job_record_id":result["job_record_id"],"scheduler_job_id":result["scheduler_job_id"],
                "workflow_run_id":result["workflow_run_id"],"project_run_id":result["project_run_id"],
                "task_id":result["task_id"],"stage_id":result["stage_id"],"backend_id":result["backend_id"],
            }
            result["manifest"]={
                "schema_version":"1.0.0","job_reference":reference,"artifacts":result["job_artifacts"],
            }
        else:
            result["manifest"]=None
        return result
    def authorize_new_job_submission(self,rid,tid):
        """Authorize one explicit retry after the previous scheduler Job is terminal."""
        self._db.execute("BEGIN IMMEDIATE")
        try:
            task=self.task(rid,tid)
            runtime=json.loads(task.get("result_json") or "{}") if task.get("result_json") else {}
            if not isinstance(runtime,dict):
                runtime={}
            previous_id=runtime.get("job_record_id")
            if not previous_id:
                raise JobRecordError("cannot authorize a new Job without an existing durable Job Record")
            previous=self._db.execute(
                "SELECT status FROM workflow_job_records WHERE job_record_id=? AND workflow_run_id=? AND task_id=?",
                (previous_id,rid,tid),
            ).fetchone()
            if previous is None:
                raise JobRecordError("previous Job Record does not belong to this Workflow Run/Task")
            terminal_failures={
                "FAILED_PERMANENT","FAILED_INFRASTRUCTURE","CANCELLED",
                "RETRY_WAIT","ARTIFACTS_INCOMPLETE","LEGACY_SUBMISSION_RECOVERED",
            }
            if previous["status"] not in terminal_failures:
                raise JobRecordError(
                    f"new scheduler Job is not authorized while previous Job Record is {previous['status']!r}"
                )
            for key in (
                "job_id","submission_intent","remote_workdir","submission_time",
                "input_hashes","job_record_error","job_artifacts",
                "job_artifact_manifest_sha256","job_artifact_manifest_error",
                "expected_job_output_roles","job_record_status",
                "job_artifact_manifest_ready","job_record_diagnostics",
            ):
                runtime.pop(key,None)
            runtime.update({
                "new_job_submission":True,
                "previous_job_record_id":previous_id,
                "execution_mode":"real",
            })
            now=time.time()
            self._db.execute(
                "UPDATE workflow_tasks SET status='READY',job_id=NULL,result_json=?,error=NULL,updated_at=? "
                "WHERE run_id=? AND task_id=?",
                (json.dumps(runtime,sort_keys=True,ensure_ascii=False),now,rid,tid),
            )
            self.event(rid,tid,"NEW_JOB_SUBMISSION_AUTHORIZED",{
                "previous_job_record_id":previous_id,
                "previous_job_status":previous["status"],
            })
            self._db.execute("COMMIT")
            return self.job_records_for_task(rid,tid)
        except Exception:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise
    def job_records_for_task(self,rid,tid):
        rows=self._db.execute(
            "SELECT job_record_id FROM workflow_job_records WHERE workflow_run_id=? AND task_id=? ORDER BY created_at,job_record_id",
            (rid,tid),
        ).fetchall()
        return [self.get_job_record(row["job_record_id"]) for row in rows]
    def job_record_for_task(self,rid,tid):
        row=self._db.execute(
            "SELECT job_record_id FROM workflow_job_records WHERE workflow_run_id=? AND task_id=? ORDER BY created_at DESC LIMIT 1",
            (rid,tid),
        ).fetchone()
        return self.get_job_record(row["job_record_id"]) if row else None
    def add_task(self,rid,task):
        self._db.execute("INSERT OR IGNORE INTO workflow_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?)",(rid,task["task_id"],task["stage_id"],task["operation"],json.dumps(task.get("dependencies",[])),json.dumps(dict(task),sort_keys=True,ensure_ascii=False),task.get("status","PENDING"),None,None,None,time.time()))
    def task(self,rid,tid):
        row=self._db.execute("SELECT * FROM workflow_tasks WHERE run_id=? AND task_id=?",(rid,tid)).fetchone()
        if row is None: raise KeyError(tid)
        return dict(row)
    def tasks(self,rid): return [dict(x) for x in self._db.execute("SELECT * FROM workflow_tasks WHERE run_id=? ORDER BY rowid",(rid,))]
    def event(self,rid,tid,event,payload):
        self._db.execute("INSERT INTO workflow_events(run_id,task_id,event,payload_json,created_at) VALUES(?,?,?,?,?)",(rid,tid,event,json.dumps(dict(payload),sort_keys=True,ensure_ascii=False),time.time()))
    def update_task(self,rid,tid,status,*,job_id=None,result=None,error=None,merge_result=False):
        if status not in TASK_STATES: raise ValueError(f"invalid task state: {status}")
        serialized=None
        if result is not None:
            value=dict(result)
            if merge_result:
                old=self._db.execute("SELECT result_json FROM workflow_tasks WHERE run_id=? AND task_id=?",(rid,tid)).fetchone()
                previous=json.loads(old["result_json"]) if old and old["result_json"] else {}
                previous.update(value); value=previous
            serialized=json.dumps(value,sort_keys=True,ensure_ascii=False)
        self._db.execute("UPDATE workflow_tasks SET status=?,job_id=COALESCE(?,job_id),result_json=COALESCE(?,result_json),error=?,updated_at=? WHERE run_id=? AND task_id=?",(status,job_id,serialized,error,time.time(),rid,tid))
        self.event(rid,tid,status,{"job_id":job_id,"error":error})
    def attempt_start(self,rid,tid,job_id=None):
        aid="att-"+uuid.uuid4().hex[:12]
        self._db.execute("INSERT INTO workflow_attempts VALUES(?,?,?,?,?,?,?,?)",(rid,tid,aid,time.time(),None,"RUNNING",job_id,"[]"))
        return aid
    def attempt_finish(self,rid,tid,aid,status,job_id,diagnostics):
        self._db.execute("UPDATE workflow_attempts SET finished_at=?,status=?,job_id=?,diagnostics_json=? WHERE run_id=? AND task_id=? AND attempt_id=?",(time.time(),status,job_id,json.dumps(list(diagnostics)),rid,tid,aid))
    def run_info(self,rid):
        row=self._db.execute("SELECT * FROM workflow_runs WHERE run_id=?",(rid,)).fetchone()
        if row is None: raise KeyError(rid)
        return dict(row)
    def set_run_status(self,rid,status):
        self._db.execute("UPDATE workflow_runs SET status=?,updated_at=? WHERE run_id=?",(status,time.time(),rid))
    def events(self,rid): return [dict(x) for x in self._db.execute("SELECT * FROM workflow_events WHERE run_id=? ORDER BY event_id",(rid,))]
    @staticmethod
    def _pid_alive(pid):
        try: os.kill(pid,0)
        except ProcessLookupError: return False
        except (PermissionError,OSError): return True
        return True
    def acquire_run_lock(self,rid):
        token=uuid.uuid4().hex; self._db.execute("BEGIN IMMEDIATE")
        try:
            row=self._db.execute("SELECT owner_pid FROM workflow_locks WHERE run_id=?",(rid,)).fetchone()
            if row and self._pid_alive(int(row["owner_pid"])):
                self._db.execute("ROLLBACK"); return None
            if row: self._db.execute("DELETE FROM workflow_locks WHERE run_id=?",(rid,))
            self._db.execute("INSERT INTO workflow_locks VALUES(?,?,?,?)",(rid,token,os.getpid(),time.time()))
            self._db.execute("COMMIT"); return token
        except Exception:
            self._db.execute("ROLLBACK"); raise
    def release_run_lock(self,rid,token):
        self._db.execute("DELETE FROM workflow_locks WHERE run_id=? AND owner_token=?",(rid,token))

class WorkflowController:
    def __init__(self,store:WorkflowStore,adapter:WorkflowAdapter|None): self.store,self.adapter=store,adapter
    def create(self,plan,*,job_context=None):
        plan.require_valid()
        mode=getattr(self.adapter,"execution_mode","real") if self.adapter else "real"
        input_identity=None
        resolution_error=None
        resolver=getattr(self.adapter,"resolve_plan_input",None)
        if callable(resolver):
            try:
                input_identity=resolver()
            except Exception as exc:
                resolution_error=f"{type(exc).__name__}: {exc}"
        context=dict(job_context or {})
        if input_identity:
            context.setdefault("initial_structure_artifact",dict(input_identity))
        rid=self.store.create_run(plan,mode,job_context=context)
        tasks=compile_initial_tasks(plan,input_identity=input_identity)
        for task in tasks:
            self.store.add_task(rid,task)
        self.store.event(rid,None,"PLAN_COMPILED",{"plan_hash":plan.sha256,"input_identity":input_identity})
        if resolution_error:
            self.store.update_task(rid,tasks[0]["task_id"],"UNAVAILABLE",error=resolution_error)
            self.store.set_run_status(rid,"UNAVAILABLE")
            self.store.event(rid,tasks[0]["task_id"],"INPUT_ARTIFACT_UNAVAILABLE",{"reason":resolution_error})
        return rid
    @staticmethod
    def _decode_runtime(row):
        try: return json.loads(row.get("result_json") or "{}")
        except (TypeError,json.JSONDecodeError): return {}
    @staticmethod
    def _execute(adapter,task,job,runtime,on_intent,on_job):
        handoff = runtime.get("prepared_input_handoff")
        if handoff is not None:
            method = getattr(adapter, "execute_prepared", None)
            if not callable(method):
                raise RuntimeError("adapter cannot execute a persisted Prepared Input handoff")
            positional = (task, handoff)
        else:
            method = adapter.execute
            positional = (task,)
        try:
            params=inspect.signature(method).parameters
            accepts_kwargs=any(p.kind==inspect.Parameter.VAR_KEYWORD for p in params.values())
        except (TypeError,ValueError): params,accepts_kwargs={},False
        kwargs={}
        for key,val in (("runtime_state",runtime),("on_submission_intent",on_intent),("on_job_submitted",on_job)):
            if accepts_kwargs or key in params: kwargs[key]=val
        return method(*positional,existing_job_id=job,**kwargs)
    def run(self,rid,plan):
        if self.store.run_info(rid)["status"]=="UNAVAILABLE":
            return "UNAVAILABLE"
        if self.adapter is None:
            self.store.set_run_status(rid,"UNAVAILABLE"); self.store.event(rid,None,"ADAPTER_UNAVAILABLE",{"message":"No real adapter injected; no Mock fallback."}); return "UNAVAILABLE"
        lock=self.store.acquire_run_lock(rid)
        if lock is None:
            self.store.event(rid,None,"RUN_LOCKED",{"pid":os.getpid()}); return "LOCKED"
        try:
            self.store.set_run_status(rid,"RUNNING"); processed=set()
            while True:
                row=next((x for x in self.store.tasks(rid) if x["status"]!="COMPLETED" and x["task_id"] not in processed),None)
                if row is None: break
                tid=row["task_id"]; processed.add(tid); state=row["status"]
                if state in {"FAILED_PERMANENT","FAILED_INFRASTRUCTURE","CANCELLED","RETRY_WAIT"}:
                    final = {
                        "FAILED_PERMANENT": "FAILED",
                        "FAILED_INFRASTRUCTURE": "FAILED_INFRASTRUCTURE",
                        "CANCELLED": "CANCELLED",
                        "RETRY_WAIT": "RETRY_WAIT",
                    }[state]
                    self.store.set_run_status(rid,final); return final
                task=json.loads(row["task_json"]); deps=json.loads(row["dependencies_json"])
                if any(self.store.task(rid,d)["status"]!="COMPLETED" for d in deps):
                    self.store.update_task(rid,tid,"BLOCKED",error="Dependency has not completed."); continue
                runtime=self._decode_runtime(row)
                handoff = runtime.get("prepared_input_handoff")
                if handoff is not None:
                    prepared_preflight = getattr(self.adapter, "preflight_prepared", None)
                    if not callable(prepared_preflight):
                        preflight = {"ready": False, "status": "BLOCKED",
                                     "reason": "adapter cannot consume a persisted prepared-input handoff"}
                    else:
                        preflight = prepared_preflight(task, handoff)
                else:
                    preflight=self.adapter.preflight(task)
                if not preflight.get("ready"):
                    reason=str(preflight.get("reason") or preflight.get("status") or "real runtime unavailable")
                    outcome="UNAVAILABLE" if str(preflight.get("status","")).upper()=="UNAVAILABLE" else "BLOCKED"
                    self.store.update_task(rid,tid,outcome,error=reason); self.store.set_run_status(rid,outcome)
                    self.store.event(rid,tid,"PREFLIGHT_BLOCKED",{"reason":reason}); return outcome
                existing=row.get("job_id")
                aid=self.store.attempt_start(rid,tid,existing)
                def on_intent(details):
                    job_record_id=self.store.persist_submission_intent(
                        rid,tid,details,
                        new_submission=bool(
                            details.get("new_job_submission", False)
                            or runtime.pop("new_job_submission", False)
                        ),
                    )
                    context=self.store.run_job_context(rid)["context"]
                    runtime.update({
                        "job_record_id":job_record_id,
                        "workflow_run_id":rid,
                        "project_run_id":context.get("project_run_id"),
                    })
                    return job_record_id
                def on_job(job_id,details):
                    if self.store.run_info(rid).get("execution_mode") != "real":
                        return None
                    if runtime.get("job_record_error") and runtime.get("job_id")==str(job_id):
                        return None
                    try:
                        job_record_id=self.store.persist_job_id(rid,tid,job_id,details)
                    except JobRecordError as exc:
                        # Preserve scheduler recovery for older/custom adapters that
                        # did not emit the durable pre-submit callback. They remain
                        # explicitly untracked and can never yield a ready manifest.
                        diagnostic=f"{type(exc).__name__}: {exc}"
                        current=self.store.task(rid,tid)
                        saved=self._decode_runtime(current)
                        saved.update(dict(details))
                        saved.update({
                            "job_id":str(job_id),"execution_mode":"real",
                            "job_record_error":diagnostic,
                        })
                        self.store.update_task(
                            rid,tid,"SUBMITTED",job_id=str(job_id),
                            result=saved,merge_result=False,
                        )
                        self.store.event(rid,tid,"JOB_RECORD_UNTRACKED",{
                            "job_id":str(job_id),"diagnostic":diagnostic,
                        })
                        runtime.update({
                            "job_id":str(job_id),"job_record_error":diagnostic,
                        })
                        return None
                    runtime.update({"job_record_id":job_record_id,"job_id":str(job_id)})
                    return job_record_id
                self.store.update_task(rid,tid,"INTERRUPTED_RECOVERY" if existing or state in {"SUBMITTING","SUBMISSION_UNKNOWN"} else "READY",job_id=existing)
                try:
                    result=self._execute(self.adapter,task,existing,runtime,on_intent,on_job)
                    for observed in result.state_trace:
                        if observed in {"SUBMITTED","QUEUED","RUNNING"}:
                            self.store.update_task(rid,tid,observed,job_id=result.job_id)
                    payload={"status":result.status,"job_id":result.job_id,"scheduler_state":result.scheduler_state,
                        "application_exit_code":result.application_exit_code,"output_artifacts":[dict(x) for x in result.output_artifacts],
                        "converged":result.converged,"qc":dict(result.qc),"analysis_run_id":result.analysis_run_id,
                        "evidence_package_id":result.evidence_package_id,"diagnostics":list(result.diagnostics),
                        "execution_mode":result.execution_mode,**dict(result.runtime)}
                    if runtime.get("job_record_error"):
                        payload["job_record_error"]=runtime["job_record_error"]
                    if result.job_id and not existing: on_job(result.job_id,payload)
                    job_record=self.store.job_record_for_task(rid,tid)
                    if job_record and result.execution_mode=="real":
                        if result.status=="COMPLETED":
                            try:
                                descriptors=list(result.runtime.get("job_artifacts") or [])
                                if result.runtime.get("job_artifact_manifest_error"):
                                    raise JobRecordError(str(result.runtime["job_artifact_manifest_error"]))
                                if not descriptors:
                                    raise JobRecordError("real adapter returned no verified registered Job Artifact descriptors")
                                job_record=self.store.freeze_job_artifact_manifest(
                                    job_record["job_record_id"],descriptors,
                                    expected_output_roles=tuple(result.runtime.get("expected_job_output_roles") or ()),
                                )
                            except Exception as exc:
                                self.store.update_job_record_status(
                                    job_record["job_record_id"],"ARTIFACTS_INCOMPLETE",
                                    f"{type(exc).__name__}: {exc}",
                                )
                                job_record=self.store.get_job_record(job_record["job_record_id"])
                        else:
                            self.store.update_job_record_status(
                                job_record["job_record_id"],str(result.status),
                                "; ".join(result.diagnostics) or None,
                            )
                            job_record=self.store.get_job_record(job_record["job_record_id"])
                        payload.update({
                            "job_record_id":job_record["job_record_id"],
                            "job_record_status":job_record["status"],
                            "job_artifact_manifest_sha256":job_record.get("job_artifact_manifest_sha256"),
                            "job_artifact_manifest_ready":job_record["manifest_ready"],
                            "job_record_diagnostics":job_record["diagnostics"],
                            "missing_lineage":job_record["missing_lineage"],
                            "provenance_complete":job_record["provenance_complete"],
                            "job_record_ready":job_record["job_record_ready"],
                        })
                    if result.execution_mode=="real" and result.status=="COMPLETED":
                        if job_record is None or not job_record.get("job_record_ready"):
                            reasons=list((job_record or {}).get("diagnostics") or [])
                            for missing in (job_record or {}).get("missing_lineage") or []:
                                if missing not in reasons:
                                    reasons.append(missing)
                            if not reasons:
                                reasons=["No durable, verified same-Job Artifact Manifest is available."]
                            message="Real scheduler Job completed, but its authoritative same-Job Artifact Manifest is not ready: " + "; ".join(map(str,reasons))
                            self.store.update_task(
                                rid,tid,"FAILED_PERMANENT",job_id=result.job_id,
                                result=payload,error=message,merge_result=True,
                            )
                            self.store.attempt_finish(
                                rid,tid,aid,"FAILED_PERMANENT",result.job_id,[message],
                            )
                            self.store.set_run_status(rid,"FAILED")
                            self.store.event(rid,tid,"JOB_ARTIFACT_MANIFEST_BLOCKED",{
                                "job_record_id":job_record.get("job_record_id") if job_record else None,
                                "diagnostics":reasons,
                            })
                            return "FAILED"
                    if result.status in {"SUBMITTED","QUEUED","RUNNING","SUBMISSION_UNKNOWN","INTERRUPTED_RECOVERY","RETRY_WAIT","BLOCKED","UNAVAILABLE","FAILED_INFRASTRUCTURE","CANCELLED"}:
                        self.store.update_task(rid,tid,result.status,job_id=result.job_id,result=payload,error="; ".join(result.diagnostics) or None,merge_result=True)
                        self.store.attempt_finish(rid,tid,aid,result.status,result.job_id,result.diagnostics)
                        self.store.set_run_status(rid,result.status); return result.status
                    if result.status!="COMPLETED":
                        self.store.update_task(rid,tid,"FAILED_PERMANENT",job_id=result.job_id,result=payload,error="; ".join(result.diagnostics) or result.status,merge_result=True)
                        self.store.attempt_finish(rid,tid,aid,"FAILED_PERMANENT",result.job_id,result.diagnostics)
                        self.store.set_run_status(rid,"FAILED"); return "FAILED"
                    if result.scheduler_state!="COMPLETED" or result.application_exit_code!=0 or not result.output_artifacts:
                        self.store.update_task(rid,tid,"FAILED_PERMANENT",job_id=result.job_id,result=payload,error="Scheduler completion is insufficient: app exit code/output verification missing.",merge_result=True)
                        self.store.attempt_finish(rid,tid,aid,"FAILED_PERMANENT",result.job_id,result.diagnostics)
                        self.store.set_run_status(rid,"FAILED"); return "FAILED"
                    self.store.update_task(rid,tid,"POSTPROCESSING",job_id=result.job_id,result=payload,merge_result=True)
                    if task["operation"]=="cp2k.geo_opt":
                        if result.converged is not True:
                            self.store.update_task(rid,tid,"FAILED_PERMANENT",result=payload,error="GEO_OPT convergence gate failed; ENERGY not created.",merge_result=True)
                            self.store.attempt_finish(rid,tid,aid,"FAILED_PERMANENT",result.job_id,result.diagnostics)
                            self.store.set_run_status(rid,"FAILED"); return "FAILED"
                        optimized=next((x for x in result.output_artifacts if x.get("kind")=="optimized_structure" and x.get("sha256")),None)
                        if optimized is None:
                            self.store.update_task(rid,tid,"FAILED_PERMANENT",result=payload,error="Optimized structure Artifact/SHA256 missing.",merge_result=True)
                            self.store.attempt_finish(rid,tid,aid,"FAILED_PERMANENT",result.job_id,result.diagnostics)
                            self.store.set_run_status(rid,"FAILED"); return "FAILED"
                        self.store.update_task(rid,tid,"QC_PASSED",result=payload,merge_result=True)
                        nxt=compile_energy_task(plan,task,optimized); self.store.add_task(rid,nxt)
                        self.store.event(rid,tid,"DYNAMIC_TASK_ADDED",{"task_id":nxt["task_id"],"condition":"geo_opt_converged","parent_artifact_id":optimized["artifact_id"],"parent_sha256":optimized["sha256"]})
                        self.store.update_task(rid,tid,"COMPLETED",result=payload,merge_result=True)
                    elif task["operation"]=="cp2k.energy":
                        analysis_task=dict(task); analysis_task["_upstream_job_reference"]=result.job_id
                        if result.execution_mode=="real":
                            analysis_job_record=self.store.job_record_for_task(rid,tid)
                            if analysis_job_record is None:
                                raise JobRecordError(
                                    "Data_analysis handoff is blocked because this Task has no stable Job Record"
                                )
                            if not analysis_job_record.get("job_record_ready"):
                                raise JobRecordError(
                                    "Data_analysis handoff is blocked because the source lineage or same-Job Artifact Manifest is incomplete"
                                )
                            analysis_task["_job_record_id"]=analysis_job_record["job_record_id"]
                            analysis_task["_job_artifacts"]=analysis_job_record["job_artifacts"]
                            analysis_task["_job_artifact_manifest_sha256"]=analysis_job_record["job_artifact_manifest_sha256"]
                            analysis_task["_job_reference"]=dict(analysis_job_record["job_artifacts"][0]["job_reference"])
                            analysis_task["_job_producer_provenance"]=dict(analysis_job_record["provenance"])
                        analysis=self.adapter.analyze(analysis_task,result.output_artifacts)
                        if analysis.status!="COMPLETED" or not analysis.analysis_run_id or not analysis.evidence_package_id:
                            self.store.update_task(rid,tid,"FAILED_PERMANENT",result=analysis.__dict__,error="Data_analysis Analysis Run/Evidence incomplete.")
                            self.store.attempt_finish(rid,tid,aid,"FAILED_PERMANENT",result.job_id,analysis.diagnostics)
                            self.store.set_run_status(rid,"FAILED"); return "FAILED"
                        self.store.update_task(rid,tid,"COMPLETED",result=analysis.__dict__)
                    else:
                        self.store.update_task(rid,tid,"FAILED_PERMANENT",error="No registered workflow executor.")
                        self.store.set_run_status(rid,"FAILED"); return "FAILED"
                    self.store.attempt_finish(rid,tid,aid,"COMPLETED",result.job_id,result.diagnostics)
                except SubmissionUnknown as exc:
                    self.store.update_task(rid,tid,"SUBMISSION_UNKNOWN",result={"submission_intent":True,"remote_workdir":exc.remote_workdir,"execution_mode":"real"},error=str(exc),merge_result=True)
                    self.store.attempt_finish(rid,tid,aid,"SUBMISSION_UNKNOWN",existing,[str(exc)])
                    self.store.set_run_status(rid,"SUBMISSION_UNKNOWN"); return "SUBMISSION_UNKNOWN"
                except JobSubmissionInterrupted as exc:
                    self.store.update_task(rid,tid,"INTERRUPTED_RECOVERY",job_id=exc.job_id,error=str(exc))
                    self.store.attempt_finish(rid,tid,aid,"INTERRUPTED_RECOVERY",exc.job_id,[str(exc)])
                    self.store.set_run_status(rid,"INTERRUPTED_RECOVERY"); return "INTERRUPTED_RECOVERY"
                except (ConnectionError,TimeoutError) as exc:
                    self.store.update_task(rid,tid,"INTERRUPTED_RECOVERY",job_id=existing,error=str(exc))
                    self.store.attempt_finish(rid,tid,aid,"INTERRUPTED_RECOVERY",existing,[str(exc)])
                    self.store.set_run_status(rid,"INTERRUPTED_RECOVERY"); return "INTERRUPTED_RECOVERY"
                except Exception as exc:
                    message=f"{type(exc).__name__}: {exc}"
                    self.store.update_task(rid,tid,"FAILED_PERMANENT",job_id=existing,error=message)
                    self.store.attempt_finish(rid,tid,aid,"FAILED_PERMANENT",existing,[message])
                    self.store.set_run_status(rid,"FAILED"); return "FAILED"
            states=[x["status"] for x in self.store.tasks(rid)]
            final="COMPLETED" if states and all(x=="COMPLETED" for x in states) else "BLOCKED"
            self.store.set_run_status(rid,final); return final
        finally:
            self.store.release_run_lock(rid,lock)
    def resume(self,rid,plan):
        self.store.event(rid,None,"RESUME_REQUESTED",{}); return self.run(rid,plan)
    def report(self,rid):
        info=self.store.run_info(rid); tasks=self.store.tasks(rid)
        counts={s:sum(x["status"]==s for x in tasks) for s in sorted(TASK_STATES)}
        return {"workflow_run_id":rid,"plan_id":info["plan_id"],"plan_sha256":info["plan_hash"],
            "status":info["status"],"execution_mode":info["execution_mode"],"task_counts":counts,
            "tasks":tasks,"events":self.store.events(rid)}

class MockCP2KWorkflowAdapter:
    """Lifecycle simulator only; never executes CP2K or claims scientific data."""
    execution_mode="mock"
    def __init__(self,*,geo_opt_converged=True,interrupt_once=False):
        self.geo_opt_converged=geo_opt_converged; self.interrupt_once=interrupt_once
        self.submissions={}; self.polls={}; self._interrupted=False
    def preflight(self,task): return {"ready":True,"mode":"mock"}
    def execute(self,task,existing_job_id=None):
        tid=task["task_id"]; job=existing_job_id or self.submissions.get(tid)
        if job is None:
            job="mock-"+tid; self.submissions[tid]=job
            if self.interrupt_once and not self._interrupted:
                self._interrupted=True; raise JobSubmissionInterrupted(job,"simulated connection loss after durable Job ID")
        self.polls[tid]=self.polls.get(tid,0)+1
        converged=self.geo_opt_converged if task["operation"]=="cp2k.geo_opt" else True
        if task["operation"]=="cp2k.geo_opt":
            artifacts=({"artifact_id":"mock-"+tid+"-output","sha256":"a"*64,"kind":"cp2k_output"},
                       {"artifact_id":"mock-"+tid+"-structure","sha256":"b"*64,"kind":"optimized_structure"})
        else: artifacts=({"artifact_id":"mock-"+tid+"-energy","sha256":"c"*64,"kind":"cp2k_output"},)
        return ExecutionResult("COMPLETED",job,"COMPLETED",0,artifacts,converged,{"converged":converged},
            state_trace=("SUBMITTED","QUEUED","RUNNING","COMPLETED"),execution_mode="mock")
    def analyze(self,task,artifacts):
        return ExecutionResult("COMPLETED",scheduler_state="NOT_APPLICABLE",application_exit_code=0,
            output_artifacts=({"artifact_id":"mock-derived-"+task["task_id"],"sha256":"d"*64,"kind":"derived"},),
            analysis_run_id="mock-analysis-"+task["task_id"],evidence_package_id="mock-evidence-"+task["task_id"],
            execution_mode="mock")
