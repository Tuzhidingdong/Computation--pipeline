"""Provenance-preserving natural-language Project intake.

The service owns intake and orchestration only. Semantic extraction is delegated to
the existing SemanticIntent frontend; profile and USER_ANSWER resolution are injected
through their parallel public contracts. This module never invokes a Builder.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib
import inspect
import json
from pathlib import Path
import re
import shutil
import uuid
from typing import Any, Callable, Mapping

TEXT_INTAKE_SCHEMA_VERSION = "pipeline.user_request_provenance/1"
_USER_TEXT_FILE = "user-request.txt"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# Explicit source vocabulary for the model-family class named by the user. This
# is a deterministic reading of the retained user text, not an LLM inference:
# a family is admitted only when the exact cited excerpt names it and no other
# listed family is also named.
_MODEL_FAMILY_TERMS = {
    "MOLECULE": ("分子", "molecule", "molecular"),
    "CRYSTAL": ("晶体", "crystal", "crystalline"),
    "SURFACE": ("表面", "surface"),
    "SLAB": ("slab", "薄片"),
    "ADSORPTION": ("吸附", "adsorption", "adsorbate"),
    "EXPLICIT_SOLVENT": ("溶剂盒", "solvent box", "solvated box"),
}


def _explicit_model_families(text: Any) -> set[str]:
    """Return only model families explicitly named by the source text."""
    if not isinstance(text, str) or not text.strip():
        return set()
    folded = text.casefold()
    return {
        family
        for family, terms in _MODEL_FAMILY_TERMS.items()
        if any(term.casefold() in folded for term in terms)
    }


class _TextIntakeBlocker(RuntimeError):
    def __init__(self, blocker: Mapping[str, Any]):
        self.blocker = deepcopy(dict(blocker))
        super().__init__(str(self.blocker.get("message") or self.blocker.get("code") or "blocked"))


class _InjectedSemanticProviderRegistry:
    """Compatibility adapter that still routes injected transports through explicit selection."""

    def __init__(self, transport):
        if not callable(transport):
            raise TypeError("semantic_transport must be callable")
        self._transport = transport

    def list_available_candidates(self):
        return ({
            "provider_id": "injected",
            "model_id": "injected-semantic-transport",
            "display_name": "Injected semantic transport",
            "capabilities": ["text", "json_schema"],
            "credential_profile_ref": "injected:semantic-transport",
        },)

    def create_transport(self, _candidate):
        return self._transport


def _canonical_sha256(value: Any) -> str:
    from .scientific_planning.bundle import canonical_sha256
    return canonical_sha256(value)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _write_atomic(path: Path, value: Any, *, immutable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _json_bytes(value)
    if immutable and path.exists():
        if path.read_bytes() != data:
            raise ValueError(f"immutable text-intake record already exists with different content: {path.name}")
        return
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(data)
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()


_MODEL_SELECTION_SCHEMA = "pipeline.semantic_model_selection"
_MODEL_SELECTION_VERSION = "1.0.0"
_MODEL_CANDIDATE_KEYS = {
    "candidate_id", "provider_id", "model_id", "display_name",
    "capabilities", "credential_profile_ref",
}


def _normalize_model_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    from .scientific_planning.semantic_model_selector import _normalize_registry_candidate

    if not isinstance(candidate, Mapping):
        raise TypeError("selected SemanticIntent model candidate must be a mapping")
    # READY selector responses include run-time presentation counters and the
    # required-capability echo. Persist only the strict, stable catalogue identity.
    allowed = _MODEL_CANDIDATE_KEYS | {
        "is_default", "use_count", "required_capabilities",
        "availability_status", "availability_reason",
    }
    if set(candidate) - allowed or not _MODEL_CANDIDATE_KEYS.issubset(candidate):
        raise ValueError("selected SemanticIntent model candidate has unknown or missing fields")
    stable = {key: candidate[key] for key in sorted(_MODEL_CANDIDATE_KEYS)}
    normalized = _normalize_registry_candidate(stable)
    if stable != normalized:
        raise ValueError("selected SemanticIntent model candidate identity is not canonical")
    return normalized


def _build_model_selection_record(
    *, project_id: str, project_run_id: str,
    semantic_intent: Mapping[str, Any], candidate: Mapping[str, Any],
) -> dict[str, Any]:
    normalized = _normalize_model_candidate(candidate)
    body = {
        "schema": _MODEL_SELECTION_SCHEMA,
        "schema_version": _MODEL_SELECTION_VERSION,
        "project_id": project_id,
        "project_run_id": project_run_id,
        "semantic_intent_id": semantic_intent.get("intent_id"),
        "semantic_intent_sha256": semantic_intent.get("intent_sha256"),
        "candidate": normalized,
    }
    if not isinstance(body["semantic_intent_id"], str) or not body["semantic_intent_id"]:
        raise ValueError("validated SemanticIntent has no intent_id for model-selection binding")
    if not isinstance(body["semantic_intent_sha256"], str) or not _SHA256_RE.fullmatch(body["semantic_intent_sha256"]):
        raise ValueError("validated SemanticIntent has no valid SHA-256 for model-selection binding")
    return {**body, "selection_sha256": _canonical_sha256(body)}


def _validate_model_selection_record(
    record: Mapping[str, Any], *, project_id: str, project_run_id: str,
    semantic_intent: Mapping[str, Any],
) -> dict[str, Any]:
    expected_keys = {
        "schema", "schema_version", "project_id", "project_run_id",
        "semantic_intent_id", "semantic_intent_sha256", "candidate", "selection_sha256",
    }
    if not isinstance(record, Mapping) or set(record) != expected_keys:
        raise ValueError("saved model-selection record has an invalid schema")
    body = {key: value for key, value in record.items() if key != "selection_sha256"}
    if (
        body.get("schema") != _MODEL_SELECTION_SCHEMA
        or body.get("schema_version") != _MODEL_SELECTION_VERSION
        or body.get("project_id") != project_id
        or body.get("project_run_id") != project_run_id
        or body.get("semantic_intent_id") != semantic_intent.get("intent_id")
        or body.get("semantic_intent_sha256") != semantic_intent.get("intent_sha256")
        or not isinstance(record.get("selection_sha256"), str)
        or record["selection_sha256"] != _canonical_sha256(body)
    ):
        raise ValueError("saved model-selection record does not bind the exact Project Run and SemanticIntent")
    candidate = _normalize_model_candidate(body.get("candidate"))
    return {
        "status": "REUSED",
        "candidate": candidate,
        "details": {
            "reused_saved_semantic_intent": True,
            "selection_sha256": record["selection_sha256"],
        },
    }


def _save_model_selection_record(
    run_root: Path, *, project_id: str, project_run_id: str,
    semantic_intent: Mapping[str, Any], candidate: Mapping[str, Any],
) -> dict[str, Any]:
    record = _build_model_selection_record(
        project_id=project_id, project_run_id=project_run_id,
        semantic_intent=semantic_intent, candidate=candidate,
    )
    selection_path = run_root / "text_intake" / "semantic_model_selection.json"
    if selection_path.is_symlink():
        raise ValueError("selected-model provenance sidecar must not be a symlink")
    _write_atomic(selection_path, record, immutable=True)
    return record


def load_callable_spec(spec: str | None):
    """Load an explicitly configured module:function integration, without importing vendors."""
    if spec is None or not str(spec).strip():
        return None
    module_name, separator, attribute = str(spec).partition(":")
    if not separator or not module_name.strip() or not attribute.strip():
        raise ValueError("integration must use module:function syntax")
    module = importlib.import_module(module_name.strip())
    callback = getattr(module, attribute.strip(), None)
    if not callable(callback):
        raise TypeError(f"configured integration {spec!r} is not callable")
    return callback


def build_user_request_manifest(
    text: str, *, project_id: str, submitted_by: str | None = None,
    submitted_at: str | None = None,
) -> tuple[dict[str, Any], bytes]:
    """Create a generic Manifest source record bound to exact UTF-8 user text bytes."""
    if not isinstance(project_id, str) or not project_id.strip():
        raise ValueError("project_id must be a non-empty string")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("user text must be a non-empty string")
    raw = text.encode("utf-8", errors="strict")
    digest = hashlib.sha256(raw).hexdigest()
    source_uri = f"user-input://sha256/{digest}"
    evidence_id = f"user-statement-{digest[:20]}"
    timestamp = submitted_at or _utc_now()
    provenance = {
        "schema_version": TEXT_INTAKE_SCHEMA_VERSION,
        "project_id": project_id,
        "project_run_id": None,
        "scope": {"kind": "PROJECT", "project_id": project_id},
        "submitted_at": timestamp,
        "submitted_by": submitted_by,
        "encoding": "utf-8",
        "byte_length": len(raw),
        "content_sha256": digest,
        "source_uri": source_uri,
        "source_relative_path": f"source/{_USER_TEXT_FILE}",
    }
    manifest = {
        "schema_version": "1.0.0",
        "compilation_status": "READY_FOR_REVIEW",
        "project": {
            "project_id": project_id,
            "source_format": "plain_text",
            "intake_mode": "natural_language",
        },
        "source_document": {
            "file_name": _USER_TEXT_FILE,
            "size_bytes": len(raw),
            "sha256": digest,
            "source_type": "user_statement",
            "source_uri": source_uri,
            "compiler": "semantic_intent_frontend",
        },
        "user_request_provenance": provenance,
        "evidence": [{
            "evidence_id": evidence_id,
            "source_type": "user_statement",
            "source_sha256": digest,
            "source_uri": source_uri,
            "source": {"record": "user-request-text"},
            "block_kind": "user_statement",
        }],
        "diagnostics": [],
    }
    return manifest, raw


def validate_user_request_provenance(
    manifest: Mapping[str, Any], *, project_id: str, project_run_id: str,
    raw_text: bytes,
) -> None:
    """Fail closed unless Manifest, Run identity and exact retained bytes all agree."""
    if not isinstance(manifest, Mapping):
        raise ValueError("Manifest is not an object")
    provenance = manifest.get("user_request_provenance")
    source = manifest.get("source_document")
    project = manifest.get("project")
    if not isinstance(provenance, Mapping) or not isinstance(source, Mapping) or not isinstance(project, Mapping):
        raise ValueError("user-request provenance, source record or Project identity is missing")
    if provenance.get("schema_version") != TEXT_INTAKE_SCHEMA_VERSION:
        raise ValueError("unsupported user-request provenance schema")
    if str(project.get("project_id") or "") != project_id or str(provenance.get("project_id") or "") != project_id:
        raise ValueError("user-request provenance belongs to a different Project")
    if str(provenance.get("project_run_id") or "") != project_run_id:
        raise ValueError("user-request provenance belongs to a different Project Run")
    if str(provenance.get("scope", {}).get("kind") if isinstance(provenance.get("scope"), Mapping) else "") != "PROJECT":
        raise ValueError("user-request provenance scope is not Project-scoped")
    if source.get("source_type") != "user_statement" or provenance.get("encoding") != "utf-8":
        raise ValueError("retained primary source is not a UTF-8 user statement")
    actual = hashlib.sha256(raw_text).hexdigest()
    expected = str(provenance.get("content_sha256") or "").lower()
    if (
        not _SHA256_RE.fullmatch(expected)
        or expected != actual
        or str(source.get("sha256") or "").lower() != actual
        or provenance.get("byte_length") != len(raw_text)
        or int(source.get("size_bytes", -1)) != len(raw_text)
        or str(provenance.get("source_uri") or "") != f"user-input://sha256/{actual}"
        or str(source.get("source_uri") or "") != f"user-input://sha256/{actual}"
    ):
        raise ValueError("retained user text bytes do not match their recorded digest/length/URI")


def attach_semantic_intent_to_planning_input(
    planning_input: Mapping[str, Any], semantic_intent: Mapping[str, Any],
) -> dict[str, Any]:
    """Retain the complete typed intent and project only exact quote-backed facts."""
    if not isinstance(planning_input, Mapping) or not isinstance(semantic_intent, Mapping):
        raise TypeError("planning_input and semantic_intent must be mappings")
    from .scientific_planning.semantic_intent_frontend import validate_semantic_intent
    validate_semantic_intent(semantic_intent)
    result = deepcopy(dict(planning_input))
    refs = result.get("evidence_refs")
    if not isinstance(refs, list):
        raise ValueError("planning input has no EvidenceRef list")
    refs_by_id = {
        str(item.get("evidence_id")): dict(item)
        for item in refs if isinstance(item, Mapping) and item.get("evidence_id")
    }
    if len(refs_by_id) != len(refs):
        raise ValueError("planning input contains duplicate or malformed EvidenceRef IDs")
    for ref in semantic_intent.get("source_evidence_refs", []):
        evidence_id = str(ref.get("evidence_id") or "")
        if evidence_id not in refs_by_id or _canonical_sha256(refs_by_id[evidence_id]) != _canonical_sha256(ref):
            raise ValueError("SemanticIntent EvidenceRef is not bound unchanged to this Project Run Manifest")
    records = result.setdefault("model_requirements", [])
    if not isinstance(records, list):
        raise ValueError("planning_input.model_requirements must be an array")
    provenance = {
        "semantic_intent_id": semantic_intent.get("intent_id"),
        "semantic_intent_sha256": semantic_intent.get("intent_sha256"),
    }
    for index, fact in enumerate(semantic_intent.get("parameter_projection", {}).get("source_facts", [])):
        if not isinstance(fact, Mapping):
            raise ValueError(f"SemanticIntent parameter_source_facts[{index}] is malformed")
        ids = fact.get("evidence_ids")
        if not isinstance(ids, list) or not ids or any(str(item) not in refs_by_id for item in ids):
            raise ValueError(f"SemanticIntent parameter_source_facts[{index}] has unbound EvidenceRefs")
        if "value" not in fact:
            raise ValueError(f"SemanticIntent parameter_source_facts[{index}] has no source value")
        field_path = fact.get("field_path")
        if not isinstance(field_path, str) or not field_path.strip():
            raise ValueError(f"SemanticIntent parameter_source_facts[{index}] has no field path")
        quoted_sources = [
            row for row in semantic_intent.get("source_facts", [])
            if isinstance(row, Mapping)
            and row.get("field_path") == field_path
            and set(row.get("evidence_ids") or []).intersection(str(item) for item in ids)
        ]
        evidence_quotes = list(dict.fromkeys(
            str(row.get("evidence_quote")) for row in quoted_sources
            if isinstance(row.get("evidence_quote"), str) and row.get("evidence_quote")
        ))
        records.append({
            "record_kind": "semantic_intent_source_fact",
            "field_path": field_path,
            "value": deepcopy(fact["value"]),
            "claim_status": "SOURCE_CONFIRMED",
            "evidence_ids": list(ids),
            "evidence_quote": evidence_quotes[0] if len(evidence_quotes) == 1 else None,
            "evidence_quotes": evidence_quotes,
            "source_evidence_refs": [deepcopy(refs_by_id[str(item)]) for item in ids],
            "semantic_intent_provenance": deepcopy(provenance),
        })
    # A user statement that names exactly one model family in the exact cited
    # text is a source-backed model classification, not an LLM inference. Project
    # it into the Planner's model_type/scientific_role slots with the same
    # EvidenceRefs and quote so fuzzy text requests can reach the normal recipe
    # path without guessing a family or inventing a role.
    intent_facts = [
        row for row in semantic_intent.get("parameter_projection", {}).get("source_facts", [])
        if isinstance(row, Mapping) and row.get("field_path") == "structure.intent"
    ]
    existing_confirmed = {
        str(row.get("field_path") or "")
        for row in records
        if str(row.get("claim_status") or "").upper() in {"SOURCE_CONFIRMED", "CONFIRMED", "USER_CONFIRMED"}
    }
    if len(intent_facts) == 1:
        intent_value = intent_facts[0].get("value")
        families = _explicit_model_families(intent_value)
        family = next(iter(families)) if len(families) == 1 else None
        ids = [str(item) for item in (intent_facts[0].get("evidence_ids") or [])]
        quote_row = next(
            (row for row in semantic_intent.get("source_facts", [])
             if isinstance(row, Mapping)
             and row.get("field_path") == "structure.intent"
             and set(row.get("evidence_ids") or []).intersection(ids)),
            None,
        )
        quote = quote_row.get("evidence_quote") if isinstance(quote_row, Mapping) else None
        if family and ids and isinstance(quote, str) and quote:
            for field_path, value in (
                ("model_recipe.model_type", family),
                ("model_recipe.target_definition.scientific_role", intent_value),
            ):
                if field_path in existing_confirmed:
                    continue
                records.append({
                    "record_kind": "semantic_intent_source_fact",
                    "field_path": field_path,
                    "value": deepcopy(value),
                    "claim_status": "SOURCE_CONFIRMED",
                    "evidence_ids": list(ids),
                    "evidence_quote": quote,
                    "evidence_quotes": [quote],
                    "source_evidence_refs": [deepcopy(refs_by_id[item]) for item in ids],
                    "semantic_intent_provenance": deepcopy(provenance),
                })
    unresolved = result.setdefault("unresolved_or_unmapped", [])
    if not isinstance(unresolved, list):
        raise ValueError("planning_input.unresolved_or_unmapped must be an array")
    for item in semantic_intent.get("interpretations", []):
        unresolved.append({
            "source_manifest_path": "semantic_intent.interpretations",
            "raw_value": {
                "field": item.get("field_path"),
                "value": deepcopy(item.get("candidate_value")),
                "status": item.get("status", "CANDIDATE"),
                "evidence_ids": deepcopy(item.get("evidence_ids") or []),
            },
            "reason": "LLM interpretation is a candidate, not a source fact or approval.",
            "evidence_ids": deepcopy(item.get("evidence_ids") or []),
        })
    for key in ("declared_unknowns", "unresolved_slots"):
        for item in semantic_intent.get(key, []):
            unresolved.append({
                "source_manifest_path": f"semantic_intent.{key}",
                "raw_value": deepcopy(dict(item)),
                "reason": "SemanticIntent uncertainty is retained without selecting or inventing a value.",
                "evidence_ids": deepcopy(item.get("evidence_ids") or []),
            })
    result["semantic_intent"] = deepcopy(dict(semantic_intent))
    result["semantic_intent_provenance"] = deepcopy(provenance)
    return result


def _load_default_profile_resolver():
    try:
        from .project_profile_resolution import resolve_project_profile_for_run
        return resolve_project_profile_for_run
    except (ImportError, AttributeError):
        return None


def _call_with_supported_kwargs(callback: Callable[..., Any], values: Mapping[str, Any]) -> Any:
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
        raise TypeError(f"injected adapter requires unsupported arguments: {', '.join(required)}")
    return callback(**accepted)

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
        or "BUILDER" in code
        or "OPERATION" in code
        or "BUILDER" in capability_identity
        or "BUILDER" in field_path.upper()
        or "OPERATION" in capability_identity
    )


def _default_text_workflow_plan_adapter(
    *, project_id: str, project_run_id: str, target_id: str | None,
    planner_result: Mapping[str, Any], request_mode: str = "NEXT_STEP",
    **_kwargs,
) -> dict[str, Any]:
    """Build the conservative default NEXT_STEP graph from the active Planner gaps.

    The default graph has two ordered stages: source-backed ModelRecipe definition,
    then explicitly declared Builder parameters. It does not invent later calculation
    or analysis stages. FULL_WORKFLOW requires a caller-owned complete workflow DAG.
    """
    from .scientific_planning.next_step_policy import (
        CapabilityReadiness, ExecutionBlocker, BlockerKind,
        RunStageState, WorkflowPlan, WorkflowStep,
    )

    if str(request_mode or "NEXT_STEP").upper() != "NEXT_STEP":
        raise ValueError("FULL_WORKFLOW requires an explicit complete WorkflowPlan adapter")

    missing_codes = {
        "MODEL_CONSTRUCTION_INPUT_MISSING", "SCIENTIFIC_INFORMATION_MISSING",
        "REQUIRED_FIELD_MISSING", "PLANNING_FIELD_MISSING",
    }
    definition_paths: list[str] = []
    builder_paths: list[str] = []
    capability_rows: list[Mapping[str, Any]] = []
    unmapped_rows: list[Mapping[str, Any]] = []
    gaps = planner_result.get("evidence_gaps") or []
    for row in gaps:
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

    builder_implementation_gaps = [row for row in implementation_gaps if _is_builder_stage_gap(row)]
    builder_rejected_capabilities = [row for row in rejected_capabilities if _is_builder_stage_gap(row)]
    builder_available = not bool(
        builder_implementation_gaps or builder_rejected_capabilities or capability_rows
    )
    blockers = []
    if capability_rows:
        blockers.append(ExecutionBlocker(
            "BUILDER_CAPABILITY_UNRESOLVED",
            BlockerKind.SOFTWARE_CAPABILITY,
            "The ModelRecipe requires a Builder capability identity that is not resolved by the configured registry; it is not a user-supplied scientific parameter.",
            tuple(str(row.get("field_path") or row.get("path") or "model_recipe.plugin_id") for row in capability_rows),
        ))
    if unmapped_rows:
        blockers.append(ExecutionBlocker(
            "PLANNER_GAP_STAGE_UNMAPPED",
            BlockerKind.TECHNICAL_PROVENANCE,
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
    completed = ()
    if not definition_paths:
        completed = ("model-recipe-definition",)
    if not definition_paths and not builder_paths and builder_available:
        completed = ("model-recipe-definition", "builder-parameter-readiness")
    state = RunStageState(
        project_id=project_id,
        project_run_id=project_run_id,
        target_id=target_id,
        completed_step_ids=completed,
        global_blockers=tuple(blockers),
    )
    return {"workflow_plan": WorkflowPlan(steps, goal_step_ids=("builder-parameter-readiness",)),
            "run_stage_state": state}


def _evaluate_typed_next_step_policy(
    adapter: Callable[..., Any], *, planner_result: Mapping[str, Any],
    planning_input: Mapping[str, Any], profile: Mapping[str, Any] | None,
    project_id: str, project_run_id: str, target_id: str | None,
    request_mode: str, profile_sha256: str | None = None,
) -> dict[str, Any]:
    """Bridge a Project-owned workflow-plan adapter to the shared #284 policy API."""
    from .scientific_planning.next_step_policy import (
        DecisionStatus, NextStepExecutionPolicy, RequestMode, RunStageState,
        WorkflowPlan, scope_planner_result_for_information_gap_loop,
    )
    context = _call_with_supported_kwargs(adapter, {
        "project_id": project_id, "project_run_id": project_run_id, "target_id": target_id,
        "planning_input": deepcopy(dict(planning_input)),
        "planner_result": deepcopy(dict(planner_result)),
        "profile": deepcopy(dict(profile)) if isinstance(profile, Mapping) else None,
        "request_mode": request_mode,
    })
    if not isinstance(context, Mapping):
        raise TypeError("workflow-plan adapter must return a mapping")
    workflow_plan = context.get("workflow_plan")
    run_stage_state = context.get("run_stage_state")
    if not isinstance(workflow_plan, WorkflowPlan):
        raise TypeError("workflow-plan adapter must return the #284 WorkflowPlan instance")
    if not isinstance(run_stage_state, RunStageState):
        raise TypeError("workflow-plan adapter must return the #284 RunStageState instance")
    if run_stage_state.project_id != project_id or run_stage_state.project_run_id != project_run_id:
        raise ValueError("workflow-plan adapter returned a RunStageState for another Project or Run")
    if target_id is not None and run_stage_state.target_id != target_id:
        raise ValueError("workflow-plan adapter returned a RunStageState for another target")
    mode = RequestMode(str(request_mode or "NEXT_STEP").upper())
    decision = NextStepExecutionPolicy().evaluate(workflow_plan, run_stage_state, mode)
    scoped = scope_planner_result_for_information_gap_loop(
        planner_result, decision, planning_input=planning_input, profile=profile,
    )
    status = decision.status.value
    blockers = [{
        "code": item.code, "kind": item.kind.value, "message": item.message,
        "step_id": getattr(item, "step_id", None), "field_paths": list(item.field_paths),
        "source_refs": list(item.source_refs),
    } for item in decision.blockers]
    active_status_rank = {
        "READY_TO_EXECUTE_NEXT_STEP": 0,
        "WAITING_FOR_NEXT_STEP_INPUT": 1,
        "FULL_WORKFLOW_INPUTS_REQUIRED": 1,
        "BLOCKED_TECHNICAL": 2,
        "BLOCKED_CAPABILITY": 3,
    }

    def add_planner_blocker(code, kind, message, rows, *, status_value):
        nonlocal status
        field_paths = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            value = row.get("field_path") or row.get("path") or row.get("decision_key") or row.get("subject")
            if isinstance(value, str) and value and value not in field_paths:
                field_paths.append(value)
        blockers.append({
            "code": code, "kind": kind, "message": message,
            "step_id": decision.next_step_id, "field_paths": field_paths,
            "source_refs": [],
        })
        if active_status_rank.get(status_value, 0) > active_status_rank.get(status, 0):
            status = status_value

    owner_requirements = planner_result.get("owner_decision_requirements") or []
    decision_proposals = planner_result.get("decision_proposals") or []
    if owner_requirements or decision_proposals:
        add_planner_blocker(
            "PLANNER_OWNER_DECISION_REQUIRED", "OWNER_AUTHORIZATION",
            "The ModelRecipe Planner has a formal Owner decision or unresolved decision proposal. It cannot be converted into an ordinary user clarification.",
            list(owner_requirements) + list(decision_proposals),
            status_value=DecisionStatus.BLOCKED_TECHNICAL.value,
        )

    implementation_gaps = planner_result.get("implementation_gaps") or []
    evidence_rows = planner_result.get("evidence_gaps") or []
    rejected_capabilities = planner_result.get("rejected_capabilities") or []
    deferred_step_ids = {
        str(item.step_id) for item in decision.deferred_blockers if getattr(item, "step_id", None)
    }
    current_implementation_gaps = []
    deferred_implementation_gaps = []
    for row in implementation_gaps:
        row_step_id = str(row.get("step_id") or "") if isinstance(row, Mapping) else ""
        if row_step_id and row_step_id in deferred_step_ids:
            deferred_implementation_gaps.append(row)
        elif (
            decision.next_step_id == "model-recipe-definition"
            and _is_builder_stage_gap(row)
        ):
            deferred_implementation_gaps.append(row)
        else:
            current_implementation_gaps.append(row)
    if current_implementation_gaps:
        add_planner_blocker(
            "PLANNER_IMPLEMENTATION_GAP", "SOFTWARE_CAPABILITY",
            "The current Planner stage has a software/capability gap. It is not a scientific information question.",
            current_implementation_gaps,
            status_value=DecisionStatus.BLOCKED_CAPABILITY.value,
        )

    current_rejected_capabilities = []
    deferred_rejected_capabilities = []
    for row in rejected_capabilities:
        row_step_id = str(row.get("step_id") or "") if isinstance(row, Mapping) else ""
        if row_step_id and row_step_id in deferred_step_ids:
            deferred_rejected_capabilities.append(row)
        elif (
            decision.next_step_id == "model-recipe-definition"
            and _is_builder_stage_gap(row)
        ):
            deferred_rejected_capabilities.append(row)
        else:
            current_rejected_capabilities.append(row)
    if current_rejected_capabilities:
        add_planner_blocker(
            "PLANNER_REJECTED_CAPABILITY", "SOFTWARE_CAPABILITY",
            "The current Planner stage rejected a required software capability. It cannot be converted into a user science question.",
            current_rejected_capabilities,
            status_value=DecisionStatus.BLOCKED_CAPABILITY.value,
        )

    planner_status = str(planner_result.get("status") or "").upper()
    # BLOCKED is also the Planner's normal status when typed evidence gaps
    # identify missing inputs. Only unclassified terminal/non-ready states
    # become global blockers here; recognized gaps are validated below.
    if planner_status in {"FAILED", "INVALID"}:
        add_planner_blocker(
            "PLANNER_STATUS_NOT_READY", "TECHNICAL_PROVENANCE",
            f"The ModelRecipe Planner returned {planner_status}; this is not an actionable input request.",
            [],
            status_value=DecisionStatus.BLOCKED_TECHNICAL.value,
        )
    elif planner_status == "DECISION_REQUIRED" and not (
        owner_requirements or decision_proposals
    ):
        add_planner_blocker(
            "PLANNER_STATUS_NOT_READY", "TECHNICAL_PROVENANCE",
            "The ModelRecipe Planner returned DECISION_REQUIRED without a typed Owner decision or proposal.",
            [],
            status_value=DecisionStatus.BLOCKED_TECHNICAL.value,
        )
    elif planner_status in {"TOOL_UNAVAILABLE", "IMPLEMENTATION_GAP", "CAPABILITY_UNAVAILABLE"} and not (
        current_implementation_gaps or current_rejected_capabilities
        or deferred_implementation_gaps or deferred_rejected_capabilities
        or evidence_rows
    ):
        add_planner_blocker(
            "PLANNER_CAPABILITY_STATUS_UNCLASSIFIED", "SOFTWARE_CAPABILITY",
            f"The ModelRecipe Planner returned {planner_status} without a typed current/deferred capability or input record.",
            [],
            status_value=DecisionStatus.BLOCKED_CAPABILITY.value,
        )
    elif planner_status == "PLANNABLE_WITH_UNRESOLVED_CANDIDATES":
        add_planner_blocker(
            "PLANNER_CANDIDATE_SELECTION_REQUIRED", "OWNER_AUTHORIZATION",
            "The Planner has unresolved candidate selection. It must remain an explicit decision gate, not an ordinary science clarification.",
            [],
            status_value=DecisionStatus.BLOCKED_TECHNICAL.value,
        )
    elif planner_status == "BLOCKED" and not (
        evidence_rows or owner_requirements or decision_proposals
        or current_implementation_gaps or current_rejected_capabilities
        or deferred_implementation_gaps or deferred_rejected_capabilities
    ):
        add_planner_blocker(
            "PLANNER_STATUS_NOT_READY", "TECHNICAL_PROVENANCE",
            "The ModelRecipe Planner returned BLOCKED without a typed evidence gap, Owner decision or capability record.",
            [],
            status_value=DecisionStatus.BLOCKED_TECHNICAL.value,
        )

    current_paths = set(decision.missing_external_field_paths)
    deferred_paths = set(decision.deferred_field_paths)
    unmatched_current_rows = []
    for row in evidence_rows:
        if not isinstance(row, Mapping):
            unmatched_current_rows.append(row)
            continue
        field_path = row.get("field_path") or row.get("path")
        code = str(row.get("code") or "").upper()
        if code in {"MODEL_CONSTRUCTION_INPUT_MISSING", "SCIENTIFIC_INFORMATION_MISSING",
                    "REQUIRED_FIELD_MISSING", "PLANNING_FIELD_MISSING"}:
            if field_path in current_paths or field_path in deferred_paths:
                continue
        unmatched_current_rows.append(row)
    if unmatched_current_rows:
        add_planner_blocker(
            "PLANNER_EVIDENCE_GAP_NOT_SCOPED", "TECHNICAL_PROVENANCE",
            "One or more Planner evidence gaps are not identified as current-step missing inputs or explicitly deferred by the #284 workflow. They are retained as blockers rather than turned into questions.",
            unmatched_current_rows,
            status_value=DecisionStatus.BLOCKED_TECHNICAL.value,
        )

    scoped_planner_result = None
    scoped_planning_input = None
    scoped_profile = None
    if decision.status in {
        DecisionStatus.WAITING_FOR_NEXT_STEP_INPUT,
        DecisionStatus.FULL_WORKFLOW_INPUTS_REQUIRED,
    }:
        if not scoped.should_evaluate or not isinstance(scoped.planner_result, Mapping):
            add_planner_blocker(
                "NEXT_STEP_POLICY_NO_MATCHING_PLANNER_GAPS", "TECHNICAL_PROVENANCE",
                "The policy identified required fields but no exact source-neutral Planner gaps matched them.",
                [{"field_path": path} for path in decision.missing_external_field_paths],
                status_value=DecisionStatus.BLOCKED_TECHNICAL.value,
            )
        elif status == decision.status.value:
            scoped_planner_result = deepcopy(dict(scoped.planner_result))
            scoped_planning_input = scoped.planning_input
            scoped_profile = deepcopy(dict(scoped.profile)) if isinstance(scoped.profile, Mapping) else {}
    if status in {DecisionStatus.BLOCKED_CAPABILITY.value, DecisionStatus.BLOCKED_TECHNICAL.value}:
        scoped_planner_result = None
        scoped_planning_input = None
        scoped_profile = None
    return {
        "status": status, "request_mode": mode.value,
        "required_field_paths": list(decision.required_field_paths),
        "missing_external_field_paths": list(decision.missing_external_field_paths),
        "generated_by_pipeline_field_paths": list(decision.generated_by_pipeline_field_paths),
        "deferred_field_paths": list(decision.deferred_field_paths),
        "blockers": blockers,
        "deferred_blockers": [{
            "code": item.code, "kind": item.kind.value, "message": item.message,
            "step_id": getattr(item, "step_id", None), "field_paths": list(item.field_paths),
            "source_refs": list(item.source_refs),
        } for item in decision.deferred_blockers],
        "deferred_planner_evidence_gaps": [
            deepcopy(dict(row)) for row in evidence_rows
            if isinstance(row, Mapping)
            and (row.get("field_path") or row.get("path")) in deferred_paths
        ],
        "deferred_planner_implementation_gaps": deepcopy(list(deferred_implementation_gaps)),
        "deferred_planner_rejected_capabilities": deepcopy(list(deferred_rejected_capabilities)),
        "policy_decision": decision.to_dict(),
        "scoped_planner_result": scoped_planner_result,
        "target_id": run_stage_state.target_id,
        "scoped_planning_input": scoped_planning_input,
        "scoped_profile": scoped_profile,
        "original_profile_sha256": profile_sha256,
        "scope_reason": scoped.reason,
    }



