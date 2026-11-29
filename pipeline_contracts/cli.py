"""CLI: plan, validate, preflight, run, status, resume and report."""
from __future__ import annotations
import argparse, json
from pathlib import Path

from .calculation_plan import CalculationPlan, compile_initial_tasks
from .real_workflow import build_real_workflow_adapter
from .workflow import WorkflowController, WorkflowStore, MockCP2KWorkflowAdapter
from .md_postprocessing import run_existing_md_analysis


def _state_path(plan):
    return Path(plan.project_root).expanduser().resolve() / ".pipeline" / "workflow.sqlite"


def _runtime_path(plan, supplied):
    return Path(supplied).expanduser().resolve() if supplied else (
        Path(plan.project_root).expanduser().resolve() / ".pipeline" / "runtime.local.json"
    )


def main(argv=None):
    parser=argparse.ArgumentParser(prog="computation-pipeline")
    sub=parser.add_subparsers(dest="command",required=True)
    for name in ("plan","validate","preflight","run"):
        p=sub.add_parser(name); p.add_argument("plan_file")
        if name in {"preflight","run"}:
            p.add_argument("--runtime-config")
        if name=="run":
            p.add_argument("--mock",action="store_true")
            p.add_argument("--state-db")
    for name in ("status","resume","report"):
        p=sub.add_parser(name); p.add_argument("run_id"); p.add_argument("--state-db",required=True)
        if name=="resume":
            p.add_argument("--mock",action="store_true")
            p.add_argument("--runtime-config")
        if name=="report": p.add_argument("--output")
    md=sub.add_parser("md-analyze", help="post-process already registered MD Artifact IDs; never submits HPC work")
    md.add_argument("--project-root", required=True)
    md.add_argument("--operation", required=True, help="registered Data_analysis operation ID, e.g. md.rdf")
    md.add_argument("--artifact", action="append", required=True, metavar="ARTIFACT_ID=FORMAT_ID",
                    help="registered Artifact ID and explicit Data_analysis format ID; repeat for each source")
    md.add_argument("--parameters-json", help="JSON file containing operation parameters")
    md.add_argument("--metadata-json", help="JSON file containing explicit source metadata (units/PBC/cell/topology)")
    md.add_argument("--roles-json", help="JSON file mapping Artifact IDs to semantic input roles")
    md.add_argument("--upstream-job-reference", help="existing HPC job reference associated with the source Artifacts")
    md.add_argument("--state-db", help="WorkflowStore SQLite path (default: PROJECT_ROOT/.pipeline/workflow.sqlite)")
    md.add_argument("--output", help="optional path for the resulting Workflow Run report")

    args=parser.parse_args(argv)

    if args.command == "md-analyze":
        def read_mapping(path, option):
            if not path:
                return {}
            value = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError(f"{option} must contain a JSON object")
            return value

        artifacts = []
        for value in args.artifact:
            if "=" not in value:
                raise ValueError("--artifact must use ARTIFACT_ID=FORMAT_ID")
            artifact_id, format_id = value.split("=", 1)
            if not artifact_id.strip() or not format_id.strip():
                raise ValueError("--artifact requires both ARTIFACT_ID and FORMAT_ID")
            artifacts.append({"artifact_id": artifact_id.strip(), "format_id": format_id.strip()})
        project_root = Path(args.project_root).expanduser().resolve()
        state_path = Path(args.state_db).expanduser().resolve() if args.state_db else (
            project_root / ".pipeline" / "workflow.sqlite"
        )
        store = WorkflowStore(state_path)
        try:
            report = run_existing_md_analysis(
                store,
                project_root,
                operation_id=args.operation,
                input_artifacts=artifacts,
                parameters=read_mapping(args.parameters_json, "--parameters-json"),
                metadata=read_mapping(args.metadata_json, "--metadata-json"),
                artifact_roles=read_mapping(args.roles_json, "--roles-json"),
                upstream_job_reference=args.upstream_job_reference,
            )
            report["state_db"] = str(store.path)
            if args.output:
                output = Path(args.output).expanduser().resolve()
                if output.exists():
                    raise FileExistsError(f"refusing to overwrite existing report: {output}")
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return 0 if report.get("status") == "COMPLETED" else 1
        finally:
            store.close()

    if args.command in {"plan","validate","preflight","run"}:
        plan=CalculationPlan.load(args.plan_file)
        issues=plan.validate()
        if args.command=="validate":
            print(json.dumps({"valid":not issues,"issues":issues,"plan_sha256":plan.sha256},indent=2))
            return 0 if not issues else 2
        if issues:
            print(json.dumps({"valid":False,"issues":issues},indent=2))
            return 2
        if args.command=="plan":
            print(json.dumps({"plan_sha256":plan.sha256,"initial_tasks":compile_initial_tasks(plan),
                              "dynamic_rule":"cp2k.energy is created only after GEO_OPT QC passes"},indent=2))
            return 0
        runtime_path=_runtime_path(plan,args.runtime_config)
        if args.command=="preflight":
            adapter=build_real_workflow_adapter(plan,plan.project_root,runtime_path)
            task=compile_initial_tasks(plan)[0]
            result=adapter.preflight(task)
            payload={"execution_mode":"real","ready":bool(result.get("ready")),
                     "backend":plan.execution.get("backend"),"runtime_config":str(runtime_path),
                     "preflight":dict(result)}
            print(json.dumps(payload,indent=2,ensure_ascii=False))
            return 0 if result.get("ready") else 1
        state_path=Path(args.state_db).expanduser().resolve() if args.state_db else _state_path(plan)
        store=WorkflowStore(state_path)
        adapter=MockCP2KWorkflowAdapter() if args.mock else build_real_workflow_adapter(plan,plan.project_root,runtime_path)
        ctl=WorkflowController(store,adapter); run_id=ctl.create(plan)
        status=ctl.run(run_id,plan)
        mode="mock" if args.mock else getattr(adapter,"execution_mode","real")
        detail=getattr(adapter,"reason",None)
        payload={"workflow_run_id":run_id,"status":status,"state_db":str(store.path),
                 "execution_mode":mode,"runtime_config":None if args.mock else str(runtime_path)}
        if detail: payload["unavailable_reason"]=detail
        print(json.dumps(payload,indent=2,ensure_ascii=False))
        store.close()
        return 0 if status=="COMPLETED" else 1

    store=WorkflowStore(args.state_db)
    info=store.run_info(args.run_id)
    plan=CalculationPlan.from_mapping(json.loads(info["plan_json"]))
    if args.command=="status":
        result={"workflow_run_id":args.run_id,"status":info["status"],
                "execution_mode":info["execution_mode"],"tasks":store.tasks(args.run_id)}
    else:
        runtime_path=_runtime_path(plan,getattr(args,"runtime_config",None))
        adapter=MockCP2KWorkflowAdapter() if getattr(args,"mock",False) else build_real_workflow_adapter(plan,plan.project_root,runtime_path)
        ctl=WorkflowController(store,adapter)
        if args.command=="resume":
            status=ctl.resume(args.run_id,plan)
            result={"workflow_run_id":args.run_id,"status":status,
                    "execution_mode":getattr(adapter,"execution_mode","real")}
            reason=getattr(adapter,"reason",None)
            if reason: result["unavailable_reason"]=reason
        else:
            result=ctl.report(args.run_id)
            if args.output:
                Path(args.output).write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    print(json.dumps(result,indent=2,ensure_ascii=False))
    store.close()
    return 0


if __name__=="__main__":
    raise SystemExit(main())
