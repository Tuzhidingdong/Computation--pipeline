"""CLI for CalculationPlan workflows and persistent project-level orchestration."""
from __future__ import annotations
import argparse
import json
import hashlib
from pathlib import Path

from .calculation_plan import CalculationPlan, compile_initial_tasks
from .real_workflow import build_real_workflow_adapter
from .workflow import WorkflowController, WorkflowStore, MockCP2KWorkflowAdapter
from .plan_compiler import compile_docx, confirm_manifest_claims, compile_confirmed_manifest, write_manifest


def _emit_json(payload, *, indent=2):
    """ASCII-safe stdout for legacy Windows console encodings; files remain UTF-8."""
    import sys
    sys.stdout.write(json.dumps(payload, ensure_ascii=True, indent=indent, default=str) + "\n")


def _read_cli_json_object(path, *, label, attach_source=False):
    """Read a JSON object without executing or importing user-supplied code."""
    source = Path(path).expanduser()
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise ValueError(f"cannot read {label} file {source}: {exc}") from exc
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} must be a UTF-8 JSON object: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} must contain a JSON object")
    result = dict(value)
    if attach_source:
        result["source_path"] = str(source.resolve())
        result["source_sha256"] = hashlib.sha256(raw).hexdigest()
    return result


def _load_cli_schema_pack(args):
    """Resolve one exact, validated Schema Pack from an explicit directory registry."""
    from .intake.registry import SchemaPackRegistry

    directory = (
        Path(args.schema_pack_dir).expanduser()
        if args.schema_pack_dir
        else Path(__file__).resolve().parent / "intake" / "schemas"
    )
    registry = SchemaPackRegistry.from_directory(directory)
    pack = registry.get(args.schema_pack_id, args.schema_pack_version)
    if pack is not None:
        return pack
    versions = registry.versions(args.schema_pack_id)
    if versions:
        raise ValueError(
            f"schema pack version mismatch for {args.schema_pack_id}: "
            f"requested {args.schema_pack_version}; registered versions: {', '.join(versions)}"
        )
    raise ValueError(
        f"schema pack is not registered: {args.schema_pack_id}@{args.schema_pack_version} "
        f"(registry directory: {directory.resolve()})"
    )


def _load_cli_project_profile(args):
    """Load an explicitly selected Project Profile and verify its exact version."""
    profile_path = args.project_profile
    selected_version = args.profile_version
    if not profile_path:
        if selected_version:
            raise ValueError("--profile-version requires --project-profile")
        return None
    if not selected_version:
        raise ValueError("--profile-version is required with --project-profile")
    profile = _read_cli_json_object(
        profile_path, label="Project Profile", attach_source=True,
    )
    project_id = profile.get("project_id")
    actual_version = profile.get("profile_version")
    if not isinstance(project_id, str) or not project_id.strip():
        raise ValueError("Project Profile must declare a non-empty project_id")
    if not isinstance(actual_version, str) or not actual_version.strip():
        raise ValueError("Project Profile must declare a non-empty profile_version")
    if actual_version != selected_version:
        raise ValueError(
            f"Project Profile version mismatch: requested {selected_version}; "
            f"file declares {actual_version}"
        )
    return profile


def _resolve_cli_intake_adapter(adapter_id, registry):
    """Resolve only an already-registered in-process adapter; never import a ref."""
    if adapter_id is None:
        return None
    from .intake.compiler import IntakeAdapterRegistry

    if not isinstance(adapter_id, str) or not adapter_id.strip():
        raise ValueError("--adapter-id must be a non-empty registered adapter ID")
    if any(token in adapter_id for token in ("/", "\\", ":", "..")):
        raise ValueError(
            "--adapter-id must be a registry key; module paths and import references are unsafe"
        )
    if not isinstance(registry, IntakeAdapterRegistry):
        raise ValueError(
            f"adapter '{adapter_id}' is not available: no explicit IntakeAdapterRegistry "
            "was supplied by the embedding application"
        )
    try:
        return registry.resolve(adapter_id)
    except KeyError as exc:
        raise ValueError(str(exc)) from exc


def _add_generic_schema_pack_arguments(command):
    command.add_argument("--schema-pack-id", required=True,
                         help="exact registered Task Schema Pack ID")
    command.add_argument("--schema-pack-version", required=True,
                         help="exact registered Task Schema Pack version; no latest fallback")
    command.add_argument(
        "--schema-pack-dir",
        help="directory containing validated *.schema-pack.json files "
             "(default: the package's built-in schema registry)",
    )


def _add_generic_profile_arguments(command):
    command.add_argument("--project-profile", help="JSON Project Profile file; values remain separate from owner Intake")
    command.add_argument(
        "--profile-version",
        help="exact Project Profile version; required whenever --project-profile is supplied",
    )


