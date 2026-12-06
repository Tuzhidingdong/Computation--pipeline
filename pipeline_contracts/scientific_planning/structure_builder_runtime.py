"""Trusted, version-pinned dispatch for versioned Structure plugin Builders.

The Manifest supplies scientific values only. It never supplies an import path,
callable name, or module to import. Entrypoints are loaded exclusively from the
validated, packaged StructurePluginRegistry catalogue.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import math
from pathlib import Path
import platform as platform_module
import re
from typing import Any, Callable, Mapping, Sequence


_REF_SCHEMA = "structure_builder_capability_ref/1.0.0"
_TRUSTED_MODULE_PREFIX = "pipeline_contracts.model_plugins.structure."
_SAFE_FUNCTION = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _canonical_sha(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _host_platform() -> str:
    value = platform_module.system().casefold()
    return {"windows": "win32", "linux": "linux", "darwin": "darwin"}.get(value, value)


def _normal_composition(value: Any) -> dict[str, int]:
    if not isinstance(value, Mapping) or not value:
        raise ValueError("ModelRecipe.composition must be an exact non-empty element-count mapping")
    result: dict[str, int] = {}
    for element, count in value.items():
        if not isinstance(element, str) or not element.strip():
            raise ValueError("composition element symbols must be non-empty strings")
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError("composition counts must be positive integers")
        result[element] = count
    return dict(sorted(result.items()))


def _exact_owner_decision_object_ref(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return the immutable approval ObjectRef without conflating it with decision_id."""
    approval_ref = record.get("approval_ref")
    if not isinstance(approval_ref, Mapping):
        return None
    object_id = str(approval_ref.get("object_id") or "").strip()
    digest = str(approval_ref.get("sha256") or "").lower()
    recorded_object_id = record.get("decision_record_id")
    if (
        approval_ref.get("object_type") != "LifecycleOwnerDecisionRecord"
        or not object_id
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
        or (
            recorded_object_id is not None
            and str(recorded_object_id).strip() != object_id
        )
    ):
        return None
    return approval_ref


def builder_scope_candidates(
    registry: Any,
    model_type: str,
    composition: Mapping[str, int] | None,
    geometry: str | None,
    *,
    platform: str | None = None,
) -> list[dict[str, Any]]:
    """Return available Builders matching the exact declared model/composition/geometry scope."""
    if not isinstance(model_type, str) or not model_type.strip():
        return []
    if not isinstance(composition, Mapping) or not composition or not isinstance(geometry, str) or not geometry.strip():
        return []
    wanted = _normal_composition(composition)
    host = platform or _host_platform()
    selected = []
    for row in registry.descriptors("BUILDER"):
        if model_type.upper() not in {str(x).upper() for x in row.get("model_types", [])}:
            continue
        element_scope = str(row.get("element_scope") or "ENUMERATED").upper()
        if element_scope == "ASE_PERIODIC_TABLE":
            try:
                from ase.data import atomic_numbers
                valid_elements = set(atomic_numbers)
            except Exception:
                valid_elements = set()
            if not set(wanted).issubset(valid_elements):
                continue
        elif "*" not in set(row.get("supported_elements") or []) and not set(wanted).issubset(set(row.get("supported_elements") or [])):
            continue
        composition_scope = str(row.get("composition_scope") or "ENUMERATED").upper()
        composition_policy = str(row.get("composition_scope_policy") or "EXACT_DECLARED")
        supported = [
            _normal_composition(item)
            for item in row.get("supported_compositions", [])
            if isinstance(item, Mapping)
        ]
        if (
            composition_scope != "ANY_VALID_COMPOSITION"
            and composition_policy != "ANY_VALID_COMPOSITION"
            and wanted not in supported
        ):
            continue
        if composition_policy == "UNARY_RUNTIME_COMPOSITION":
            if len(wanted) != 1 or "*" not in set(row.get("supported_elements") or []):
                continue
            element = next(iter(wanted))
            try:
                from ase.data import atomic_numbers
            except ImportError:
                continue
            if element not in atomic_numbers or atomic_numbers[element] <= 0:
                continue
        elif composition_scope != "ANY_VALID_COMPOSITION" and composition_policy != "ANY_VALID_COMPOSITION":
            if not set(wanted).issubset(set(row.get("supported_elements") or [])):
                continue
            supported = [
                _normal_composition(item)
                for item in row.get("supported_compositions", [])
                if isinstance(item, Mapping)
            ]
            if wanted not in supported:
                continue
        if geometry not in (row.get("geometry_types") or []):
            continue
        if host not in (row.get("platforms") or []):
            continue
        if row.get("applicability_status") != "VERIFIED_FOR_SCOPE":
            continue
        if row.get("execution_status") != "AVAILABLE":
            continue
        selected.append(dict(row))
    return selected