def _resolve_project_profile(
    pipeline, run_id: str, project_id: str, run_root: Path, *,
    explicit_profile_path=None, resolver=None, context_store=None,
    project_profile_adapter=None, project_root: str | Path | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    callback = resolver or _load_default_profile_resolver()
    if callback is None:
        return ({"status": "UNAVAILABLE", "profile": None, "profile_ref": None}, [{
            "code": "PROJECT_PROFILE_RESOLVER_UNAVAILABLE",
            "message": "The #278 Project Profile resolver is not installed or injected; no template/default profile was selected.",
        }])
    try:
        result = _call_with_supported_kwargs(callback, {
            "project_id": project_id,
            "project_run_id": run_id,
            "project_root": str(Path(project_root).expanduser().resolve()) if project_root is not None else str(pipeline.output_root),
            "run_root": str(run_root),
            "explicit_profile_path": str(explicit_profile_path) if explicit_profile_path else None,
            "supplied_profile": None,
            "context_store": context_store,
            "required_fields": (),
            "project_profile_adapter": project_profile_adapter,
        })
    except Exception as exc:
        return ({"status": "FAILED", "profile": None, "profile_ref": None}, [{
            "code": "PROJECT_PROFILE_RESOLUTION_FAILED",
            "message": f"{type(exc).__name__}: the injected Project Profile resolver failed.",
        }])
    if not isinstance(result, Mapping):
        return ({"status": "INVALID", "profile": None, "profile_ref": None}, [{
            "code": "PROJECT_PROFILE_RESOLVER_INVALID_OUTPUT",
            "message": "Project Profile resolver did not return a mapping.",
        }])
    resolved = deepcopy(dict(result))
    status = str(resolved.get("status") or "INVALID").upper()
    resolved["status"] = status
    if status == "FOUND":
        profile = resolved.get("profile")
        profile_ref = resolved.get("profile_ref")
        if not isinstance(profile, Mapping) or not isinstance(profile_ref, Mapping):
            return ({"status": "INVALID", "profile": None, "profile_ref": None}, [{
                "code": "PROJECT_PROFILE_INVALID",
                "message": "FOUND Project Profile result must contain both a profile mapping and its verified profile_ref.",
            }])
        digest_candidates = [
            profile_ref.get(key) for key in ("canonical_sha256",)
        ]
        expected_profile_digest = _canonical_sha256(dict(profile))
        if not any(
            isinstance(item, str)
            and _SHA256_RE.fullmatch(item.lower())
            and item.lower() == expected_profile_digest
            for item in digest_candidates
        ):
            return ({"status": "INVALID", "profile": None, "profile_ref": None}, [{
                "code": "PROJECT_PROFILE_INVALID",
                "message": "FOUND Project Profile reference canonical digest does not match the resolved Profile content.",
            }])
        for scope_key, expected in (("project_id", project_id), ("project_run_id", run_id)):
            actual = profile_ref.get(scope_key)
            if not isinstance(actual, str) or actual != expected:
                return ({"status": "INVALID", "profile": None, "profile_ref": None}, [{
                    "code": "PROJECT_PROFILE_INVALID",
                    "message": f"FOUND Project Profile reference must bind the exact {scope_key}.",
                }])
        resolved["profile"] = dict(profile)
        resolved["profile_ref"] = dict(profile_ref)
        resolved["clarification_request"] = deepcopy(resolved.get("clarification_request"))
        _write_atomic(run_root / "text_intake" / "resolved_project_profile.json", {
            "profile": dict(profile), "profile_ref": dict(profile_ref),
            "clarification_request": deepcopy(resolved.get("clarification_request")),
        }, immutable=True)
        return resolved, []
    code = {
        "MISSING": "PROJECT_PROFILE_MISSING",
        "CONFLICT": "PROJECT_PROFILE_CONFLICT",
        "INVALID": "PROJECT_PROFILE_INVALID",
        "STALE": "PROJECT_PROFILE_STALE",
        "UNAVAILABLE": "PROJECT_PROFILE_RESOLVER_UNAVAILABLE",
    }.get(status, "PROJECT_PROFILE_RESOLUTION_BLOCKED")
    return resolved, [{
        "code": code,
        "message": "Project Profile was not resolved; no profile value was inferred or borrowed.",
        "missing_required_fields": deepcopy(resolved.get("missing_required_fields") or []),
        "diagnostics": deepcopy(resolved.get("diagnostics") or []),
        "blockers": deepcopy(resolved.get("blockers") or []),
        "clarification_request": deepcopy(resolved.get("clarification_request")),
    }]



def _sqlite_connection(value: Any):
    connection = getattr(value, "connection", None)
    return connection if connection is not None else getattr(value, "_db", None)


def _resolve_information_gap_components(pipeline, *, information_gap_loop=None, context_store=None):
    """Bind #267 and #261 to this Run's existing WorkflowStore connection only."""
    workflow_store = getattr(getattr(pipeline, "lifecycle", None), "store", None)
    workflow_db = getattr(workflow_store, "_db", None)
    if workflow_store is None or workflow_db is None:
        return information_gap_loop, context_store, [{
            "code": "INFORMATION_GAP_WORKFLOW_STORE_UNAVAILABLE",
            "message": "ProjectLifecycle does not expose its existing WorkflowStore connection.",
        }]
    resolved_context_store = context_store
    if resolved_context_store is None and information_gap_loop is not None:
        resolved_context_store = getattr(information_gap_loop, "context_store", None)
    if resolved_context_store is None:
        try:
            from .scientific_context import ScientificContextStore
            resolved_context_store = ScientificContextStore(workflow_store)
        except (ImportError, AttributeError):
            resolved_context_store = None
        except Exception as exc:
            return information_gap_loop, None, [{
                "code": "SCIENTIFIC_CONTEXT_STORE_UNAVAILABLE",
                "message": f"{type(exc).__name__}: the shared Context Store could not bind to the existing WorkflowStore.",
            }]
    if resolved_context_store is not None:
        context_db = _sqlite_connection(resolved_context_store)
        if context_db is not workflow_db:
            return information_gap_loop, None, [{
                "code": "SCIENTIFIC_CONTEXT_STORE_DATABASE_MISMATCH",
                "message": "Scientific Context Store is not bound to this Project's existing WorkflowStore database.",
            }]
    resolved_loop = information_gap_loop
    if resolved_loop is None:
        try:
            from .scientific_planning.information_gap_loop import InformationGapLoop
            resolved_loop = InformationGapLoop(workflow_store, context_store=resolved_context_store)
        except (ImportError, AttributeError):
            resolved_loop = None
        except Exception as exc:
            return None, resolved_context_store, [{
                "code": "INFORMATION_GAP_LOOP_UNAVAILABLE",
                "message": f"{type(exc).__name__}: the #257 clarification loop could not bind to the existing WorkflowStore.",
            }]
    if resolved_loop is None:
        return None, resolved_context_store, [{
            "code": "INFORMATION_GAP_LOOP_UNAVAILABLE",
            "message": "The #257 InformationGapLoop implementation is not available on this branch; no parallel question store was created.",
        }]
    loop_db = _sqlite_connection(resolved_loop)
    if loop_db is not workflow_db:
        return None, resolved_context_store, [{
            "code": "INFORMATION_GAP_LOOP_DATABASE_MISMATCH",
            "message": "InformationGapLoop is not bound to this Project's existing WorkflowStore database.",
        }]
    if resolved_context_store is None:
        return resolved_loop, None, [{
            "code": "SCIENTIFIC_CONTEXT_STORE_UNAVAILABLE",
            "message": "The #261 shared ScientificContextStore is not available; actionable USER_ANSWER questions must remain blocked.",
        }]
    if getattr(resolved_loop, "context_store", resolved_context_store) is not resolved_context_store:
        return None, resolved_context_store, [{
            "code": "INFORMATION_GAP_CONTEXT_STORE_MISMATCH",
            "message": "InformationGapLoop is not using the same injected Scientific Context Store instance.",
        }]
    if not callable(getattr(resolved_loop, "evaluate", None)) or not callable(getattr(resolved_loop, "build_replan_request", None)):
        return None, resolved_context_store, [{
            "code": "INFORMATION_GAP_LOOP_INVALID",
            "message": "InformationGapLoop must expose both evaluate() and build_replan_request() public contracts.",
        }]
    return resolved_loop, resolved_context_store, []


def _profile_digest(profile_result: Mapping[str, Any]) -> str | None:
    profile_ref = profile_result.get("profile_ref")
    if not isinstance(profile_ref, Mapping):
        return None
    profile = profile_result.get("profile")
    if not isinstance(profile, Mapping):
        return None
    expected = _canonical_sha256(dict(profile))
    for key in ("canonical_sha256",):
        value = profile_ref.get(key)
        if (
            isinstance(value, str)
            and _SHA256_RE.fullmatch(value.lower())
            and value.lower() == expected
        ):
            return value.lower()
    return None


def _evaluate_information_gap_loop(
    loop, *, project_id, run_id, planning_input, planner_result, profile_result,
    target_id=None, profile_sha256_override=None,
):
    """Use #257 to classify/reconcile current Planner gaps without copying answers."""
    if str(profile_result.get("status") or "").upper() != "FOUND":
        return None, []
    profile = profile_result.get("profile")
    profile_sha = profile_sha256_override or _profile_digest(profile_result)
    if not isinstance(profile, Mapping) or not isinstance(profile_sha, str) or not _SHA256_RE.fullmatch(profile_sha):
        return None, [{
            "code": "PROJECT_PROFILE_INVALID",
            "message": "Information-gap evaluation requires the resolver's verified Profile and canonical profile_ref digest.",
        }]
    try:
        evaluated = loop.evaluate(
            project_id=project_id, project_run_id=run_id,
            # Preserve the #284 digest-preserving Planning Input view: its overridden
            # .get() limits candidate rows before #267 can derive or persist questions.
            planning_input=planning_input,
            planner_result=deepcopy(dict(planner_result)),
            profile=deepcopy(dict(profile)), profile_sha256=profile_sha,
            target_id=target_id, bound_artifacts=(), allow_run_scoped_sources=False,
        )
    except Exception as exc:
        return None, [{
            "code": "INFORMATION_GAP_EVALUATION_FAILED",
            "message": f"{type(exc).__name__}: the #257 same-Run blocker/clarification evaluation failed closed.",
        }]
    required = ("session_id", "pending_questions", "answered_questions", "blocking_software_gaps", "replan_status")
    if not isinstance(evaluated, Mapping) or any(key not in evaluated for key in required):
        return None, [{
            "code": "INFORMATION_GAP_LOOP_INVALID",
            "message": "InformationGapLoop.evaluate() did not return its complete versioned result mapping.",
        }]
    return deepcopy(dict(evaluated)), []


def _information_gap_attempt_summary(result):
    if not isinstance(result, Mapping):
        return None
    pending, answered = result.get("pending_questions"), result.get("answered_questions")
    return {
        "schema_version": result.get("schema_version"),
        "status": result.get("status"),
        "replan_status": result.get("replan_status"),
        "session_id": result.get("session_id"),
        "pending_question_count": len(pending) if isinstance(pending, list) else 0,
        "pending_question_refs": [
            {"question_id": row.get("question_id"), "field_path": row.get("field_path")}
            for row in pending if isinstance(row, Mapping)
        ] if isinstance(pending, list) else [],
        "answered_question_count": len(answered) if isinstance(answered, list) else 0,
        "blocking_software_gap_count": len(result.get("blocking_software_gaps") or []),
        "blocking_technical_failure_count": len(result.get("blocking_technical_failures") or []),
        "stale_answer_record_count": len(result.get("stale_answer_records") or []),
    }



def _build_information_gap_replan_request(
    loop, *, run_root: Path, planning_input: Mapping[str, Any],
    profile_result: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Validate a prior clarification session before exposing its USER_ANSWER records."""
    latest_path = run_root / "text_intake" / "latest_result.json"
    if not latest_path.is_file():
        return None, []
    try:
        previous = json.loads(latest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, [{
            "code": "INFORMATION_GAP_PREVIOUS_ATTEMPT_INVALID",
            "message": f"{type(exc).__name__}: previous text-intake attempt cannot be read safely.",
        }]
    if not isinstance(previous, Mapping):
        return None, [{
            "code": "INFORMATION_GAP_PREVIOUS_ATTEMPT_INVALID",
            "message": "Previous text-intake attempt is not a mapping.",
        }]
    previous_gap = previous.get("information_gap_loop")
    session_id = previous_gap.get("session_id") if isinstance(previous_gap, Mapping) else None
    if not session_id:
        return None, []
    if str(profile_result.get("status") or "").upper() != "FOUND":
        return None, [{
            "code": "INFORMATION_GAP_REPLAN_PROFILE_UNAVAILABLE",
            "message": "A prior clarification session cannot be resumed until its verified Project Profile is resolved again.",
        }]
    profile_sha = _profile_digest(profile_result)
    # The clarification session is evaluated against the stage-scoped Planner
    # result selected by the next-step policy, not the unfiltered result. Reuse
    # that exact object so the session digest check compares like with like.
    policy = previous.get("information_gap_policy")
    scoped_planner = policy.get("scoped_planner_result") if isinstance(policy, Mapping) else None
    previous_planner = (
        scoped_planner if isinstance(scoped_planner, Mapping)
        else previous.get("model_recipe_planner_result")
    )
    if profile_sha is None or not isinstance(previous_planner, Mapping):
        return None, [{
            "code": "INFORMATION_GAP_PREVIOUS_ATTEMPT_INVALID",
            "message": "Previous clarification session lacks its verified Profile digest or exact Planner result.",
        }]
    builder = getattr(loop, "build_replan_request", None)
    if not callable(builder):
        return None, [{
            "code": "INFORMATION_GAP_REPLAN_UNAVAILABLE",
            "message": "InformationGapLoop does not expose build_replan_request().",
        }]
    try:
        request = builder(
            session_id=str(session_id),
            planning_input=deepcopy(dict(planning_input)),
            profile_sha256=profile_sha,
            planner_result=deepcopy(dict(previous_planner)),
        )
    except Exception as exc:
        return None, [{
            "code": "INFORMATION_GAP_REPLAN_VALIDATION_FAILED",
            "message": f"{type(exc).__name__}: previous USER_ANSWER records could not be verified.",
        }]
    if not isinstance(request, Mapping):
        return None, [{
            "code": "INFORMATION_GAP_REPLAN_INVALID",
            "message": "build_replan_request() did not return a mapping.",
        }]
    request = deepcopy(dict(request))
    status = str(request.get("status") or "").upper()
    if status in {"READY", "NO_NEW_ANSWERS"}:
        if (
            request.get("schema_version") != "information-gap-replan/v1"
            or str(request.get("planning_input_sha256") or "").lower() != _canonical_sha256(planning_input).lower()
            or not isinstance(request.get("user_answer_context"), list)
        ):
            return None, [{
                "code": "INFORMATION_GAP_REPLAN_INVALID",
                "message": "Replan request schema, planning digest or USER_ANSWER collection is invalid.",
            }]
        for record in request.get("user_answer_context", []):
            if not isinstance(record, Mapping) or record.get("source_kind") != "USER_ANSWER":
                return None, [{
                    "code": "INFORMATION_GAP_REPLAN_INVALID",
                    "message": "Replan request contains a non-USER_ANSWER or malformed context record.",
                }]
        return request, []
    code = {
        "STALE_INPUT": "INFORMATION_GAP_REPLAN_STALE_INPUT",
        "STALE_ANSWERS": "INFORMATION_GAP_REPLAN_STALE_ANSWERS",
    }.get(status, "INFORMATION_GAP_REPLAN_BLOCKED")
    return None, [{
        "code": code,
        "message": "The prior clarification session is stale or blocked; re-evaluate its questions before using any answer.",
        "replan_status": request.get("replan_status"),
        "reason": request.get("reason"),
        "stale_answer_record_ids": deepcopy(request.get("stale_answer_record_ids") or []),
    }]


def _information_gap_replan_summary(request):
    if not isinstance(request, Mapping):
        return None
    answer_records = request.get("user_answer_context")
    return {
        "schema_version": request.get("schema_version"),
        "status": request.get("status"),
        "replan_status": request.get("replan_status"),
        "planning_input_sha256": request.get("planning_input_sha256"),
        "suppressed_field_paths": deepcopy(request.get("suppressed_field_paths") or []),
        "suppressed_question_ids": deepcopy(request.get("suppressed_question_ids") or []),
        "verified_user_answer_count": len(answer_records) if isinstance(answer_records, list) else 0,
        "preserve_manifest_and_evidence_bytes": request.get("preserve_manifest_and_evidence_bytes") is True,
        "user_answers_are_not_evidence": request.get("user_answers_are_not_evidence") is True,
        "user_answers_are_not_owner_approval": request.get("user_answers_are_not_owner_approval") is True,
    }

def _read_verified_text_run(pipeline, run_id: str) -> dict[str, Any]:
    info = pipeline.lifecycle.run_info(run_id)
    project_id = str(info.get("project_id") or "")
    run_root = pipeline._run_root(run_id).resolve(strict=True)
    stages = pipeline.lifecycle.stages(run_id)
    ingest = next((item for item in stages if item.get("stage") == "DOCX_INGEST"), None)
    outputs = (ingest or {}).get("outputs") or {}
    source_value = outputs.get("source_user_text")
    if not isinstance(source_value, str) or not source_value:
        raise ValueError("Project Run does not retain a source_user_text input")
    source_candidate = Path(source_value).expanduser()
    if source_candidate.is_symlink():
        raise ValueError("retained user text must not be a symlink")
    source_path = source_candidate.resolve(strict=True)
    if not source_path.is_file():
        raise ValueError("retained user text is not a regular file")
    try:
        source_path.relative_to(run_root)
    except ValueError as exc:
        raise ValueError("retained user text escapes the Project Run root") from exc
    raw = source_path.read_bytes()
    validate_user_request_provenance(
        info["manifest"], project_id=project_id, project_run_id=run_id, raw_text=raw,
    )
    if str(outputs.get("source_sha256") or "").lower() != hashlib.sha256(raw).hexdigest():
        raise ValueError("DOCX_INGEST source SHA-256 does not match retained user text")
    text_value = raw.decode("utf-8", errors="strict")
    return {
        "project_id": project_id, "run_id": run_id, "run_root": run_root,
        "manifest": deepcopy(info["manifest"]), "source_path": source_path,
        "raw": raw, "text": text_value, "source_sha256": hashlib.sha256(raw).hexdigest(),
    }


def _base_planning_input(run: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
    from .scientific_planning.manifest_adapter import adapt_manifest_for_scientific_planning
    manifest_path = Path(run["run_root"]) / "manifest.json"
    manifest_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    planning_input = adapt_manifest_for_scientific_planning(
        run["manifest"], project_id=run["project_id"], project_run_id=run["run_id"],
        manifest_sha256=manifest_sha,
    )
    provenance = planning_input.get("provenance") or {}
    if (
        planning_input.get("schema_version") != "manifest-planning-input/v1"
        or str((planning_input.get("project") or {}).get("project_id") or "") != run["project_id"]
        or str((planning_input.get("project") or {}).get("project_run_id") or "") != run["run_id"]
        or str(provenance.get("source_type") or "") != "user_statement"
        or str(provenance.get("source_document_sha256") or "").lower() != run["source_sha256"]
    ):
        raise ValueError("Manifest adapter returned planning input with mismatched Project/Run/source identity")
    return planning_input, manifest_sha


def _persist_attempt(run_root: Path, attempt: Mapping[str, Any]) -> None:
    attempts = run_root / "text_intake" / "attempts"
    attempt_id = str(attempt["attempt_id"])
    _write_atomic(attempts / f"{attempt_id}.json", dict(attempt), immutable=True)
    _write_atomic(run_root / "text_intake" / "latest_result.json", dict(attempt))




def _call_text_planner(
    planner_callback, planning_input: Mapping[str, Any], semantic_intent: Mapping[str, Any],
    *, target_id=None, user_answer_context=None,
):
    """Pass typed SemanticIntent and verified USER_ANSWER only through declared Planner inputs."""
    try:
        parameters = inspect.signature(planner_callback).parameters
    except (TypeError, ValueError):
        parameters = {}
    accepts_kwargs = any(
        item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters.values()
    )
    kwargs: dict[str, Any] = {}
    if accepts_kwargs or "semantic_intent" in parameters:
        kwargs["semantic_intent"] = deepcopy(dict(semantic_intent))
    if accepts_kwargs or "target_id" in parameters:
        kwargs["target_id"] = target_id
    if user_answer_context is not None:
        if not (accepts_kwargs or "user_answer_context" in parameters):
            raise TypeError("active Planner does not accept typed user_answer_context")
        kwargs["user_answer_context"] = deepcopy(dict(user_answer_context))
    return planner_callback(deepcopy(dict(planning_input)), **kwargs)



def _process_text_run(
    pipeline, run_id: str, *, explicit_profile_path=None, profile_resolver=None,
    project_profile_adapter=None, project_root: str | Path | None = None,
    information_gap_loop=None,
    request_mode="NEXT_STEP", context_store=None, semantic_transport=None,
    provider_registry=None, selected_model_candidate_id=None, model_catalog_path=None,
    workflow_plan_adapter=None, planner=None,
) -> dict[str, Any]:
    from .scientific_planning.semantic_intent_frontend import (
        compile_semantic_intent, validate_semantic_intent,
    )

    run = _read_verified_text_run(pipeline, run_id)
    run_root = run["run_root"]
    text_dir = run_root / "text_intake"
    text_dir.mkdir(parents=True, exist_ok=True)
    if text_dir.is_symlink():
        raise ValueError("text-intake Run directory must not be a symlink")
    blockers: list[dict[str, Any]] = []
    resolved_gap_loop, resolved_context_store, gap_components_blockers = _resolve_information_gap_components(
        pipeline, information_gap_loop=information_gap_loop,
        context_store=context_store,
    )
    profile_result, profile_blockers = _resolve_project_profile(
        pipeline, run_id, run["project_id"], run_root,
        explicit_profile_path=explicit_profile_path,
        resolver=profile_resolver, context_store=resolved_context_store,
        project_profile_adapter=project_profile_adapter, project_root=project_root,
    )
    blockers.extend(profile_blockers)

    planning_input, manifest_sha = _base_planning_input(run)
    semantic_path = text_dir / "semantic_intent.json"
    model_selection_path = text_dir / "semantic_model_selection.json"
    semantic_result = None
    semantic_intent = None
    model_selection_result = None
    if semantic_path.is_symlink() or (
        semantic_path.exists() and not semantic_path.is_file()
    ):
        blockers.append({
            "code": "SEMANTIC_INTENT_PROVENANCE_INVALID",
            "message": "Saved SemanticIntent is not a regular Run-local file.",
        })
    elif model_selection_path.is_symlink() or (
        model_selection_path.exists() and not model_selection_path.is_file()
    ):
        blockers.append({
            "code": "SEMANTIC_MODEL_SELECTION_PROVENANCE_INVALID",
            "message": "Saved selected-model provenance is not a regular Run-local file.",
        })
    elif model_selection_path.is_file() and not semantic_path.is_file():
        blockers.append({
            "code": "SEMANTIC_MODEL_SELECTION_INCOMPLETE",
            "message": "A selected-model sidecar exists without its validated SemanticIntent. Refusing to invoke an LLM again for a partially persisted selection.",
        })
    if (
        semantic_path.is_file()
        and not any(item["code"] == "SEMANTIC_INTENT_PROVENANCE_INVALID" for item in blockers)
    ):
        try:
            semantic_intent = json.loads(semantic_path.read_text(encoding="utf-8"))
            validate_semantic_intent(semantic_intent)
            expected_ref = next(
                ref for ref in planning_input["evidence_refs"]
                if ref.get("evidence_id") == f"user-statement-{run['source_sha256'][:20]}"
            )
            if expected_ref not in semantic_intent.get("source_evidence_refs", []):
                raise ValueError("saved SemanticIntent does not bind this Run's exact user statement EvidenceRef")

            if model_selection_path.is_symlink():
                raise ValueError("saved selected-model provenance sidecar must not be a symlink")
            if model_selection_path.is_file():
                selection_record = json.loads(model_selection_path.read_text(encoding="utf-8"))
            else:
                # Migrate a just-created Run whose latest attempt already retained
                # the selected descriptor but predates the dedicated immutable sidecar.
                previous_result_path = text_dir / "latest_result.json"
                previous_result = (
                    json.loads(previous_result_path.read_text(encoding="utf-8"))
                    if previous_result_path.is_file() else {}
                )
                previous_selection = previous_result.get("model_selection") if isinstance(previous_result, Mapping) else None
                previous_candidate = previous_selection.get("candidate") if isinstance(previous_selection, Mapping) else None
                if (
                    not isinstance(previous_result, Mapping)
                    or previous_result.get("project_id") != run["project_id"]
                    or previous_result.get("project_run_id") != run_id
                    or previous_result.get("semantic_intent_sha256") != semantic_intent.get("intent_sha256")
                    or not isinstance(previous_selection, Mapping)
                    or str(previous_selection.get("status") or "").upper() not in {"READY", "REUSED"}
                    or not isinstance(previous_candidate, Mapping)
                ):
                    raise ValueError("saved SemanticIntent has no exact-Run selected-model provenance record")
                selection_record = _save_model_selection_record(
                    run_root, project_id=run["project_id"], project_run_id=run_id,
                    semantic_intent=semantic_intent, candidate=previous_candidate,
                )
            model_selection_result = _validate_model_selection_record(
                selection_record, project_id=run["project_id"],
                project_run_id=run_id, semantic_intent=semantic_intent,
            )
            semantic_result = {
                "status": semantic_intent.get("status"), "intent": semantic_intent,
                "blockers": [], "provider": semantic_intent.get("provider") or {},
                "details": {"reused_saved_semantic_intent": True},
            }
        except Exception as exc:
            semantic_intent = None
            semantic_result = None
            blockers.append({
                "code": "SEMANTIC_MODEL_SELECTION_PROVENANCE_INVALID",
                "message": f"{type(exc).__name__}: saved SemanticIntent/model selection could not be verified for this exact Project Run.",
            })
    if semantic_result is None and not any(
        item["code"] in {
            "SEMANTIC_INTENT_PROVENANCE_INVALID",
            "SEMANTIC_MODEL_SELECTION_PROVENANCE_INVALID",
            "SEMANTIC_MODEL_SELECTION_INCOMPLETE",
        }
        for item in blockers
    ):
        user_ref = next(
            (ref for ref in planning_input.get("evidence_refs", [])
             if ref.get("evidence_id") == f"user-statement-{run['source_sha256'][:20]}"),
            None,
        )
        if not isinstance(user_ref, Mapping):
            blockers.append({
                "code": "SEMANTIC_INTENT_PROVENANCE_INVALID",
                "message": "Manifest adapter did not produce the user statement's source-bound EvidenceRef.",
            })
        else:
            try:
                from .scientific_planning.semantic_model_selector import (
                    record_semantic_model_success, resolve_semantic_model,
                )
                selected_registry = provider_registry
                if selected_registry is None and semantic_transport is not None:
                    selected_registry = _InjectedSemanticProviderRegistry(semantic_transport)
                resolution = resolve_semantic_model(
                    provider_registry=selected_registry,
                    required_capabilities=("text", "json_schema"),
                    catalog_path=model_catalog_path,
                    selected_candidate_id=selected_model_candidate_id,
                )
            except Exception as exc:
                resolution = {
                    "status": "BLOCKED",
                    "blocker": {
                        "code": "SEMANTIC_MODEL_SELECTOR_UNAVAILABLE",
                        "message": f"{type(exc).__name__}: secure SemanticIntent model selection is unavailable.",
                    },
                }
            resolution_status = str(resolution.get("status") or "BLOCKED").upper()
            if resolution_status == "MODEL_SELECTION_REQUIRED":
                model_selection_result = {
                    "status": "MODEL_SELECTION_REQUIRED",
                    "reason_code": resolution.get("reason_code"),
                    "message": resolution.get("message"),
                    "choices": deepcopy(resolution.get("choices") or []),
                    "unavailable_candidates": deepcopy(resolution.get("unavailable_candidates") or []),
                    "details": deepcopy(resolution.get("details") or {}),
                }
                semantic_result = {
                    "status": "MODEL_SELECTION_REQUIRED", "intent": None,
                    "blockers": [], "provider": {}, "details": deepcopy(model_selection_result),
                }
            elif resolution_status != "READY":
                blocker = deepcopy(dict(resolution.get("blocker") or {}))
                resolution_details = resolution.get("details")
                provider_diagnostics = (
                    resolution_details.get("provider_diagnostics")
                    if isinstance(resolution_details, Mapping) else None
                )
                if (
                    blocker.get("code") == "MODEL_NO_ELIGIBLE_PROVIDER"
                    and isinstance(provider_diagnostics, Mapping)
                    and provider_diagnostics.get("code") == "SEMANTIC_PROVIDER_UNAVAILABLE"
                ):
                    blocker["code"] = "SEMANTIC_PROVIDER_UNAVAILABLE"
                    blocker["message"] = (
                        "No configured SemanticIntent provider is available. Configure a credential-resolvable "
                        "provider with text and JSON-schema output capability, then retry this same Project Run."
                    )
                if not blocker:
                    blocker = {
                        "code": "SEMANTIC_MODEL_SELECTION_BLOCKED",
                        "message": "SemanticIntent model selection did not return a usable provider.",
                    }
                blockers.append(blocker)
                semantic_result = {
                    "status": "BLOCKED", "intent": None,
                    "blockers": [blocker], "provider": {},
                    "details": deepcopy(resolution_details or {}),
                }
            else:
                candidate_descriptor = resolution.get("candidate")
                try:
                    candidate_descriptor = _normalize_model_candidate(candidate_descriptor)
                except Exception as exc:
                    candidate_descriptor = None
                    blocker = {
                        "code": "SEMANTIC_MODEL_CANDIDATE_INVALID",
                        "message": f"{type(exc).__name__}: the selected model candidate descriptor failed validation.",
                    }
                    blockers.append(blocker)
                    semantic_result = {"status": "BLOCKED", "intent": None, "blockers": [blocker]}
                if isinstance(candidate_descriptor, Mapping):
                    model_selection_result = {
                        "status": "SELECTED",
                        "candidate": deepcopy(dict(candidate_descriptor)),
                        "details": deepcopy(resolution.get("details") or {}),
                    }
                selected_transport = resolution.get("transport")
                if not isinstance(candidate_descriptor, Mapping):
                    pass
                elif not callable(selected_transport):
                    blocker = {
                        "code": "SEMANTIC_PROVIDER_TRANSPORT_UNAVAILABLE",
                        "message": "The selected SemanticIntent model did not provide a callable secure transport.",
                    }
                    blockers.append(blocker)
                    semantic_result = {"status": "BLOCKED", "intent": None, "blockers": [blocker]}
                else:
                    semantic_result = compile_semantic_intent(
                        [{"evidence_ref": dict(user_ref), "excerpt": run["text"]}],
                        intent_request=run["text"], transport=selected_transport,
                    )
                    blockers.extend(deepcopy(semantic_result.get("blockers") or []))
                    semantic_intent = semantic_result.get("intent")
                    if isinstance(semantic_intent, Mapping):
                        try:
                            validate_semantic_intent(semantic_intent)
                        except Exception as exc:
                            semantic_intent = None
                            blockers.append({
                                "code": "SEMANTIC_INTENT_PROVENANCE_INVALID",
                                "message": f"{type(exc).__name__}: compiled SemanticIntent failed exact Run validation.",
                            })
                        if isinstance(semantic_intent, Mapping):
                            try:
                                record_semantic_model_success(resolution)
                            except Exception as exc:
                                semantic_intent = None
                                model_selection_result = {"status": "BLOCKED", "candidate": deepcopy(dict(candidate_descriptor))}
                                blockers.append({
                                    "code": "MODEL_CANDIDATE_CATALOG_WRITE_FAILED",
                                    "message": f"{type(exc).__name__}: validated model use could not be recorded in the local catalogue.",
                                })
                            else:
                                try:
                                    selection_record = _save_model_selection_record(
                                        run_root, project_id=run["project_id"], project_run_id=run_id,
                                        semantic_intent=semantic_intent, candidate=candidate_descriptor,
                                    )
                                    _write_atomic(semantic_path, dict(semantic_intent), immutable=True)
                                except Exception as exc:
                                    semantic_intent = None
                                    model_selection_result = {
                                        "status": "BLOCKED",
                                        "candidate": deepcopy(dict(candidate_descriptor)),
                                    }
                                    blockers.append({
                                        "code": "SEMANTIC_MODEL_SELECTION_PROVENANCE_WRITE_FAILED",
                                        "message": f"{type(exc).__name__}: selected model identity could not be retained immutably in this Project Run.",
                                    })
                                else:
                                    model_selection_result = {
                                        "status": "READY",
                                        "candidate": deepcopy(dict(candidate_descriptor)),
                                        "details": {
                                            **deepcopy(resolution.get("details") or {}),
                                            "selection_sha256": selection_record["selection_sha256"],
                                        },
                                    }

    if isinstance(semantic_intent, Mapping):
        try:
            planning_input = attach_semantic_intent_to_planning_input(planning_input, semantic_intent)
            _write_atomic(text_dir / "manifest_planning_input.json", planning_input, immutable=True)
        except Exception as exc:
            planning_input = None
            blockers.append({
                "code": "MANIFEST_PLANNING_INPUT_INVALID",
                "message": f"{type(exc).__name__}: SemanticIntent could not be mapped losslessly into the Run-scoped planning input.",
            })
    else:
        # Keep the source-only planning input for diagnostics; no Planner call occurs without a typed intent.
        _write_atomic(text_dir / "manifest_planning_input.source_only.json", planning_input, immutable=True)

    information_gap_replan_request = None
    information_gap_replan_blockers: list[dict[str, Any]] = []
    if (
        isinstance(planning_input, Mapping)
        and isinstance(semantic_intent, Mapping)
        and resolved_gap_loop is not None
    ):
        information_gap_replan_request, information_gap_replan_blockers = _build_information_gap_replan_request(
            resolved_gap_loop, run_root=run_root, planning_input=planning_input,
            profile_result=profile_result,
        )

    user_answer_context = {"status": "NOT_APPLICABLE"}
    user_answer_blockers = []
    planning_input_sha = _canonical_sha256(planning_input)
    if information_gap_replan_blockers:
        user_answer_context = {"status": "STALE"}
    elif isinstance(information_gap_replan_request, Mapping):
        user_answer_context = {
            "status": str(information_gap_replan_request.get("status") or "NO_NEW_ANSWERS")
        }
    blockers.extend(information_gap_replan_blockers)
    blockers.extend(user_answer_blockers)
    blockers.extend(gap_components_blockers)

    planner_result = None
    information_gap_result = None
    if isinstance(planning_input, Mapping) and isinstance(semantic_intent, Mapping):
        try:
            planner_callback = planner
            if planner_callback is None:
                from .scientific_planning.model_recipe_planner import plan_model_recipe_from_context
                planner_callback = plan_model_recipe_from_context
            target_id = (planning_input.get("project") or {}).get("target_id")
            answer_rows = (
                information_gap_replan_request.get("user_answer_context")
                if isinstance(information_gap_replan_request, Mapping)
                else None
            )
            verified_context = None
            if isinstance(answer_rows, list) and answer_rows:
                if information_gap_replan_request.get("status") != "READY":
                    raise ValueError("USER_ANSWER replan request is not READY")
                if resolved_context_store is None:
                    raise ValueError("verified USER_ANSWER resume requires the shared ScientificContextStore")
                try:
                    from .scientific_planning.user_answer_context import build_user_answer_context_for_run
                except (ImportError, AttributeError) as exc:
                    raise _TextIntakeBlocker({
                        "code": "CLARIFICATION_ADAPTER_UNAVAILABLE",
                        "message": f"{type(exc).__name__}: the official #279 USER_ANSWER context adapter is unavailable; same-Run resume is blocked.",
                    }) from exc
                raw_context = _call_with_supported_kwargs(build_user_answer_context_for_run, {
                    "project_id": run["project_id"],
                    "project_run_id": run_id,
                    "run_id": run_id,
                    "target_id": target_id,
                    "planning_input": deepcopy(dict(planning_input)),
                    "planning_input_sha256": planning_input_sha,
                    "context_store": resolved_context_store,
                    "information_gap_result": deepcopy(information_gap_replan_request),
                })
                if not isinstance(raw_context, Mapping):
                    raise TypeError("#279 build_user_answer_context_for_run did not return a Mapping")
                answer_status = str(raw_context.get("status") or "INVALID").upper()
                user_answer_context = {"status": answer_status}
                if answer_status in {"READY", "EMPTY", "CONFLICT"}:
                    try:
                        from .scientific_planning.user_answer_context import validate_user_answer_context
                        verified_context = validate_user_answer_context(
                            raw_context, planning_input, target_id=target_id,
                        )
                        if verified_context is None:
                            raise ValueError("#289 returned no scoped USER_ANSWER context")
                    except Exception:
                        user_answer_context = {"status": "INVALID"}
                        raise
                else:
                    blockers.append({
                        "code": {
                            "STALE": "USER_ANSWER_CONTEXT_STALE",
                            "INVALID": "USER_ANSWER_CONTEXT_INVALID",
                            "UNAVAILABLE": "CLARIFICATION_ADAPTER_UNAVAILABLE",
                            "MISSING": "USER_ANSWER_CONTEXT_MISSING",
                        }.get(answer_status, "USER_ANSWER_CONTEXT_BLOCKED"),
                        "message": "The #289 USER_ANSWER context builder could not provide a safe record for this exact planning pass.",
                        "details": deepcopy(raw_context.get("blockers") or raw_context.get("diagnostics") or []),
                    })
            if verified_context is None:
                planner_result = _call_text_planner(
                    planner_callback, planning_input, semantic_intent,
                    target_id=target_id,
                )
            else:
                # READY and CONFLICT are passed intact. The Planner applies only
                # exact registered Builder paths and retains all conflict sources.
                planner_result = _call_text_planner(
                    planner_callback, planning_input, semantic_intent,
                    target_id=target_id, user_answer_context=verified_context,
                )
            if not isinstance(planner_result, Mapping):
                raise TypeError("ModelRecipe Planner did not return a mapping")
            planner_result = deepcopy(dict(planner_result))
            gaps = list(planner_result.get("evidence_gaps") or []) + list(planner_result.get("implementation_gaps") or [])
            if any(
                isinstance(item, Mapping) and item.get("code") == "PLANNING_INPUT_IDENTITY_INCOMPLETE"
                for item in gaps
            ):
                blockers.append({
                    "code": "MODEL_RECIPE_PLANNER_SOURCE_TYPE_UNSUPPORTED",
                    "message": "The active Planner does not yet accept the primary user_statement source type; refusing to relabel the prompt as a document.",
                })
            _write_atomic(text_dir / "model_recipe_planning_result.latest.json", planner_result)
        except _TextIntakeBlocker as exc:
            blockers.append(exc.blocker)
        except Exception as exc:
            blockers.append({
                "code": "MODEL_RECIPE_PLANNER_FAILED",
                "message": f"{type(exc).__name__}: source-neutral ModelRecipe planning failed closed.",
            })

    information_gap_policy_result = None
    if isinstance(planning_input, Mapping) and isinstance(planner_result, Mapping):
        planner_status = str(planner_result.get("status") or "").upper()
        planner_has_gaps = bool(
            planner_result.get("evidence_gaps")
            or planner_result.get("implementation_gaps")
            or planner_result.get("owner_decision_requirements")
            or planner_result.get("decision_proposals")
            or planner_result.get("rejected_capabilities")
        )
        planner_is_ready = planner_status in {"READY", "PLANNABLE_ONLY"}
        normalized_request_mode = str(request_mode or "NEXT_STEP").upper()
        if (
            normalized_request_mode == "FULL_WORKFLOW"
            and workflow_plan_adapter is None
        ):
            blockers.append({
                "code": "FULL_WORKFLOW_PLAN_ADAPTER_REQUIRED",
                "message": "FULL_WORKFLOW requires an explicit complete WorkflowPlan/RunStageState adapter; the default intake graph intentionally covers only the current ModelRecipe and Builder-parameter gates.",
            })
        elif (
            normalized_request_mode == "NEXT_STEP"
            and planner_is_ready
            and not planner_has_gaps
        ):
            information_gap_policy_result = {
                "status": "READY_TO_EXECUTE_NEXT_STEP",
                "request_mode": request_mode,
                "required_field_paths": [],
                "missing_external_field_paths": [],
                "generated_by_pipeline_field_paths": [],
                "deferred_field_paths": [],
                "blockers": [],
                "policy": "PLANNER_READY_WITH_NO_PENDING_DECISIONS_OR_GAPS",
            }
        else:
            try:
                policy_kwargs = {
                    "planning_input": deepcopy(dict(planning_input)),
                    "planner_result": deepcopy(dict(planner_result)),
                    "profile": deepcopy(profile_result.get("profile")) if isinstance(profile_result.get("profile"), Mapping) else None,
                    "profile_sha256": _profile_digest(profile_result),
                    "project_id": run["project_id"], "project_run_id": run_id,
                    "target_id": (planning_input.get("project") or {}).get("target_id"),
                    "request_mode": request_mode,
                }
                selected_workflow_plan_adapter = (
                    workflow_plan_adapter or _default_text_workflow_plan_adapter
                )
                information_gap_policy_result = _evaluate_typed_next_step_policy(
                    selected_workflow_plan_adapter,
                    planner_result=policy_kwargs["planner_result"],
                    planning_input=policy_kwargs["planning_input"],
                    profile=policy_kwargs["profile"],
                    project_id=policy_kwargs["project_id"],
                    project_run_id=policy_kwargs["project_run_id"],
                    target_id=policy_kwargs["target_id"],
                    request_mode=request_mode,
                    profile_sha256=policy_kwargs["profile_sha256"],
                )
                if not isinstance(information_gap_policy_result, Mapping):
                    raise TypeError("next-step policy did not return a mapping")
                policy_status = str(information_gap_policy_result.get("status") or "").upper()
                scoped_planner_result = information_gap_policy_result.get("scoped_planner_result")
                if policy_status in {"WAITING_FOR_NEXT_STEP_INPUT", "FULL_WORKFLOW_INPUTS_REQUIRED"}:
                    if not isinstance(scoped_planner_result, Mapping):
                        raise ValueError("next-step policy omitted its scoped_planner_result")
                    if resolved_gap_loop is None:
                        raise ValueError("InformationGapLoop is not available for scoped missing inputs")
                    scoped_input = information_gap_policy_result.get("scoped_planning_input")
                    scoped_profile = information_gap_policy_result.get("scoped_profile")
                    scoped_profile_result = dict(profile_result)
                    planning_input_for_gap_loop = (
                        scoped_input if isinstance(scoped_input, Mapping) else planning_input
                    )
                    if isinstance(scoped_profile, Mapping):
                        scoped_profile_result["profile"] = dict(scoped_profile)
                    information_gap_result, information_gap_blockers = _evaluate_information_gap_loop(
                        resolved_gap_loop, project_id=run["project_id"], run_id=run_id,
                        planning_input=planning_input_for_gap_loop, planner_result=scoped_planner_result,
                        profile_result=scoped_profile_result,
                        target_id=information_gap_policy_result.get("target_id"),
                        profile_sha256_override=information_gap_policy_result.get("original_profile_sha256"),
                    )
                    blockers.extend(information_gap_blockers)
                elif policy_status not in {"READY_TO_EXECUTE_NEXT_STEP", "BLOCKED_CAPABILITY", "BLOCKED_TECHNICAL"}:
                    raise ValueError(f"unsupported next-step policy status: {policy_status}")
                if policy_status in {"BLOCKED_CAPABILITY", "BLOCKED_TECHNICAL"}:
                    blockers.extend(deepcopy(information_gap_policy_result.get("blockers") or []))
            except Exception as exc:
                blockers.append({
                    "code": "NEXT_STEP_POLICY_INVALID",
                    "message": f"{type(exc).__name__}: stage-aware question scoping failed closed.",
                })

    attempt = {
        "schema_version": TEXT_INTAKE_SCHEMA_VERSION,
        "attempt_id": uuid.uuid4().hex,
        "project_id": run["project_id"],
        "project_run_id": run_id,
        "user_request_provenance": deepcopy(run["manifest"]["user_request_provenance"]),
        "manifest_sha256": manifest_sha,
        "semantic_intent_status": semantic_result.get("status") if isinstance(semantic_result, Mapping) else "NOT_RUN",
        "semantic_intent_id": semantic_intent.get("intent_id") if isinstance(semantic_intent, Mapping) else None,
        "semantic_intent_sha256": semantic_intent.get("intent_sha256") if isinstance(semantic_intent, Mapping) else None,
        "provider": deepcopy((semantic_result or {}).get("provider") or {}) if isinstance(semantic_result, Mapping) else {},
        "model_selection": deepcopy(model_selection_result),
        "project_profile_resolution": {
            "status": profile_result.get("status"),
            "profile_ref": deepcopy(profile_result.get("profile_ref")),
            "missing_required_fields": deepcopy(profile_result.get("missing_required_fields") or []),
            "clarification_request": deepcopy(profile_result.get("clarification_request")),
        },
        "information_gap_loop": _information_gap_attempt_summary(information_gap_result),
        "information_gap_policy": deepcopy(dict(information_gap_policy_result)) if isinstance(information_gap_policy_result, Mapping) else None,
        "information_gap_replan": _information_gap_replan_summary(information_gap_replan_request),
        "planning_input_sha256": planning_input_sha,
        "user_answer_context_status": user_answer_context.get("status"),
        "model_recipe_planner_status": planner_result.get("status") if isinstance(planner_result, Mapping) else "NOT_RUN",
        "model_recipe_planner_result": deepcopy(planner_result),
        "blockers": blockers,
        "scientific_approval": False,
        "decision_records_created": False,
        "builder_invoked": False,
        "artifact_registered": False,
        "workflow_created": False,
        "calculation_plan_created": False,
    }
    _persist_attempt(run_root, attempt)
    status = "BLOCKED" if blockers else str(attempt["model_recipe_planner_status"] or "PLANNABLE_ONLY")
    if (
        not blockers
        and isinstance(model_selection_result, Mapping)
        and str(model_selection_result.get("status") or "").upper() == "MODEL_SELECTION_REQUIRED"
    ):
        status = "MODEL_SELECTION_REQUIRED"
    if not blockers and isinstance(information_gap_policy_result, Mapping):
        status = str(information_gap_policy_result.get("status") or status)
    elif not blockers and isinstance(information_gap_result, Mapping):
        status = str(information_gap_result.get("replan_status") or status)
    return {
        "status": status,
        "project_id": run["project_id"],
        "project_run_id": run_id,
        "source_type": "user_statement",
        "source_sha256": run["source_sha256"],
        "source_path": str(run["source_path"]),
        "semantic_intent_status": attempt["semantic_intent_status"],
        "semantic_intent_id": attempt["semantic_intent_id"],
        "semantic_intent_sha256": attempt["semantic_intent_sha256"],
        "model_selection": deepcopy(model_selection_result),
        "project_profile_status": profile_result.get("status"),
        "project_profile_clarification_request": deepcopy(profile_result.get("clarification_request")),
        "user_answer_context_status": user_answer_context.get("status"),
        "information_gap": deepcopy(information_gap_result),
        "information_gap_policy": deepcopy(dict(information_gap_policy_result)) if isinstance(information_gap_policy_result, Mapping) else None,
        "information_gap_replan": _information_gap_replan_summary(information_gap_replan_request),
        "planning_input_sha256": planning_input_sha,
        "planning_status": attempt["model_recipe_planner_status"],
        "planner_result": deepcopy(planner_result),
        "blockers": deepcopy(blockers),
        "no_builder_invoked": True,
        "no_artifact_registered": True,
        "no_scientific_approval": True,
        "attempt_id": attempt["attempt_id"],
    }


def start_text_project_run(
    pipeline, text: str, *, project_id: str, submitted_by: str | None = None,
    explicit_profile_path=None, profile_resolver=None, project_profile_adapter=None,
    project_root: str | Path | None = None,
    information_gap_loop=None, workflow_plan_adapter=None, request_mode="NEXT_STEP",
    context_store=None, semantic_transport=None, provider_registry=None,
    selected_model_candidate_id=None, model_catalog_path=None, planner=None,
) -> dict[str, Any]:
    """Create one Project Run, retain exact prompt bytes, then enter semantic planning."""
    try:
        manifest, raw = build_user_request_manifest(
            text, project_id=project_id, submitted_by=submitted_by,
        )
    except Exception as exc:
        return {
            "status": "BLOCKED",
            "blockers": [{
                "code": "TEXT_INTAKE_PROVENANCE_INVALID",
                "message": f"{type(exc).__name__}: project identity or user text is invalid UTF-8/non-empty input.",
            }],
            "project_run_created": False,
        }
    run_id = None
    run_root = None
    try:
        run_id = pipeline.lifecycle.create(project_id, manifest)
        run_root = pipeline._run_root(run_id)
        (run_root / "source").mkdir(parents=True, exist_ok=False)
        source_path = run_root / "source" / _USER_TEXT_FILE
        source_path.write_bytes(raw)
        if hashlib.sha256(source_path.read_bytes()).hexdigest() != manifest["user_request_provenance"]["content_sha256"]:
            raise ValueError("retained user text failed SHA-256 read-back")
        manifest["user_request_provenance"]["project_run_id"] = run_id
        manifest["project"]["project_run_id"] = run_id
        validate_user_request_provenance(
            manifest, project_id=project_id, project_run_id=run_id, raw_text=raw,
        )
        manifest_path = run_root / "manifest.json"
        _write_atomic(manifest_path, manifest)
        pipeline.lifecycle.update_manifest(run_id, manifest)
        diagnostics_path = run_root / "compile_diagnostics.json"
        _write_atomic(diagnostics_path, [])
        manifest_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        pipeline.lifecycle.transition(
            run_id, "DOCX_INGEST", "COMPLETED",
            outputs={
                "source_user_text": str(source_path),
                "source_sha256": manifest["user_request_provenance"]["content_sha256"],
                "source_size_bytes": len(raw),
                "source_type": "user_statement",
            },
        )
        pipeline.lifecycle.transition(
            run_id, "PLAN_COMPILE", "COMPLETED",
            outputs={
                "manifest_path": str(manifest_path),
                "manifest_sha256": manifest_sha,
                "diagnostics_path": str(diagnostics_path),
                "intake_kind": "natural_language",
            },
        )
        pipeline.lifecycle.transition(
            run_id, "EVIDENCE_REVIEW", "RUNNING",
            outputs={"review_required": True, "primary_source_type": "user_statement"},
        )
    except Exception as exc:
        if run_id is not None:
            try:
                pipeline.lifecycle.discard_created_run(run_id)
            except Exception:
                pass
        if run_root is not None:
            shutil.rmtree(run_root, ignore_errors=True)
        return {
            "status": "BLOCKED",
            "project_run_id": run_id,
            "blockers": [{
                "code": "TEXT_INTAKE_RUN_CREATION_FAILED",
                "message": f"{type(exc).__name__}: Project Run creation or source read-back failed.",
            }],
            "project_run_created": False,
        }
    try:
        result = _process_text_run(
            pipeline, run_id, explicit_profile_path=explicit_profile_path,
            profile_resolver=profile_resolver,
            project_profile_adapter=project_profile_adapter, project_root=project_root,
            information_gap_loop=information_gap_loop,
            request_mode=request_mode, context_store=context_store, semantic_transport=semantic_transport,
            provider_registry=provider_registry, selected_model_candidate_id=selected_model_candidate_id,
            model_catalog_path=model_catalog_path, workflow_plan_adapter=workflow_plan_adapter, planner=planner,
        )
        result["project_run_created"] = True
        return result
    except Exception as exc:
        return {
            "status": "BLOCKED",
            "project_id": project_id,
            "project_run_id": run_id,
            "project_run_created": True,
            "blockers": [{
                "code": "TEXT_INTAKE_PROCESSING_FAILED",
                "message": f"{type(exc).__name__}: text intake was retained, but semantic planning failed closed.",
            }],
            "no_builder_invoked": True,
            "no_artifact_registered": True,
        }


def resume_text_project_run(
    pipeline, run_id: str, *, explicit_profile_path=None, profile_resolver=None,
    project_profile_adapter=None, project_root: str | Path | None = None,
    information_gap_loop=None, workflow_plan_adapter=None, request_mode="NEXT_STEP",
    context_store=None, semantic_transport=None, provider_registry=None,
    selected_model_candidate_id=None, model_catalog_path=None, planner=None,
) -> dict[str, Any]:
    """Continue a text-originated Run by its existing ID; never create a replacement Run."""
    try:
        run = _read_verified_text_run(pipeline, run_id)
    except KeyError:
        return {
            "status": "BLOCKED", "project_run_id": run_id,
            "blockers": [{"code": "PROJECT_RUN_NOT_FOUND", "message": "The requested Project Run does not exist."}],
            "project_run_created": False,
        }
    except Exception as exc:
        return {
            "status": "BLOCKED", "project_run_id": run_id,
            "blockers": [{
                "code": "TEXT_INTAKE_PROVENANCE_INVALID",
                "message": f"{type(exc).__name__}: this Run cannot be resumed because its original prompt provenance failed verification.",
            }],
            "project_run_created": False,
        }
    try:
        result = _process_text_run(
            pipeline, run_id, explicit_profile_path=explicit_profile_path,
            profile_resolver=profile_resolver,
            project_profile_adapter=project_profile_adapter, project_root=project_root,
            information_gap_loop=information_gap_loop,
            request_mode=request_mode, context_store=context_store, semantic_transport=semantic_transport,
            provider_registry=provider_registry, selected_model_candidate_id=selected_model_candidate_id,
            model_catalog_path=model_catalog_path, workflow_plan_adapter=workflow_plan_adapter, planner=planner,
        )
        result["project_run_created"] = False
        result["resumed_same_project_run"] = True
        return result
    except Exception as exc:
        return {
            "status": "BLOCKED",
            "project_id": run["project_id"],
            "project_run_id": run_id,
            "project_run_created": False,
            "resumed_same_project_run": True,
            "blockers": [{
                "code": "TEXT_INTAKE_PROCESSING_FAILED",
                "message": f"{type(exc).__name__}: same-Run resume failed closed.",
            }],
            "no_builder_invoked": True,
            "no_artifact_registered": True,
        }


__all__ = [
    "TEXT_INTAKE_SCHEMA_VERSION",
    "attach_semantic_intent_to_planning_input",
    "build_user_request_manifest",
    "load_callable_spec",
    "resume_text_project_run",
    "start_text_project_run",
    "validate_user_request_provenance",
]