def _generic_cli_error(code, error, *, exit_code=2):
    _emit_json({"valid": False, "error_code": code, "error": str(error)})
    return exit_code


def _project_result_exit_code(result) -> int:
    """Return non-zero when either the Project result or nested pipeline result failed."""
    nested = result.get("pipeline_result") if isinstance(result, dict) else None
    statuses = []
    for item in (result, nested):
        if isinstance(item, dict):
            statuses.extend([item.get("status"), item.get("project_status")])
    if "BLOCKED" in statuses or (
        isinstance(result, dict)
        and result.get("planning_status") in {"BLOCKED", "NEEDS_DECISION", "UNSUPPORTED"}
    ):
        return 2
    if any(status in {"FAIL", "FAILED", "FAILED_INFRASTRUCTURE"} for status in statuses):
        return 1
    return 0


def _state_path(plan):
    return Path(plan.project_root).expanduser().resolve() / ".pipeline" / "workflow.sqlite"


def _runtime_path(plan, supplied):
    return Path(supplied).expanduser().resolve() if supplied else (
        Path(plan.project_root).expanduser().resolve() / ".pipeline" / "runtime.local.json"
    )


def _project_cli(args) -> int:
    from .project_pipeline import ProjectPipeline, load_integration_factory

    if args.project_action in {"structure-inventory", "select-structures"}:
        state_db = Path(args.state_db).expanduser()
        output_root = Path(args.output_root).expanduser()
        if not state_db.is_file():
            raise FileNotFoundError(
                f"read-only Structure Inventory commands require the existing ProjectPipeline database: {state_db}"
            )
        if not output_root.is_dir():
            raise FileNotFoundError(
                f"read-only Structure Inventory commands require the existing Project Run output root: {output_root}"
            )
    pipeline = ProjectPipeline(args.state_db, args.output_root)
    try:
        if args.project_action == "start":
            result = pipeline.start_docx(args.docx_file, project_id=args.project_id,
                                         compiler=args.compiler, plan_version=args.plan_version)
        elif args.project_action == "start-resolved":
            result = pipeline.start_from_resolved_manifest(
                args.resolved_manifest_file,
                parent_manifest_path=args.parent_manifest_file,
                frozen_docx_path=args.docx_file,
                project_id=args.project_id,
                project_profile_path=args.project_profile,
                expected_resolved_manifest_sha256=args.expected_resolved_manifest_sha256,
                expected_parent_manifest_sha256=args.expected_parent_manifest_sha256,
                expected_frozen_docx_sha256=args.expected_frozen_docx_sha256,
            )
        elif args.project_action == "structure-inventory":
            result = pipeline.build_structure_inventory(
                args.project_run_id, project_profile_path=args.project_profile,
            )
        elif args.project_action == "select-structures":
            if not args.confirm_selection:
                raise ValueError("explicit --confirm-selection is required; selection never starts model generation")
            result = pipeline.select_structure_targets(
                args.project_run_id, mode=args.mode,
                target_ids=args.target_id or [],
                selected_by=args.selected_by, rationale=args.rationale,
                expected_inventory_sha256=args.expected_inventory_sha256,
                project_profile_path=args.project_profile,
            )
        elif args.project_action == "generate-models":
            run_root = pipeline._run_root(args.project_run_id)
            integrations = load_integration_factory(
                args.integration_factory,
                project_root=run_root, run_root=run_root,
                factory_options={
                    "source_root": args.data_analysis_source_root,
                    "data_analysis_project_root": args.data_analysis_project_root,
                },
            )
            model_config = None
            if args.model_generation_config:
                model_config = json.loads(Path(args.model_generation_config).read_text(encoding="utf-8"))
                if not isinstance(model_config, dict):
                    raise ValueError("--model-generation-config must contain a JSON object")
            result = pipeline.generate_models(
                args.project_run_id, model_config,
                data_analysis_api=integrations["data_analysis_api"],
                preview_renderer=integrations.get("preview_renderer"),
                structure_writer=integrations.get("structure_writer"),
                validator=integrations.get("validator"),
                project_profile_path=args.project_profile,
                data_analysis_project_root=integrations.get(
                    "data_analysis_project_root", args.data_analysis_project_root
                ),
            )
        elif args.project_action == "freeze-plan":
            plan_data = json.loads(Path(args.calculation_plan_file).read_text(encoding="utf-8"))
            if not isinstance(plan_data, dict):
                raise ValueError("CalculationPlan file must contain a JSON object")
            result = pipeline.freeze_calculation_plan(args.project_run_id, plan_data)
        elif args.project_action == "prepare-inputs":
            run_root = pipeline._run_root(args.project_run_id)
            approval_stage = pipeline.lifecycle.stage(args.project_run_id, "MODEL_APPROVAL")
            bound_artifact_root = (
                approval_stage["outputs"].get("data_analysis_project_root")
                or args.data_analysis_project_root
            )
            integrations = load_integration_factory(
                args.integration_factory,
                project_root=run_root, run_root=run_root,
                factory_options={
                    "source_root": args.data_analysis_source_root,
                    "data_analysis_project_root": bound_artifact_root,
                },
            )
            from .integrations.chem_scitoolkit import build_chem_scitoolkit_integration
            chem_integration = build_chem_scitoolkit_integration(args.chem_scitoolkit_source_root)
            result = pipeline.prepare_cp2k_inputs(
                args.project_run_id,
                data_analysis_api=integrations["data_analysis_api"],
                chem_scitoolkit=chem_integration,
                data_analysis_project_root=integrations.get(
                    "data_analysis_project_root", bound_artifact_root
                ),
            )
        elif args.project_action in {"preflight-prepared-inputs", "execute-prepared-inputs"}:
            run_root = pipeline._run_root(args.project_run_id)
            approval_stage = pipeline.lifecycle.stage(args.project_run_id, "MODEL_APPROVAL")
            bound_artifact_root = (
                approval_stage["outputs"].get("data_analysis_project_root")
                or args.data_analysis_project_root
            )
            integrations = load_integration_factory(
                args.integration_factory,
                project_root=run_root, run_root=run_root,
                factory_options={
                    "source_root": args.data_analysis_source_root,
                    "data_analysis_project_root": bound_artifact_root,
                },
            )
            result = pipeline.execute_prepared_cp2k_inputs(
                args.project_run_id,
                data_analysis_api=integrations["data_analysis_api"],
                data_analysis_project_root=integrations.get(
                    "data_analysis_project_root", bound_artifact_root
                ),
                runtime_config=args.runtime_config,
                authorize_submission=(args.project_action == "execute-prepared-inputs"),
            )
            if args.project_action == "execute-prepared-inputs" and not args.authorize_submit:
                raise ValueError("execute-prepared-inputs requires explicit --authorize-submit")
        elif args.project_action == "status":
            result = pipeline.status(args.project_run_id)
        elif args.project_action == "review":
            result = pipeline.review(args.project_run_id)
        elif args.project_action == "confirm":
            try:
                changes = json.loads(args.changes)
            except json.JSONDecodeError as exc:
                raise ValueError("--changes must be a JSON object") from exc
            if not isinstance(changes, dict):
                raise ValueError("--changes must decode to a JSON object")
            result = pipeline.confirm_evidence(
                args.project_run_id, evidence_ids=args.evidence_id,
                confirmer=args.confirmed_by, rationale=args.rationale, changes=changes,
            )
        elif args.project_action == "plan":
            integrations = {}
            if args.integration_factory:
                integrations = load_integration_factory(
                    args.integration_factory,
                    project_root=pipeline._run_root(args.project_run_id),
                    run_root=pipeline._run_root(args.project_run_id),
                    factory_options={
                        "source_root": getattr(args, "data_analysis_source_root", None),
                        "data_analysis_project_root": getattr(args, "data_analysis_project_root", None),
                    },
                )
            result = pipeline.plan_scientific(
                args.project_run_id,
                profile_path=args.project_profile,
                data_analysis_api=integrations.get("data_analysis_api"),
                data_analysis_project_root=integrations.get("data_analysis_project_root", args.data_analysis_project_root),
                runtime_verified_version=args.runtime_verified_version,
            )
        elif args.project_action == "research":
            integrations = {}
            if args.integration_factory:
                integrations = load_integration_factory(
                    args.integration_factory,
                    project_root=pipeline._run_root(args.project_run_id),
                    run_root=pipeline._run_root(args.project_run_id),
                    factory_options={
                        "source_root": getattr(args, "data_analysis_source_root", None),
                        "data_analysis_project_root": getattr(args, "data_analysis_project_root", None),
                    },
                )
            result = pipeline.research_scientific(
                args.project_run_id, profile_path=args.project_profile,
                skill_executor=integrations.get("skill_executor"),
                allow_external_ai=args.allow_external_ai,
                paperqa2_documents=args.paperqa2_document or (),
                paperqa2_consent=args.allow_paperqa2_processing,
                allow_local_evidence_to_external_ai=args.allow_local_evidence_to_external_ai,
                data_analysis_api=integrations.get("data_analysis_api"),
                data_analysis_project_root=integrations.get("data_analysis_project_root", args.data_analysis_project_root),
                full_text_enabled=args.full_text,
                literature_acquisition_config_path=args.literature_config,
                max_full_text_candidates=args.max_full_text_candidates,
                max_records=args.max_records, max_calls=args.max_calls,
            )
        elif args.project_action == "decisions":
            result = pipeline.scientific_decisions(args.project_run_id)
        elif args.project_action == "approve-decision":
            integrations = {}
            if args.integration_factory:
                integrations = load_integration_factory(
                    args.integration_factory,
                    project_root=pipeline._run_root(args.project_run_id),
                    run_root=pipeline._run_root(args.project_run_id),
                    factory_options={
                        "source_root": getattr(args, "data_analysis_source_root", None),
                        "data_analysis_project_root": getattr(args, "data_analysis_project_root", None),
                    },
                )
            result = pipeline.approve_scientific_decision(
                args.project_run_id, decision_id=args.decision_id,
                option_id=args.option_id, approved_by=args.approved_by,
                rationale=args.rationale, profile_path=args.project_profile,
                data_analysis_api=integrations.get("data_analysis_api"),
                data_analysis_project_root=integrations.get("data_analysis_project_root", args.data_analysis_project_root),
            )
        elif args.project_action == "approve":
            result = pipeline.approve_model(
                args.project_run_id, candidate_id=args.candidate_id,
                approver=args.approver, approved=args.approve,
            )
        elif args.project_action == "resume":
            run_root = pipeline._run_root(args.project_run_id)
            integrations = load_integration_factory(
                args.integration_factory, project_root=run_root, run_root=run_root,
            )
            model_config = json.loads(Path(args.model_spec).read_text(encoding="utf-8")) if args.model_spec else None
            plan_data = json.loads(Path(args.calculation_plan).read_text(encoding="utf-8")) if args.calculation_plan else None
            result = pipeline.resume_mock(
                args.project_run_id,
                data_analysis_api=integrations["data_analysis_api"],
                model_config=model_config, calculation_plan_data=plan_data,
                preview_renderer=integrations.get("preview_renderer"),
                structure_writer=integrations.get("structure_writer"),
                validator=integrations.get("validator"),
            )
        elif args.project_action == "report":
            result = pipeline.report(args.project_run_id)
            if args.output:
                Path(args.output).expanduser().resolve().write_text(
                    json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n",
                    encoding="utf-8",
                )
        else:
            raise ValueError(f"unsupported project action: {args.project_action}")
        _emit_json(result)
        return _project_result_exit_code(result)
    finally:
        pipeline.close()