def builder_model_descriptors(registry: Any, model_type: str) -> list[dict[str, Any]]:
    """List available family declarations to expose their schema fields to the Planner."""
    return [
        dict(row) for row in registry.descriptors("BUILDER")
        if model_type.upper() in {str(x).upper() for x in row.get("model_types", [])}
        and row.get("applicability_status") == "VERIFIED_FOR_SCOPE"
        and row.get("execution_status") == "AVAILABLE"
    ]


def _implementation(row: Mapping[str, Any]) -> tuple[str, str, str]:
    entrypoint = row.get("entrypoint")
    if not isinstance(entrypoint, str) or entrypoint.count(":") != 1:
        raise ValueError("registered Builder entrypoint must be a trusted module:function declaration")
    module_name, function_name = entrypoint.split(":", 1)
    if (
        not module_name.startswith(_TRUSTED_MODULE_PREFIX)
        or not _SAFE_FUNCTION.fullmatch(function_name)
        or ".." in module_name.split(".")
    ):
        raise ValueError("registered Builder entrypoint is outside the trusted Structure plugin package")
    spec = importlib.util.find_spec(module_name)
    if spec is None or not isinstance(spec.origin, str):
        raise LookupError(f"registered Builder module {module_name!r} cannot be resolved")
    module_path = Path(spec.origin).resolve()
    package_root = Path(__file__).resolve().parents[1]
    try:
        module_path.relative_to(package_root)
    except ValueError as exc:
        raise ValueError("registered Builder module resolves outside pipeline_contracts") from exc
    if not module_path.is_file():
        raise LookupError("registered Builder module has no readable source file")
    digest = hashlib.sha256(module_path.read_bytes()).hexdigest()
    return module_name, function_name, digest


def make_builder_capability_ref(row: Mapping[str, Any]) -> dict[str, str]:
    """Pin descriptor identity, implementation bytes, and the parameter schema digest."""
    _, _, implementation_sha = _implementation(row)
    parameter_schema = row.get("parameter_schema")
    if not isinstance(parameter_schema, Mapping):
        raise ValueError("registered Builder parameter_schema must be an object")
    return {
        "schema_version": _REF_SCHEMA,
        "plugin_id": str(row["plugin_id"]),
        "capability_id": str(row["capability_id"]),
        "capability_version": str(row["capability_version"]),
        "implementation_version": "sha256:" + implementation_sha,
        "implementation_sha256": implementation_sha,
        "parameter_schema_sha256": _canonical_sha(parameter_schema),
    }


