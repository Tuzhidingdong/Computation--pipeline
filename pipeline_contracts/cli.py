"""CLI for CalculationPlan workflows and persistent project-level orchestration."""
from __future__ import annotations
import argparse
import json
from pathlib import Path

from .calculation_plan import CalculationPlan, compile_initial_tasks
from .real_workflow import build_real_workflow_adapter
from .workflow import WorkflowController, WorkflowStore, MockCP2KWorkflowAdapter
from .plan_compiler import compile_docx, confirm_manifest_claims, compile_confirmed_manifest, write_manifest


def _emit_json(payload, *, indent=2):
    """ASCII-safe stdout for legacy Windows console encodings; files remain UTF-8."""
    import sys
    sys.stdout.write(json.dumps(payload, ensure_ascii=True, indent=indent, default=str) + "\n")


def _project_result_exit_code(result) -> int:
    """Return non-zero when either the Project result or nested pipeline result failed."""
    nested = result.get("pipeline_result") if isinstance(result, dict) else None
    statuses = []
    for item in (result, nested):
        if isinstance(item, dict):
            statuses.extend([item.get("status"), item.get("project_status")])
    if any(
        isinstance(status, str) and (
            status == "BLOCKED" or status.startswith("BLOCKED_")
            or status == "EVIDENCE_REVIEW_BLOCKED"
        )
        for status in statuses
    ) or (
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



def _load_semantic_provider_registry(spec: str | None):
    """Instantiate an explicitly configured existing Provider Registry for CLI use."""
    if spec is None or not str(spec).strip():
        return None
    from .text_intake import load_callable_spec

    factory = load_callable_spec(spec)
    registry = factory()
    if not callable(getattr(registry, "list_available_candidates", None)) or not callable(
        getattr(registry, "create_transport", None)
    ):
        raise TypeError(
            "--semantic-provider-registry must resolve to a zero-argument factory returning "
            "an object with list_available_candidates() and create_transport(candidate)"
        )
    return registry




class _RegisteredProjectProfileAdapterBridge:
    """Adapt a trusted, catalog-registered ProjectAdapter to the #282 read-only bridge.

    Resolution, source hashing, schema/identity checks and Project/Run binding remain
    owned by resolve_project_profile_for_run. Missing optional authority methods
    deliberately return False rather than granting context or Run-copy trust.
    """

    def __init__(self, project_adapter):
        self._project_adapter = project_adapter

    def resolve_project_profile(self, *, project_id, project_root):
        resolver = getattr(self._project_adapter, "resolve_project_profile", None)
        if not callable(resolver):
            return None
        return resolver(project_id=project_id, project_root=project_root)

    def validate_project_profile(self, profile, *, project_id):
        validator = getattr(self._project_adapter, "validate_project_profile", None)
        if not callable(validator):
            raise ValueError(
                "the registered ProjectAdapter does not implement validate_project_profile; "
                "the explicit Project Profile cannot be authorized"
            )
        return validator(profile, project_id=project_id)

    def verify_context_record(self, record, *, project_id):
        verifier = getattr(self._project_adapter, "verify_context_record", None)
        if not callable(verifier):
            return False
        return verifier(record, project_id=project_id)

    def verify_project_run_profile_binding(
        self, *, project_id, project_run_id, manifest_sha256,
        source_lineage_sha256, profile_sha256,
    ):
        verifier = getattr(self._project_adapter, "verify_project_run_profile_binding", None)
        if not callable(verifier):
            return False
        return verifier(
            project_id=project_id,
            project_run_id=project_run_id,
            manifest_sha256=manifest_sha256,
            source_lineage_sha256=source_lineage_sha256,
            profile_sha256=profile_sha256,
        )


def _reject_duplicate_profile_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Project Profile JSON contains duplicate key: {key}")
        result[key] = value
    return result


def _reject_profile_json_constant(value):
    raise ValueError(f"Project Profile JSON contains unsupported constant: {value}")


def _load_registered_profile_adapter(profile_file):
    """Select only a ProjectAdapter already present in the trusted adapter catalog.

    The local file is read here only to identify its registered adapter. The #282
    resolver independently reopens the exact path and performs authoritative
    identity, schema and digest checks before accepting any Profile content.
    """
    from .project_adapters import get_project_adapter

    supplied_path = Path(profile_file).expanduser()
    absolute_path = supplied_path if supplied_path.is_absolute() else Path.cwd() / supplied_path
    current = absolute_path
    while True:
        if current.is_symlink():
            raise ValueError("Project Profile path contains a symbolic link")
        if current.parent == current:
            break
        current = current.parent
    resolved_path = absolute_path.resolve(strict=True)
    if not resolved_path.is_file():
        raise ValueError("--profile-file must identify a regular JSON file")
    raw = resolved_path.read_bytes()
    try:
        document = json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_reject_duplicate_profile_json_keys,
            parse_constant=_reject_profile_json_constant,
        )
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("--profile-file must contain a strict UTF-8 Project Profile JSON object") from exc
    if not isinstance(document, dict):
        raise ValueError("--profile-file must contain a JSON object")
    project_adapter = document.get("project_adapter")
    if not isinstance(project_adapter, dict):
        raise ValueError("Project Profile is missing its registered project_adapter identity")
    adapter_id = project_adapter.get("id")
    version = project_adapter.get("version")
    api_version = project_adapter.get("api_version")
    if not all(isinstance(value, str) and value.strip() for value in (adapter_id, version, api_version)):
        raise ValueError("Project Profile project_adapter id/version/api_version are required")
    adapter = get_project_adapter(adapter_id, expected_version=version)
    if str(getattr(adapter, "api_version", "")) != api_version:
        raise ValueError("Project Profile ProjectAdapter API version does not match the trusted registry")
    return _RegisteredProjectProfileAdapterBridge(adapter)


def _project_profile_cli_options(args, load_callable_spec):
    """Build unchanged legacy options or strict #282 options for --profile-file."""
    profile_file = getattr(args, "profile_file", None)
    if not profile_file:
        return {
            "profile_path": getattr(args, "project_profile", None),
            "profile_resolver": load_callable_spec(getattr(args, "profile_resolver", None)),
            "project_profile_adapter": load_callable_spec(
                getattr(args, "project_profile_adapter", None)
            ),
        }
    if getattr(args, "project_profile", None):
        raise ValueError("--profile-file cannot be combined with the legacy --project-profile option")
    if getattr(args, "profile_resolver", None):
        raise ValueError("--profile-file always uses the built-in #282 resolver; omit --profile-resolver")

    from .project_profile_resolution import resolve_project_profile_for_run

    adapter_spec = getattr(args, "project_profile_adapter", None)
    if adapter_spec:
        factory = load_callable_spec(adapter_spec)
        if not callable(factory):
            raise TypeError("--project-profile-adapter must resolve to a zero-argument bridge factory")
        adapter = factory()
    else:
        adapter = _load_registered_profile_adapter(profile_file)
    if not callable(getattr(adapter, "validate_project_profile", None)):
        raise TypeError(
            "the Project Profile bridge must implement validate_project_profile(profile, project_id=...)"
        )
    return {
        "profile_path": profile_file,
        "profile_resolver": resolve_project_profile_for_run,
        "project_profile_adapter": adapter,
    }