def main(argv=None, *, intake_adapter_registry=None):
    """Run the CLI; adapters are accepted only from an explicit in-process registry."""
    parser=argparse.ArgumentParser(prog="computation-pipeline")
    sub=parser.add_subparsers(dest="command",required=True)

    project=sub.add_parser("project", help="persistent project-level DOCX-to-report orchestration")
    project_sub=project.add_subparsers(dest="project_action",required=True)
    p=project_sub.add_parser("start", help="retain and compile a Frozen DOCX into a Project Run")
    p.add_argument("docx_file"); p.add_argument("--project-id",required=True)
    p.add_argument("--compiler",choices=["generic","corr_dft_v4_1"],default="corr_dft_v4_1")
    p.add_argument("--plan-version"); p.add_argument("--state-db",required=True)
    p.add_argument("--output-root",required=True)
    p=project_sub.add_parser(
        "start-resolved",
        help="create an immutable Project Run from a verified resolved Manifest, its parent Manifest and Frozen DOCX",
    )
    p.add_argument("resolved_manifest_file")
    p.add_argument("--parent-manifest-file", required=True)
    p.add_argument("--docx-file", required=True)
    p.add_argument("--project-id", required=True)
    p.add_argument("--project-profile", required=True)
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--expected-resolved-manifest-sha256")
    p.add_argument("--expected-parent-manifest-sha256")
    p.add_argument("--expected-frozen-docx-sha256")
    p=project_sub.add_parser(
        "structure-inventory",
        help="extract a SHA-bound read-only target inventory from one retained Project Run; invokes no Builder",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--project-profile", help="exact Project Profile file when no run-owned copy/Manifest overlay is available")
    p=project_sub.add_parser(
        "select-structures",
        help="record an explicit ALL or SPECIFIED structure scope selection; does not generate structures",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--project-profile", help="same exact Project Profile file used to create the current Inventory")
    p.add_argument("--mode", choices=["all", "specified"], required=True)
    p.add_argument("--target-id", action="append", default=[], help="repeat for each selected target; required with --mode specified")
    p.add_argument("--selected-by", required=True)
    p.add_argument("--rationale", required=True)
    p.add_argument("--expected-inventory-sha256", required=True)
    p.add_argument("--confirm-selection", action="store_true", required=True,
                   help="affirm that this command records the requested selection; it does not grant scientific approval")
    p=project_sub.add_parser(
        "generate-models",
        help="plan model recipes directly from the reviewed Project Run Manifest, invoke the registered Builder, and prepare candidates for explicit review",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--project-profile", help="versioned Project Profile; defaults to the retained Run copy")
    p.add_argument("--model-generation-config",
                   help="optional compatibility override JSON; supply model_specs only for the legacy explicit ModelSpec route")
    p.add_argument("--integration-factory", required=True,
                   help="module:function returning the existing Data_analysis API and registered 3D preview renderer")
    p.add_argument("--data-analysis-source-root", required=True,
                   help="exact reviewed Data_analysis PR #11 checkout")
    p.add_argument("--data-analysis-project-root", required=True,
                   help="existing Data_analysis project registry holding source Artifact parents")
    p=project_sub.add_parser(
        "freeze-plan",
        help="validate and freeze a CalculationPlan after explicit model approval; creates no Workflow Run",
    )
    p.add_argument("project_run_id")
    p.add_argument("calculation_plan_file")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p=project_sub.add_parser(
        "prepare-inputs",
        help="prepare and register local CP2K input files from the approved structure Artifact and frozen Plan; never executes",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--integration-factory", required=True,
                   help="Data_analysis module:function factory for the exact PR #11 Artifact API")
    p.add_argument("--data-analysis-source-root", required=True,
                   help="exact reviewed Data_analysis PR #11 checkout")
    p.add_argument("--data-analysis-project-root",
                   help="existing Data_analysis project workspace; defaults to the root recorded at candidate approval")
    p.add_argument("--chem-scitoolkit-source-root", required=True,
                   help="clean chem-scitoolkit PR #1 checkout at the reviewed pinned commit")
    for name in ("preflight-prepared-inputs", "execute-prepared-inputs"):
        p=project_sub.add_parser(
            name,
            help=("read-only real HPC preflight for the already registered CP2K input" if name == "preflight-prepared-inputs"
                  else "explicitly authorize execution of the already registered CP2K input through the existing Real HPC adapter"),
        )
        p.add_argument("project_run_id")
        p.add_argument("--state-db", required=True)
        p.add_argument("--output-root", required=True)
        p.add_argument("--runtime-config", required=True,
                       help="local-only runtime JSON; its Data_analysis source_root must point to the pinned PR #11 checkout")
        p.add_argument("--integration-factory", required=True,
                       help="module:function returning the pinned Data_analysis Artifact API")
        p.add_argument("--data-analysis-source-root", required=True,
                       help="clean Data_analysis PR #11 checkout at the pinned commit")
        p.add_argument("--data-analysis-project-root",
                       help="existing Data_analysis project workspace; defaults to the root recorded at approval")
        if name == "execute-prepared-inputs":
            p.add_argument("--authorize-submit", action="store_true", required=True,
                           help="explicit authorization gate for HPC staging and Slurm submission")
    for name in ("status","review","report"):
        p=project_sub.add_parser(name)
        p.add_argument("project_run_id"); p.add_argument("--state-db",required=True)
        p.add_argument("--output-root",required=True)
        if name=="report": p.add_argument("--output")
    p=project_sub.add_parser("confirm", help="record explicit source-evidence confirmation")
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True)
    p.add_argument("--output-root",required=True); p.add_argument("--evidence-id",action="append",required=True)
    p.add_argument("--confirmed-by",required=True); p.add_argument("--rationale",required=True)
    p.add_argument("--changes",required=True,help="JSON object describing the confirmation/change")
    p=project_sub.add_parser("plan", help="compile an evidence-first Scientific Planning Bundle for an existing Project Run")
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True)
    p.add_argument("--output-root",required=True); p.add_argument("--project-profile")
    p.add_argument("--integration-factory",help="optional existing Data_analysis API factory module:function")
    p.add_argument("--data-analysis-project-root")
    p.add_argument("--data-analysis-source-root", help="exact Data_analysis Git checkout; required by the pinned PR #11 factory")
    p.add_argument(
        "--runtime-verified-version",
        help="independent version observed from the installed runtime; never inferred from Project Profile or source documents",
    )
    p=project_sub.add_parser("research", help="classify scientific issues and run bounded academic literature research")
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True); p.add_argument("--output-root",required=True)
    p.add_argument("--project-profile"); p.add_argument("--integration-factory",help="optional existing host factory returning skill_executor and/or Data_analysis API")
    p.add_argument("--data-analysis-project-root",help="existing Data_analysis project root to reuse while compiling Source Package Artifacts")
    p.add_argument("--data-analysis-source-root",help="exact Data_analysis PR #11 checkout at commit 489ac0da2999e002add50d8181d8cb92274c7d05")
    p.add_argument("--full-text",action="store_true",help="after literature metadata search, download supported publisher MAIN/SI full text and preprocess Source Packages")
    p.add_argument("--literature-config",help="local-only literature acquisition JSON config; Cookie files are referenced by path and never embedded")
    p.add_argument("--max-full-text-candidates",type=int,help="override the configured maximum full-text targets for this Project Run")
    p.add_argument("--allow-external-ai",action="store_true",help="explicitly allow the configured host Skill executor to assess retrieved evidence")
    p.add_argument("--paperqa2-document",action="append",default=[],help="local paper file for optional PaperQA2")
    p.add_argument("--allow-paperqa2-processing",action="store_true",help="consent to send selected local papers to the configured PaperQA2 provider")
    p.add_argument("--allow-local-evidence-to-external-ai",action="store_true",help="separately allow local PaperQA2 excerpts to be passed to the optional external Skill executor")
    p.add_argument("--max-records",type=int,default=100); p.add_argument("--max-calls",type=int,default=8)
    p=project_sub.add_parser("decisions", help="display the latest Scientific Decision Dossier")
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True); p.add_argument("--output-root",required=True)
    p=project_sub.add_parser("approve-decision", help="approve one proposed scientific option and recompile a new Project Run revision")
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True); p.add_argument("--output-root",required=True)
    p.add_argument("--decision-id",required=True); p.add_argument("--option-id",required=True)
    p.add_argument("--approved-by",required=True); p.add_argument("--rationale",required=True)
    p.add_argument("--project-profile"); p.add_argument("--integration-factory",help="optional existing Data_analysis API factory")
    p.add_argument("--data-analysis-project-root")
    p.add_argument("--data-analysis-source-root", help="exact Data_analysis Git checkout; required by the pinned PR #11 factory")
    p=project_sub.add_parser("approve", help="explicitly approve and freeze a reviewed model candidate")
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True); p.add_argument("--output-root",required=True)
    p.add_argument("--candidate-id",required=True); p.add_argument("--approver",required=True)
    p.add_argument("--approve",action="store_true",required=True)
    p=project_sub.add_parser("resume", help="continue model and Mock workflow stages from persisted state")
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True); p.add_argument("--output-root",required=True)
    p.add_argument("--mode",choices=["mock"],required=True)
    p.add_argument("--integration-factory",required=True,help="module:function returning the existing Data_analysis API and preview renderer")
    p.add_argument("--model-spec",help="JSON ModelSpec bundle; required on first resume before candidate generation")
    p.add_argument("--calculation-plan",help="complete CalculationPlan JSON; required before calculation after approval")

    generate_template = sub.add_parser(
        "generate-intake-template",
        help="generate a deterministic project-neutral TOML Intake template from an exact registered Schema Pack",
    )
    _add_generic_schema_pack_arguments(generate_template)
    _add_generic_profile_arguments(generate_template)
    generate_template.add_argument("--task-context", help="optional JSON task/applicability context")
    generate_template.add_argument("--output", required=True)

    compile_intake_parser = sub.add_parser(
        "compile-intake",
        help="compile a generic owner TOML Intake into the existing Project Manifest contract",
    )
    compile_intake_parser.add_argument("intake_file")
    _add_generic_schema_pack_arguments(compile_intake_parser)
    _add_generic_profile_arguments(compile_intake_parser)
    compile_intake_parser.add_argument(
        "--adapter-id",
        help="exact ID of an adapter already registered by the embedding application",
    )
    compile_intake_parser.add_argument("--plan-version")
    compile_intake_parser.add_argument("--output", required=True)

    for name in ("compile-docx", "compile-v41-docx"):
        p=sub.add_parser(name); p.add_argument("docx_file")
        p.add_argument("--plan-version"); p.add_argument("--output", required=True)
        if name == "compile-docx": p.add_argument("--project-id", required=True)
    p=sub.add_parser("compile-v41-intake")
    p.add_argument("intake_file")
    p.add_argument("--plan-version")
    p.add_argument("--output", required=True)
    p=sub.add_parser("confirm-manifest")
    p.add_argument("manifest_file"); p.add_argument("--evidence-id", action="append", required=True)
    p.add_argument("--confirmed-by", required=True); p.add_argument("--rationale", required=True)
    p.add_argument("--output", required=True)
    p=sub.add_parser("resolve-v41-planning")
    p.add_argument("manifest_file")
    p.add_argument("--orientation-scope", choices=["per_catalyst","across_both_systems"], required=True)
    p.add_argument("--fragment-spin-resolution", choices=["retain_all_six","select_four_explicitly"], required=True)
    p.add_argument("--fragment-spin-candidate", action="append", default=[])
    p.add_argument("--confirmed-by", required=True); p.add_argument("--rationale", required=True)
    p.add_argument("--output", required=True)
    p=sub.add_parser("compile-calculation-plan")
    p.add_argument("manifest_file"); p.add_argument("calculation_plan_file")
    for name in ("plan","validate","preflight","run"):
        p=sub.add_parser(name); p.add_argument("plan_file")
        if name in {"preflight","run"}: p.add_argument("--runtime-config")
        if name=="run": p.add_argument("--mock",action="store_true"); p.add_argument("--state-db")
    for name in ("status","resume","report"):
        p=sub.add_parser(name); p.add_argument("run_id"); p.add_argument("--state-db",required=True)
        if name=="resume": p.add_argument("--mock",action="store_true"); p.add_argument("--runtime-config")
        if name=="report": p.add_argument("--output")
    args=parser.parse_args(argv)

    if args.command == "generate-intake-template":
        try:
            schema_pack = _load_cli_schema_pack(args)
            project_profile = _load_cli_project_profile(args)
            task_context = (
                _read_cli_json_object(args.task_context, label="Task Context")
                if args.task_context else None
            )
            from .intake.template import generate_intake_template
            rendered = generate_intake_template(
                schema_pack=schema_pack,
                project_profile=project_profile,
                task_context=task_context,
            )
        except (OSError, ValueError, TypeError, KeyError) as exc:
            return _generic_cli_error("TEMPLATE_INPUT_ERROR", exc)
        rendered_bytes = rendered.encode("utf-8")
        try:
            target = Path(args.output).expanduser().resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            # Write the exact bytes that are hashed below. Path.write_text() uses
            # platform text-mode newline translation on Windows (LF -> CRLF).
            target.write_bytes(rendered_bytes)
        except (OSError, ValueError) as exc:
            return _generic_cli_error("OUTPUT_ERROR", exc, exit_code=1)
        _emit_json({
            "valid": True,
            "template": str(target),
            "schema_pack_id": schema_pack.schema_pack_id,
            "schema_pack_version": schema_pack.schema_pack_version,
            "project_id": project_profile.get("project_id") if project_profile else None,
            "profile_version": project_profile.get("profile_version") if project_profile else None,
            "template_sha256": hashlib.sha256(rendered_bytes).hexdigest(),
            "diagnostics": [],
        })
        return 0
    if args.command == "compile-intake":
        try:
            schema_pack = _load_cli_schema_pack(args)
            project_profile = _load_cli_project_profile(args)
            adapter = _resolve_cli_intake_adapter(args.adapter_id, intake_adapter_registry)
            from .intake.compiler import compile_intake
            result = compile_intake(
                args.intake_file,
                schema_pack=schema_pack,
                profile=project_profile,
                adapter=adapter,
                plan_version=args.plan_version,
            )
        except (OSError, ValueError, TypeError, KeyError) as exc:
            return _generic_cli_error("COMPILATION_ERROR", exc)
        try:
            written = write_manifest(result, args.output)
        except (OSError, ValueError) as exc:
            return _generic_cli_error("OUTPUT_ERROR", exc, exit_code=1)
        manifest = result.manifest
        intake_source = manifest.get("intake_source", {})
        _emit_json({
            "valid": True,
            "manifest": str(written.resolve()),
            "compilation_status": manifest.get("compilation_status"),
            "schema_pack_id": schema_pack.schema_pack_id,
            "schema_pack_version": schema_pack.schema_pack_version,
            "source_sha256": intake_source.get("sha256"),
            "pending_records": list(manifest.get("unresolved_structured_fields", [])),
            "conflict_records": list(manifest.get("source_conflicts", [])),
            "decision_records": list(manifest.get("intake_decision_records", [])),
            "diagnostics": [dict(item) for item in result.diagnostics],
        })
        # Partial, valid Intakes are successful compilations; their pending records
        # remain reviewable in the Manifest and do not turn the command into a failure.
        return 0
    if args.command == "project":
        return _project_cli(args)
    if args.command == "compile-docx":
        result = compile_docx(args.docx_file, project_id=args.project_id, plan_version=args.plan_version)
        write_manifest(result, args.output)
        _emit_json({"manifest":str(Path(args.output).resolve()),
                    "compilation_status":result.manifest["compilation_status"],
                    "diagnostics":list(result.diagnostics)})
        return 2 if any(item.get("blocks_execution") for item in result.diagnostics) else 0
    if args.command == "compile-v41-docx":
        from projects.corr_dft_v4_1.plan_compiler import compile_v41_docx
        result = compile_v41_docx(args.docx_file, plan_version=args.plan_version)
        write_manifest(result, args.output)
        _emit_json({"manifest":str(Path(args.output).resolve()),
                    "compilation_status":result.manifest["compilation_status"],
                    "diagnostics":list(result.diagnostics)})
        return 2 if any(item.get("blocks_execution") for item in result.diagnostics) else 0
    if args.command == "compile-v41-intake":
        from projects.corr_dft_v4_1.intake_compiler import (
            V41IntakeCompilationError, compile_v41_intake,
        )
        try:
            result = compile_v41_intake(args.intake_file, plan_version=args.plan_version)
        except (V41IntakeCompilationError, OSError) as exc:
            _emit_json({"valid":False,"error":str(exc)})
            return 2
        write_manifest(result, args.output)
        manifest = result.manifest
        _emit_json({
            "valid": True,
            "manifest": str(Path(args.output).resolve()),
            "compilation_status": manifest["compilation_status"],
            "source_type": manifest["intake_source"]["source_type"],
            "source_sha256": manifest["intake_source"]["sha256"],
            "claims": len(manifest.get("claims", [])),
            "evidence": len(manifest.get("evidence", [])),
            "pending_fields": len(manifest.get("unresolved_structured_fields", [])),
            "profile_conflicts": sum(
                1 for item in manifest.get("profile_reconciliation", [])
                if item.get("status") == "conflict"
            ),
            "diagnostics": list(result.diagnostics),
        })
        # A valid partial Intake is a successful compilation. Review-pending
        # scientific fields are exposed in the Manifest, not treated as parse errors.
        return 0
    if args.command == "confirm-manifest":
        manifest = json.loads(Path(args.manifest_file).read_text(encoding="utf-8"))
        confirmed = confirm_manifest_claims(manifest, evidence_ids=args.evidence_id,
                                            confirmer=args.confirmed_by, rationale=args.rationale)
        write_manifest(confirmed, args.output)
        _emit_json({"manifest":str(Path(args.output).resolve()),
                    "remaining_unresolved":len(confirmed.get("unresolved_definitions", []))})
        return 0
    if args.command == "resolve-v41-planning":
        from projects.corr_dft_v4_1.plan_rules import confirm_v41_resolutions
        manifest = json.loads(Path(args.manifest_file).read_text(encoding="utf-8"))
        resolved = confirm_v41_resolutions(
            manifest, orientation_scope=args.orientation_scope,
            fragment_spin_resolution=args.fragment_spin_resolution,
            selected_fragment_spin_candidates=args.fragment_spin_candidate,
            confirmed_by=args.confirmed_by, rationale=args.rationale,
        )
        write_manifest(resolved, args.output)
        _emit_json({"manifest":str(Path(args.output).resolve()),
                    "compilation_status":resolved["compilation_status"],
                    "remaining_blockers":[x["code"] for x in resolved["diagnostics"]]})
        return 2 if resolved["compilation_status"] == "BLOCKED" else 0
    if args.command == "compile-calculation-plan":
        manifest = json.loads(Path(args.manifest_file).read_text(encoding="utf-8"))
        raw_plan = json.loads(Path(args.calculation_plan_file).read_text(encoding="utf-8"))
        plan = compile_confirmed_manifest(manifest, raw_plan)
        _emit_json({"calculation_plan":plan.as_dict(),"plan_sha256":plan.sha256})
        return 0

    if args.command in {"plan","validate","preflight","run"}:
        plan=CalculationPlan.load(args.plan_file)
        issues=plan.validate()
        if args.command=="validate":
            _emit_json({"valid":not issues,"issues":issues,"plan_sha256":plan.sha256})
            return 0 if not issues else 2
        if issues:
            _emit_json({"valid":False,"issues":issues})
            return 2
        if args.command=="plan":
            _emit_json({"plan_sha256":plan.sha256,"initial_tasks":compile_initial_tasks(plan),
                        "dynamic_rule":"cp2k.energy is created only after GEO_OPT QC passes"})
            return 0
        runtime_path=_runtime_path(plan,args.runtime_config)
        if args.command=="preflight":
            adapter=build_real_workflow_adapter(plan,plan.project_root,runtime_path)
            task=compile_initial_tasks(plan)[0]; result=adapter.preflight(task)
            _emit_json({"execution_mode":"real","ready":bool(result.get("ready")),
                        "backend":plan.execution.get("backend"),"runtime_config":str(runtime_path),
                        "preflight":dict(result)})
            return 0 if result.get("ready") else 1
        state_path=Path(args.state_db).expanduser().resolve() if args.state_db else _state_path(plan)
        store=WorkflowStore(state_path)
        adapter=MockCP2KWorkflowAdapter() if args.mock else build_real_workflow_adapter(plan,plan.project_root,runtime_path)
        ctl=WorkflowController(store,adapter); run_id=ctl.create(plan); status=ctl.run(run_id,plan)
        mode="mock" if args.mock else getattr(adapter,"execution_mode","real")
        payload={"workflow_run_id":run_id,"status":status,"state_db":str(store.path),
                 "execution_mode":mode,"runtime_config":None if args.mock else str(runtime_path)}
        detail=getattr(adapter,"reason",None)
        if detail: payload["unavailable_reason"]=detail
        _emit_json(payload); store.close()
        return 0 if status=="COMPLETED" else 1

    store=WorkflowStore(args.state_db)
    try:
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
        _emit_json(result)
        return 0
    finally:
        store.close()


if __name__=="__main__":
    raise SystemExit(main())