def select_structure_builder(
    registry: Any,
    *,
    model_type: str,
    composition: Mapping[str, int],
    geometry: str,
    parameters: Mapping[str, Any],
    platform: str | None = None,
    pinned_ref: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Resolve exactly one scope- and JSON-Schema-compatible registered Builder."""
    if not isinstance(parameters, Mapping):
        raise TypeError("Builder parameters must be a Mapping")
    scope = builder_scope_candidates(
        registry, model_type, composition, geometry, platform=platform,
    )
    if pinned_ref is not None:
        if not isinstance(pinned_ref, Mapping) or pinned_ref.get("schema_version") != _REF_SCHEMA:
            raise ValueError("builder_capability_ref has an unsupported schema_version")
        scope = [row for row in scope if (
            row.get("plugin_id") == pinned_ref.get("plugin_id")
            and row.get("capability_id") == pinned_ref.get("capability_id")
            and row.get("capability_version") == pinned_ref.get("capability_version")
        )]
        if not scope:
            raise LookupError("pinned Builder capability no longer resolves in the trusted registry for this exact target scope")
    if not scope:
        raise LookupError("no available, verified Structure Builder covers the exact model type, composition, geometry and platform")
    try:
        import jsonschema
    except ImportError as exc:
        raise RuntimeError("jsonschema is required for Structure Builder resolution") from exc
    accepted: list[dict[str, Any]] = []
    rejected: list[str] = []
    for row in scope:
        properties = row["parameter_schema"].get("properties") or {}
        candidate_parameters = {
            key: value for key, value in parameters.items() if key in properties
        }
        errors = sorted(
            jsonschema.Draft202012Validator(row["parameter_schema"]).iter_errors(candidate_parameters),
            key=lambda error: (list(error.absolute_path), error.message),
        )
        if errors:
            rejected.append(
                row["plugin_id"] + ": " + "; ".join(
                    f"{'.'.join(map(str, error.absolute_path)) or '<root>'}: {error.message}"
                    for error in errors[:6]
                )
            )
        else:
            accepted.append(row)
    if len(accepted) != 1:
        if not accepted:
            detail = " | ".join(rejected) or "no descriptor passed its parameter schema"
            raise ValueError("Builder parameters do not satisfy a unique registered capability: " + detail)
        raise LookupError(
            "Builder selection is ambiguous after exact scope and parameter-schema validation: "
            + ", ".join(str(row.get("plugin_id")) for row in accepted)
        )
    row = accepted[0]
    reference = make_builder_capability_ref(row)
    if pinned_ref is not None and dict(pinned_ref) != reference:
        raise ValueError("builder_capability_ref is stale or has been altered; descriptor, implementation or parameter schema changed")
    return row, reference


def _format_extension(format_id: str) -> str:
    return {"extxyz": ".extxyz", "xyz": ".xyz", "cif": ".cif", "poscar": ".vasp"}.get(format_id, "")


def _readback(path: Path, expected_composition: Mapping[str, int]) -> dict[str, Any]:
    try:
        from ase.io import read
    except ImportError as exc:
        raise RuntimeError("ASE is required for independent Structure Builder read-back") from exc
    frames = read(str(path), index=":")
    if not isinstance(frames, list):
        frames = [frames]
    if len(frames) != 1:
        raise ValueError(f"Builder output must contain exactly one structure frame; got {len(frames)}")
    atoms = frames[0]
    if len(atoms) < 1:
        raise ValueError("Builder output contains no atoms")
    positions = atoms.positions
    if not all(math.isfinite(float(value)) for value in positions.reshape(-1)):
        raise ValueError("Builder output contains non-finite Cartesian coordinates")
    cell = atoms.cell.array
    if not all(math.isfinite(float(value)) for value in cell.reshape(-1)):
        raise ValueError("Builder output contains a non-finite cell")
    observed: dict[str, int] = {}
    for symbol in atoms.get_chemical_symbols():
        observed[symbol] = observed.get(symbol, 0) + 1
    observed = dict(sorted(observed.items()))
    expected = dict(sorted(dict(expected_composition).items()))
    if observed != expected:
        raise ValueError(f"Builder read-back composition mismatch: expected {expected}, received {observed}")
    if [bool(value) for value in atoms.pbc.tolist()] != [False, False, False]:
        raise ValueError("finite-cluster Builder read-back must preserve PBC=false on every axis")
    return {
        "status": "PASS",
        "validator_id": "structure_builder_runtime.ase_readback",
        "frame_count": len(frames),
        "atom_count": len(atoms),
        "composition": observed,
        "coordinates_finite": True,
        "cell_finite": True,
        "pbc": [bool(value) for value in atoms.pbc.tolist()],
    }


def _validate_construction_parameter_sources(
    recipe: Mapping[str, Any],
    parameters: Mapping[str, Any],
    source_rows: Any,
    operation_descriptor_ref: Any = None,
) -> list[dict[str, Any]]:
    """Bind every Builder parameter to one exact Owner decision or same-Run evidence."""
    # The typed DAG dispatcher adds internal execution context to the argument
    # mapping. These are not scientific Builder parameters and never require
    # source rows; ignoring them must not hide a missing row for a real one.
    _internal_keys = {"model_recipe_context", "calculator", "calculator_provenance"}
    parameters = {
        key: value for key, value in dict(parameters).items()
        if key not in _internal_keys
    }
    if not isinstance(source_rows, list):
        raise ValueError("construction-step parameter_sources must be an explicit list")
    if not source_rows:
        raise ValueError("construction-step parameter_sources must not be empty")
    source_paths = [
        str(row.get("parameter_path") or "")
        for row in source_rows if isinstance(row, Mapping)
    ]
    uncovered = [
        key for key in parameters
        if not any(path == key or path.startswith(key + ".") for path in source_paths)
    ]
    if uncovered:
        raise ValueError(f"every Builder parameter requires explicit source provenance: {sorted(uncovered)}")

    def resolve_parameter_path(path: str) -> Any:
        value: Any = parameters
        for segment in path.split("."):
            if not segment or not isinstance(value, Mapping) or segment not in value:
                raise ValueError(f"Builder source parameter path {path!r} does not resolve through exact mapping keys")
            value = value[segment]
        return value

    owner_records = [
        row for row in (recipe.get("decision_records") or [])
        if isinstance(row, Mapping) and row.get("decision_id")
    ]
    owner_by_id: dict[str, list[Mapping[str, Any]]] = {}
    for record in owner_records:
        owner_by_id.setdefault(str(record.get("decision_id")), []).append(record)
    evidence_by_id = {
        str(row.get("evidence_id")): dict(row)
        for row in (recipe.get("source_evidence_refs") or [])
        if isinstance(row, Mapping) and row.get("evidence_id")
    }
    artifact_by_id = {}
    for collection_name in ("input_artifact_refs", "source_artifact_refs"):
        for row in recipe.get(collection_name, []) or []:
            if isinstance(row, Mapping):
                artifact_id = row.get("artifact_id") or row.get("object_id")
                if artifact_id:
                    artifact_by_id.setdefault(str(artifact_id), []).append(dict(row))
    seen_paths: set[str] = set()
    normalized: list[dict[str, Any]] = []
    project_id = str(recipe.get("project_id") or "")
    project_run_id = str(recipe.get("project_run_id") or "")
    target_id = str(recipe.get("target_id") or "")
    for index, raw in enumerate(source_rows):
        if not isinstance(raw, Mapping):
            raise ValueError(f"construction parameter source row {index} must be an object")
        row = dict(raw)
        name = str(row.get("parameter_path") or "")
        if not name or name in seen_paths:
            raise ValueError(f"construction parameter source row {index} has an absent or duplicate parameter_path")
        parameter_value = resolve_parameter_path(name)
        seen_paths.add(name)
        if row.get("value_sha256") != _canonical_sha(parameter_value):
            raise ValueError(f"construction parameter source {name!r} does not match its exact value SHA-256")
        source_kind = str(row.get("source_kind") or "").upper()
        if source_kind == "APPROVED_DECISION":
            decision_id = str(row.get("decision_id") or "")
            matches = owner_by_id.get(decision_id) or []
            if len(matches) != 1:
                raise ValueError(f"Builder parameter {name!r} must resolve to exactly one Owner DecisionRecord")
            record = matches[0]
            subject = str(record.get("subject") or "")
            expected_subject = str(
                row.get("decision_subject")
                or f"model_recipe.construction_steps.parameters.{name}"
            )
            source_refs = row.get("source_refs")
            requires_immutable_ref = (
                row.get("decision_subject") is not None
                and expected_subject != f"model_recipe.construction_steps.parameters.{name}"
            )
            if requires_immutable_ref or source_refs is not None:
                approval_ref = _exact_owner_decision_object_ref(record)
            else:
                raw_approval_ref = record.get("approval_ref")
                approval_ref = dict(raw_approval_ref) if isinstance(raw_approval_ref, Mapping) else None
            decision_sha = str(approval_ref.get("sha256") or "").lower() if isinstance(approval_ref, Mapping) else ""
            if (
                subject not in ({expected_subject, "model_recipe.composition"} if name == "composition" else {expected_subject})
                or record.get("status") != "APPROVED_BY_USER"
                or record.get("selected_value") != parameter_value
                or record.get("project_id") != project_id
                or record.get("project_run_id") != project_run_id
                or record.get("target_id") != target_id
                or not str(record.get("owner_identity") or "").strip()
                or record.get("owner_authority") not in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
                or record.get("requires_user_approval") is not False
                or (
                    (requires_immutable_ref or source_refs is not None)
                    and not isinstance(approval_ref, Mapping)
                )
                or (
                    requires_immutable_ref
                    and (
                        not isinstance(source_refs, list)
                        or len(source_refs) != 1
                        or not isinstance(source_refs[0], Mapping)
                        or dict(source_refs[0]) != dict(approval_ref)
                    )
                )
                or (
                    source_refs is not None and (
                        not isinstance(source_refs, list)
                        or len(source_refs) != 1
                        or not isinstance(source_refs[0], Mapping)
                        or dict(source_refs[0]) != dict(approval_ref)
                    )
                )
                or (
                    isinstance(approval_ref, Mapping)
                    and record.get("decision_record_id") is not None
                    and str(record.get("decision_record_id")) != str(approval_ref.get("object_id"))
                )
                or (
                    (requires_immutable_ref or source_refs is not None)
                    and (
                        len(decision_sha) != 64
                        or any(char not in "0123456789abcdef" for char in decision_sha)
                    )
                )
            ):
                raise ValueError(f"Builder parameter {name!r} is not bound to an exact approved same-Run Owner DecisionRecord")
            row["decision_subject"] = subject
            if isinstance(approval_ref, Mapping):
                row["decision_record_sha256"] = decision_sha
                row["decision_record_ref"] = dict(approval_ref)
        elif source_kind == "OPERATION_DEFAULT":
            if name != "vacuum_padding_per_side_angstrom":
                raise ValueError(f"Builder parameter {name!r} cannot use an operation default")
            from pipeline_contracts.model_plugins.structure.operation_policy import (
                load_operation_descriptor, operation_descriptor_ref as make_descriptor_ref,
            )
            descriptor_version = str(row.get("operation_descriptor_version") or "")
            descriptor = load_operation_descriptor("build_finite_metal_cluster", descriptor_version)
            registered_ref = make_descriptor_ref(descriptor)
            default = (descriptor.get("default_parameters") or {}).get(name)
            if not isinstance(default, Mapping):
                raise ValueError("the pinned finite-cluster OperationDescriptor no longer defines the vacuum default")
            if (
                row.get("operation_descriptor_id") != registered_ref.get("descriptor_id")
                or row.get("operation_descriptor_version") != registered_ref.get("descriptor_version")
                or row.get("operation_descriptor_sha256") != registered_ref.get("descriptor_sha256")
                or row.get("default_id") != default.get("default_id")
                or default.get("provenance_class") != "OPERATION_DEFAULT"
                or default.get("value") != parameter_value
                or row.get("value_sha256") != _canonical_sha(parameter_value)
            ):
                raise ValueError("finite-cluster vacuum operation default does not match the exact pinned descriptor and value SHA-256")
            if not isinstance(operation_descriptor_ref, Mapping) or dict(operation_descriptor_ref) != registered_ref:
                raise ValueError("ModelRecipe operation_descriptor_ref does not pin the exact Builder default descriptor")
            row["operation_descriptor_ref"] = registered_ref
        elif source_kind in {"MANIFEST_EVIDENCE", "PROJECT_PROFILE", "ARTIFACT_METADATA"}:
            evidence_ids = row.get("evidence_ids")
            if not isinstance(evidence_ids, list) or not evidence_ids or any(
                not isinstance(value, str) or not value.strip() for value in evidence_ids
            ) or len(evidence_ids) != len(set(evidence_ids)):
                raise ValueError(f"Builder parameter {name!r} has no unique exact evidence identifiers")
            if source_kind == "ARTIFACT_METADATA":
                for artifact_id in evidence_ids:
                    if not artifact_by_id.get(str(artifact_id)):
                        raise ValueError(f"Builder parameter {name!r} references an Artifact outside this ModelRecipe")
            else:
                for evidence_id in evidence_ids:
                    if not evidence_by_id.get(str(evidence_id)):
                        raise ValueError(f"Builder parameter {name!r} references Evidence outside this Project Run")
                expected_refs = [dict(evidence_by_id[str(evidence_id)]) for evidence_id in evidence_ids]
                source_refs = row.get("source_refs")
                if source_refs is not None and (
                    not isinstance(source_refs, list)
                    or [_canonical_sha(item) for item in source_refs]
                    != [_canonical_sha(item) for item in expected_refs]
                ):
                    raise ValueError(f"Builder parameter {name!r} source_refs do not exactly match same-Run EvidenceRefs")
                if name.endswith(".source_evidence_refs"):
                    actual_ids = [
                        str(item.get("evidence_id") or "")
                        for item in parameter_value if isinstance(item, Mapping)
                    ] if isinstance(parameter_value, list) else []
                    if (
                        not isinstance(parameter_value, list)
                        or actual_ids != evidence_ids
                        or [_canonical_sha(item) for item in parameter_value]
                        != [_canonical_sha(item) for item in expected_refs]
                        or not isinstance(source_refs, list)
                    ):
                        raise ValueError("the complete build request EvidenceRef collection is not exactly pinned to current same-Run source EvidenceRefs")
            row["evidence_refs"] = (
                [dict(evidence_by_id[str(evidence_id)]) for evidence_id in evidence_ids]
                if source_kind != "ARTIFACT_METADATA" else []
            )
        else:
            raise ValueError(f"Builder parameter {name!r} has unsupported or unresolved source_kind {source_kind!r}")
        normalized.append(row)
    covered_parameters = {
        key for key in parameters
        if any(path == key or path.startswith(key + ".") for path in seen_paths)
    }
    if covered_parameters != set(parameters):
        missing = sorted(set(parameters) - covered_parameters)
        raise ValueError(f"Builder parameters lack source provenance rows: {missing}")
    return normalized


def invoke_registered_structure_builder(
    recipe: Mapping[str, Any],
    step: Mapping[str, Any],
    *,
    output_dir: str | Path,
    registry: Any,
    custody_root: str | Path | None = None,
) -> dict[str, Any]:
    """Invoke the exact pinned registered Builder and preserve its original output bytes."""
    model_type = str(recipe.get("model_type") or "")
    composition = _normal_composition(recipe.get("composition"))
    parameters = step.get("parameters")
    if not isinstance(parameters, Mapping):
        raise ValueError("construction step parameters must be an object")
    geometry = parameters.get("geometry_type", parameters.get("geometry", parameters.get("shape")))
    if not isinstance(geometry, str) or not geometry.strip():
        raise ValueError("Builder parameters must include the source-backed geometry selector (geometry_type or geometry)")
    descriptor, pin = select_structure_builder(
        registry,
        model_type=model_type,
        composition=composition,
        geometry=geometry,
        parameters=parameters,
        pinned_ref=step.get("builder_capability_ref"),
    )
    module_name, function_name, implementation_sha = _implementation(descriptor)
    module = importlib.import_module(module_name)
    builder = getattr(module, function_name, None)
    if not callable(builder):
        raise TypeError("registered Builder entrypoint does not resolve to a callable")
    format_id = descriptor.get("output_format")
    if not isinstance(format_id, str) or not format_id:
        raise ValueError("registered Builder descriptor must declare output_format")
    extension = _format_extension(format_id)
    if not extension:
        raise ValueError(f"no safe filename extension is registered for Builder format {format_id!r}")
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = root / ("structure" + extension)
    if target.exists():
        raise FileExistsError("Builder output path already exists; existing files are never overwritten")

    # Builder execution receives a flattened, immutable view of ModelRecipe
    # plus the exact registered construction-step parameters. The original
    # Recipe remains embedded for downstream provenance and re-validation.
    builder_recipe = dict(recipe)
    builder_recipe.update(dict(parameters))
    builder_recipe["model_recipe"] = dict(recipe)
    builder_recipe["construction_parameters"] = dict(parameters)
    validated_parameter_sources = _validate_construction_parameter_sources(
        recipe, parameters, step.get("parameter_sources"),
        step.get("operation_descriptor_ref"),
    )
    builder_recipe["construction_parameter_sources"] = validated_parameter_sources
    builder_recipe["operation_descriptor_ref"] = (
        dict(step["operation_descriptor_ref"])
        if isinstance(step.get("operation_descriptor_ref"), Mapping) else None
    )
    canonical_recipe_sha = _canonical_sha(dict(recipe))
    declared_recipe_sha = str(step.get("recipe_sha256") or canonical_recipe_sha).lower()
    if declared_recipe_sha != canonical_recipe_sha:
        raise ValueError("construction-step recipe SHA-256 does not match the exact ModelRecipe mapping")
    builder_recipe["model_recipe_sha256"] = canonical_recipe_sha
    builder_recipe["construction_parameters_sha256"] = _canonical_sha(dict(parameters))
    builder_recipe["construction_parameter_sources_sha256"] = _canonical_sha(validated_parameter_sources)
    builder_recipe["construction_step_id"] = str(step.get("step_id") or "")
    decision_rows = [
        row for row in (recipe.get("decision_records") or [])
        if isinstance(row, Mapping)
        and row.get("subject") == "model_recipe.construction_mode"
    ]
    if len(decision_rows) != 1:
        raise ValueError("exactly one Owner construction-mode DecisionRecord is required before finite-cluster Builder invocation")
    owner_decision = decision_rows[0]
    approval_ref = _exact_owner_decision_object_ref(owner_decision)
    approval_sha = str(approval_ref.get("sha256") or "").lower() if isinstance(approval_ref, Mapping) else ""
    if not (
        owner_decision.get("status") == "APPROVED_BY_USER"
        and owner_decision.get("selected_value") == "OWNER_APPROVED_BUILDER_GENERATION"
        and owner_decision.get("project_id") == recipe.get("project_id")
        and owner_decision.get("project_run_id") == recipe.get("project_run_id")
        and owner_decision.get("target_id") == recipe.get("target_id")
        and str(owner_decision.get("owner_identity") or "").strip()
        and owner_decision.get("owner_authority") in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
        and owner_decision.get("requires_user_approval") is False
        and isinstance(approval_ref, Mapping)
        and len(approval_sha) == 64
        and all(char in "0123456789abcdef" for char in approval_sha)
    ):
        raise ValueError("Owner construction DecisionRecord is not exact Project/Run/target-bound with a SHA-256 approval receipt")
    builder_recipe["owner_construction_decision"] = {
        "decision_id": owner_decision.get("decision_id"),
        "decision_record_id": approval_ref.get("object_id"),
        "subject": owner_decision.get("subject"),
        "selected_value": owner_decision.get("selected_value"),
        "project_id": owner_decision.get("project_id"),
        "project_run_id": owner_decision.get("project_run_id"),
        "target_id": owner_decision.get("target_id"),
        "owner_identity": owner_decision.get("owner_identity"),
        "owner_authority": owner_decision.get("owner_authority"),
        "requires_user_approval": owner_decision.get("requires_user_approval"),
        "applicable_scope": owner_decision.get("applicable_scope"),
        "decision_sha256": approval_sha,
        "approval_ref": dict(approval_ref),
    }
    result = builder(recipe=builder_recipe, output_path=target)
    if not isinstance(result, Mapping):
        raise TypeError("registered Builder must return a Mapping")
    status = str(result.get("status") or "").upper()
    if status not in {"STRUCTURE_BUILT_FOR_REVIEW", "STRUCTURE_BUILT", "VALIDATED_INITIAL_STRUCTURE"}:
        raise RuntimeError(
            f"registered Builder {descriptor['plugin_id']} did not return a successful structure status: "
            f"{status or result.get('errors') or result.get('reason')} "
            f"decision_required={result.get('decision_required')}"
        )
    output_record = result.get("output_record")
    if not isinstance(output_record, Mapping):
        raise ValueError("registered Builder result must include output_record with path and sha256")
    output_path_value = output_record.get("path")
    if not isinstance(output_path_value, str) or not output_path_value.strip():
        raise ValueError("Builder output_record.path is required")
    declared_output_path = Path(output_path_value).expanduser()
    if target.is_symlink() or declared_output_path.is_symlink():
        raise ValueError("Builder output path must not be a symlink")
    actual_path = declared_output_path.resolve()
    try:
        actual_path.relative_to(root)
    except ValueError as exc:
        raise ValueError("Builder output path escaped its assigned step directory") from exc
    if actual_path != target.resolve() or not actual_path.is_file():
        raise ValueError("Builder must write the exact output path assigned by the Pipeline")
    actual_sha = hashlib.sha256(actual_path.read_bytes()).hexdigest()
    declared_hashes = [
        output_record.get("sha256"),
        (result.get("provenance") or {}).get("output_sha256")
        if isinstance(result.get("provenance"), Mapping) else None,
    ]
    declared_hashes = [value.lower() for value in declared_hashes if isinstance(value, str)]
    if not declared_hashes or any(value != actual_sha for value in declared_hashes):
        raise ValueError("Builder output SHA-256 is missing or does not match the exact output bytes")
    returned_format = output_record.get("format_id")
    if not isinstance(returned_format, str) or returned_format != format_id:
        raise ValueError("Builder output_record must declare the exact registered output_format")
    declared_size = output_record.get("size_bytes")
    if isinstance(declared_size, bool) or not isinstance(declared_size, int) or declared_size != actual_path.stat().st_size:
        raise ValueError("Builder output_record.size_bytes does not match the exact output bytes")
    independent_readback = _readback(actual_path, composition)
    from .structure_validators import validate_finite_cluster_build_readback
    finite_cluster_validation = validate_finite_cluster_build_readback(
        {
            "model_recipe": dict(recipe),
            "model_recipe_sha256": canonical_recipe_sha,
            "construction_parameters": dict(parameters),
            "construction_parameter_sources": validated_parameter_sources,
            "operation_descriptor_ref": step.get("operation_descriptor_ref"),
            "shape": parameters.get("shape", parameters.get("geometry", parameters.get("geometry_type"))),
            "project_id": recipe.get("project_id"),
            "project_run_id": recipe.get("project_run_id"),
            "target_id": recipe.get("target_id"),
            "expected_composition": composition,
            "output_record": {
                "path": str(actual_path),
                "format_id": returned_format,
                "sha256": actual_sha,
                "size_bytes": declared_size,
            },
        },
        output_dir=root / "finite-cluster-validation",
    )
    if finite_cluster_validation.get("status") != "PASS":
        raise ValueError(
            "independent finite-cluster Builder Validator did not pass: "
            + json.dumps({
                "status": finite_cluster_validation.get("status"),
                "violations": finite_cluster_validation.get("violations"),
                "blockers": finite_cluster_validation.get("blockers"),
            }, ensure_ascii=False, sort_keys=True)
        )
    plugin_validation = result.get("validation")
    if isinstance(plugin_validation, Mapping) and str(plugin_validation.get("status") or "").upper() in {"FAIL", "FAILED", "ERROR"}:
        raise ValueError("registered Builder's own validation report indicates failure")
    from .structure_builder_handoff import write_pipeline_generated_structure_handoff
    handoff = write_pipeline_generated_structure_handoff(
        actual_path,
        custody_root=custody_root or (root / "structure-custody"),
        project_id=recipe.get("project_id"),
        project_run_id=recipe.get("project_run_id"),
        target_id=recipe.get("target_id"),
        format_id=returned_format,
        expected_composition=composition,
        recipe_id=str(recipe.get("recipe_id") or ""),
        step_id=str(step.get("step_id") or ""),
        builder_provenance={
            "plugin_id": str(descriptor["plugin_id"]),
            "capability_id": str(descriptor["capability_id"]),
            "capability_version": str(descriptor["capability_version"]),
            "implementation_sha256": implementation_sha,
            "parameter_schema_sha256": pin["parameter_schema_sha256"],
            "owner_construction_decision": builder_recipe["owner_construction_decision"],
            "model_recipe_sha256": builder_recipe["model_recipe_sha256"],
            "construction_parameter_sources_sha256": _canonical_sha(validated_parameter_sources),
            "finite_cluster_validation_report_id": finite_cluster_validation.get("report_id"),
            "finite_cluster_validation_report_sha256": finite_cluster_validation.get("output_report_sha256"),
            "finite_cluster_validation_report_file_sha256": finite_cluster_validation.get("report_file_sha256"),
            "construction_parameters_sha256": hashlib.sha256(
                json.dumps(dict(parameters), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            ).hexdigest(),
        },
    )
    return {
        **handoff,
        "builder_output_path": str(actual_path),
        "builder_result": dict(result),
        "builder_capability_ref": pin,
        "descriptor": dict(descriptor),
        "independent_readback": independent_readback,
        "finite_cluster_validation_report": finite_cluster_validation,
    }


def register_structure_artifact(
    registrar: Callable[..., Mapping[str, Any]],
    artifact: Mapping[str, Any],
    validation_report: Mapping[str, Any],
    run_binding: Mapping[str, Any],
    *,
    custody_root: str | Path,
) -> dict[str, Any]:
    """Invoke the public #256 registrar with the immutable three-Mapping contract."""
    if not callable(registrar):
        raise TypeError("structure_artifact_registrar must be callable")
    if not all(isinstance(value, Mapping) for value in (artifact, validation_report, run_binding)):
        raise TypeError("#256 requires StructureArtifact, validation report and Run/target binding Mappings")
    from .structure_builder_handoff import verify_structure_builder_handoff
    expected_scope = {
        "project_id": artifact.get("project_id"),
        "project_run_id": artifact.get("project_run_id"),
        "target_id": artifact.get("target_id"),
    }
    verified = verify_structure_builder_handoff(
        artifact, validation_report, run_binding,
        custody_root=custody_root, expected_scope=expected_scope,
    )
    details_method = getattr(registrar, "register_with_provenance", None)
    if callable(details_method):
        details = details_method(
            verified["artifact"], verified["validation_report"], verified["binding"]
        )
        if not isinstance(details, Mapping):
            raise TypeError("#256 register_with_provenance must return a Mapping")
        reference = details.get("object_ref")
        provenance = details.get("provenance")
        expected_provenance = {
            **verified["scope"],
            "source_type": verified["artifact"]["source_type"],
            "structure_artifact_id": verified["artifact"]["artifact_id"],
            "source_sha256": verified["artifact"]["sha256"],
            "validation_report_id": verified["validation_report"]["report_id"],
            "validation_report_sha256": verified["validation_report"]["report_sha256"],
            "binding_id": verified["binding"]["binding_id"],
            "binding_sha256": verified["binding"]["binding_sha256"],
            "derived_structure_sha256": verified["validation_report"]["derived_structure_sha256"],
            "structure_fingerprint_sha256": verified["validation_report"]["structure_fingerprint_sha256"],
        }
        if not isinstance(provenance, Mapping) or any(
            provenance.get(key) != value for key, value in expected_provenance.items()
        ):
            raise ValueError("#256 registrar provenance does not preserve the exact custody/report/Run identity")
    else:
        details = None
        reference = registrar(
            verified["artifact"], verified["validation_report"], verified["binding"]
        )
    required = {"object_type", "object_id", "schema_version", "sha256"}
    if not isinstance(reference, Mapping) or set(reference) != required:
        raise ValueError("#256 registrar must return exactly the canonical four-field DataAnalysisArtifact ObjectRef")
    if (
        reference.get("object_type") != "DataAnalysisArtifact"
        or not isinstance(reference.get("object_id"), str) or not reference["object_id"].strip()
        or not isinstance(reference.get("schema_version"), str) or not reference["schema_version"].strip()
        or reference.get("sha256") != verified["artifact"]["sha256"]
    ):
        raise ValueError("#256 registrar ObjectRef does not identify the exact original StructureArtifact bytes")
    # The #256 callable already performs this resolver read-back. Recheck the exposed
    # public API when available; this validates only and never registers a second copy.
    api = getattr(registrar, "data_analysis_api", None)
    project_root = getattr(registrar, "data_analysis_project_root", None)
    if api is not None and project_root is not None:
        record = api.read_artifact_record(project_root, reference["object_id"])
        path = Path(api.resolve_artifact_path(project_root, reference["object_id"])).expanduser().resolve(strict=True)
        path.relative_to(Path(project_root).expanduser().resolve(strict=True))
        if (
            not isinstance(record, Mapping)
            or record.get("artifact_id") != reference["object_id"]
            or record.get("sha256") != verified["artifact"]["sha256"]
            or record.get("size_bytes") != verified["artifact"]["size_bytes"]
            or not path.is_file()
            or path.stat().st_size != verified["artifact"]["size_bytes"]
            or hashlib.sha256(path.read_bytes()).hexdigest() != verified["artifact"]["sha256"]
        ):
            raise ValueError("#256 canonical ObjectRef failed independent Data_analysis record/byte read-back")
    return dict(reference)