def _project_cli(args) -> int:
    from .project_pipeline import ProjectPipeline, load_integration_factory

    if args.project_action in {"structure-inventory", "select-structures", "bind-secondary-evidence"}:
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
            result = pipeline.start_docx(
                args.docx_file,
                project_id=args.project_id,
                compiler=args.compiler,
                plan_version=args.plan_version,
                project_adapter_id=args.project_adapter_id,
            )


        elif args.project_action == "start-input":
            from .text_intake import load_callable_spec
            text_value = args.text
            if args.text_file:
                text_value = Path(args.text_file).expanduser().resolve(strict=True).read_bytes().decode("utf-8", errors="strict")
            semantic_provider_registry = _load_semantic_provider_registry(args.semantic_provider_registry)
            integrations = {}
            if args.integration_factory:
                if not args.data_analysis_project_root:
                    raise ValueError("--integration-factory requires --data-analysis-project-root")
                data_root = Path(args.data_analysis_project_root).expanduser().resolve(strict=True)
                integrations = load_integration_factory(
                    args.integration_factory, project_root=data_root, run_root=data_root,
                )
            profile_options = _project_profile_cli_options(args, load_callable_spec)
            result = pipeline.start_input(
                args.mode, project_id=args.project_id,
                source_path=args.source_path, text=text_value,
                structure_path=args.structure_path,
                source_root=args.source_root, structure_file=args.structure_file,
                input_files=args.input_file or [],
                artifact_id=args.artifact_id, result_file=args.result_file,
                expected_sha256=args.expected_sha256, format_id=args.format_id,
                source_type=args.source_type,
                data_analysis_api=integrations.get("data_analysis_api"),
                data_analysis_project_root=args.data_analysis_project_root,
                target_id=args.target_id, imported_by=args.imported_by,
                request_mode=args.request_mode,
                **profile_options,
                project_root=args.project_root,
                workflow_plan_adapter=load_callable_spec(args.workflow_plan_adapter),
                provider_registry=semantic_provider_registry,
                selected_model_candidate_id=args.selected_model_candidate_id,
                builder_evidence_resolver=integrations.get("builder_evidence_resolver"),
                builder_artifact_registrar=integrations.get("builder_artifact_registrar"),
                builder_capability_registry=integrations.get("builder_capability_registry"),
                builder_operation_registry=integrations.get("builder_operation_registry"),
                builder_validator=integrations.get("builder_validator"),
            )
        elif args.project_action == "resume-input":
            from .text_intake import load_callable_spec
            semantic_provider_registry = _load_semantic_provider_registry(args.semantic_provider_registry)
            integrations = {}
            if args.integration_factory:
                if not args.data_analysis_project_root:
                    raise ValueError("--integration-factory requires --data-analysis-project-root")
                data_root = Path(args.data_analysis_project_root).expanduser().resolve(strict=True)
                integrations = load_integration_factory(
                    args.integration_factory, project_root=data_root, run_root=data_root,
                )
            profile_options = _project_profile_cli_options(args, load_callable_spec)
            result = pipeline.resume_input(
                args.project_run_id, mode=args.mode,
                data_analysis_api=integrations.get("data_analysis_api"),
                data_analysis_project_root=args.data_analysis_project_root,
                request_mode=args.request_mode,
                **profile_options,
                project_root=args.project_root,
                workflow_plan_adapter=load_callable_spec(args.workflow_plan_adapter),
                provider_registry=semantic_provider_registry,
                selected_model_candidate_id=args.selected_model_candidate_id,
                builder_evidence_resolver=integrations.get("builder_evidence_resolver"),
                builder_artifact_registrar=integrations.get("builder_artifact_registrar"),
                builder_capability_registry=integrations.get("builder_capability_registry"),
                builder_operation_registry=integrations.get("builder_operation_registry"),
                builder_validator=integrations.get("builder_validator"),
            )
        elif args.project_action == "start-text":
            from .text_intake import load_callable_spec
            semantic_provider_registry = _load_semantic_provider_registry(args.semantic_provider_registry)
            text_value = (
                Path(args.text_file).expanduser().resolve(strict=True).read_bytes().decode("utf-8", errors="strict")
                if args.text_file else args.text
            )
            profile_options = _project_profile_cli_options(args, load_callable_spec)
            result = pipeline.start_text(
                text_value, project_id=args.project_id, submitted_by=args.submitted_by,
                **profile_options,
                project_root=args.project_root,
                provider_registry=semantic_provider_registry,
                workflow_plan_adapter=load_callable_spec(args.workflow_plan_adapter),
                request_mode=args.request_mode,
                selected_model_candidate_id=args.selected_model_candidate_id,
            )
        elif args.project_action == "resume-text":
            from .text_intake import load_callable_spec
            semantic_provider_registry = _load_semantic_provider_registry(args.semantic_provider_registry)
            result = pipeline.resume_text(
                args.project_run_id, profile_path=args.project_profile,
                profile_resolver=load_callable_spec(args.profile_resolver),
                project_profile_adapter=load_callable_spec(args.project_profile_adapter),
                project_root=args.project_root,
                provider_registry=semantic_provider_registry,
                workflow_plan_adapter=load_callable_spec(args.workflow_plan_adapter),
                request_mode=args.request_mode,
                selected_model_candidate_id=args.selected_model_candidate_id,
            )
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
                project_adapter_id=args.project_adapter_id,
            )
        elif args.project_action == "structure-inventory":
            result = pipeline.build_structure_inventory(
                args.project_run_id, project_profile_path=args.project_profile,
            )
        elif args.project_action == "select-structures":
            if not args.confirm_selection:
                raise ValueError("explicit --confirm-selection is required; selection never starts model generation")
            candidate_set = None
            if args.candidate_set_file:
                candidate_set = json.loads(Path(args.candidate_set_file).read_text(encoding="utf-8"))
                if not isinstance(candidate_set, dict):
                    raise ValueError("--candidate-set-file must contain a CandidateSet JSON object")
                if not args.selected_target_id or not args.selected_candidate_id or not args.expected_candidate_set_sha256:
                    raise ValueError("CandidateSet selection requires --selected-target-id, --selected-candidate-id and --expected-candidate-set-sha256")
            elif any((args.selected_target_id, args.selected_candidate_id, args.expected_candidate_set_sha256)):
                raise ValueError("candidate selection flags require --candidate-set-file")
            result = pipeline.select_structure_targets(
                args.project_run_id, mode=args.mode,
                target_ids=args.target_id or [],
                selected_by=args.selected_by, rationale=args.rationale,
                expected_inventory_sha256=args.expected_inventory_sha256,
                project_profile_path=args.project_profile,
                selected_target_id=args.selected_target_id,
                candidate_set=candidate_set,
                selected_candidate_id=args.selected_candidate_id,
                expected_candidate_set_sha256=args.expected_candidate_set_sha256,
            )
        elif args.project_action == "evidence-review":
            result = pipeline.build_manifest_evidence_review(args.project_run_id)
        elif args.project_action == "review-evidence-mention-only":
            integrations = load_integration_factory(
                args.integration_factory,
                project_root=pipeline._run_root(args.project_run_id),
                run_root=pipeline._run_root(args.project_run_id),
                factory_options={
                    "owner_identity": args.owner_identity,
                    "owner_authority": args.owner_authority,
                    "authorization_ref": args.authorization_ref,
                    "confirm_owner_decision": args.confirm_owner_decision,
                },
                required_keys=("owner_authorizer",),
            )
            result = pipeline.review_evidence_mention_only(
                args.project_run_id,
                target_id=args.target_id,
                item_ids=args.item_id or [],
                disposition=args.disposition.upper(),
                owner_identity=args.owner_identity,
                owner_authority=args.owner_authority,
                authorization_ref=args.authorization_ref,
                rationale=args.rationale,
                owner_authorizer=integrations.get("owner_authorizer"),
            )
        elif args.project_action == "confirm-evidence-fact":
            integrations = load_integration_factory(
                args.integration_factory,
                project_root=pipeline._run_root(args.project_run_id),
                run_root=pipeline._run_root(args.project_run_id),
                factory_options={
                    "owner_identity": args.owner_identity,
                    "owner_authority": args.owner_authority,
                    "authorization_ref": args.authorization_ref,
                    "confirm_owner_decision": args.confirm_owner_decision,
                },
                required_keys=("owner_authorizer",),
            )
            result = pipeline.confirm_evidence_fact(
                args.project_run_id,
                target_id=args.target_id,
                item_id=args.item_id,
                evidence_review_sha256=args.evidence_review_sha256,
                owner_identity=args.owner_identity,
                owner_authority=args.owner_authority,
                authorization_ref=args.authorization_ref,
                rationale=args.rationale,
                owner_authorizer=integrations.get("owner_authorizer"),
            )
        elif args.project_action == "bind-secondary-evidence":
            binding_request = json.loads(
                Path(args.binding_json).expanduser().resolve(strict=True).read_text(encoding="utf-8")
            )
            if not isinstance(binding_request, dict) or not isinstance(binding_request.get("sources"), list):
                raise ValueError("--binding-json must be a UTF-8 JSON object with a non-empty sources array")
            run_root = pipeline._run_root(args.project_run_id)
            from .integrations.data_analysis import build_data_analysis_integration
            integration = build_data_analysis_integration(
                project_root=run_root,
                run_root=run_root,
                source_root=args.data_analysis_source_root,
                data_analysis_project_root=args.data_analysis_project_root,
            )
            result = pipeline.bind_secondary_evidence_sources(
                args.project_run_id, binding_request["sources"],
                expected_manifest_sha256=args.expected_manifest_sha256,
                data_analysis_api=integration["data_analysis_api"],
                data_analysis_project_root=integration["data_analysis_project_root"],
            )
        elif args.project_action == "approve-evidence-owner":
            selected_value = json.loads(args.selected_value_json)
            result = pipeline.approve_evidence_review_owner(
                args.project_run_id,
                field_path=args.field_path,
                selected_value=selected_value,
                approved_by=args.approved_by,
                rationale=args.rationale,
                evidence_ids=args.evidence_id or [],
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
            source_resolutions = None
            if args.source_resolutions_file:
                source_resolutions = json.loads(
                    Path(args.source_resolutions_file).read_text(encoding="utf-8")
                )
                if not isinstance(source_resolutions, list) or not all(
                    isinstance(item, dict) for item in source_resolutions
                ):
                    raise ValueError("--source-resolutions-file must contain a JSON list of objects")
            result = pipeline.generate_models(
                args.project_run_id, model_config,
                data_analysis_api=integrations["data_analysis_api"],
                preview_renderer=integrations.get("preview_renderer"),
                structure_writer=integrations.get("structure_writer"),
                validator=integrations.get("validator"),
                calculator_bindings=integrations.get("calculator_bindings"),
                project_profile_path=args.project_profile,
                data_analysis_project_root=integrations.get(
                    "data_analysis_project_root", args.data_analysis_project_root
                ),
                source_resolutions=source_resolutions,
            )
        elif args.project_action == "freeze-plan":
            plan_data = json.loads(Path(args.calculation_plan_file).read_text(encoding="utf-8"))
            if not isinstance(plan_data, dict):
                raise ValueError("CalculationPlan file must contain a JSON object")
            result = pipeline.freeze_calculation_plan(args.project_run_id, plan_data)
        elif args.project_action == "input-generation-options":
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
            result = pipeline.input_generation_tier_options(
                args.project_run_id,
                data_analysis_api=integrations["data_analysis_api"],
                data_analysis_project_root=integrations.get(
                    "data_analysis_project_root", bound_artifact_root
                ),
            )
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
            overrides = None
            if args.input_generation_overrides_file:
                overrides = json.loads(
                    Path(args.input_generation_overrides_file).read_text(encoding="utf-8")
                )
                if not isinstance(overrides, dict):
                    raise ValueError("--input-generation-overrides-file must contain a JSON object")
            restart_bindings = None
            if args.resume_from_restart:
                restart_payload = json.loads(
                    Path(args.resume_from_restart).read_text(encoding="utf-8")
                )
                if not isinstance(restart_payload, dict):
                    raise ValueError("--resume-from-restart must contain a JSON object")
                restart_bindings = {
                    key: restart_payload[key]
                    for key in ("restart_artifact", "wfn_artifact")
                    if key in restart_payload
                }
                if not restart_bindings:
                    raise ValueError(
                        "--resume-from-restart must declare restart_artifact and/or wfn_artifact"
                    )
            result = pipeline.prepare_cp2k_inputs(
                args.project_run_id,
                data_analysis_api=integrations["data_analysis_api"],
                chem_scitoolkit=chem_integration,
                data_analysis_project_root=integrations.get(
                    "data_analysis_project_root", bound_artifact_root
                ),
                input_generation_tier=args.input_generation_tier,
                input_generation_overrides=overrides,
                restart_bindings=restart_bindings,
                expected_parent_run_id=args.parent_run_id,
            )
        elif args.project_action == "check-dedup":
            from .integrations.data_analysis import build_data_analysis_integration
            run_root = pipeline._run_root(args.project_run_id)
            integration = build_data_analysis_integration(
                project_root=run_root, run_root=run_root,
                source_root=args.data_analysis_source_root,
                data_analysis_project_root=args.data_analysis_project_root,
            )
            result = pipeline.check_dedup(
                args.project_run_id,
                data_analysis_api=integration["data_analysis_api"],
                data_analysis_project_root=integration["data_analysis_project_root"],
                task_id=args.task_id,
            )
        elif args.project_action == "postprocess":
            from .integrations.data_analysis import build_data_analysis_integration
            from .postprocess import postprocess_project_run
            run_root = pipeline._run_root(args.project_run_id)
            integration = build_data_analysis_integration(
                project_root=run_root, run_root=run_root,
                source_root=args.data_analysis_source_root,
                data_analysis_project_root=args.data_analysis_project_root,
            )
            def split_requests(values):
                return tuple(
                    item.strip()
                    for value in (values or ())
                    for item in str(value).split(",")
                    if item.strip()
                )
            result = postprocess_project_run(
                pipeline,
                args.project_run_id,
                workflow_run_id=args.workflow_run_id,
                data_analysis_api=integration["data_analysis_api"],
                data_analysis_project_root=str(integration["data_analysis_project_root"]),
                data_analysis_source_root=args.data_analysis_source_root,
                runtime_config=args.runtime_config,
                stages=split_requests(args.stages) if args.stages is not None else None,
                requested_analyses=split_requests(args.analyses),
                requested_plots=split_requests(args.plots),
                force_partial_report=args.force_partial_report,
                engine_name=args.engine_name,
            )
        elif args.project_action == "deliver-final-report":
            from .integrations.data_analysis import build_data_analysis_integration
            run_root = pipeline._run_root(args.project_run_id)
            integration = build_data_analysis_integration(
                project_root=run_root, run_root=run_root,
                source_root=args.data_analysis_source_root,
                data_analysis_project_root=args.data_analysis_project_root,
            )
            result = pipeline.deliver_final_report(
                args.project_run_id,
                data_analysis_api=integration["data_analysis_api"],
                data_analysis_project_root=integration["data_analysis_project_root"],
                force_partial_report=args.force_partial_report,
                data_analysis_source_root=args.data_analysis_source_root,
                auto_discover_visualizations=False,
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
                authorization_ref=getattr(args, "authorization_ref", None),
            )
            if args.project_action == "execute-prepared-inputs" and not args.authorize_submit:
                raise ValueError("execute-prepared-inputs requires explicit --authorize-submit")
            if result.get("workflow_run_id"):
                result["recovery"] = pipeline.recovery_brief(
                    args.project_run_id,
                    data_analysis_api=integrations["data_analysis_api"],
                    data_analysis_project_root=integrations.get(
                        "data_analysis_project_root", bound_artifact_root
                    ),
                )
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
        elif args.project_action == "submit-owner-decision":
            integrations = load_integration_factory(
                args.integration_factory,
                project_root=pipeline._run_root(args.project_run_id),
                run_root=pipeline._run_root(args.project_run_id),
                factory_options={
                    "source_root": getattr(args, "data_analysis_source_root", None),
                    "data_analysis_project_root": getattr(args, "data_analysis_project_root", None),
                    "owner_identity": args.owner_identity,
                    "owner_authority": args.owner_authority,
                    "authorization_ref": args.authorization_ref,
                    "confirm_owner_decision": args.confirm_owner_decision,
                },
                required_keys=("owner_authorizer",),
            )
            result = pipeline.submit_owner_scientific_decision(
                args.project_run_id,
                target_id=args.target_id,
                decision_key=args.decision_key,
                decision_value=json.loads(args.decision_value_json),
                owner_identity=args.owner_identity,
                owner_authority=args.owner_authority,
                authorization_ref=args.authorization_ref,
                rationale=args.rationale,
                source_evidence_ids=args.evidence_id or [],
                owner_authorizer=integrations.get("owner_authorizer"),
                expires_at=args.expires_at,
            )
        elif args.project_action == "revoke-owner-decision":
            integrations = load_integration_factory(
                args.integration_factory,
                project_root=pipeline._run_root(args.project_run_id),
                run_root=pipeline._run_root(args.project_run_id),
                factory_options={
                    "source_root": getattr(args, "data_analysis_source_root", None),
                    "data_analysis_project_root": getattr(args, "data_analysis_project_root", None),
                    "owner_identity": args.revoked_by,
                    "owner_authority": args.owner_authority,
                    "authorization_ref": args.authorization_ref,
                    "confirm_owner_decision": args.confirm_owner_decision,
                },
                required_keys=("owner_authorizer",),
            )
            result = pipeline.revoke_owner_scientific_decision(
                args.project_run_id, args.decision_record_id,
                revoked_by=args.revoked_by,
                owner_authority=args.owner_authority,
                authorization_ref=args.authorization_ref,
                reason=args.reason,
                owner_authorizer=integrations.get("owner_authorizer"),
            )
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
        elif args.project_action == "attach-validation-reports":
            raw_reports = json.loads(Path(args.reports_json_file).read_text(encoding="utf-8"))
            if isinstance(raw_reports, dict):
                raw_reports = raw_reports.get("independent_validation_reports")
            if not isinstance(raw_reports, list):
                raise ValueError("--reports-json-file must contain an array or an object with independent_validation_reports")
            result = pipeline.attach_independent_validation_reports(
                args.project_run_id, candidate_id=args.candidate_id,
                independent_validation_reports=raw_reports,
            )
        elif args.project_action == "approve":
            result = pipeline.approve_model(
                args.project_run_id, candidate_id=args.candidate_id,
                approver=args.approver, approved=args.approve,
                rationale=args.rationale, evidence_ids=args.evidence_id or [],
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



def _user_supplied_cli(args) -> int:
    """Dispatch the byte-preserving USER_SUPPLIED import/validate/confirm/run/resume route."""
    from .project_pipeline import (
        confirm_user_supplied_package,
        execute_user_supplied_workflow,
        resume_user_supplied_workflow,
        validate_user_supplied_package,
    )
    from .runtime_config import load_runtime_config
    from .user_supplied import UserSuppliedPackage

    def selected_runtime():
        runtime = load_runtime_config(args.runtime_config)
        runtime["execution"] = {
            "backend": args.backend,
            "resources": {"profile": args.resource_profile},
        }
        return runtime

    if args.user_action == "import":
        package = UserSuppliedPackage.import_package(
            args.source_root,
            structure_file=args.structure_file,
            input_files=args.input_file,
            store_root=args.store_root,
            project_id=args.project_id,
            run_id=args.run_id,
            imported_by=args.imported_by,
        )
        _emit_json({
            "status": "IMPORTED",
            "source_kind": "USER_SUPPLIED",
            "package_id": package.package_path.name,
            "package_path": str(package.package_path),
            "package_digest": package.package_digest,
            "input_decks": package.manifest["input_decks"],
            "scientific_review": "NOT_ASSESSED",
        })
        return 0

    package = None if args.user_action == "resume" else UserSuppliedPackage(args.package)
    if args.user_action == "validate":
        runtime = selected_runtime()
        report = validate_user_supplied_package(
            package,
            runtime_config=runtime,
            cp2k_version=args.cp2k_version,
            structure_target_id=args.structure_target_id,
            report_path=args.output,
        )
        output = Path(args.output).expanduser().resolve()
        _emit_json({
            "status": report["status"],
            "report": str(output),
            "report_digest": report["report_digest"],
            "package_digest": report["package_digest"],
            "cases": [{
                "case_id": item["case_id"],
                "deck_path": item["deck_path"],
                "workflow_operation": item.get("workflow_operation"),
                "run_type": item.get("run_type"),
                "status": item["status"],
                "stages": item["stages"],
                "blockers": item["blockers"],
            } for item in report["cases"]],
            "scientific_review": "NOT_ASSESSED",
        })
        return 0 if report["status"] == "READY_FOR_USER_CONFIRMATION" else 2

    if args.user_action == "confirm":
        runtime = selected_runtime()
        report_path = Path(args.report).expanduser().resolve(strict=True)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        authorization = confirm_user_supplied_package(
            package, report, runtime_config=runtime, actor=args.actor,
            confirm_exact_package=args.confirm_exact_package,
        )
        _emit_json({
            "status": "AUTHORIZED_FOR_EXECUTION",
            "authorization": str(authorization["authorization_path"]),
            "authorization_id": authorization["authorization_id"],
            "authorization_digest": authorization["authorization_digest"],
            "package_digest": package.package_digest,
            "scientific_review": "NOT_ASSESSED",
            "scientific_approval": "NOT_CLAIMED",
        })
        return 0

    if args.user_action in {"run", "resume"}:
        runtime = selected_runtime()
        workspace = Path(runtime["data_analysis"]["project_root"]).expanduser().resolve(strict=True)
        from .integrations.data_analysis import build_data_analysis_integration
        integrations = build_data_analysis_integration(
            project_root=workspace,
            run_root=workspace,
            source_root=args.data_analysis_source_root,
            data_analysis_project_root=workspace,
        )
        data_analysis_api = integrations["data_analysis_api"]
        required_api_methods = (
            "register_inputs", "register_derived_artifact", "resolve_artifact_path",
            "read_artifact_record", "load_artifact_record", "open_artifact",
            "list_dft_readers", "list_dft_operations", "get_dft_operation",
            "run_dft_operation", "run_dft_analysis",
        )
        missing_api_methods = [
            name for name in required_api_methods
            if not callable(getattr(data_analysis_api, name, None))
        ]
        if getattr(data_analysis_api, "supports_dft_analysis", True) is False:
            missing_api_methods.append("DFT analysis function bindings")
        if missing_api_methods:
            from .integrations.data_analysis import DataAnalysisIntegrationUnavailable
            raise DataAnalysisIntegrationUnavailable(
                "Data_analysis API is incomplete for USER_SUPPLIED run/resume; missing callable(s): "
                + ", ".join(missing_api_methods)
            )
        if args.user_action == "run":
            report_path = Path(args.report).expanduser().resolve(strict=True)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            authorization_path = Path(args.authorization).expanduser().resolve(strict=True)
            authorization = json.loads(authorization_path.read_text(encoding="utf-8"))
            # These two locations are excluded from authorization_digest by the
            # verifier, but are required by the backend-owned USER_SUPPLIED
            # receipt. Point at the immutable evidence copies inside the package,
            # not at the external CLI input/output paths.
            authorization["authorization_path"] = str(
                package.package_path / "authorizations"
                / (str(authorization.get("authorization_id") or "") + ".json")
            )
            authorization["validation_report_path"] = str(
                package.package_path / "validation_reports"
                / (str(report.get("report_digest") or "") + ".json")
            )
            result = execute_user_supplied_workflow(
                package, report, authorization,
                runtime_config=runtime,
                data_analysis_api=data_analysis_api,
                data_analysis_project_root=args.data_analysis_project_root,
                structure_custody_root=args.structure_custody_root,
                state_db=args.state_db,
                authorize_submit=args.authorize_submit,
            )
        else:
            result = resume_user_supplied_workflow(
                args.workflow_run_id,
                runtime_config=runtime,
                data_analysis_api=data_analysis_api,
                data_analysis_project_root=args.data_analysis_project_root,
                state_db=args.state_db,
                authorize_submit=args.authorize_submit,
            )
        _emit_json(result)
        return 0 if result["status"] in {
            "COMPLETED", "SUBMITTED", "RUNNING", "INTERRUPTED_RECOVERY",
        } else 1

    raise ValueError(f"unsupported USER_SUPPLIED action: {args.user_action}")


def main(argv=None):
    parser=argparse.ArgumentParser(prog="computation-pipeline")
    sub=parser.add_subparsers(dest="command",required=True)

    direct = sub.add_parser(
        "direct",
        help="engine-explicit direct input build/check/plugin discovery without a DOCX Project Run",
    )
    direct_sub = direct.add_subparsers(dest="direct_action", required=True)
    direct_build = direct_sub.add_parser(
        "build-input", help="build one CP2K, ORCA or LAMMPS input from an existing structure",
    )
    direct_build.add_argument("--engine", required=True, choices=("cp2k", "orca", "lammps"))
    direct_build.add_argument("--structure", required=True)
    direct_build.add_argument("--spec", required=True, help="UTF-8 JSON file containing the selected engine method")
    direct_build.add_argument("--output-dir", required=True)

    direct_check = direct_sub.add_parser(
        "check-input", help="parse and check an existing engine input without creating a Project Run",
    )
    direct_check.add_argument("--engine", required=True, choices=("cp2k", "orca", "lammps"))
    direct_check.add_argument("--input", required=True)
    direct_check.add_argument("--spec", help="optional UTF-8 JSON file with explicit dialect/runtime context")

    direct_sub.add_parser("list-plugins", help="list available registered Structure modeling plugins")

    health = sub.add_parser(
        "inspect-cp2k-health",
        help="read-only CP2K output health inspection and bounded remediation planning",
    )
    health.add_argument("--output-file", required=True)
    health.add_argument("--expected-multiplicity", type=int)
    health.add_argument("--has-bs", action="store_true")
    health.add_argument("--job-id", help="original scheduler job ID for the audit receipt")
    health.add_argument("--attempt-index", type=int, default=0)
    health.add_argument("--max-remediations", type=int, default=2)
    health.add_argument("--json", action="store_true", help="emit structured JSON")

    user_supplied = sub.add_parser(
        "user-supplied",
        help="import, technically validate, explicitly authorize and execute original user-authored CP2K decks",
    )
    user_sub = user_supplied.add_subparsers(dest="user_action", required=True)
    p = user_sub.add_parser("import", help="byte-preserving import of a structure and CP2K input decks")
    p.add_argument("--source-root", required=True)
    p.add_argument("--structure-file", required=True)
    p.add_argument("--input-file", action="append", required=True)
    p.add_argument("--store-root", required=True)
    p.add_argument("--project-id", required=True)
    p.add_argument("--run-id", required=True)
    p.add_argument("--imported-by", required=True)

    p = user_sub.add_parser("validate", help="validate original decks against the selected target CP2K/HPC runtime")
    p.add_argument("--package", required=True)
    p.add_argument("--runtime-config", required=True)
    p.add_argument("--backend", choices=["ucas", "beilong"], required=True)
    p.add_argument("--resource-profile", required=True)
    p.add_argument("--cp2k-version", required=True)
    p.add_argument("--structure-target-id", required=True)
    p.add_argument("--output", required=True)

    p = user_sub.add_parser("confirm", help="authorize the exact validated USER_SUPPLIED package")
    p.add_argument("--package", required=True)
    p.add_argument("--report", required=True)
    p.add_argument("--runtime-config", required=True)
    p.add_argument("--backend", choices=["ucas", "beilong"], required=True)
    p.add_argument("--resource-profile", required=True)
    p.add_argument("--actor", required=True)
    p.add_argument("--confirm-exact-package", action="store_true", required=True)

    p = user_sub.add_parser("run", help="register the confirmed package and execute it through the real CP2K/HPC workflow")
    p.add_argument("--package", required=True)
    p.add_argument("--report", required=True)
    p.add_argument("--authorization", required=True)
    p.add_argument("--runtime-config", required=True)
    p.add_argument("--backend", choices=["ucas", "beilong"], required=True)
    p.add_argument("--resource-profile", required=True)
    p.add_argument("--data-analysis-source-root", required=True)
    p.add_argument("--data-analysis-project-root", required=True)
    p.add_argument("--state-db")
    p.add_argument("--structure-custody-root", required=True)
    p.add_argument("--authorize-submit", action="store_true", required=True,
                   help="explicitly authorize submission of the already confirmed exact USER_SUPPLIED package")

    p = user_sub.add_parser("resume", help="resume an existing USER_SUPPLIED Workflow Run")
    p.add_argument("workflow_run_id")
    p.add_argument("--runtime-config", required=True)
    p.add_argument("--backend", choices=["ucas", "beilong"], required=True)
    p.add_argument("--resource-profile", required=True)
    p.add_argument("--data-analysis-source-root", required=True)
    p.add_argument("--data-analysis-project-root", required=True)
    p.add_argument("--state-db", required=True)
    p.add_argument("--authorize-submit", action="store_true", required=True,
                   help="explicitly authorize continuing this already confirmed Workflow Run")


    project=sub.add_parser("project", help="persistent project-level DOCX-to-report orchestration")
    project_sub=project.add_subparsers(dest="project_action",required=True)
    p=project_sub.add_parser("start", help="retain and compile a Frozen DOCX into a Project Run")
    p.add_argument("docx_file"); p.add_argument("--project-id",required=True)
    p.add_argument(
        "--compiler", default="generic",
        help="source compiler to use; defaults to the generic document compiler",
    )
    p.add_argument(
        "--project-adapter-id",
        help="explicit project capability provider, independent of the source compiler",
    )
    p.add_argument("--plan-version"); p.add_argument("--state-db",required=True)
    p.add_argument("--output-root",required=True)


    p=project_sub.add_parser(
        "start-input",
        help="unified explicit router for DOCX, text, structure, structure+inputs and result-file intake",
    )
    p.add_argument("--mode", required=True,
                   choices=("DOCX", "TEXT", "STRUCTURE_ONLY", "STRUCTURE_AND_INPUTS", "RESULT_FILE"))
    p.add_argument("--project-id", required=True)
    p.add_argument("--source-path", help="DOCX source path")
    text_source = p.add_mutually_exclusive_group()
    text_source.add_argument("--text", help="exact user text")
    text_source.add_argument("--text-file", help="UTF-8 file containing exact user text")
    p.add_argument("--structure-path")
    p.add_argument("--source-root")
    p.add_argument("--structure-file")
    p.add_argument("--input-file", action="append", help="repeat for each CP2K input deck")
    result_source = p.add_mutually_exclusive_group()
    result_source.add_argument("--artifact-id", help="existing Data_analysis Artifact ID")
    result_source.add_argument("--result-file", help="original computational result file")
    p.add_argument("--expected-sha256")
    p.add_argument("--format-id")
    p.add_argument("--source-type", default="computational_output")
    p.add_argument("--data-analysis-project-root")
    p.add_argument("--integration-factory", help="explicit module:function factory for the existing Data_analysis API")
    p.add_argument("--target-id")
    p.add_argument("--imported-by")
    p.add_argument("--request-mode", choices=("NEXT_STEP", "FULL_WORKFLOW"), default="NEXT_STEP")
    p.add_argument("--project-profile")
    p.add_argument("--profile-file", help="explicit local Project Profile JSON; uses the built-in #282 resolver")
    p.add_argument("--project-root")
    p.add_argument("--profile-resolver")
    p.add_argument("--project-profile-adapter")
    p.add_argument("--semantic-provider-registry")
    p.add_argument("--workflow-plan-adapter")
    p.add_argument("--selected-model-candidate-id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)

    p=project_sub.add_parser(
        "resume-input",
        help="resume an existing Project Run using its input-specific owner contract",
    )
    p.add_argument("project_run_id")
    p.add_argument("--mode", choices=("DOCX", "TEXT", "STRUCTURE_ONLY", "STRUCTURE_AND_INPUTS", "RESULT_FILE"))
    p.add_argument("--data-analysis-project-root")
    p.add_argument("--integration-factory", help="explicit module:function factory for the existing Data_analysis API")
    p.add_argument("--request-mode", choices=("NEXT_STEP", "FULL_WORKFLOW"), default="NEXT_STEP")
    p.add_argument("--project-profile")
    p.add_argument("--profile-file", help="explicit local Project Profile JSON; uses the built-in #282 resolver")
    p.add_argument("--project-root")
    p.add_argument("--profile-resolver")
    p.add_argument("--project-profile-adapter")
    p.add_argument("--semantic-provider-registry")
    p.add_argument("--workflow-plan-adapter")
    p.add_argument("--selected-model-candidate-id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)

    p=project_sub.add_parser(
        "start-text",
        help="retain exact UTF-8 user text and start a Project Run through SemanticIntent",
    )
    text_source = p.add_mutually_exclusive_group(required=True)
    text_source.add_argument("--text", help="exact user text as one shell-quoted argument")
    text_source.add_argument("--text-file", help="path to a UTF-8 text file; bytes are retained and SHA-256 verified")
    p.add_argument("--project-id", required=True)
    p.add_argument("--submitted-by", help="optional user-supplied identity label; not an approval")
    p.add_argument("--project-profile", help="legacy explicit Project Profile path passed to the configured resolver")
    p.add_argument("--profile-file", help="explicit local Project Profile JSON; uses the built-in #282 resolver")
    p.add_argument("--project-root", help="Project-owned root directory passed to the Profile resolver")
    p.add_argument("--profile-resolver", help="optional module:function implementing the #278 public resolver contract")
    p.add_argument("--project-profile-adapter", help="optional module:function for the #278 read-only ProjectAdapter bridge")
    p.add_argument("--semantic-provider-registry", help="optional module:function zero-arg factory for an existing multi-provider SemanticIntent Registry")
    p.add_argument("--workflow-plan-adapter", help="module:function returning #284 WorkflowPlan and RunStageState for the active Project Run")
    p.add_argument("--request-mode", choices=("NEXT_STEP", "FULL_WORKFLOW"), default="NEXT_STEP")
    p.add_argument("--selected-model-candidate-id", help="resume this Project Run with one of the returned model candidate IDs")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p=project_sub.add_parser(
        "resume-text",
        help="resume text-originated planning in an existing Project Run without creating another Run",
    )
    p.add_argument("project_run_id")
    p.add_argument("--project-profile", help="explicit Project Profile path passed to the injected resolver")
    p.add_argument("--project-root", help="Project-owned root directory passed to the Profile resolver")
    p.add_argument("--profile-resolver", help="optional module:function implementing the #278 public resolver contract")
    p.add_argument("--project-profile-adapter", help="optional module:function for the #278 read-only ProjectAdapter bridge")
    p.add_argument("--semantic-provider-registry", help="optional module:function zero-arg factory for an existing multi-provider SemanticIntent Registry")
    p.add_argument("--workflow-plan-adapter", help="module:function returning #284 WorkflowPlan and RunStageState for the active Project Run")
    p.add_argument("--request-mode", choices=("NEXT_STEP", "FULL_WORKFLOW"), default="NEXT_STEP")
    p.add_argument("--selected-model-candidate-id", help="select a SemanticIntent model while resuming this Project Run")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p=project_sub.add_parser(
        "start-resolved",
        help="create an immutable Project Run from a verified resolved Manifest, its parent Manifest and Frozen DOCX",
    )
    p.add_argument("resolved_manifest_file")
    p.add_argument("--parent-manifest-file", required=True)
    p.add_argument("--docx-file", required=True)
    p.add_argument("--project-id", required=True)
    p.add_argument("--project-profile", required=True)
    p.add_argument("--project-adapter-id", help="registered adapter ID for the resolved Manifest's project")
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
    p.add_argument("--candidate-set-file", help="validated CandidateSet JSON to bind one exact candidate")
    p.add_argument("--selected-target-id")
    p.add_argument("--selected-candidate-id")
    p.add_argument("--expected-candidate-set-sha256")
    p.add_argument("--confirm-selection", action="store_true", required=True,
                   help="affirm that this command records the requested selection; it does not grant scientific approval")
    p=project_sub.add_parser(
        "evidence-review",
        help="build or refresh a source-aware Evidence Review package for one Project Run; invokes no Builder",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p=project_sub.add_parser(
        "review-evidence-mention-only",
        help="approve or reject selected-target mention_only facts with a payload-bound Owner authorization; never creates EvidenceRefs",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--target-id", required=True)
    p.add_argument("--item-id", action="append", required=True,
                   help="pending mention_only Evidence Review item ID; repeat to authorize an exact batch")
    p.add_argument("--disposition", choices=["approve", "reject"], required=True)
    p.add_argument("--owner-identity", required=True)
    p.add_argument("--owner-authority", choices=["PROJECT_OWNER", "AUTHORIZED_DELEGATE"], required=True)
    p.add_argument("--authorization-ref", required=True)
    p.add_argument("--rationale", required=True)
    p.add_argument("--integration-factory", required=True,
                   help="reuse the #362 owner_authorizer integration factory")
    p.add_argument("--confirm-owner-decision", action="store_true",
                   help="explicitly confirm this exact Evidence Review package, target and item payload")
    p=project_sub.add_parser(
        "confirm-evidence-fact",
        help="explicitly confirm one in-scope SOURCE_BACKED_UNCONFIRMED fact with a payload-bound Owner authorization; never clears SOURCE_EVIDENCE_MISSING or SOURCE_CONFLICT",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--target-id", required=True)
    p.add_argument("--item-id", required=True,
                   help="pending SOURCE_BACKED_UNCONFIRMED Evidence Review item ID")
    p.add_argument("--evidence-review-sha256", required=True,
                   help="exact SHA-256 digest from the item's required_decision contract")
    p.add_argument("--owner-identity", required=True)
    p.add_argument("--owner-authority", choices=["PROJECT_OWNER", "AUTHORIZED_DELEGATE"], required=True)
    p.add_argument("--authorization-ref", required=True)
    p.add_argument("--rationale", required=True)
    p.add_argument("--integration-factory", required=True,
                   help="owner_authorizer integration factory module:function")
    p.add_argument("--confirm-owner-decision", action="store_true",
                   help="explicitly confirm this exact target, item digest and Evidence Review package")
    p=project_sub.add_parser(
        "bind-secondary-evidence",
        help="register custody-verified Data_analysis DOCX/PDF Evidence rows in one Owner Intake or Resolved-Manifest (Document) Run; accepts existing evidence_ids or exact Inventory claim_bindings; stores verified excerpts locally without copying original DOCX/PDF files",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--binding-json", required=True,
                   help="UTF-8 JSON containing sources with source_id, source_type, artifact_id, and either existing evidence_ids or claim_bindings[{target_id,field_path}]")
    p.add_argument("--expected-manifest-sha256", required=True)
    p.add_argument("--data-analysis-source-root", required=True,
                   help="clean checkout at the pinned Data_analysis PR #11 commit")
    p.add_argument("--data-analysis-project-root", required=True,
                   help="existing Data_analysis workspace containing the official Artifact Registry")
    p=project_sub.add_parser(
        "approve-evidence-owner",
        help="record an explicit owner decision for a blocking Evidence Review item in this exact Project Run",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--field-path", required=True)
    p.add_argument("--selected-value-json", required=True)
    p.add_argument("--approved-by", required=True)
    p.add_argument("--rationale", required=True)
    p.add_argument("--evidence-id", action="append", default=[])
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
    p.add_argument("--source-resolutions-file",
                   help="UTF-8 JSON list of Owner-adjudicated source resolutions forwarded to target-scoped planning")
    p.add_argument("--integration-factory", required=True,
                   help="module:function returning the existing Data_analysis API and registered 3D preview renderer")
    p.add_argument("--data-analysis-source-root", required=True,
                   help="exact reviewed Data_analysis PR #96 checkout")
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
        "input-generation-options",
        help="show structure- and frozen-Plan-derived Fast/Balanced/High-Accuracy CP2K input proposals; does not generate or register an input",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--integration-factory", required=True,
                   help="Data_analysis module:function factory for the official Artifact resolver")
    p.add_argument("--data-analysis-source-root", required=True,
                   help="exact reviewed Data_analysis checkout")
    p.add_argument("--data-analysis-project-root",
                   help="existing Data_analysis project workspace; defaults to the root recorded at candidate approval")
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
                   help="exact reviewed Data_analysis PR #96 checkout")
    p.add_argument("--data-analysis-project-root",
                   help="existing Data_analysis project workspace; defaults to the root recorded at candidate approval")
    p.add_argument("--chem-scitoolkit-source-root", required=True,
                   help="clean chem-scitoolkit PR #1 checkout at the reviewed pinned commit")
    p.add_argument("--input-generation-tier", required=True,
                   choices=("Fast", "Balanced", "High-Accuracy"),
                   help="explicit user-selected CP2K input-generation tier; obtain options first")
    p.add_argument("--input-generation-overrides-file",
                   help="optional UTF-8 JSON object containing allow-listed parameter overrides")
    p.add_argument("--resume-from-restart",
                   help="UTF-8 JSON object with restart_artifact and/or wfn_artifact parent bindings, "
                        "each carrying artifact_id, sha256, parent_run_id, role and file_name")
    p.add_argument("--parent-run-id",
                   help="expected parent_run_id every resume binding must match")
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
                       help="local-only runtime JSON; its Data_analysis source_root must point to the pinned PR #96 checkout")
        p.add_argument("--integration-factory", required=True,
                       help="module:function returning the pinned Data_analysis Artifact API")
        p.add_argument("--data-analysis-source-root", required=True,
                       help="clean Data_analysis PR #96 checkout at the pinned commit")
        p.add_argument("--data-analysis-project-root",
                       help="existing Data_analysis project workspace; defaults to the root recorded at approval")
        if name == "execute-prepared-inputs":
            p.add_argument("--authorize-submit", action="store_true", required=True,
                           help="explicit authorization gate for the backend-owned execution lifecycle")
            p.add_argument("--authorization-ref", required=True,
                           help="opaque authorization reference issued by the selected backend and bound to this package digest + operation")
    p=project_sub.add_parser(
        "check-dedup",
        help="read-only exact-fingerprint preflight for reusable same-project task results",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--data-analysis-source-root", required=True)
    p.add_argument("--data-analysis-project-root", required=True)
    p.add_argument("--task-id")
    p=project_sub.add_parser(
        "postprocess",
        help="run only explicitly selected collection, QC, analysis, plotting or report stages",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--data-analysis-source-root", required=True)
    p.add_argument("--data-analysis-project-root", required=True)
    p.add_argument("--engine-name", required=True, choices=("cp2k", "orca", "lammps"), help="explicit persisted calculation engine; never inferred")
    p.add_argument("--runtime-config", help="local runtime JSON used only to attach to persisted HPC jobs and run RealCSTAdapter QC")
    p.add_argument("--workflow-run-id", help="explicit persisted Workflow Run ID when it is not bound on the Project Run")
    p.add_argument("--stages", action="append", help="comma-separated stages: collect,qc,analyze,plot,report; default: collect,qc")
    p.add_argument("--analyses", action="append", default=[], help="explicit comma-separated Data_analysis operation IDs or unique operation suffixes")
    p.add_argument("--plots", action="append", default=[], help="explicit comma-separated plot kinds such as pdos,scf,cube")
    p.add_argument("--force-partial-report", action="store_true",
                   help="allow a clearly labelled interim report when report stage is explicitly selected")
    p=project_sub.add_parser(
        "deliver-final-report",
        help="gate and register computational methods, workbook, visualization bundle and scientific conclusions",
    )
    p.add_argument("project_run_id")
    p.add_argument("--state-db", required=True)
    p.add_argument("--output-root", required=True)
    p.add_argument("--data-analysis-source-root", required=True)
    p.add_argument("--data-analysis-project-root", required=True)
    p.add_argument("--force-partial-report", action="store_true",
                   help="explicitly request a clearly labelled interim report despite unfinished/QC-failed subtasks")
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
    p.add_argument("--data-analysis-source-root",help="exact Data_analysis PR #96 merge checkout at commit b8118be37bf80274932c43dffc4710e0fb531ed8")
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
    p=project_sub.add_parser(
        "submit-owner-decision",
        help="submit one target-scoped Owner ModelRecipe decision; requires a trusted owner_authorizer integration",
    )
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True); p.add_argument("--output-root",required=True)
    p.add_argument("--target-id",required=True)
    p.add_argument(
        "--decision-key",
        required=True,
        help=(
            "registered ModelRecipe decision subject or "
            "model_recipe.construction_steps.parameters.<registered-builder-field>; "
            "the ProjectPipeline validates the exact subject against the active capability"
        ),
    )
    p.add_argument("--decision-value-json",required=True)
    p.add_argument("--owner-identity",required=True)
    p.add_argument("--owner-authority",choices=["PROJECT_OWNER","AUTHORIZED_DELEGATE"],required=True)
    p.add_argument("--authorization-ref",required=True)
    p.add_argument("--rationale",required=True)
    p.add_argument("--evidence-id",action="append",default=[],help="same-Run EvidenceRef ID; repeat as needed")
    p.add_argument("--expires-at",help="optional ISO-8601 expiry with timezone; an expired decision is never consumed")
    p.add_argument("--integration-factory",required=True,help="factory must return a trusted owner_authorizer callback")
    p.add_argument(
        "--confirm-owner-decision", action="store_true",
        help="explicitly confirm this exact target/decision payload for the declared Owner identity",
    )
    p.add_argument("--data-analysis-project-root")
    p.add_argument("--data-analysis-source-root")
    p=project_sub.add_parser(
        "revoke-owner-decision",
        help="revoke future use of an immutable Owner DecisionRecord with owner authorization",
    )
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True); p.add_argument("--output-root",required=True)
    p.add_argument("--decision-record-id",required=True)
    p.add_argument("--revoked-by",required=True)
    p.add_argument("--owner-authority",choices=["PROJECT_OWNER","AUTHORIZED_DELEGATE"],required=True)
    p.add_argument("--authorization-ref",required=True)
    p.add_argument("--reason",required=True)
    p.add_argument("--integration-factory",required=True)
    p.add_argument(
        "--confirm-owner-decision", action="store_true",
        help="explicitly confirm revocation of this exact Owner DecisionRecord for the declared Owner identity",
    )
    p.add_argument("--data-analysis-project-root")
    p.add_argument("--data-analysis-source-root")
    p=project_sub.add_parser("approve-decision", help="approve one proposed scientific option and recompile a new Project Run revision")
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True); p.add_argument("--output-root",required=True)
    p.add_argument("--decision-id",required=True); p.add_argument("--option-id",required=True)
    p.add_argument("--approved-by",required=True); p.add_argument("--rationale",required=True)
    p.add_argument("--project-profile"); p.add_argument("--integration-factory",help="optional existing Data_analysis API factory")
    p.add_argument("--data-analysis-project-root")
    p.add_argument("--data-analysis-source-root", help="exact Data_analysis Git checkout; required by the pinned PR #11 factory")
    p=project_sub.add_parser(
        "attach-validation-reports",
        help="attach #169 independent Geometry/Topology PASS receipts to one registered candidate in this Project Run",
    )
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True); p.add_argument("--output-root",required=True)
    p.add_argument("--candidate-id",required=True); p.add_argument("--reports-json-file",required=True)
    p=project_sub.add_parser("approve", help="explicitly approve and freeze a reviewed model candidate")
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True); p.add_argument("--output-root",required=True)
    p.add_argument("--candidate-id",required=True); p.add_argument("--approver",required=True)
    p.add_argument("--rationale", help="specific reason for approving this exact validated candidate")
    p.add_argument("--evidence-id", action="append", default=[], help="EvidenceRef ID from this same Project Run; repeat for multiple IDs")
    p.add_argument("--approve",action="store_true",required=True)
    p=project_sub.add_parser("resume", help="continue model and Mock workflow stages from persisted state")
    p.add_argument("project_run_id"); p.add_argument("--state-db",required=True); p.add_argument("--output-root",required=True)
    p.add_argument("--mode",choices=["mock"],required=True)
    p.add_argument("--integration-factory",required=True,help="module:function returning the existing Data_analysis API and preview renderer")
    p.add_argument("--model-spec",help="JSON ModelSpec bundle; required on first resume before candidate generation")
    p.add_argument("--calculation-plan",help="complete CalculationPlan JSON; required before calculation after approval")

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
    reporting = sub.add_parser(
        "render-report",
        help="parse engine logs and render universal report.json/report.md artifacts",
    )
    reporting.add_argument("--input-file", action="append", required=True, help="calculation output/log; repeat for a batch")
    reporting.add_argument("--input-deck", action="append", help="optional input deck; repeat in the same order as --input-file")
    reporting.add_argument("--metadyn-log", action="append", default=[], help="optional companion *-COLVAR.metadynLog or *-HILLS.metadynLog; repeat as needed")
    reporting.add_argument("--engine", default="CP2K", help="registered calculation engine (default: CP2K)")
    reporting.add_argument("--trigger-mode", default="TERMINAL_SUMMARY",
                           choices=["MONITORING_SNAPSHOT", "MANUAL_INSPECTION", "TERMINAL_SUMMARY", "INCIDENT_GATE_REPORT"])
    reporting.add_argument("--output-dir", required=True)
    reporting.add_argument("--job-id", action="append", help="scheduler JobID; repeat in the same order as --input-file")
    reporting.add_argument("--job-name")
    reporting.add_argument("--scheduler-json", help="UTF-8 JSON object with scheduler metadata")
    reporting.add_argument("--metadata-json", help="UTF-8 JSON object for envelope fields")
    reporting.add_argument("--pipeline-commit-sha")
    reporting.add_argument("--parent-continuation-sha256")
    reporting.add_argument("--correction-attempt", type=int, default=0)
    reporting.add_argument("--correction-budget", type=int, default=0)

    schema_export = sub.add_parser(
        "export-report-schema",
        help="export the Universal Calculation Reporting Framework JSON Schema",
    )
    schema_export.add_argument(
        "--output", default="schemas/universal_calculation_report.schema.json",
        help="destination JSON Schema file",
    )

    args=parser.parse_args(argv)

    if args.command == "direct":
        try:
            from .direct_mode import (
                direct_build_input,
                direct_check_input,
                direct_list_plugins,
            )

            if args.direct_action == "list-plugins":
                _emit_json(direct_list_plugins())
                return 0

            specification = {}
            if getattr(args, "spec", None):
                specification = json.loads(
                    Path(args.spec).expanduser().read_text(encoding="utf-8")
                )
                if not isinstance(specification, dict):
                    raise ValueError("--spec must contain a JSON object")

            if args.direct_action == "build-input":
                result = direct_build_input(
                    args.engine, args.structure, specification, args.output_dir,
                )
            elif args.direct_action == "check-input":
                context = dict(specification.get("context") or specification)
                if "method" not in context and isinstance(specification.get("method"), dict):
                    context["method"] = specification["method"]
                for key in (
                    "operation", "target_lammps_version", "runtime_version",
                    "runtime_packages", "orca_version_dialect", "cp2k_version",
                ):
                    if key not in context and key in specification:
                        context[key] = specification[key]
                result = direct_check_input(
                    args.engine, args.input, context=context,
                )
            else:
                raise ValueError(f"unsupported direct action: {args.direct_action}")
            _emit_json(result)
            return 0 if result.get("status") == "PASS" else 2
        except (OSError, ValueError, TypeError, KeyError) as exc:
            _emit_json({
                "status": "FAIL",
                "error": f"{type(exc).__name__}: {exc}",
            })
            return 2

    if args.command == "export-report-schema":
        from .reporting import export_json_schema
        schema_path = export_json_schema(args.output)
        _emit_json({"json_schema": str(schema_path.resolve()), "bytes": schema_path.stat().st_size})
        return 0

    if args.command == "render-report":
        import os
        from .reporting import ReportEnvelope, TriggerMode, sha256_file, write_report_artifacts
        from .reporting_registry import parse_calculation_report

        metadata = {}
        if args.metadata_json:
            metadata = json.loads(Path(args.metadata_json).expanduser().read_text(encoding="utf-8"))
            if not isinstance(metadata, dict):
                raise ValueError("--metadata-json must contain a JSON object")
        scheduler = {}
        if args.scheduler_json:
            scheduler = json.loads(Path(args.scheduler_json).expanduser().read_text(encoding="utf-8"))
            if not isinstance(scheduler, dict):
                raise ValueError("--scheduler-json must contain a JSON object")
        scheduler.update(metadata.get("scheduler", {}) if isinstance(metadata.get("scheduler", {}), dict) else {})
        def _per_job(values, index, count, label):
            if not values:
                return None
            if len(values) == 1:
                return values[0]
            if len(values) != count:
                raise ValueError(f"--{label} must be supplied once or exactly {count} times for this batch")
            return values[index]

        deck_values = args.input_deck or []
        job_values = args.job_id or []
        if len(deck_values) not in (0, 1, len(args.input_file)):
            raise ValueError("--input-deck must be supplied once or exactly once per --input-file")
        if len(job_values) not in (0, 1, len(args.input_file)):
            raise ValueError("--job-id must be supplied once or exactly once per --input-file")
        reports = []
        explicit_metadyn_paths = [Path(value).expanduser().resolve(strict=True) for value in args.metadyn_log]
        used_explicit_metadyn_paths: set[Path] = set()
        for index, path_value in enumerate(args.input_file):
            log_path = Path(path_value).expanduser().resolve(strict=True)
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            deck_value = _per_job(deck_values, index, len(args.input_file), "input-deck")
            job_id_value = _per_job(job_values, index, len(args.input_file), "job-id")
            deck_path = Path(deck_value).expanduser().resolve(strict=True) if deck_value else None
            input_text = deck_path.read_text(encoding="utf-8", errors="replace") if deck_path else ""
            input_digest = sha256_file(deck_path) if deck_path else None
            job_scheduler = dict(scheduler)
            per_job_scheduler = metadata.get("jobs", [])
            if isinstance(per_job_scheduler, list) and index < len(per_job_scheduler) and isinstance(per_job_scheduler[index], dict):
                job_scheduler.update(per_job_scheduler[index].get("scheduler", {}))
            parent_digest = args.parent_continuation_sha256 or metadata.get("parent_continuation_sha256")
            if parent_digest is not None and (
                not isinstance(parent_digest, str) or len(parent_digest) != 64
                or any(ch not in "0123456789abcdefABCDEF" for ch in parent_digest)
            ):
                raise ValueError("parent continuation SHA-256 must contain exactly 64 hexadecimal characters")
            commit_sha = (
                args.pipeline_commit_sha or metadata.get("pipeline_commit_sha")
                or os.environ.get("PIPELINE_COMMIT_SHA") or os.environ.get("GITHUB_SHA")
            )
            if commit_sha is None:
                import subprocess
                git_root = Path(__file__).resolve().parents[1]
                try:
                    probe = subprocess.run(
                        ["git", "rev-parse", "HEAD"], cwd=git_root,
                        capture_output=True, text=True, check=False,
                    )
                except OSError:
                    probe = None
                candidate = probe.stdout.strip() if probe is not None else ""
                if probe is not None and probe.returncode == 0 and len(candidate) in {40, 64} and all(
                    char in "0123456789abcdefABCDEF" for char in candidate
                ):
                    commit_sha = candidate
            job_metadata = {}
            jobs_metadata = metadata.get("jobs")
            if isinstance(jobs_metadata, list) and index < len(jobs_metadata) and isinstance(jobs_metadata[index], dict):
                job_metadata = jobs_metadata[index]
            job_id = job_id_value or job_metadata.get("job_id") or metadata.get("job_id")
            envelope = ReportEnvelope(
                trigger_mode=TriggerMode(args.trigger_mode),
                job_id=job_id,
                job_name=job_metadata.get("job_name") or args.job_name or log_path.stem,
                scheduler=job_scheduler,
                pipeline_commit_sha=commit_sha,
                input_sha256=input_digest,
                parent_continuation_sha256=parent_digest,
                correction_attempt=args.correction_attempt,
                correction_budget=args.correction_budget,
            )
            companion_candidates = list(explicit_metadyn_paths)
            companion_candidates.extend(
                item for pattern in ("*-COLVAR.metadynLog", "*-HILLS.metadynLog")
                for item in sorted(log_path.parent.glob(pattern))
                if item not in companion_candidates
            )
            if len(args.input_file) > 1:
                # Never attach another batch member's COLVAR/HILLS data to this job.
                companion_paths = [
                    item for item in companion_candidates
                    if item.parent == log_path.parent
                    and item.name.startswith(log_path.stem + "-")
                ]
            else:
                companion_paths = companion_candidates
            metadyn_texts = []
            for companion in companion_paths:
                if companion in explicit_metadyn_paths:
                    used_explicit_metadyn_paths.add(companion)
                marker = "HILLS" if "HILLS" in companion.name.upper() else "COLVAR"
                metadyn_texts.append(f"# __SOURCE_NAME__={marker}\n" + companion.read_text(encoding="utf-8", errors="replace"))
            report = parse_calculation_report(
                args.engine, log_text, input_text, envelope=envelope,
                source_log_path=str(log_path), source_input_path=str(deck_path) if deck_path else None,
                metadyn_log_texts=metadyn_texts,
            )
            report.envelope.input_artifacts.append({"path": str(log_path), "sha256": sha256_file(log_path), "role": "calculation_output"})
            if deck_path:
                report.envelope.input_artifacts.append({"path": str(deck_path), "sha256": input_digest, "role": "calculation_input"})
            for companion in companion_paths:
                report.envelope.input_artifacts.append({"path": str(companion), "sha256": sha256_file(companion), "role": "metadynamics_companion"})
            reports.append(report)
        if len(args.input_file) > 1:
            unbound_explicit = sorted(set(explicit_metadyn_paths) - used_explicit_metadyn_paths)
            if unbound_explicit:
                paths = ", ".join(str(item) for item in unbound_explicit)
                raise ValueError(
                    "Batch --metadyn-log files must be in the matching job log directory "
                    "and named with the log stem plus -COLVAR/-HILLS; unbound path(s): " + paths
                )
        result = write_report_artifacts(reports, args.output_dir)
        result["reports"] = [
            {"job_id": report.envelope.job_id, "status": report.status, "converged": report.converged,
             "families": report.family_names, "alerts": [item.code for item in report.alerts]}
            for report in reports
        ]
        _emit_json(result)
        return 0

    if args.command == "inspect-cp2k-health":
        from .cp2k_runtime_watchdog import inspect_cp2k_runtime_health, plan_cp2k_remediation

        output_text = Path(args.output_file).expanduser().read_text(encoding="utf-8", errors="replace")
        report = inspect_cp2k_runtime_health(
            output_text, expected_multiplicity=args.expected_multiplicity, has_bs=args.has_bs,
            job_id=args.job_id,
        )
        plan = plan_cp2k_remediation(
            report, {}, attempt_index=args.attempt_index,
            max_auto_remediations=args.max_remediations,
        )
        payload = {"health_report": report, "remediation_plan": plan}
        if args.json:
            _emit_json(payload)
        else:
            print(f"{report.status}: pathology={report.pathology_code or 'NONE'}; action={plan['decision']}")
        if report.status in {"ABORT_AND_REMEDIATE", "FAILED_TERMINAL"}:
            return 1
        if plan["decision"] == "STOP_AND_ESCALATE":
            return 2
        return 0

    if args.command == "user-supplied":
        return _user_supplied_cli(args)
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
        from .project_adapters import get_project_adapter
        adapter = get_project_adapter(
            "corr_dft_v4_1", required_capabilities=("document_compiler",),
        )
        result = adapter.compile_document(args.docx_file, plan_version=args.plan_version)
        write_manifest(result, args.output)
        _emit_json({"manifest":str(Path(args.output).resolve()),
                    "compilation_status":result.manifest["compilation_status"],
                    "diagnostics":list(result.diagnostics)})
        return 2 if any(item.get("blocks_execution") for item in result.diagnostics) else 0
    if args.command == "compile-v41-intake":
        from .project_adapters import get_project_adapter
        adapter = get_project_adapter(
            "corr_dft_v4_1", required_capabilities=("owner_intake_compiler",),
        )
        try:
            result = adapter.compile_owner_intake(args.intake_file, plan_version=args.plan_version)
        except (ValueError, OSError) as exc:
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
        from .project_adapters import get_project_adapter
        adapter = get_project_adapter(
            "corr_dft_v4_1", required_capabilities=("manifest_resolution_confirmation",),
        )
        manifest = json.loads(Path(args.manifest_file).read_text(encoding="utf-8"))
        resolved = adapter.confirm_manifest_resolutions(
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
