"""Resumable Project intake for original structures and supplied calculation decks."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from pathlib import Path, PurePosixPath
from typing import Any
import hashlib
import importlib
import importlib.util
import inspect
import json
import os
import re
import uuid

from .project_lifecycle import ProjectLifecycle
from .workflow import WorkflowStore

SCHEMA_VERSION = "project-input-intake/1.0.0"
PLANNING_INPUT_SCHEMA = "manifest-planning-input/v1"
_SHA256 = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)


class ProjectInputIntakeError(RuntimeError):
    """Fail-closed intake error with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        self.code = str(code)
        super().__init__(message)


def _json_bytes(value: Any, *, pretty: bool = False) -> bytes:
    if pretty:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False, default=str) + "\n"
    else:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str)
    return text.encode("utf-8")


def _sha_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _has_symlink_component(path: str | Path) -> bool:
    candidate = Path(path).expanduser().absolute()
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _write_json(path: Path, value: Mapping[str, Any]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    if _has_symlink_component(path.parent) or path.is_symlink():
        raise ProjectInputIntakeError("RUN_CUSTODY_UNSAFE", f"refusing to write through a symlink: {path.name}")
    payload = _json_bytes(dict(value), pretty=True)
    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    try:
        with temporary.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return _sha_bytes(payload)


def _read_json(path: Path, label: str) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ProjectInputIntakeError("RUN_RECORD_MISSING", f"{label} is missing or not a regular file")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ProjectInputIntakeError("RUN_RECORD_INVALID", f"{label} cannot be read") from exc
    if not isinstance(value, Mapping):
        raise ProjectInputIntakeError("RUN_RECORD_INVALID", f"{label} must be a JSON object")
    return dict(value)


def _source_file(root: Path, value: str | Path, label: str) -> tuple[Path, str]:
    raw = Path(value).expanduser()
    lexical = raw if raw.is_absolute() else root / raw
    if _has_symlink_component(lexical):
        raise ProjectInputIntakeError("SOURCE_PATH_UNSAFE", f"{label} traverses a symlink")
    try:
        resolved = lexical.resolve(strict=True)
        relative = resolved.relative_to(root).as_posix()
    except (OSError, ValueError) as exc:
        raise ProjectInputIntakeError("SOURCE_PATH_OUTSIDE_ROOT", f"{label} must be beneath source_root") from exc
    if not resolved.is_file() or not relative or relative.startswith("../"):
        raise ProjectInputIntakeError("SOURCE_FILE_INVALID", f"{label} is not a regular file")
    return resolved, relative


def _inventory(root: Path) -> list[dict[str, Any]]:
    if root.is_symlink() or _has_symlink_component(root):
        raise ProjectInputIntakeError("SOURCE_ROOT_UNSAFE", "source_root must not traverse a symlink")
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ProjectInputIntakeError("SOURCE_ROOT_INVALID", "source_root must be an existing directory")
    result = []
    for current, directories, filenames in os.walk(root, followlinks=False):
        current_path = Path(current)
        for name in list(directories):
            if (current_path / name).is_symlink():
                raise ProjectInputIntakeError("SOURCE_TREE_UNSAFE", "source tree contains a symlink directory")
        for name in filenames:
            path = current_path / name
            if path.is_symlink() or not path.is_file():
                raise ProjectInputIntakeError("SOURCE_TREE_UNSAFE", "source tree contains a non-regular file")
            result.append({
                "path": path.relative_to(root).as_posix(),
                "size_bytes": path.stat().st_size,
                "sha256": _sha_file(path),
            })
    result.sort(key=lambda item: item["path"])
    if not result:
        raise ProjectInputIntakeError("SOURCE_TREE_EMPTY", "source_root contains no regular files")
    return result


def _validation_status(value: Mapping[str, Any], default: str = "BLOCKED") -> str:
    raw = str(value.get("status") or value.get("validation_status") or "").strip().upper()
    if raw in {"PASS", "PASSED", "VALID", "VALIDATED", "SUCCESS", "OK"} or value.get("passed") is True:
        return "PASS"
    if raw in {"FAIL", "FAILED", "INVALID", "ERROR", "UNSUPPORTED"} or value.get("passed") is False:
        return "FAIL"
    if raw in {"BLOCKED", "UNAVAILABLE", "NOT_AVAILABLE", "MISSING"}:
        return "BLOCKED"
    return default


class ProjectInputIntake:
    """Public service for structure-only and structure-plus-existing-input intake.

    The current USER_SUPPLIED package integration supports CP2K .inp decks. The
    service preserves each deck as a separate case and does not create a workflow.
    """

    def __init__(
        self,
        state_db: str | Path,
        output_root: str | Path,
        *,
        structure_custody_root: str | Path | None = None,
        package_store_root: str | Path | None = None,
        project_root: str | Path | None = None,
        project_profile_resolver=None,
        project_profile_adapter=None,
        context_store=None,
        workflow_plan_adapter=None,
        information_gap_loop=None,
        user_answer_context_builder=None,
        user_answer_context_validator=None,
        planner=None,
        request_mode: str = "NEXT_STEP",
        workflow_request: Mapping[str, Any] | None = None,
        allow_run_scoped_sources: bool = False,
    ):
        self.store = WorkflowStore(state_db)
        self.lifecycle = ProjectLifecycle(self.store)
        self.output_root = Path(output_root).expanduser().resolve()
        self.output_root.mkdir(parents=True, exist_ok=True)
        self.structure_custody_root = Path(structure_custody_root).expanduser().resolve() if structure_custody_root else None
        self.package_store_root = Path(package_store_root).expanduser().resolve() if package_store_root else None
        self.project_root = Path(project_root).expanduser().resolve() if project_root is not None else None
        self.project_profile_resolver = project_profile_resolver
        self.project_profile_adapter = project_profile_adapter
        self.context_store = context_store
        self.workflow_plan_adapter = workflow_plan_adapter
        self.information_gap_loop = information_gap_loop
        self.user_answer_context_builder = user_answer_context_builder
        self.user_answer_context_validator = user_answer_context_validator
        self.planner = planner
        self.request_mode = str(request_mode or "NEXT_STEP").strip().upper()
        if self.request_mode not in {"NEXT_STEP", "FULL_WORKFLOW"}:
            raise ValueError("request_mode must be NEXT_STEP or FULL_WORKFLOW")
        self.workflow_request = dict(workflow_request or {})
        self.allow_run_scoped_sources = bool(allow_run_scoped_sources)

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> "ProjectInputIntake":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    @staticmethod
    def _call_with_supported_kwargs(callback, values: Mapping[str, Any]):
        signature = inspect.signature(callback)
        if any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in signature.parameters.values()):
            return callback(**dict(values))
        accepted = {key: value for key, value in values.items() if key in signature.parameters}
        required = [
            name for name, parameter in signature.parameters.items()
            if parameter.default is inspect.Parameter.empty
            and parameter.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
            and name not in accepted
        ]
        if required:
            raise TypeError("adapter requires unsupported arguments: " + ", ".join(required))
        return callback(**accepted)

    @staticmethod
    def _load_optional_callable(explicit, module_name: str, attribute: str):
        if callable(explicit):
            return explicit
        try:
            module = importlib.import_module(module_name)
        except (ImportError, ModuleNotFoundError):
            return None
        value = getattr(module, attribute, None)
        return value if callable(value) else None

    def _resolve_project_profile(self, *, project_id: str, run_id: str, run_root: Path):
        unavailable = {
            "status": "UNAVAILABLE", "project_id": project_id,
            "project_run_id": run_id, "profile": None, "profile_ref": None,
            "missing_required_fields": [], "diagnostics": [],
            "blockers": [{
                "code": "PROJECT_PROFILE_RESOLVER_UNAVAILABLE",
                "message": "The optional #282 Project Profile resolver or Project root is not configured.",
            }],
        }
        if self.project_root is None:
            return unavailable, {}, _sha_bytes(_json_bytes({}))
        callback = self._load_optional_callable(
            self.project_profile_resolver,
            "pipeline_contracts.project_profile_resolution",
            "resolve_project_profile_for_run",
        )
        if callback is None:
            return unavailable, {}, _sha_bytes(_json_bytes({}))
        try:
            raw = self._call_with_supported_kwargs(callback, {
                "project_id": project_id,
                "project_run_id": run_id,
                "project_root": str(self.project_root),
                "run_root": str(run_root),
                "explicit_profile_path": None,
                "supplied_profile": None,
                "context_store": self.context_store,
                # Capability-scoped requirements are selected by #284 after the
                # current Planner result is available; never send universal fields.
                "required_fields": (),
                "project_profile_adapter": self.project_profile_adapter,
            })
        except Exception as exc:
            return {
                **unavailable, "status": "INVALID",
                "blockers": [{
                    "code": "PROJECT_PROFILE_RESOLUTION_FAILED",
                    "message": f"{type(exc).__name__}: the #282 resolver failed closed.",
                }],
            }, {}, _sha_bytes(_json_bytes({}))
        if not isinstance(raw, Mapping):
            return {
                **unavailable, "status": "INVALID",
                "blockers": [{
                    "code": "PROJECT_PROFILE_RESOLVER_INVALID_OUTPUT",
                    "message": "The #282 resolver did not return a Mapping.",
                }],
            }, {}, _sha_bytes(_json_bytes({}))
        result = deepcopy(dict(raw))
        status = str(result.get("status") or "INVALID").upper()
        result["status"] = status
        profile = result.get("profile")
        profile_ref = result.get("profile_ref")
        if status != "FOUND":
            return result, {}, _sha_bytes(_json_bytes({}))
        if not isinstance(profile, Mapping) or not isinstance(profile_ref, Mapping):
            result["status"] = "INVALID"
            result.setdefault("blockers", []).append({
                "code": "PROJECT_PROFILE_INVALID",
                "message": "FOUND Project Profile must contain a profile and its verified profile_ref.",
            })
            return result, {}, _sha_bytes(_json_bytes({}))
        digest = _sha_bytes(_json_bytes(dict(profile)))
        if (
            profile_ref.get("project_id") != project_id
            or profile_ref.get("project_run_id") != run_id
            or str(profile_ref.get("canonical_sha256") or "").lower() != digest
        ):
            result["status"] = "INVALID"
            result.setdefault("blockers", []).append({
                "code": "PROJECT_PROFILE_SCOPE_OR_DIGEST_INVALID",
                "message": "Project Profile reference does not match this Project Run and canonical profile digest.",
            })
            return result, {}, _sha_bytes(_json_bytes({}))
        return result, dict(profile), digest

    @staticmethod
    def _profile_summary(result: Mapping[str, Any]) -> dict[str, Any]:
        safe = deepcopy(dict(result))
        safe.pop("profile", None)
        return safe

    def _get_information_gap_loop(self):
        if self.information_gap_loop is not None:
            loop = self.information_gap_loop
        elif self.context_store is not None:
            try:
                module = importlib.import_module("pipeline_contracts.scientific_planning.information_gap_loop")
                cls = getattr(module, "InformationGapLoop")
                loop = cls(self.store, context_store=self.context_store)
            except (ImportError, AttributeError, TypeError):
                return None
        else:
            return None
        loop_db = getattr(loop, "_db", None)
        if loop_db is not None and loop_db is not self.store._db:
            raise ProjectInputIntakeError(
                "INFORMATION_GAP_STORE_MISMATCH",
                "InformationGapLoop must use the same WorkflowStore SQLite connection as ProjectInputIntake.",
            )
        return loop

    def _resolve_workflow_plan_adapter(self):
        if callable(self.workflow_plan_adapter):
            return self.workflow_plan_adapter
        if self.request_mode == "FULL_WORKFLOW":
            return None
        return self._default_workflow_plan_adapter

    @staticmethod
    def _is_builder_stage_gap(row: Any) -> bool:
        if not isinstance(row, Mapping):
            return False
        field_path = str(row.get("field_path") or row.get("path") or "")
        code = str(row.get("code") or "").upper()
        capability_identity = " ".join(
            str(row.get(key) or "")
            for key in ("operation_id", "capability_id", "plugin_id", "provider_id", "capability", "name")
        ).upper()
        return (
            field_path == "model_recipe.plugin_id"
            or field_path.startswith("model_recipe.construction_steps")
            or "BUILDER" in code or "OPERATION" in code
            or "BUILDER" in capability_identity or "BUILDER" in field_path.upper()
            or "OPERATION" in capability_identity
        )

    def _default_workflow_plan_adapter(
        self, *, project_id: str, project_run_id: str, target_id: str | None,
        planner_result: Mapping[str, Any], request_mode: str = "NEXT_STEP", **_kwargs,
    ) -> Mapping[str, Any]:
        """Construct only the known generic ModelRecipe -> Builder readiness stages."""
        from .scientific_planning.next_step_policy import (
            BlockerKind, CapabilityReadiness, ExecutionBlocker,
            RunStageState, WorkflowPlan, WorkflowStep,
        )
        if str(request_mode or "NEXT_STEP").upper() != "NEXT_STEP":
            raise ValueError("FULL_WORKFLOW requires a caller-owned complete WorkflowPlan/RunStageState adapter")

        missing_codes = {
            "MODEL_CONSTRUCTION_INPUT_MISSING", "SCIENTIFIC_INFORMATION_MISSING",
            "REQUIRED_FIELD_MISSING", "PLANNING_FIELD_MISSING",
        }
        definition_paths: list[str] = []
        builder_paths: list[str] = []
        capability_rows: list[Mapping[str, Any]] = []
        unmapped_rows: list[Mapping[str, Any]] = []
        for row in planner_result.get("evidence_gaps") or []:
            if not isinstance(row, Mapping):
                unmapped_rows.append({"code": "PLANNER_EVIDENCE_GAP_MALFORMED"})
                continue
            path = row.get("field_path") or row.get("path")
            code = str(row.get("code") or "").upper()
            if code not in missing_codes or not isinstance(path, str) or not path:
                unmapped_rows.append(row)
            elif path == "model_recipe.plugin_id":
                capability_rows.append(row)
            elif path.startswith("model_recipe.construction_steps.parameters."):
                if path not in builder_paths:
                    builder_paths.append(path)
            elif path.startswith(("model_recipe.", "planning.", "structure.")):
                if path not in definition_paths:
                    definition_paths.append(path)
            else:
                unmapped_rows.append(row)

        implementation_gaps = planner_result.get("implementation_gaps") or []
        rejected_capabilities = planner_result.get("rejected_capabilities") or []
        builder_implementation_gaps = [row for row in implementation_gaps if self._is_builder_stage_gap(row)]
        builder_rejected_capabilities = [row for row in rejected_capabilities if self._is_builder_stage_gap(row)]
        builder_available = not bool(builder_implementation_gaps or builder_rejected_capabilities or capability_rows)

        global_blockers = []
        if capability_rows:
            global_blockers.append(ExecutionBlocker(
                "BUILDER_CAPABILITY_UNRESOLVED", BlockerKind.SOFTWARE_CAPABILITY,
                "The ModelRecipe requires a Builder capability identity that is not resolved by the configured registry; it is not a user-supplied scientific parameter.",
                tuple(str(row.get("field_path") or row.get("path") or "model_recipe.plugin_id") for row in capability_rows),
            ))
        if unmapped_rows:
            global_blockers.append(ExecutionBlocker(
                "PLANNER_GAP_STAGE_UNMAPPED", BlockerKind.TECHNICAL_PROVENANCE,
                "A Planner evidence gap cannot be assigned to the default ModelRecipe-definition or Builder-parameter stage without guessing.",
                tuple(
                    str(row.get("field_path") or row.get("path"))
                    for row in unmapped_rows
                    if isinstance(row, Mapping) and (row.get("field_path") or row.get("path"))
                ),
            ))

        steps = (
            WorkflowStep(
                "model-recipe-definition", 1,
                required_external_inputs=tuple(definition_paths),
                produces=("model_recipe.definition",),
                capability=CapabilityReadiness("pipeline.model_recipe_planner", "1.0.0"),
            ),
            WorkflowStep(
                "builder-parameter-readiness", 2,
                dependencies=("model-recipe-definition",),
                required_external_inputs=tuple(builder_paths),
                capability=CapabilityReadiness(
                    "pipeline.model_recipe_builder_parameters", "1.0.0",
                    registered=True, available=builder_available,
                ),
            ),
        )
        completed: tuple[str, ...] = ()
        if not definition_paths:
            completed = ("model-recipe-definition",)
        if not definition_paths and not builder_paths and builder_available:
            completed = ("model-recipe-definition", "builder-parameter-readiness")
        state = RunStageState(
            project_id=project_id, project_run_id=project_run_id, target_id=target_id,
            completed_step_ids=completed,
            dependency_fingerprints={
                "planning_input_sha256": _sha_bytes(_json_bytes(dict(_kwargs.get("planning_input") or {}))),
            },
            global_blockers=tuple(global_blockers),
        )
        return {
            "workflow_plan": WorkflowPlan(steps, goal_step_ids=("builder-parameter-readiness",)),
            "run_stage_state": state,
        }

    def _evaluate_typed_next_step_policy(
        self, *, adapter, planner_result: Mapping[str, Any],
        planning_input: Mapping[str, Any], profile: Mapping[str, Any] | None,
        profile_sha256: str, project_id: str, project_run_id: str, target_id: str | None,
    ) -> dict[str, Any]:
        module = importlib.import_module("pipeline_contracts.scientific_planning.next_step_policy")
        context = self._call_with_supported_kwargs(adapter, {
            "project_id": project_id, "project_run_id": project_run_id, "target_id": target_id,
            "planning_input": deepcopy(dict(planning_input)),
            "planner_result": deepcopy(dict(planner_result)),
            "profile": deepcopy(dict(profile)) if isinstance(profile, Mapping) else None,
            "request_mode": self.request_mode,
            "workflow_request": deepcopy(self.workflow_request),
        })
        if not isinstance(context, Mapping):
            raise TypeError("workflow-plan adapter must return a Mapping")
        workflow_plan = context.get("workflow_plan")
        run_state = context.get("run_stage_state")
        if not isinstance(workflow_plan, module.WorkflowPlan):
            raise TypeError("workflow-plan adapter must return the #284 WorkflowPlan instance")
        if not isinstance(run_state, module.RunStageState):
            raise TypeError("workflow-plan adapter must return the #284 RunStageState instance")
        if run_state.project_id != project_id or run_state.project_run_id != project_run_id:
            raise ValueError("workflow-plan adapter returned a RunStageState for another Project or Run")
        if target_id is not None and run_state.target_id != target_id:
            raise ValueError("workflow-plan adapter returned a RunStageState for another target")

        mode = module.RequestMode(self.request_mode)
        decision = module.NextStepExecutionPolicy().evaluate(workflow_plan, run_state, mode)
        scoped = module.scope_planner_result_for_information_gap_loop(
            planner_result, decision, planning_input=planning_input, profile=profile,
        )
        status = decision.status.value
        blockers = [{
            "code": item.code, "kind": item.kind.value, "message": item.message,
            "step_id": getattr(item, "step_id", None),
            "field_paths": list(item.field_paths), "source_refs": list(item.source_refs),
        } for item in decision.blockers]
        deferred_blockers = [{
            "code": item.code, "kind": item.kind.value, "message": item.message,
            "step_id": getattr(item, "step_id", None),
            "field_paths": list(item.field_paths), "source_refs": list(item.source_refs),
        } for item in decision.deferred_blockers]
        rank = {
            module.DecisionStatus.READY_TO_EXECUTE_NEXT_STEP.value: 0,
            module.DecisionStatus.WAITING_FOR_NEXT_STEP_INPUT.value: 1,
            module.DecisionStatus.FULL_WORKFLOW_INPUTS_REQUIRED.value: 1,
            module.DecisionStatus.BLOCKED_TECHNICAL.value: 2,
            module.DecisionStatus.BLOCKED_CAPABILITY.value: 3,
        }

        def add_blocker(code: str, kind: str, message: str, rows: Sequence[Any], next_status: str):
            nonlocal status
            paths = []
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                value = row.get("field_path") or row.get("path") or row.get("decision_key") or row.get("subject")
                if isinstance(value, str) and value and value not in paths:
                    paths.append(value)
            blockers.append({
                "code": code, "kind": kind, "message": message,
                "step_id": decision.next_step_id, "field_paths": paths, "source_refs": [],
            })
            if rank.get(next_status, 0) > rank.get(status, 0):
                status = next_status

        owner_rows = list(planner_result.get("owner_decision_requirements") or []) + list(planner_result.get("decision_proposals") or [])
        if owner_rows:
            add_blocker(
                "PLANNER_OWNER_DECISION_REQUIRED", "OWNER_AUTHORIZATION",
                "A formal Owner decision or unresolved decision proposal cannot become an ordinary user clarification.",
                owner_rows, module.DecisionStatus.BLOCKED_TECHNICAL.value,
            )

        deferred_step_ids = {
            str(item.step_id) for item in decision.deferred_blockers if getattr(item, "step_id", None)
        }
        deferred_implementation = []
        deferred_rejected = []
        current_implementation = []
        current_rejected = []
        for row in planner_result.get("implementation_gaps") or []:
            row_step = str(row.get("step_id") or "") if isinstance(row, Mapping) else ""
            if (row_step and row_step in deferred_step_ids) or (
                decision.next_step_id == "model-recipe-definition" and self._is_builder_stage_gap(row)
            ):
                deferred_implementation.append(row)
            else:
                current_implementation.append(row)
        for row in planner_result.get("rejected_capabilities") or []:
            row_step = str(row.get("step_id") or "") if isinstance(row, Mapping) else ""
            if (row_step and row_step in deferred_step_ids) or (
                decision.next_step_id == "model-recipe-definition" and self._is_builder_stage_gap(row)
            ):
                deferred_rejected.append(row)
            else:
                current_rejected.append(row)
        if current_implementation:
            add_blocker(
                "PLANNER_IMPLEMENTATION_GAP", "SOFTWARE_CAPABILITY",
                "The current Planner stage has a software/capability gap, not a scientific information question.",
                current_implementation, module.DecisionStatus.BLOCKED_CAPABILITY.value,
            )
        if current_rejected:
            add_blocker(
                "PLANNER_REJECTED_CAPABILITY", "SOFTWARE_CAPABILITY",
                "The current Planner stage rejected a required software capability.",
                current_rejected, module.DecisionStatus.BLOCKED_CAPABILITY.value,
            )

        evidence_rows = list(planner_result.get("evidence_gaps") or [])
        planner_status = str(planner_result.get("status") or "").upper()
        if planner_status in {"FAILED", "INVALID"}:
            add_blocker(
                "PLANNER_STATUS_NOT_READY", "TECHNICAL_PROVENANCE",
                f"ModelRecipe Planner returned {planner_status}; it is not an actionable input request.",
                [], module.DecisionStatus.BLOCKED_TECHNICAL.value,
            )
        elif planner_status == "DECISION_REQUIRED" and not owner_rows:
            add_blocker(
                "PLANNER_STATUS_NOT_READY", "TECHNICAL_PROVENANCE",
                "Planner returned DECISION_REQUIRED without a typed Owner decision or proposal.",
                [], module.DecisionStatus.BLOCKED_TECHNICAL.value,
            )
        elif planner_status in {"TOOL_UNAVAILABLE", "IMPLEMENTATION_GAP", "CAPABILITY_UNAVAILABLE"} and not (
            current_implementation or current_rejected or deferred_implementation or deferred_rejected or evidence_rows
        ):
            add_blocker(
                "PLANNER_CAPABILITY_STATUS_UNCLASSIFIED", "SOFTWARE_CAPABILITY",
                f"Planner returned {planner_status} without a typed current/deferred capability or input record.",
                [], module.DecisionStatus.BLOCKED_CAPABILITY.value,
            )
        elif planner_status == "PLANNABLE_WITH_UNRESOLVED_CANDIDATES":
            add_blocker(
                "PLANNER_CANDIDATE_SELECTION_REQUIRED", "OWNER_AUTHORIZATION",
                "Unresolved candidate selection is a decision gate, not an ordinary science clarification.",
                [], module.DecisionStatus.BLOCKED_TECHNICAL.value,
            )
        elif planner_status == "BLOCKED" and not (
            evidence_rows or owner_rows or current_implementation or current_rejected
            or deferred_implementation or deferred_rejected
        ):
            add_blocker(
                "PLANNER_STATUS_NOT_READY", "TECHNICAL_PROVENANCE",
                "Planner returned BLOCKED without a typed evidence gap, Owner decision or capability record.",
                [], module.DecisionStatus.BLOCKED_TECHNICAL.value,
            )

        current_paths = set(decision.missing_external_field_paths)
        deferred_paths = set(decision.deferred_field_paths)
        unmatched = []
        missing_codes = {
            "MODEL_CONSTRUCTION_INPUT_MISSING", "SCIENTIFIC_INFORMATION_MISSING",
            "REQUIRED_FIELD_MISSING", "PLANNING_FIELD_MISSING",
        }
        for row in evidence_rows:
            path = (row.get("field_path") or row.get("path")) if isinstance(row, Mapping) else None
            code = str(row.get("code") or "").upper() if isinstance(row, Mapping) else ""
            if code in missing_codes and path in current_paths | deferred_paths:
                continue
            unmatched.append(row)
        if unmatched:
            add_blocker(
                "PLANNER_EVIDENCE_GAP_NOT_SCOPED", "TECHNICAL_PROVENANCE",
                "Planner evidence gaps not assigned to current or deferred workflow inputs remain blockers.",
                unmatched, module.DecisionStatus.BLOCKED_TECHNICAL.value,
            )

        scoped_result = None
        scoped_input = None
        scoped_profile = None
        if status in {
            module.DecisionStatus.WAITING_FOR_NEXT_STEP_INPUT.value,
            module.DecisionStatus.FULL_WORKFLOW_INPUTS_REQUIRED.value,
        }:
            if not scoped.should_evaluate or not isinstance(scoped.planner_result, Mapping):
                add_blocker(
                    "NEXT_STEP_POLICY_NO_MATCHING_PLANNER_GAPS", "TECHNICAL_PROVENANCE",
                    "The policy identified required fields but no exact Planner gaps matched them.",
                    [{"field_path": path} for path in decision.missing_external_field_paths],
                    module.DecisionStatus.BLOCKED_TECHNICAL.value,
                )
            elif status == decision.status.value:
                scoped_result = deepcopy(dict(scoped.planner_result))
                scoped_input = scoped.planning_input
                scoped_profile = deepcopy(dict(scoped.profile)) if isinstance(scoped.profile, Mapping) else {}

        if status in {
            module.DecisionStatus.BLOCKED_CAPABILITY.value,
            module.DecisionStatus.BLOCKED_TECHNICAL.value,
        }:
            scoped_result = None
            scoped_input = None
            scoped_profile = None
        return {
            "status": status,
            "schema": decision.schema, "schema_version": decision.schema_version,
            "request_mode": mode.value,
            "policy_decision": decision.to_dict(),
            "required_field_paths": list(decision.required_field_paths),
            "missing_external_field_paths": list(decision.missing_external_field_paths),
            "generated_by_pipeline_field_paths": list(decision.generated_by_pipeline_field_paths),
            "deferred_field_paths": list(decision.deferred_field_paths),
            "blockers": blockers, "deferred_blockers": deferred_blockers,
            "deferred_planner_implementation_gaps": deepcopy(list(deferred_implementation)),
            "deferred_planner_rejected_capabilities": deepcopy(list(deferred_rejected)),
            "deferred_planner_evidence_gaps": [
                deepcopy(dict(row)) for row in evidence_rows
                if isinstance(row, Mapping) and (row.get("field_path") or row.get("path")) in deferred_paths
            ],
            "target_id": run_state.target_id,
            "scoped_planner_result": scoped_result,
            "scoped_planning_input": scoped_input,
            "scoped_profile": scoped_profile,
            "original_profile_sha256": profile_sha256,
            "scope_reason": scoped.reason,
        }

    def _resolve_user_answer_builder(self):
        return self._load_optional_callable(
            self.user_answer_context_builder,
            "pipeline_contracts.scientific_planning.user_answer_context",
            "build_user_answer_context_for_run",
        )

    def _resolve_user_answer_validator(self):
        return self._load_optional_callable(
            self.user_answer_context_validator,
            "pipeline_contracts.scientific_planning.user_answer_context",
            "validate_user_answer_context",
        )

    @staticmethod
    def _planner_ready_without_gaps(planner_result: Mapping[str, Any]) -> bool:
        status = str(planner_result.get("status") or "").upper()
        return (
            status in {"READY", "PLANNABLE_ONLY"}
            and not planner_result.get("evidence_gaps")
            and not planner_result.get("implementation_gaps")
            and not planner_result.get("owner_decision_requirements")
            and not planner_result.get("decision_proposals")
            and not planner_result.get("rejected_capabilities")
        )

    def _advance_planning_frontier(
        self, *, planning_input: Mapping[str, Any], project_id: str, run_id: str,
        target_id: str, run_root: Path, previous_planner_result: Mapping[str, Any] | None = None,
        previous_information_gap_result: Mapping[str, Any] | None = None,
        previous_scoped_planner_result: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        profile_result, profile, profile_sha = self._resolve_project_profile(
            project_id=project_id, run_id=run_id, run_root=run_root,
        )
        planner_callback = self.planner
        if planner_callback is None:
            from .scientific_planning.model_recipe_planner import plan_model_recipe_from_context
            planner_callback = plan_model_recipe_from_context

        user_answer_status = "NOT_APPLICABLE"
        user_answer_context = None
        replan_request = None
        planner_blockers: list[dict[str, Any]] = []
        existing_session = (
            previous_information_gap_result.get("session_id")
            if isinstance(previous_information_gap_result, Mapping) else None
        )
        if existing_session:
            loop = self._get_information_gap_loop()
            if loop is None:
                user_answer_status = "UNAVAILABLE"
                planner_blockers.append({
                    "code": "INFORMATION_GAP_LOOP_UNAVAILABLE",
                    "message": "The existing Run has a clarification session but #267 is not configured for resume.",
                })
            else:
                try:
                    if not isinstance(previous_scoped_planner_result, Mapping):
                        raise ProjectInputIntakeError(
                            "INFORMATION_GAP_SCOPED_PLANNER_MISSING",
                            "the persisted #284 policy result has no scoped Planner payload for the existing #267 session",
                        )
                    replan_request = loop.build_replan_request(
                        session_id=str(existing_session),
                        planning_input=deepcopy(dict(planning_input)),
                        profile_sha256=profile_sha,
                        # #267 binds its session to the scoped Planner result it evaluated,
                        # not the unfiltered top-level Planner result.
                        planner_result=deepcopy(dict(previous_scoped_planner_result)),
                    )
                except Exception as exc:
                    user_answer_status = "INVALID"
                    planner_blockers.append({
                        "code": "INFORMATION_GAP_REPLAN_FAILED",
                        "message": f"{type(exc).__name__}: #267 could not build the exact-Run replan request.",
                    })
                if isinstance(replan_request, Mapping):
                    replan_status = str(replan_request.get("status") or "").upper()
                    if replan_status == "READY":
                        builder = self._resolve_user_answer_builder()
                        validator = self._resolve_user_answer_validator()
                        if builder is None or validator is None or self.context_store is None:
                            user_answer_status = "UNAVAILABLE"
                            planner_blockers.append({
                                "code": "USER_ANSWER_CONTEXT_UNAVAILABLE",
                                "message": "A verified #279 USER_ANSWER builder/validator and the shared Context Store are required to resume answered questions.",
                            })
                        else:
                            raw_context = self._call_with_supported_kwargs(builder, {
                                "project_id": project_id,
                                "project_run_id": run_id,
                                "run_id": run_id,
                                "target_id": target_id,
                                "planning_input": deepcopy(dict(planning_input)),
                                "planning_input_sha256": _sha_bytes(_json_bytes(dict(planning_input))),
                                "context_store": self.context_store,
                                "information_gap_result": deepcopy(dict(replan_request)),
                            })
                            if not isinstance(raw_context, Mapping):
                                user_answer_status = "INVALID"
                                planner_blockers.append({
                                    "code": "USER_ANSWER_CONTEXT_INVALID",
                                    "message": "#279 did not return a Mapping.",
                                })
                            else:
                                user_answer_status = str(raw_context.get("status") or "INVALID").upper()
                                if user_answer_status in {"READY", "CONFLICT"}:
                                    user_answer_context = self._call_with_supported_kwargs(
                                        validator,
                                        {"user_answer_context": raw_context,
                                         "planning_input": planning_input, "target_id": target_id},
                                    )
                                    if not isinstance(user_answer_context, Mapping):
                                        user_answer_status = "INVALID"
                                        user_answer_context = None
                                        planner_blockers.append({
                                            "code": "USER_ANSWER_CONTEXT_INVALID",
                                            "message": "#279 validator did not return a Mapping.",
                                        })
                                elif user_answer_status != "EMPTY":
                                    planner_blockers.append({
                                        "code": {
                                            "STALE": "USER_ANSWER_CONTEXT_STALE",
                                            "INVALID": "USER_ANSWER_CONTEXT_INVALID",
                                            "UNAVAILABLE": "USER_ANSWER_CONTEXT_UNAVAILABLE",
                                            "MISSING": "USER_ANSWER_CONTEXT_MISSING",
                                        }.get(user_answer_status, "USER_ANSWER_CONTEXT_BLOCKED"),
                                        "message": "#279 could not provide a safe USER_ANSWER context for this exact planning pass.",
                                        "details": deepcopy(raw_context.get("blockers") or raw_context.get("diagnostics") or []),
                                    })
                    elif replan_status == "NO_NEW_ANSWERS":
                        user_answer_status = "EMPTY"
                    else:
                        user_answer_status = replan_status or "INVALID"
                        planner_blockers.append({
                            "code": "USER_ANSWER_REPLAN_STALE",
                            "message": "#267 reports stale input or answer dependencies; re-evaluate the current Run before replanning.",
                            "details": deepcopy(replan_request),
                        })

        if user_answer_context is not None:
            try:
                signature = inspect.signature(planner_callback)
                accepts_context = (
                    "user_answer_context" in signature.parameters
                    or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values())
                )
            except (TypeError, ValueError):
                accepts_context = False
            if not accepts_context:
                planner_blockers.append({
                    "code": "PLANNER_USER_ANSWER_CONTEXT_UNAVAILABLE",
                    "message": "The active source-neutral Planner does not expose the optional #279 user_answer_context input.",
                })
                planner_result = deepcopy(dict(previous_planner_result or {}))
            else:
                planner_result = planner_callback(
                    planning_input, target_id=target_id,
                    user_answer_context=dict(user_answer_context),
                )
        elif existing_session and user_answer_status in {"UNAVAILABLE", "INVALID", "STALE", "STALE_INPUT", "STALE_ANSWERS", "MISSING"}:
            planner_result = deepcopy(dict(previous_planner_result or {}))
        elif existing_session and user_answer_status == "EMPTY":
            planner_result = deepcopy(dict(previous_planner_result or {}))
        else:
            planner_result = planner_callback(planning_input, target_id=target_id)
        if not isinstance(planner_result, Mapping):
            raise ProjectInputIntakeError("MODEL_RECIPE_PLANNER_INVALID", "ModelRecipe Planner did not return a Mapping")
        planner_result = deepcopy(dict(planner_result))

        workflow_plan_adapter = self._resolve_workflow_plan_adapter()
        policy_module = self._load_optional_callable(
            None, "pipeline_contracts.scientific_planning.next_step_policy", "NextStepExecutionPolicy",
        )
        scope_helper = self._load_optional_callable(
            None, "pipeline_contracts.scientific_planning.next_step_policy",
            "scope_planner_result_for_information_gap_loop",
        )
        information_gap_result = None
        policy_blockers: list[dict[str, Any]] = []
        scoped_planning_input = None
        scoped_profile = None
        if self._planner_ready_without_gaps(planner_result):
            policy_result = {
                "status": "READY_TO_EXECUTE_NEXT_STEP",
                "schema_version": "pipeline.next_step_policy/1",
                "request_mode": self.request_mode,
                "required_field_paths": [], "missing_external_field_paths": [],
                "generated_by_pipeline_field_paths": [], "deferred_field_paths": [],
                "blockers": [],
                "policy": "PLANNER_READY_WITH_NO_PENDING_GAPS_OR_DECISIONS",
            }
        elif workflow_plan_adapter is None or policy_module is None or scope_helper is None:
            missing_code = "FULL_WORKFLOW_PLAN_ADAPTER_REQUIRED" if self.request_mode == "FULL_WORKFLOW" else "NEXT_STEP_POLICY_UNAVAILABLE"
            missing_message = (
                "FULL_WORKFLOW requires a caller-owned complete #284 WorkflowPlan/RunStageState adapter."
                if self.request_mode == "FULL_WORKFLOW"
                else "The typed #284 NextStepExecutionPolicy contract is not installed; no questions are persisted."
            )
            policy_result = {
                "status": "UNAVAILABLE",
                "schema": "pipeline.next_step_decision",
                "schema_version": "1.0.0",
                "request_mode": self.request_mode,
                "required_field_paths": [], "missing_external_field_paths": [],
                "generated_by_pipeline_field_paths": [], "deferred_field_paths": [],
                "blockers": [{"code": missing_code, "message": missing_message}],
            }
            policy_blockers.extend(policy_result["blockers"])
        else:
            try:
                policy_result = self._evaluate_typed_next_step_policy(
                    adapter=workflow_plan_adapter,
                    planner_result=planner_result,
                    planning_input=planning_input,
                    profile=profile,
                    profile_sha256=profile_sha,
                    project_id=project_id,
                    project_run_id=run_id,
                    target_id=target_id,
                )
                policy_result = deepcopy(dict(policy_result))
                scoped = policy_result.pop("scoped_planning_input", None)
                scoped_profile = policy_result.pop("scoped_profile", None)
                policy_status = str(policy_result.get("status") or "").upper()
                if policy_status in {"WAITING_FOR_NEXT_STEP_INPUT", "FULL_WORKFLOW_INPUTS_REQUIRED"}:
                    scoped_planner = policy_result.get("scoped_planner_result")
                    if not isinstance(scoped_planner, Mapping) or not isinstance(scoped, Mapping):
                        raise ValueError("#284 did not return a digest-preserving scoped Planner/Planning Input view")
                    if str(profile_result.get("status") or "").upper() != "FOUND" or not profile:
                        policy_blockers.append({
                            "code": "PROJECT_PROFILE_UNAVAILABLE_FOR_INFORMATION_GAP",
                            "message": "#267 requires a verified #282 Project Profile; no questions are created from an unresolved Profile.",
                        })
                    else:
                        loop = self._get_information_gap_loop()
                        if loop is None:
                            policy_blockers.append({
                                "code": "INFORMATION_GAP_LOOP_UNAVAILABLE",
                                "message": "#284 found current-step inputs, but the #267 InformationGapLoop/Context Store is unavailable.",
                            })
                        else:
                            information_gap_result = loop.evaluate(
                                project_id=project_id,
                                project_run_id=run_id,
                                planning_input=scoped,
                                planner_result=deepcopy(dict(scoped_planner)),
                                profile=deepcopy(dict(scoped_profile or {})),
                                profile_sha256=profile_sha,
                                target_id=policy_result.get("target_id") or target_id,
                                bound_artifacts=(),
                                allow_run_scoped_sources=self.allow_run_scoped_sources,
                            )
                            required_result_keys = (
                                "session_id", "pending_questions", "answered_questions",
                                "blocking_software_gaps", "replan_status",
                            )
                            if (
                                not isinstance(information_gap_result, Mapping)
                                or any(key not in information_gap_result for key in required_result_keys)
                            ):
                                raise ValueError("#267 InformationGapLoop returned an incomplete result mapping")
                if policy_status in {"BLOCKED_CAPABILITY", "BLOCKED_TECHNICAL"}:
                    policy_blockers.extend(deepcopy(policy_result.get("blockers") or []))
            except Exception as exc:
                policy_result = {
                    "status": "BLOCKED_TECHNICAL",
                    "schema": "pipeline.next_step_decision",
                    "schema_version": "1.0.0",
                    "request_mode": self.request_mode,
                    "blockers": [{
                        "code": "NEXT_STEP_POLICY_INVALID",
                        "message": f"{type(exc).__name__}: typed #284 policy evaluation or scoping failed closed.",
                    }],
                }
                policy_blockers.extend(policy_result["blockers"])

        policy_status = str(policy_result.get("status") or "").upper()
        next_step_status = policy_status
        if policy_blockers:
            codes = {str(item.get("code") or "") for item in policy_blockers}
            if "INFORMATION_GAP_LOOP_UNAVAILABLE" in codes or "PROJECT_PROFILE_UNAVAILABLE_FOR_INFORMATION_GAP" in codes:
                next_step_status = "BLOCKED_INFORMATION_GAP_LOOP_UNAVAILABLE"
            elif "NEXT_STEP_POLICY_UNAVAILABLE" in codes:
                next_step_status = "BLOCKED_POLICY_UNAVAILABLE"
            else:
                next_step_status = "BLOCKED_TECHNICAL"
        return {
            "planner_result": planner_result,
            "profile_result": self._profile_summary(profile_result),
            "profile_sha256": profile_sha,
            "next_step_policy_result": policy_result,
            "information_gap_result": dict(information_gap_result) if isinstance(information_gap_result, Mapping) else None,
            "next_step_status": next_step_status,
            "policy_blockers": policy_blockers,
            "planner_blockers": planner_blockers,
            "user_answer_context_status": user_answer_status,
            "user_answer_record_ids": [
                str(item.get("record_id")) for item in (user_answer_context or {}).get("records", [])
                if isinstance(item, Mapping) and item.get("record_id")
            ] if isinstance(user_answer_context, Mapping) else [],
        }

    @staticmethod
    def _target_id(value: str | None, structure_sha256: str) -> str:
        if value is None:
            # This is an opaque intake-scope token, not a scientific geometry identity.
            return "structure-" + structure_sha256[:20]
        candidate = str(value).strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", candidate):
            raise ProjectInputIntakeError("TARGET_ID_INVALID", "target_id must be a safe opaque identifier")
        return candidate

    @staticmethod
    def _data_analysis_root(api: Any, value: str | Path) -> Path:
        required = ("register_inputs", "read_artifact_record", "resolve_artifact_path")
        missing = [name for name in required if not callable(getattr(api, name, None))]
        if missing:
            raise ProjectInputIntakeError("DATA_ANALYSIS_API_UNAVAILABLE", "Data_analysis public API is incomplete: " + ", ".join(missing))
        raw = Path(value).expanduser()
        if raw.is_symlink() or _has_symlink_component(raw):
            raise ProjectInputIntakeError("DATA_ANALYSIS_PROJECT_ROOT_INVALID", "Data_analysis project root must not be a symlink")
        try:
            root = raw.resolve(strict=True)
        except OSError as exc:
            raise ProjectInputIntakeError("DATA_ANALYSIS_PROJECT_ROOT_UNAVAILABLE", "Data_analysis project root is unavailable") from exc
        if not root.is_dir():
            raise ProjectInputIntakeError("DATA_ANALYSIS_PROJECT_ROOT_INVALID", "Data_analysis project root must be a directory")
        return root

    def intake_structure(
        self,
        structure_path: str | Path,
        *,
        project_id: str,
        data_analysis_api: Any,
        data_analysis_project_root: str | Path,
        target_id: str | None = None,
        structure_format: str | None = None,
        imported_by: str | None = None,
    ) -> dict[str, Any]:
        source = Path(structure_path).expanduser()
        if source.is_symlink() or _has_symlink_component(source) or not source.is_file():
            raise ProjectInputIntakeError("STRUCTURE_SOURCE_INVALID", "structure_path must be a regular file")
        source = source.resolve(strict=True)
        digest = _sha_file(source)
        return self._run_intake(
            mode="STRUCTURE_ONLY",
            project_id=project_id,
            target_id=self._target_id(target_id, digest),
            structure_path=source,
            structure_relative_path=source.name,
            source_inventory=[{"path": source.name, "size_bytes": source.stat().st_size, "sha256": digest}],
            data_analysis_api=data_analysis_api,
            data_analysis_project_root=data_analysis_project_root,
            structure_format=structure_format,
            imported_by=imported_by,
        )

    def intake_structure_with_inputs(
        self,
        source_root: str | Path,
        *,
        structure_file: str | Path,
        input_files: Sequence[str | Path],
        project_id: str,
        imported_by: str,
        data_analysis_api: Any,
        data_analysis_project_root: str | Path,
        target_id: str | None = None,
        structure_format: str | None = None,
        input_backend_id: str = "cp2k",
        input_format_id: str = "cp2k_input",
        target_cp2k_version: str | None = None,
        package_linter=None,
        backend_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        root_raw = Path(source_root).expanduser()
        if root_raw.is_symlink() or _has_symlink_component(root_raw):
            raise ProjectInputIntakeError("SOURCE_ROOT_UNSAFE", "source_root must not traverse a symlink")
        root = root_raw.resolve(strict=True)
        if not root.is_dir():
            raise ProjectInputIntakeError("SOURCE_ROOT_INVALID", "source_root must be a directory")
        structure, structure_rel = _source_file(root, structure_file, "structure_file")
        if not isinstance(input_files, Sequence) or isinstance(input_files, (str, bytes)) or not input_files:
            raise ProjectInputIntakeError("INPUT_DECKS_REQUIRED", "input_files must contain at least one deck")
        deck_pairs = [_source_file(root, item, "input deck") for item in input_files]
        deck_relatives = sorted(relative for _, relative in deck_pairs)
        if len(set(deck_relatives)) != len(deck_relatives):
            raise ProjectInputIntakeError("INPUT_DECK_DUPLICATE", "input_files contains duplicate deck paths")
        if any(Path(path).suffix.lower() != ".inp" for path in deck_relatives):
            raise ProjectInputIntakeError("INPUT_FORMAT_UNSUPPORTED", "the current USER_SUPPLIED package route accepts CP2K .inp decks")
        backend = self._input_backend(input_backend_id, input_format_id)
        inventory = _inventory(root)
        structure_sha = _sha_file(structure)
        return self._run_intake(
            mode="STRUCTURE_AND_CALCULATION_INPUTS",
            project_id=project_id,
            target_id=self._target_id(target_id, structure_sha),
            structure_path=structure,
            structure_relative_path=structure_rel,
            source_inventory=inventory,
            data_analysis_api=data_analysis_api,
            data_analysis_project_root=data_analysis_project_root,
            structure_format=structure_format,
            imported_by=imported_by,
            source_root=root,
            input_deck_relatives=deck_relatives,
            input_backend=backend,
            input_backend_id=input_backend_id,
            input_format_id=input_format_id,
            target_cp2k_version=target_cp2k_version,
            package_linter=package_linter,
            backend_context=dict(backend_context or {}),
        )

    def _intake_id(self, *, mode, project_id, target_id, inventory, imported_by, structure_relative_path, input_decks):
        identity = {
            "schema_version": SCHEMA_VERSION,
            "mode": mode,
            "project_id": project_id,
            "target_id": target_id,
            "source_inventory": [dict(item) for item in inventory],
            "structure_relative_path": structure_relative_path,
            "input_deck_relatives": list(input_decks),
            "imported_by": imported_by,
        }
        return "intake-" + _sha_bytes(_json_bytes(identity))[:32]

    def _find_or_create_run(self, project_id: str, intake_id: str, initial_manifest: Mapping[str, Any]) -> tuple[str, bool]:
        rows = self.store._db.execute(
            "SELECT project_run_id, manifest_json FROM project_lifecycle_runs WHERE project_id=? ORDER BY created_at",
            (project_id,),
        ).fetchall()
        matches = []
        for row in rows:
            try:
                manifest = json.loads(row["manifest_json"] or "{}")
            except (TypeError, json.JSONDecodeError) as exc:
                raise ProjectInputIntakeError("PROJECT_RUN_MANIFEST_INVALID", "an existing Project Run manifest is unreadable") from exc
            intake = manifest.get("source_intake") if isinstance(manifest, Mapping) else None
            if isinstance(intake, Mapping) and intake.get("intake_id") == intake_id:
                matches.append(str(row["project_run_id"]))
        if len(matches) > 1:
            raise ProjectInputIntakeError("PROJECT_RUN_IDENTITY_CONFLICT", "multiple Project Runs claim this intake identity")
        if matches:
            return matches[0], True
        return self.lifecycle.create(project_id, dict(initial_manifest)), False

    def _verify_artifact_ref(self, ref: Mapping[str, Any], api: Any, data_root: Path, *, expected_size: int | None = None) -> dict[str, Any]:
        if (
            set(ref) != {"object_type", "object_id", "schema_version", "sha256"}
            or ref.get("object_type") != "DataAnalysisArtifact"
            or not str(ref.get("object_id") or "").strip()
            or not str(ref.get("schema_version") or "").strip()
            or not _SHA256.fullmatch(str(ref.get("sha256") or ""))
        ):
            raise ProjectInputIntakeError("DATA_ANALYSIS_OBJECT_REF_INVALID", "Artifact reference is not the canonical four-field ObjectRef")
        artifact_id = str(ref["object_id"])
        record = api.read_artifact_record(str(data_root), artifact_id)
        if not isinstance(record, Mapping) or record.get("artifact_id") != artifact_id:
            raise ProjectInputIntakeError("DATA_ANALYSIS_READBACK_FAILED", f"Artifact record identity mismatch: {artifact_id}")
        size = record.get("size_bytes")
        if (
            str(record.get("schema_version") or "") != str(ref["schema_version"])
            or str(record.get("sha256") or "").lower() != str(ref["sha256"]).lower()
            or record.get("custody_class") != "original_as_received"
            or record.get("source_class") != "other"
            or isinstance(size, bool) or not isinstance(size, int) or size < 0
            or (expected_size is not None and size != expected_size)
        ):
            raise ProjectInputIntakeError("DATA_ANALYSIS_READBACK_FAILED", f"Artifact record metadata mismatch: {artifact_id}")
        raw_path = Path(api.resolve_artifact_path(str(data_root), artifact_id)).expanduser()
        if raw_path.is_symlink() or _has_symlink_component(raw_path):
            raise ProjectInputIntakeError("DATA_ANALYSIS_READBACK_FAILED", f"Artifact resolver returned a symlink: {artifact_id}")
        try:
            path = raw_path.resolve(strict=True)
            path.relative_to(data_root)
        except (OSError, ValueError) as exc:
            raise ProjectInputIntakeError("DATA_ANALYSIS_READBACK_FAILED", f"Artifact path escapes Data_analysis root: {artifact_id}") from exc
        if not path.is_file() or path.stat().st_size != size or _sha_file(path) != str(ref["sha256"]).lower():
            raise ProjectInputIntakeError("DATA_ANALYSIS_READBACK_FAILED", f"Artifact bytes do not match ObjectRef: {artifact_id}")
        return {"record": dict(record), "resolved_path": str(path), "size_bytes": size}

    @staticmethod
    def _input_backend(backend_id: str, format_id: str):
        from .calculation_input import get_calculation_input_backend
        backend = get_calculation_input_backend(str(backend_id))
        if str(format_id) not in backend.capability.input_formats:
            raise ProjectInputIntakeError("INPUT_FORMAT_UNSUPPORTED", f"backend {backend_id!r} does not declare format {format_id!r}")
        return backend

    def _reuse_package(self, store_root: Path, source_root: Path, project_id: str, run_id: str,
                       structure_rel: str, deck_relatives: Sequence[str], imported_by: str):
        from .user_supplied import UserSuppliedPackage
        if not store_root.exists():
            return None
        if store_root.is_symlink():
            raise ProjectInputIntakeError("USER_SUPPLIED_STORE_UNSAFE", "package store must not be a symlink")
        matches = []
        for manifest_path in sorted(store_root.glob("usp-*/package.json")):
            package_root = manifest_path.parent
            if package_root.is_symlink() or manifest_path.is_symlink():
                raise ProjectInputIntakeError("USER_SUPPLIED_STORE_UNSAFE", "package store contains a symlink")
            package = UserSuppliedPackage(package_root)
            manifest = package.manifest
            if (
                manifest.get("project_id") != project_id
                or manifest.get("run_id") != run_id
                or manifest.get("structure_path") != structure_rel
                or sorted(manifest.get("input_decks") or []) != list(deck_relatives)
                or manifest.get("imported_by") != imported_by
            ):
                continue
            exact = True
            for entry in manifest.get("files") or []:
                relative = str(entry.get("path") or "")
                source = source_root.joinpath(*PurePosixPath(relative).parts)
                stored = package_root.joinpath(*PurePosixPath(relative).parts)
                if (
                    source.is_symlink() or stored.is_symlink() or not source.is_file() or not stored.is_file()
                    or source.stat().st_size != int(entry.get("size_bytes", -1))
                    or stored.stat().st_size != int(entry.get("size_bytes", -1))
                    or _sha_file(source) != str(entry.get("sha256") or "").lower()
                    or _sha_file(stored) != str(entry.get("sha256") or "").lower()
                ):
                    exact = False
                    break
            if exact:
                matches.append(package)
        if len(matches) > 1:
            raise ProjectInputIntakeError("USER_SUPPLIED_PACKAGE_CONFLICT", "multiple packages claim the same Project Run intake")
        return matches[0] if matches else None

    def _run_root(self, run_id: str) -> Path:
        return self.output_root / run_id

    def _run_intake(
        self, *, mode: str, project_id: str, target_id: str, structure_path: Path,
        structure_relative_path: str, source_inventory: Sequence[Mapping[str, Any]],
        data_analysis_api: Any, data_analysis_project_root: str | Path,
        structure_format: str | None, imported_by: str | None,
        source_root: Path | None = None, input_deck_relatives: Sequence[str] = (),
        input_backend=None, input_backend_id: str = "cp2k", input_format_id: str = "cp2k_input",
        target_cp2k_version: str | None = None, package_linter=None,
        backend_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        project_id = str(project_id or "").strip()
        if not project_id:
            raise ProjectInputIntakeError("PROJECT_ID_REQUIRED", "project_id is required")
        data_root = self._data_analysis_root(data_analysis_api, data_analysis_project_root)
        if not structure_path.is_file() or structure_path.is_symlink():
            raise ProjectInputIntakeError("STRUCTURE_SOURCE_INVALID", "structure source is missing or unsafe")
        structure_sha = _sha_file(structure_path)
        intake_id = self._intake_id(
            mode=mode, project_id=project_id, target_id=target_id,
            inventory=source_inventory, imported_by=imported_by,
            structure_relative_path=structure_relative_path, input_decks=input_deck_relatives,
        )
        initial_manifest = {
            "schema_version": "project-input-manifest/1.0.0",
            "project": {"project_id": project_id},
            "source_intake": {
                "schema_version": SCHEMA_VERSION, "intake_id": intake_id,
                "mode": mode, "status": "IN_PROGRESS", "target_id": target_id,
                "source_inventory": [dict(item) for item in source_inventory],
            },
        }
        run_id, resumed = self._find_or_create_run(project_id, intake_id, initial_manifest)
        run_root = self._run_root(run_id)
        run_root.mkdir(parents=True, exist_ok=True)
        custody_root = self.structure_custody_root or (run_root / "structure_custody")
        custody_root.mkdir(parents=True, exist_ok=True)
        receipt_path = run_root / "source_intake_receipt.json"
        if resumed and receipt_path.is_file():
            prior = _read_json(receipt_path, "Source Intake receipt")
            if prior.get("intake_id") != intake_id or prior.get("project_run_id") != run_id:
                raise ProjectInputIntakeError("SOURCE_INTAKE_RECEIPT_CONFLICT", "existing receipt identity differs from this request")
            if prior.get("status") == "COMPLETED":
                self._verify_completed_receipt(prior, data_analysis_api, data_root, custody_root, run_root)
                return prior

        manifest_path = run_root / "manifest.json"
        if not manifest_path.exists():
            initial = deepcopy(initial_manifest)
            initial["project"] = {"project_id": project_id, "project_run_id": run_id}
            self.lifecycle.update_manifest(run_id, initial)
            _write_json(manifest_path, initial)

        from .model_plugins.structure import intake_validate_and_bind_structure
        from .model_plugins.structure.data_analysis_artifact_bridge import make_structure_artifact_registrar
        structure_request = {
            "source_path": str(structure_path), "project_id": project_id,
            "project_run_id": run_id, "target_id": target_id, "source_type": "USER_SUPPLIED",
        }
        if structure_format:
            structure_request["format"] = structure_format
        if imported_by:
            structure_request["imported_by"] = imported_by
        handoff = intake_validate_and_bind_structure(structure_request, custody_root=custody_root)
        artifact = dict(handoff["artifact"])
        report = dict(handoff["validation_report"])
        binding = dict(handoff["binding"])
        structure_size = int(artifact["size_bytes"])
        if (
            handoff.get("route") != "USER_SUPPLIED_STRUCTURE_IMPORT"
            or handoff.get("builder_invocations") != 0
            or report.get("status") != "PASS"
            or report.get("scientific_validity_status") != "NOT_ASSESSED"
            or report.get("owner_approval_status") != "NOT_REQUESTED"
            or artifact.get("sha256") != structure_sha
            or structure_size != structure_path.stat().st_size
        ):
            raise ProjectInputIntakeError("STRUCTURE_INTAKE_INVALID", "structure import did not return the expected technical-only byte-preserving handoff")

        registrar = make_structure_artifact_registrar(
            custody_root=custody_root, data_analysis_api=data_analysis_api,
            data_analysis_project_root=data_root,
        )
        package = None
        package_report = None
        package_relative_path = None
        file_refs: dict[str, dict[str, Any]] = {}
        calculation_inputs: list[dict[str, Any]] = []

        if mode == "STRUCTURE_ONLY":
            bridge = registrar.register_with_provenance(artifact, report, binding)
            structure_ref = dict(bridge.get("object_ref") or {})
            structure_readback = self._verify_artifact_ref(structure_ref, data_analysis_api, data_root, expected_size=structure_size)
            structure_locator = dict(bridge.get("locator") or {})
            structure_provenance = dict(bridge.get("provenance") or {})
        else:
            if source_root is None or not imported_by or not str(imported_by).strip():
                raise ProjectInputIntakeError("USER_SUPPLIED_PACKAGE_CONTEXT_INVALID", "source_root and imported_by are required")
            from .user_supplied import UserSuppliedPackage
            package_store = self.package_store_root or (run_root / "user_supplied_packages")
            package_store.mkdir(parents=True, exist_ok=True)
            package = self._reuse_package(
                package_store, source_root, project_id, run_id,
                structure_relative_path, input_deck_relatives, str(imported_by),
            )
            if package is None:
                package = UserSuppliedPackage.import_package(
                    source_root, structure_file=structure_relative_path,
                    input_files=list(input_deck_relatives), store_root=package_store,
                    project_id=project_id, run_id=run_id, imported_by=str(imported_by),
                )
            package_relative_path = (
                package.package_path.relative_to(run_root).as_posix()
                if package.package_path.is_relative_to(run_root) else str(package.package_path)
            )
            package_report = package.validate(
                cp2k_version=str(target_cp2k_version or "NOT_PROBED"),
                linter=package_linter if target_cp2k_version and callable(package_linter) else None,
                structure_target_id=target_id,
            )
            registration = package.register_package_artifacts(
                data_analysis_api=data_analysis_api, data_analysis_project_root=data_root,
                structure_registrar=registrar, structure_handoff=handoff,
                structure_target_id=target_id, structure_custody_root=custody_root,
            )
            structure_ref = dict(registration.structure_object_ref)
            structure_readback = self._verify_artifact_ref(structure_ref, data_analysis_api, data_root, expected_size=structure_size)
            structure_locator = dict(registration.structure_locator)
            structure_provenance = dict(registration.structure_provenance)
            file_entries = {str(item["path"]): dict(item) for item in package.manifest.get("files", [])}
            for relative, artifact_id in registration.file_artifact_ids.items():
                entry = file_entries.get(str(relative))
                if not isinstance(entry, Mapping):
                    raise ProjectInputIntakeError("USER_SUPPLIED_ARTIFACT_MAPPING_INVALID", f"package Artifact has no file manifest: {relative}")
                record = data_analysis_api.read_artifact_record(str(data_root), str(artifact_id))
                file_ref = {
                    "object_type": "DataAnalysisArtifact", "object_id": str(artifact_id),
                    "schema_version": str(record.get("schema_version") or ""),
                    "sha256": str(entry.get("sha256") or "").lower(),
                }
                readback = self._verify_artifact_ref(
                    file_ref, data_analysis_api, data_root, expected_size=int(entry["size_bytes"]),
                )
                file_refs[str(relative)] = {
                    **file_ref, "path": str(relative), "size_bytes": int(entry["size_bytes"]),
                    "resolved_path": readback["resolved_path"],
                }

            case_reports = {
                str(item.get("deck_path")): dict(item)
                for item in package_report.get("cases", [])
                if isinstance(item, Mapping) and item.get("deck_path")
            }
            backend = input_backend or self._input_backend(input_backend_id, input_format_id)
            for deck_relative in input_deck_relatives:
                case = case_reports.get(str(deck_relative))
                deck_entry = file_entries.get(str(deck_relative))
                deck_ref = file_refs.get(str(deck_relative))
                if case is None or deck_entry is None or deck_ref is None:
                    raise ProjectInputIntakeError("USER_SUPPLIED_CASE_MISSING", f"deck case or registered input Artifact missing: {deck_relative}")
                deck_path = package.package_path.joinpath(*PurePosixPath(str(deck_relative)).parts)
                before_sha = _sha_file(deck_path)
                parsed = backend.parse_input(deck_path, format_id=input_format_id, context=dict(backend_context or {}))
                parsed = parsed if isinstance(parsed, Mapping) else {"status": "BLOCKED", "reason": "backend parser returned a non-mapping result"}
                parse_status = _validation_status(parsed)
                validation: Mapping[str, Any] = {}
                if parse_status == "PASS":
                    result = backend.validate_input(
                        deck_path, format_id=input_format_id, parsed=parsed,
                        context=dict(backend_context or {}),
                    )
                    validation = result if isinstance(result, Mapping) else {"status": "BLOCKED", "reason": "backend validator returned a non-mapping result"}
                after_sha = _sha_file(deck_path)
                if before_sha != after_sha or before_sha != str(deck_entry["sha256"]).lower():
                    raise ProjectInputIntakeError("USER_SUPPLIED_DECK_CHANGED", f"deck bytes changed during validation: {deck_relative}")

                dependency_manifest = (package.manifest.get("deck_dependencies") or {}).get(str(deck_relative), {})
                resolved_dependencies = list(dependency_manifest.get("resolved_dependency_paths") or [])
                candidate_dependencies = list(dependency_manifest.get("candidate_dependency_paths") or [])
                unresolved = list(dependency_manifest.get("unresolved_references") or [])
                dependency_refs = []
                for dependency in resolved_dependencies:
                    ref = file_refs.get(str(dependency))
                    if ref is None:
                        unresolved.append("dependency was not registered: " + str(dependency))
                    else:
                        dependency_refs.append({
                            "path": str(dependency), "sha256": str(ref["sha256"]),
                            "artifact_ref": {key: ref[key] for key in ("object_type", "object_id", "schema_version", "sha256")},
                        })
                stages = dict(case.get("stages") or {})
                statuses = (
                    parse_status,
                    _validation_status(validation) if validation else "BLOCKED",
                    str(stages.get("DEPENDENCIES_RESOLVED") or "BLOCKED").upper(),
                    str(stages.get("STRUCTURE_MATCHED") or "BLOCKED").upper(),
                    str(stages.get("VERSION_COMPATIBLE") or "BLOCKED").upper(),
                )
                input_status = "FAIL" if "FAIL" in statuses else (
                    "BLOCKED" if any(status != "PASS" for status in statuses) or unresolved else "PASS"
                )
                case_id = str(case.get("case_id") or ("case-" + _sha_bytes((str(deck_relative) + before_sha).encode())[:20]))
                from .calculation_input import CalculationInput, CALCULATION_INPUT_SCHEMA_VERSION
                calculation_input = CalculationInput(
                    schema_version=CALCULATION_INPUT_SCHEMA_VERSION,
                    input_id="calc-input-" + _sha_bytes(_json_bytes({
                        "project_id": project_id, "project_run_id": run_id,
                        "target_id": target_id, "case_id": case_id,
                        "package_digest": package.package_digest,
                        "deck_path": str(deck_relative), "deck_sha256": before_sha,
                        "backend_id": input_backend_id, "format_id": input_format_id,
                    }))[:24],
                    run_id=run_id, target_id=target_id,
                    backend_id=input_backend_id, format_id=input_format_id,
                    source={
                        "kind": "USER_SUPPLIED", "package_id": package.package_path.name,
                        "package_digest": package.package_digest, "case_id": case_id,
                        "deck_path": str(deck_relative), "dependency_closure": dependency_refs,
                        "candidate_dependency_paths": [str(item) for item in candidate_dependencies],
                        "unresolved_references": [str(item) for item in unresolved],
                    },
                    file={
                        "artifact_id": str(deck_ref["object_id"]), "path": str(deck_path),
                        "sha256": before_sha, "size_bytes": int(deck_entry["size_bytes"]),
                    },
                    structure_ref={"artifact_id": str(structure_ref["object_id"]), "sha256": str(structure_ref["sha256"])},
                    validation_status=input_status,
                )
                calculation_input.require_valid()
                calculation_inputs.append({
                    "case_id": case_id, "deck_path": str(deck_relative),
                    "deck_artifact_ref": {key: deck_ref[key] for key in ("object_type", "object_id", "schema_version", "sha256")},
                    "dependency_refs": dependency_refs,
                    "candidate_dependency_paths": [str(item) for item in candidate_dependencies],
                    "unresolved_references": [str(item) for item in unresolved],
                    "case_validation": case, "backend_parse": dict(parsed),
                    "backend_validation": dict(validation),
                    "calculation_input": calculation_input.as_dict(),
                })

        all_refs = {
            str(structure_ref["object_id"]): {key: structure_ref[key] for key in ("object_type", "object_id", "schema_version", "sha256")}
        }
        for item in file_refs.values():
            ref = {key: item[key] for key in ("object_type", "object_id", "schema_version", "sha256")}
            previous = all_refs.get(str(ref["object_id"]))
            if previous is not None and previous != ref:
                raise ProjectInputIntakeError("DATA_ANALYSIS_OBJECT_REF_CONFLICT", "conflicting ObjectRefs share an Artifact ID")
            all_refs[str(ref["object_id"])] = ref

        facts = {
            key: deepcopy(report[key])
            for key in ("atom_count", "species", "composition", "positions_angstrom", "cell_angstrom", "periodic_boundary_conditions", "structure_fingerprint_sha256")
            if key in report
        }
        manifest = {
            "schema_version": "project-input-manifest/1.0.0",
            "project": {"project_id": project_id, "project_run_id": run_id},
            "source_intake": {
                "schema_version": SCHEMA_VERSION, "intake_id": intake_id,
                "mode": mode, "status": "IMPORTED_AND_REGISTERED",
                "target_id": target_id, "source_inventory": [dict(item) for item in source_inventory],
                "source_type": "USER_SUPPLIED", "builder_invocations": 0,
            },
            "supplied_structure": {
                "source_type": "USER_SUPPLIED", "target_id": target_id,
                "original_filename": artifact["original_filename"], "format": artifact["format"],
                "size_bytes": structure_size, "sha256": structure_sha,
                "artifact": artifact, "validation_report": report,
                "run_target_binding": binding, "artifact_ref": structure_ref,
                "artifact_locator": structure_locator, "artifact_provenance": structure_provenance,
                "parsed_facts": facts, "scientific_validity_status": "NOT_ASSESSED",
                "owner_approval_status": "NOT_REQUESTED",
            },
            "artifact_refs": list(all_refs.values()),
            "calculation_inputs": deepcopy(calculation_inputs),
            "user_supplied_package": ({
                "package_id": package.package_path.name, "package_digest": package.package_digest,
                "package_relative_path": package_relative_path,
                "validation_report": package_report,
                "deck_dependency_manifests": deepcopy(package.manifest.get("deck_dependencies") or {}),
            } if package is not None else None),
            "execution_authorized": False, "scientifically_approved": False, "workflow_created": False,
        }
        manifest_sha = _write_json(run_root / "manifest.json", manifest)
        self.lifecycle.update_manifest(run_id, manifest)

        planning_input = self._planning_input(
            project_id=project_id, run_id=run_id, manifest_sha256=manifest_sha,
            structure_sha256=structure_sha, structure_ref=structure_ref,
            structure_locator=structure_locator, target_id=target_id,
        )
        planning_input_sha = _write_json(run_root / "planning_input.json", planning_input)
        frontier = self._advance_planning_frontier(
            planning_input=planning_input,
            project_id=project_id,
            run_id=run_id,
            target_id=target_id,
            run_root=run_root,
        )
        planner_result = dict(frontier["planner_result"])
        planner_sha = _write_json(run_root / "model_recipe_planner_result.json", planner_result)
        profile_summary = dict(frontier["profile_result"])
        profile_sha = str(frontier["profile_sha256"])
        profile_summary_path = run_root / "project_profile_resolution.json"
        profile_summary_sha = _write_json(profile_summary_path, profile_summary)
        policy_result = dict(frontier["next_step_policy_result"])
        policy_path = run_root / "next_step_policy_result.json"
        policy_sha = _write_json(policy_path, policy_result)
        information_gap_result = frontier.get("information_gap_result")
        information_gap_summary = None
        if isinstance(information_gap_result, Mapping):
            gap_path = run_root / "information_gap_result.json"
            gap_sha = _write_json(gap_path, information_gap_result)
            information_gap_summary = {
                "result_path": gap_path.name,
                "result_sha256": gap_sha,
                "status": information_gap_result.get("replan_status") or information_gap_result.get("status"),
                "session_id": information_gap_result.get("session_id"),
                "pending_question_count": len(information_gap_result.get("pending_questions") or []),
                "answered_question_count": len(information_gap_result.get("answered_questions") or []),
            }
        frontier_blockers = deepcopy(frontier.get("planner_blockers") or []) + deepcopy(frontier.get("policy_blockers") or [])
        next_status = str(frontier["next_step_status"])
        receipt = {
            "schema_version": SCHEMA_VERSION, "status": "COMPLETED",
            "intake_id": intake_id, "mode": mode, "project_id": project_id,
            "project_run_id": run_id, "target_id": target_id,
            "manifest_path": "manifest.json", "manifest_sha256": manifest_sha,
            "structure": {
                "original_filename": artifact["original_filename"], "format": artifact["format"],
                "size_bytes": structure_size, "sha256": structure_sha,
                "artifact_ref": structure_ref,
                "artifact_readback": {
                    "record_schema_version": structure_readback["record"].get("schema_version"),
                    "resolved_size_bytes": structure_readback["size_bytes"],
                },
                "parsed_facts": facts, "validation_status": "PASS",
            },
            "calculation_inputs": deepcopy(calculation_inputs),
            "artifact_refs": list(all_refs.values()),
            "user_supplied_package": ({
                "package_id": package.package_path.name, "package_digest": package.package_digest,
                "package_relative_path": package_relative_path,
                "validation_status": package_report.get("status"),
                "cases": [{
                    "case_id": item["case_id"], "deck_path": item["deck_path"],
                    "validation_status": item["calculation_input"]["validation_status"],
                    "unresolved_references": item["unresolved_references"],
                } for item in calculation_inputs],
            } if package is not None else None),
            "planning": {
                "planning_input_path": "planning_input.json",
                "planning_input_sha256": planning_input_sha,
                "planner_result_path": "model_recipe_planner_result.json",
                "planner_result_sha256": planner_sha,
                "planner_status": planner_result.get("status"),
                "profile_resolution_path": profile_summary_path.name,
                "profile_resolution_sha256": profile_summary_sha,
                "profile_resolution_status": profile_summary.get("status"),
                "profile_ref": deepcopy(profile_summary.get("profile_ref")),
                "profile_sha256": profile_sha,
                "next_step_policy_path": policy_path.name,
                "next_step_policy_sha256": policy_sha,
                "next_step_policy_status": policy_result.get("status"),
                "request_mode": self.request_mode,
                "information_gap": information_gap_summary,
                "user_answer_context_status": frontier.get("user_answer_context_status"),
                "user_answer_record_ids": deepcopy(frontier.get("user_answer_record_ids") or []),
                "next_step_status": next_status,
                "blockers": frontier_blockers,
                "evidence_gaps": deepcopy(planner_result.get("evidence_gaps") or []),
                "implementation_gaps": deepcopy(planner_result.get("implementation_gaps") or []),
                "decision_proposals": deepcopy(planner_result.get("decision_proposals") or []),
            },
            "builder_invocations": 0, "execution_authorized": False,
            "scientifically_approved": False, "workflow_created": False,
            "hpc_submission_attempted": False, "resumed_existing_project_run": resumed,
        }
        _write_json(run_root / "source_intake_receipt.json", receipt)
        self.store.event(run_id, None, "PROJECT_INPUT_INTAKE_COMPLETED", {
            "intake_id": intake_id, "mode": mode, "target_id": target_id,
            "structure_sha256": structure_sha, "artifact_ids": sorted(all_refs),
            "calculation_case_count": len(calculation_inputs),
            "next_step_status": next_status, "builder_invocations": 0, "workflow_created": False,
        })
        return receipt

    @staticmethod
    def _planning_input(*, project_id, run_id, manifest_sha256, structure_sha256, structure_ref, structure_locator, target_id):
        evidence_id = "structure-artifact-" + str(structure_ref["object_id"])
        locator = str(structure_locator.get("resolved_path") or structure_locator.get("uri") or "")
        evidence = {
            "evidence_id": evidence_id, "source_type": "artifact",
            "source_uri": str(structure_locator.get("uri") or locator),
            "source_sha256": structure_sha256,
            "locator": {"kind": "file", "value": locator},
            "scope": f"project={project_id};run={run_id};target={target_id}",
            "source_id": str(structure_ref["object_id"]),
        }
        return {
            "schema_version": PLANNING_INPUT_SCHEMA,
            "project_id": project_id, "project_run_id": run_id,
            "manifest_sha256": manifest_sha256, "source_document_sha256": structure_sha256,
            "source_type": "owner_intake",
            "project": {
                "project_id": project_id, "project_run_id": run_id,
                "target_id": target_id,
                "manifest_sha256": manifest_sha256,
                "source_document_sha256": structure_sha256, "source_type": "owner_intake",
            },
            "provenance": {
                "source_type": "owner_intake", "source_document_sha256": structure_sha256,
                "manifest_sha256": manifest_sha256, "intake_contract": SCHEMA_VERSION,
            },
            "evidence_refs": [evidence],
            "model_requirements": [{
                "field_path": "model_origin", "value": "SUPPLIED",
                "claim_status": "SOURCE_CONFIRMED", "evidence_ids": [evidence_id],
                "source_id": evidence_id,
            }],
            "input_artifact_refs": [dict(structure_ref)], "source_artifact_refs": [],
        }

    @staticmethod
    def _next_step_status(result: Mapping[str, Any]) -> str:
        implementation = list(result.get("implementation_gaps") or [])
        evidence = list(result.get("evidence_gaps") or [])
        decisions = list(result.get("decision_proposals") or [])
        if str(result.get("status") or "").upper() == "READY":
            return "READY_FOR_NEXT_STEP"
        if implementation:
            return "BLOCKED_CAPABILITY" if any(str(item.get("code", "")).endswith("_UNAVAILABLE") for item in implementation if isinstance(item, Mapping)) else "BLOCKED_IMPLEMENTATION"
        if decisions:
            return "WAITING_FOR_DECISION"
        if evidence:
            return "WAITING_FOR_NEXT_STEP_INPUT"
        return "WAITING_FOR_NEXT_STEP_INPUT"

    def _verify_completed_receipt(self, receipt, api, data_root, custody_root, run_root):
        structure = receipt.get("structure") if isinstance(receipt.get("structure"), Mapping) else {}
        ref = structure.get("artifact_ref")
        if not isinstance(ref, Mapping):
            raise ProjectInputIntakeError("SOURCE_INTAKE_RECEIPT_INVALID", "completed receipt has no structure ObjectRef")
        self._verify_artifact_ref(ref, api, data_root, expected_size=int(structure.get("size_bytes", -1)))
        if receipt.get("manifest_path") != "manifest.json":
            raise ProjectInputIntakeError("SOURCE_INTAKE_RECEIPT_INVALID", "manifest_path must be the fixed Run-relative manifest.json path")
        manifest_path = run_root / "manifest.json"
        if manifest_path.is_symlink() or not manifest_path.is_file() or _sha_file(manifest_path) != str(receipt.get("manifest_sha256") or ""):
            raise ProjectInputIntakeError("PROJECT_MANIFEST_STALE", "Project manifest bytes do not match the receipt SHA-256")
        manifest = _read_json(manifest_path, "Project manifest")
        project_meta = manifest.get("project") if isinstance(manifest.get("project"), Mapping) else {}
        source_meta = manifest.get("source_intake") if isinstance(manifest.get("source_intake"), Mapping) else {}
        supplied = manifest.get("supplied_structure") if isinstance(manifest.get("supplied_structure"), Mapping) else {}
        if (
            project_meta.get("project_id") != receipt.get("project_id")
            or project_meta.get("project_run_id") != receipt.get("project_run_id")
            or source_meta.get("intake_id") != receipt.get("intake_id")
            or source_meta.get("mode") != receipt.get("mode")
            or source_meta.get("target_id") != receipt.get("target_id")
            or source_meta.get("source_type") != "USER_SUPPLIED"
            or supplied.get("target_id") != receipt.get("target_id")
            or supplied.get("sha256") != structure.get("sha256")
            or supplied.get("size_bytes") != structure.get("size_bytes")
            or supplied.get("original_filename") != structure.get("original_filename")
            or supplied.get("format") != structure.get("format")
            or supplied.get("artifact_ref") != ref
            or manifest.get("artifact_refs") != receipt.get("artifact_refs")
            or manifest.get("calculation_inputs") != receipt.get("calculation_inputs")
        ):
            raise ProjectInputIntakeError("SOURCE_INTAKE_RECEIPT_STALE", "receipt identity, structure or Artifact references differ from the retained Project manifest")
        artifact = supplied.get("artifact")
        if not isinstance(artifact, Mapping):
            raise ProjectInputIntakeError("STRUCTURE_CUSTODY_INVALID", "Project manifest has no retained StructureArtifact")
        from .model_plugins.structure.user_supplied_structure import (
            bind_user_supplied_structure, validate_structure_artifact,
        )
        report = validate_structure_artifact(
            artifact, custody_root=custody_root,
            expected_project_id=str(receipt["project_id"]),
            expected_project_run_id=str(receipt["project_run_id"]),
            expected_target_id=str(receipt["target_id"]),
        )
        original_report = supplied.get("validation_report")
        binding = supplied.get("run_target_binding")
        if not isinstance(original_report, Mapping) or not isinstance(binding, Mapping):
            raise ProjectInputIntakeError("STRUCTURE_CUSTODY_INVALID", "retained validation report or Run/target binding is missing")
        rebound = bind_user_supplied_structure(
            artifact, original_report, custody_root=custody_root,
            project_id=str(receipt["project_id"]),
            project_run_id=str(receipt["project_run_id"]),
            target_id=str(receipt["target_id"]),
        )
        if (
            report.get("artifact_sha256") != structure.get("sha256")
            or report.get("report_sha256") != original_report.get("report_sha256")
            or rebound.get("binding_sha256") != binding.get("binding_sha256")
        ):
            raise ProjectInputIntakeError("STRUCTURE_CUSTODY_STALE", "structure custody, validation report or binding changed")
        if (
            manifest.get("project", {}).get("project_run_id") != receipt.get("project_run_id")
            or manifest.get("source_intake", {}).get("intake_id") != receipt.get("intake_id")
            or manifest.get("supplied_structure", {}).get("artifact_ref") != ref
            or manifest.get("artifact_refs") != receipt.get("artifact_refs")
            or manifest.get("calculation_inputs") != receipt.get("calculation_inputs")
        ):
            raise ProjectInputIntakeError("SOURCE_INTAKE_RECEIPT_STALE", "receipt and immutable Project manifest references differ")
        planning = receipt.get("planning") if isinstance(receipt.get("planning"), Mapping) else {}
        if planning.get("planning_input_path") != "planning_input.json":
            raise ProjectInputIntakeError("SOURCE_INTAKE_RECEIPT_INVALID", "planning_input_path must be planning_input.json")
        planning_path = run_root / "planning_input.json"
        if not planning_path.is_file() or planning_path.is_symlink() or _sha_file(planning_path) != str(planning.get("planning_input_sha256") or ""):
            raise ProjectInputIntakeError("PLANNING_INPUT_STALE", "retained source-neutral planning input changed")
        for path_key, expected_path, digest_key, label in (
            ("planner_result_path", "model_recipe_planner_result.json", "planner_result_sha256", "ModelRecipe Planner result"),
            ("profile_resolution_path", "project_profile_resolution.json", "profile_resolution_sha256", "Project Profile resolution"),
            ("next_step_policy_path", "next_step_policy_result.json", "next_step_policy_sha256", "Next-Step policy result"),
        ):
            relative = str(planning.get(path_key) or "")
            expected_digest = str(planning.get(digest_key) or "")
            if relative and relative != expected_path:
                raise ProjectInputIntakeError("SOURCE_INTAKE_RECEIPT_INVALID", f"{path_key} must be {expected_path}")
            if relative:
                candidate = run_root / expected_path
                if candidate.is_symlink() or not candidate.is_file() or not _SHA256.fullmatch(expected_digest) or _sha_file(candidate) != expected_digest:
                    raise ProjectInputIntakeError("PLANNING_FRONTIER_STALE", f"retained {label} changed")
        gap_summary = planning.get("information_gap")
        if isinstance(gap_summary, Mapping):
            if gap_summary.get("result_path") != "information_gap_result.json":
                raise ProjectInputIntakeError("SOURCE_INTAKE_RECEIPT_INVALID", "InformationGapLoop result path must be information_gap_result.json")
            gap_path = run_root / "information_gap_result.json"
            gap_sha = str(gap_summary.get("result_sha256") or "")
            if gap_path.is_symlink() or not gap_path.is_file() or not _SHA256.fullmatch(gap_sha) or _sha_file(gap_path) != gap_sha:
                raise ProjectInputIntakeError("INFORMATION_GAP_RESULT_STALE", "retained InformationGapLoop result changed")
        for other_ref in receipt.get("artifact_refs") or []:
            if isinstance(other_ref, Mapping) and other_ref.get("object_id") != ref.get("object_id"):
                self._verify_artifact_ref(other_ref, api, data_root)
        package_data = receipt.get("user_supplied_package")
        manifest_package = manifest.get("user_supplied_package")
        if isinstance(package_data, Mapping) != isinstance(manifest_package, Mapping):
            raise ProjectInputIntakeError("USER_SUPPLIED_PACKAGE_STALE", "receipt and Project manifest disagree about the presence of a USER_SUPPLIED package")
        if isinstance(package_data, Mapping):
            if (
                package_data.get("package_id") != manifest_package.get("package_id")
                or package_data.get("package_digest") != manifest_package.get("package_digest")
                or package_data.get("package_relative_path") != manifest_package.get("package_relative_path")
            ):
                raise ProjectInputIntakeError("USER_SUPPLIED_PACKAGE_STALE", "receipt USER_SUPPLIED package identity differs from the immutable Project manifest")
            relative = Path(str(package_data.get("package_relative_path") or ""))
            package_path = relative if relative.is_absolute() else run_root.joinpath(*PurePosixPath(str(relative)).parts)
            if package_path.is_symlink() or _has_symlink_component(package_path):
                raise ProjectInputIntakeError("USER_SUPPLIED_PACKAGE_STALE", "retained USER_SUPPLIED package path traverses a symlink")
            if not relative.is_absolute():
                try:
                    package_path.resolve(strict=True).relative_to(run_root.resolve(strict=True))
                except (OSError, ValueError) as exc:
                    raise ProjectInputIntakeError("USER_SUPPLIED_PACKAGE_STALE", "relative package path escapes the Project Run") from exc
            from .user_supplied import UserSuppliedPackage
            package = UserSuppliedPackage(package_path)
            if package.package_digest != package_data.get("package_digest"):
                raise ProjectInputIntakeError("USER_SUPPLIED_PACKAGE_STALE", "retained USER_SUPPLIED package digest changed")
            for entry in package.manifest.get("files") or []:
                stored = package.package_path.joinpath(*PurePosixPath(str(entry["path"])).parts)
                if stored.is_symlink() or not stored.is_file() or stored.stat().st_size != int(entry["size_bytes"]) or _sha_file(stored) != str(entry["sha256"]).lower():
                    raise ProjectInputIntakeError("USER_SUPPLIED_PACKAGE_STALE", f"retained package file changed: {entry['path']}")

    def _frontier_interfaces_available(self) -> bool:
        if any((
            self.project_profile_resolver, self.workflow_plan_adapter, self.information_gap_loop,
            self.context_store, self.user_answer_context_builder,
            self.user_answer_context_validator,
        )):
            return True
        if self.project_root is not None and self._load_optional_callable(
            None, "pipeline_contracts.project_profile_resolution", "resolve_project_profile_for_run"
        ):
            return True
        if self._load_optional_callable(
            None, "pipeline_contracts.scientific_planning.next_step_policy",
            "NextStepExecutionPolicy",
        ):
            return True
        if self.context_store is not None and importlib.util.find_spec(
            "pipeline_contracts.scientific_planning.information_gap_loop"
        ):
            return True
        return False

    def _refresh_frontier_on_resume(self, receipt: dict[str, Any], run_root: Path) -> dict[str, Any]:
        planning = dict(receipt.get("planning") or {})
        planning_input_path = run_root / str(planning.get("planning_input_path") or "planning_input.json")
        planning_input = _read_json(planning_input_path, "Manifest Planning Input")
        if _sha_file(planning_input_path) != str(planning.get("planning_input_sha256") or ""):
            raise ProjectInputIntakeError("PLANNING_INPUT_STALE", "retained source-neutral planning input changed")
        planner_path = run_root / str(planning.get("planner_result_path") or "model_recipe_planner_result.json")
        previous_planner_result = _read_json(planner_path, "ModelRecipe Planner result")
        expected_planner_sha = str(planning.get("planner_result_sha256") or "")
        if expected_planner_sha and _sha_file(planner_path) != expected_planner_sha:
            raise ProjectInputIntakeError("PLANNER_RESULT_STALE", "retained Planner result changed after intake")
        previous_gap_result = None
        previous_scoped_planner_result = None
        policy_path = run_root / str(planning.get("next_step_policy_path") or "next_step_policy_result.json")
        expected_policy_sha = str(planning.get("next_step_policy_sha256") or "")
        if policy_path.is_file() and not policy_path.is_symlink():
            if not _SHA256.fullmatch(expected_policy_sha) or _sha_file(policy_path) != expected_policy_sha:
                raise ProjectInputIntakeError("NEXT_STEP_POLICY_STALE", "retained #284 policy decision changed after intake")
            previous_policy = _read_json(policy_path, "Next-Step policy result")
            scoped_result = previous_policy.get("scoped_planner_result")
            if isinstance(scoped_result, Mapping):
                previous_scoped_planner_result = deepcopy(dict(scoped_result))
        gap_summary = planning.get("information_gap")
        if isinstance(gap_summary, Mapping):
            gap_path = run_root / str(gap_summary.get("result_path") or "information_gap_result.json")
            if gap_path.is_file() and not gap_path.is_symlink():
                if _sha_file(gap_path) != str(gap_summary.get("result_sha256") or ""):
                    raise ProjectInputIntakeError("INFORMATION_GAP_RESULT_STALE", "retained clarification result changed")
                previous_gap_result = _read_json(gap_path, "InformationGapLoop result")
        frontier = self._advance_planning_frontier(
            planning_input=planning_input,
            project_id=str(receipt["project_id"]),
            run_id=str(receipt["project_run_id"]),
            target_id=str(receipt["target_id"]),
            run_root=run_root,
            previous_planner_result=previous_planner_result,
            previous_information_gap_result=previous_gap_result,
            previous_scoped_planner_result=previous_scoped_planner_result,
        )
        planner_result = dict(frontier["planner_result"])
        planner_sha = _write_json(planner_path, planner_result)
        profile_summary = dict(frontier["profile_result"])
        profile_path = run_root / "project_profile_resolution.json"
        profile_sha = _write_json(profile_path, profile_summary)
        policy_result = dict(frontier["next_step_policy_result"])
        policy_path = run_root / "next_step_policy_result.json"
        policy_sha = _write_json(policy_path, policy_result)
        information_gap_result = frontier.get("information_gap_result")
        information_gap_summary = None
        if isinstance(information_gap_result, Mapping):
            gap_path = run_root / "information_gap_result.json"
            gap_sha = _write_json(gap_path, information_gap_result)
            information_gap_summary = {
                "result_path": gap_path.name,
                "result_sha256": gap_sha,
                "status": information_gap_result.get("replan_status") or information_gap_result.get("status"),
                "session_id": information_gap_result.get("session_id"),
                "pending_question_count": len(information_gap_result.get("pending_questions") or []),
                "answered_question_count": len(information_gap_result.get("answered_questions") or []),
            }
        planning.update({
            "planner_result_sha256": planner_sha,
            "planner_status": planner_result.get("status"),
            "profile_resolution_path": profile_path.name,
            "profile_resolution_sha256": profile_sha,
            "profile_resolution_status": profile_summary.get("status"),
            "profile_ref": deepcopy(profile_summary.get("profile_ref")),
            "profile_sha256": frontier["profile_sha256"],
            "next_step_policy_path": policy_path.name,
            "next_step_policy_sha256": policy_sha,
            "next_step_policy_status": policy_result.get("status"),
            "request_mode": self.request_mode,
            "information_gap": information_gap_summary,
            "user_answer_context_status": frontier.get("user_answer_context_status"),
            "user_answer_record_ids": deepcopy(frontier.get("user_answer_record_ids") or []),
            "next_step_status": frontier["next_step_status"],
            "blockers": deepcopy(frontier.get("planner_blockers") or []) + deepcopy(frontier.get("policy_blockers") or []),
            "evidence_gaps": deepcopy(planner_result.get("evidence_gaps") or []),
            "implementation_gaps": deepcopy(planner_result.get("implementation_gaps") or []),
            "decision_proposals": deepcopy(planner_result.get("decision_proposals") or []),
        })
        receipt["planning"] = planning
        receipt["resumed_existing_project_run"] = True
        _write_json(run_root / "source_intake_receipt.json", receipt)
        self.store.event(str(receipt["project_run_id"]), None, "PROJECT_INPUT_INTAKE_FRONTIER_REEVALUATED", {
            "request_mode": self.request_mode,
            "next_step_status": frontier["next_step_status"],
            "planner_status": planner_result.get("status"),
            "user_answer_context_status": frontier.get("user_answer_context_status"),
            "information_gap_session_id": (information_gap_summary or {}).get("session_id"),
            "workflow_created": False,
        })
        return receipt

    def resume(
        self,
        project_run_id: str,
        *,
        data_analysis_api: Any,
        data_analysis_project_root: str | Path,
        replan: bool = True,
    ) -> dict[str, Any]:
        run_id = str(project_run_id)
        run_info = self.lifecycle.run_info(run_id)
        run_root = self._run_root(run_id)
        receipt = _read_json(run_root / "source_intake_receipt.json", "Source Intake receipt")
        if receipt.get("status") != "COMPLETED":
            raise ProjectInputIntakeError("SOURCE_INTAKE_INCOMPLETE", "Project Run has no completed intake receipt")
        if (
            str(receipt.get("project_run_id") or "") != run_id
            or str(receipt.get("project_id") or "") != str(run_info.get("project_id") or "")
        ):
            raise ProjectInputIntakeError(
                "SOURCE_INTAKE_RECEIPT_SCOPE_MISMATCH",
                "Source Intake receipt Project/Run identity differs from the existing ProjectLifecycle Run.",
            )
        data_root = self._data_analysis_root(data_analysis_api, data_analysis_project_root)
        custody_root = self.structure_custody_root or (run_root / "structure_custody")
        self._verify_completed_receipt(receipt, data_analysis_api, data_root, custody_root, run_root)
        if replan and self._frontier_interfaces_available():
            receipt = self._refresh_frontier_on_resume(receipt, run_root)
        return receipt


__all__ = ["ProjectInputIntake", "ProjectInputIntakeError", "SCHEMA_VERSION"]
