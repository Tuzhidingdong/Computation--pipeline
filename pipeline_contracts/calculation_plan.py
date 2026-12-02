"""Versioned, backend-neutral calculation plans and task projection."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

PLAN_SCHEMA_VERSION = "1.0"


class PlanValidationError(ValueError):
    def __init__(self, issues: list[str]):
        self.issues = tuple(issues)
        super().__init__("; ".join(issues))


def canonical_hash(value: Any) -> str:
    raw = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CalculationPlan:
    """A calculation request whose engine-specific contract belongs to its backend.

    `method` remains an opaque backend-owned mapping for compatibility with
    existing plan files. The core validates only the plan envelope, stage
    identity/dependencies, execution binding and registered backend contract.
    """

    schema_version: str
    plan_id: str
    title: str
    scientific_question: str
    project_root: str
    structure: Mapping[str, Any]
    method: Mapping[str, Any]
    calculations: tuple[Mapping[str, Any], ...]
    execution: Mapping[str, Any]
    analysis: Mapping[str, Any]
    quality_gates: Mapping[str, Any]
    retry_policy: Mapping[str, Any]
    metadata: Mapping[str, Any]

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "CalculationPlan":
        if not isinstance(raw, Mapping):
            raise PlanValidationError(["plan root must be a mapping"])
        return cls(
            str(raw.get("schema_version", "")),
            str(raw.get("plan_id", "")),
            str(raw.get("title", "")),
            str(raw.get("scientific_question", "")),
            str(raw.get("project_root", "")),
            dict(raw.get("structure") or {}),
            dict(raw.get("method") or {}),
            tuple(dict(item) for item in raw.get("calculations", [])),
            dict(raw.get("execution") or {}),
            dict(raw.get("analysis") or {}),
            dict(raw.get("quality_gates") or {}),
            dict(raw.get("retry_policy") or {}),
            dict(raw.get("metadata") or {}),
        )

    @classmethod
    def load(cls, path: str | Path) -> "CalculationPlan":
        source = Path(path)
        content = source.read_text(encoding="utf-8")
        if source.suffix.lower() == ".json":
            raw = json.loads(content)
        else:
            try:
                import yaml
            except ImportError as exc:
                raise PlanValidationError([
                    "YAML input requires PyYAML; JSON is supported without dependencies"
                ]) from exc
            raw = yaml.safe_load(content)
        return cls.from_mapping(raw)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "plan_id": self.plan_id,
            "title": self.title,
            "scientific_question": self.scientific_question,
            "project_root": self.project_root,
            "structure": dict(self.structure),
            "method": dict(self.method),
            "calculations": [dict(item) for item in self.calculations],
            "execution": dict(self.execution),
            "analysis": dict(self.analysis),
            "quality_gates": dict(self.quality_gates),
            "retry_policy": dict(self.retry_policy),
            "metadata": dict(self.metadata),
        }

    @property
    def sha256(self) -> str:
        return canonical_hash(self.as_dict())

    @property
    def input_backend_id(self) -> str:
        from .calculation_input import resolve_plan_backend_id
        return resolve_plan_backend_id(self)

    def validate(self, *, include_backend_plan: bool = True) -> list[str]:
        issues: list[str] = []
        for key, value in (
            ("plan_id", self.plan_id),
            ("title", self.title),
            ("scientific_question", self.scientific_question),
            ("project_root", self.project_root),
        ):
            if not value.strip():
                issues.append(f"{key} is required")
        if self.schema_version != PLAN_SCHEMA_VERSION:
            issues.append(f"schema_version must be {PLAN_SCHEMA_VERSION!r}")
        if not any(self.structure.get(key) for key in ("path", "uri", "artifact_id")):
            issues.append("structure.path, structure.uri or structure.artifact_id is required")
        if not self.calculations:
            issues.append("at least one calculation stage is required")
        stage_ids = [str(item.get("id", "")) for item in self.calculations]
        if len(set(stage_ids)) != len(stage_ids) or any(not item for item in stage_ids):
            issues.append("calculation stage IDs must be non-empty and unique")

        known_stage_ids = set(stage_ids)
        for index, stage in enumerate(self.calculations):
            operation = str(stage.get("operation") or "").strip()
            if not operation:
                issues.append(f"calculations[{index}].operation is required")
            dependencies = stage.get("depends_on", stage.get("dependencies", []))
            if not isinstance(dependencies, (list, tuple)):
                issues.append(f"calculations[{index}] dependencies must be a list")
            else:
                unknown = sorted(set(str(item) for item in dependencies) - known_stage_ids)
                if unknown:
                    issues.append(
                        f"calculations[{index}] references unknown stage dependency(s): "
                        + ", ".join(unknown)
                    )
                if str(stage.get("id")) in {str(item) for item in dependencies}:
                    issues.append(f"calculations[{index}] cannot depend on itself")

        if not self.execution.get("backend"):
            issues.append("execution.backend execution-adapter alias is required")
        if not isinstance(self.execution.get("resources"), Mapping) or not self.execution.get("resources"):
            issues.append("execution.resources reference is required")
        if not any(not item.get("depends_on", item.get("dependencies", [])) for item in self.calculations):
            issues.append("calculation dependency graph must contain at least one initial stage")

        graph: dict[str, list[str]] = {}
        for stage in self.calculations:
            stage_id = str(stage.get("id") or "")
            dependencies = stage.get("depends_on", stage.get("dependencies", []))
            graph[stage_id] = [str(item) for item in dependencies] if isinstance(dependencies, (list, tuple)) else []
        visit_state: dict[str, int] = {}

        def visit_stage(stage_id: str) -> None:
            state = visit_state.get(stage_id, 0)
            if state == 1:
                issues.append("calculation dependency graph contains a cycle at stage " + stage_id)
                return
            if state == 2:
                return
            visit_state[stage_id] = 1
            for dependency_id in graph.get(stage_id, []):
                if dependency_id in graph:
                    visit_stage(dependency_id)
            visit_state[stage_id] = 2

        for stage_id in graph:
            if visit_state.get(stage_id, 0) == 0:
                visit_stage(stage_id)

        if not isinstance(self.method, Mapping):
            issues.append("method must be an object owned by the selected input backend")
        if not isinstance(self.analysis, Mapping):
            issues.append("analysis must be an object")
        if not isinstance(self.quality_gates, Mapping):
            issues.append("quality_gates must be an object")
        try:
            retries = self.retry_policy.get("infrastructure_retries", 0)
            if isinstance(retries, bool) or int(retries) < 0:
                issues.append("retry_policy.infrastructure_retries cannot be negative")
        except (TypeError, ValueError, OverflowError):
            issues.append("retry_policy.infrastructure_retries must be an integer")

        # A single neutral dispatch point owns format, operation, method and
        # executable-version constraints. Unknown or ambiguous backends block.
        try:
            from .calculation_input import (
                CalculationInputError,
                get_calculation_input_backend,
                resolve_plan_backend_id,
            )
            backend_id = resolve_plan_backend_id(self)
            backend = get_calculation_input_backend(backend_id)
            unsupported = sorted({
                str(item.get("operation") or "")
                for item in self.calculations
                if str(item.get("operation") or "") not in backend.capability.operations
            })
            if unsupported:
                issues.append(
                    f"backend {backend_id!r} does not declare calculation operation(s): "
                    + ", ".join(unsupported)
                )
            if include_backend_plan:
                issues.extend(backend.validate_plan(self))
            else:
                supplied_input_validator = getattr(backend, "validate_supplied_input_plan", None)
                if callable(supplied_input_validator):
                    issues.extend(supplied_input_validator(self))
        except CalculationInputError as exc:
            issues.append(f"{exc.code}: {exc}")
        except Exception as exc:
            issues.append(
                f"input backend validation failed: {type(exc).__name__}: {exc}"
            )
        return issues

    def require_valid(self, *, include_backend_plan: bool = True) -> None:
        issues = self.validate(include_backend_plan=include_backend_plan)
        if issues:
            raise PlanValidationError(issues)


def compile_initial_tasks(
    plan: CalculationPlan, input_identity: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Compile initial DAG task(s) through the selected backend when required.

    The generic fallback supports simple backends that do not need a custom
    task projection. Engine-specific stage/task semantics are delegated to the
    backend plugin rather than encoded in this module.
    """
    plan.require_valid()
    from .calculation_input import get_calculation_input_backend, resolve_plan_backend_id
    plugin = get_calculation_input_backend(resolve_plan_backend_id(plan))
    compiler = getattr(plugin, "compile_initial_tasks", None)
    if callable(compiler):
        return compiler(plan, input_identity=input_identity)

    stage = next((
        item for item in plan.calculations
        if not item.get("depends_on", item.get("dependencies", []))
    ), None)
    if stage is None:
        raise PlanValidationError(["CalculationPlan has no initial stage without dependencies"])
    input_ref = dict(input_identity or plan.structure)
    parameters = {"stage": dict(stage), "resources": dict(plan.execution["resources"])}
    task_id = "task-" + canonical_hash({
        "plan": plan.sha256, "stage": stage, "input": input_ref, "parameters": parameters,
    })[:20]
    return [{
        "task_id": task_id,
        "stage_id": str(stage["id"]),
        "operation": str(stage["operation"]),
        "dependencies": [],
        "input": input_ref,
        "parameters": parameters,
        "parameter_hash": canonical_hash(parameters),
        "input_hash": canonical_hash(input_ref),
        "tool_version": str(stage.get("tool_version") or ""),
        "backend": str(plan.execution["backend"]),
        "input_backend_id": plugin.capability.backend_id,
        "resources": dict(plan.execution["resources"]),
        "expected_outputs": list(stage.get("outputs") or []),
        "status": "PENDING",
    }]


def compile_energy_task(
    plan: CalculationPlan,
    geo_task: Mapping[str, Any],
    optimized_artifact: Mapping[str, Any],
) -> dict[str, Any]:
    """Compatibility entry point; dependent task semantics belong to the plugin."""
    plan.require_valid()
    from .calculation_input import get_calculation_input_backend, resolve_plan_backend_id
    backend = get_calculation_input_backend(resolve_plan_backend_id(plan))
    compiler = getattr(backend, "compile_dependent_task", None)
    if not callable(compiler):
        raise PlanValidationError([
            f"backend {backend.capability.backend_id!r} does not declare dependent-task compilation"
        ])
    return compiler(plan, geo_task, optimized_artifact)
