"""Strict MethodPlan -> existing CalculationPlan v1.0 projection."""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Mapping

from pipeline_contracts.calculation_plan import CalculationPlan, PlanValidationError
from .bundle import canonical_sha256, object_ref
from .engines import to_cp2k_calculation_plan_method
from .execution_modes import agent_a_execution_mode

def _field_record(fields: Mapping[str, Any], name: str) -> dict:
    cursor: Any = fields.get(name)
    if not isinstance(cursor, Mapping):
        cursor = fields
        for part in name.split("."):
            if not isinstance(cursor, Mapping) or part not in cursor:
                cursor = None
                break
            cursor = cursor[part]
    if not isinstance(cursor, Mapping):
        raise PlanValidationError([f"MethodPlan.agent_a_field_records.{name} is missing"])
    required = ("value", "provenance", "source_ref", "rationale", "applicability",
                "uncertainty", "approval_required", "status")
    missing = [key for key in required if key not in cursor]
    if missing:
        raise PlanValidationError([
            f"MethodPlan.agent_a_field_records.{name} missing provenance fields: {', '.join(missing)}"
        ])
    status = str(cursor.get("status") or "").upper()
    if status in {"MISSING", "PROPOSED", "CONFLICT", "NEEDS_DECISION", "BLOCKED",
                  "DECLARED_UNVERIFIED", "UNRESOLVED", "INVALID_DECLARATION"}:
        raise PlanValidationError([f"MethodPlan.agent_a_field_records.{name} is not source-resolved ({status})"])
    if cursor.get("approval_required") is True:
        raise PlanValidationError([f"MethodPlan.agent_a_field_records.{name} still requires user approval"])
    source_ref = str(cursor.get("source_ref") or "").strip()
    # Engine applicability is not a science parameter source, and cannot satisfy
    # CalculationPlan requirements unless Agent A marked it NOT_APPLICABLE.
    if status != "NOT_APPLICABLE" and not source_ref:
        raise PlanValidationError([f"MethodPlan.agent_a_field_records.{name} has no source_ref"])
    if cursor.get("value") is None and status != "NOT_APPLICABLE":
        raise PlanValidationError([f"MethodPlan.agent_a_field_records.{name} has no source-backed value"])
    return dict(cursor)


def _get_fields(method_plan: Mapping[str, Any]) -> Mapping[str, Any]:
    fields = method_plan.get("agent_a_field_records")
    if not isinstance(fields, Mapping):
        raise PlanValidationError(["MethodPlan.agent_a_field_records must retain Agent A's exact field records"])
    return fields


def project_method_fields(method_plan: Mapping[str, Any]) -> tuple[dict, dict]:
    fields = _get_fields(method_plan)
    method: dict[str, Any] = {}
    provenance: dict[str, Any] = {}
    issues: list[str] = []
    for source_name, target_name in FIELD_MAP.items():
        try:
            record = _field_record(fields, source_name)
            method[target_name] = deepcopy(record["value"])
            provenance[target_name] = record
        except PlanValidationError as exc:
            issues.extend(exc.issues)
    scf = {}
    for source_name, target_name in (
        ("scf.method", "method"), ("scf.eps_scf", "eps_scf"), ("scf.max_scf", "max_scf")
    ):
        try:
            record = _field_record(fields, source_name)
            scf[target_name] = deepcopy(record["value"])
            provenance["scf." + target_name] = record
        except PlanValidationError as exc:
            issues.extend(exc.issues)
    method["scf"] = scf

    try:
        periodicity_record = _field_record(fields, "periodicity")
        provenance["periodicity"] = periodicity_record
    except PlanValidationError as exc:
        issues.extend(exc.issues)
    if issues:
        raise PlanValidationError(issues)
    return method, {"field_provenance": provenance}


def _parameter_value(resource_values: Mapping[str, Any], name: str, *, allow_na: bool = False) -> Any:
    record = resource_values.get(name)
    if not isinstance(record, Mapping):
        raise PlanValidationError([f"ExecutionPlan.resource_profile.values.{name} is missing"])
    status = str(record.get("status") or "")
    if status == "NOT_APPLICABLE" and allow_na:
        return None
    if status != "EVIDENCED" or record.get("value") is None:
        raise PlanValidationError([f"ExecutionPlan.resource_profile.values.{name} is not source-resolved"])
    if not record.get("source_ref") or not record.get("source_evidence_refs"):
        raise PlanValidationError([f"ExecutionPlan.resource_profile.values.{name} has no source evidence"])
    return deepcopy(record["value"])



_ENGINE_OPERATIONS = {
    "cp2k": {"cp2k.geo_opt", "cp2k.energy"},
    "orca": {"orca.sp", "orca.opt", "orca.freq"},
    "lammps": {"lammps.minimize", "lammps.nvt", "lammps.npt"},
}
_STRUCTURE_OPERATION_COMPATIBILITY = {
    "FINITE_CLUSTER": sorted(_ENGINE_OPERATIONS["orca"] | _ENGINE_OPERATIONS["lammps"]),
    "COORDINATION_COMPLEX": sorted(_ENGINE_OPERATIONS["orca"] | _ENGINE_OPERATIONS["lammps"]),
    "USER_SUPPLIED_STRUCTURE": sorted(_ENGINE_OPERATIONS["orca"] | _ENGINE_OPERATIONS["lammps"]),
    "MOLECULE": sorted(_ENGINE_OPERATIONS["orca"] | _ENGINE_OPERATIONS["lammps"]),
    "PERIODIC_SLAB": sorted(_ENGINE_OPERATIONS["lammps"]),
    "PERIODIC_BULK": sorted(_ENGINE_OPERATIONS["lammps"]),
}


def _normalize_engine_name(value: Any) -> str:
    token = str(value or "").strip().casefold()
    if token not in _ENGINE_OPERATIONS:
        raise PlanValidationError([
            "engine_name must explicitly select one of cp2k, orca or lammps; "
            f"got {token or 'MISSING'} (engine fallback is disabled)"
        ])
    return token


def _selected_engine_name(engine_name: str | None, method_plan: Mapping[str, Any]) -> str:
    if engine_name is not None:
        selected = _normalize_engine_name(engine_name)
        engine_record = method_plan.get("engine")
        declared = (
            engine_record.get("engine_id") or engine_record.get("engine_name")
            if isinstance(engine_record, Mapping) else None
        )
        if declared:
            declared_token = str(declared).strip().casefold()
            if declared_token != selected:
                raise PlanValidationError([
                    f"explicit engine_name {selected!r} conflicts with MethodPlan engine {declared!r}"
                ])
        return selected
    engine_record = method_plan.get("engine")
    if isinstance(engine_record, Mapping):
        declared = engine_record.get("engine_id") or engine_record.get("engine_name")
        if declared:
            return _normalize_engine_name(declared)
    raise PlanValidationError([
        "engine_name is required when MethodPlan has no explicit engine binding; CP2K is not inferred"
    ])


def _explicit_method_parameters(method_plan: Mapping[str, Any]) -> dict[str, Any]:
    """Read explicit engine parameters without filling scientific defaults."""
    result: dict[str, Any] = {}
    for key in ("calculation_parameters", "method_parameters", "engine_parameters", "parameters", "method", "md_profile", "lammps_profile", "lammps"):
        candidate = method_plan.get(key)
        if isinstance(candidate, Mapping):
            result.update(deepcopy(dict(candidate)))
            break
    aliases = {
        "functional": ("functional", "xc_functional", "electronic_method", "xc"),
        "basis_set": ("basis_set", "basis"),
        "charge": ("charge", "total_charge"),
        "multiplicity": ("multiplicity", "spin_multiplicity"),
        "solvent": ("solvent", "solvent_name"),
        "solvation_model": ("solvation_model", "solvent_model"),
        "orca_version_dialect": ("orca_version_dialect", "version_dialect"),
        "maxcore_mb": ("maxcore_mb",),
        "max_scf_iterations": ("max_scf_iterations", "max_scf"),
    }
    fields = method_plan.get("agent_a_field_records")
    if isinstance(fields, Mapping):
        for target, names in aliases.items():
            if target in result:
                continue
            for name in names:
                try:
                    record = _field_record(fields, name)
                except PlanValidationError:
                    continue
                if str(record.get("status") or "").upper() == "NOT_APPLICABLE":
                    continue
                result[target] = deepcopy(record.get("value"))
                break
    for target, names in aliases.items():
        if target in result:
            continue
        for name in names:
            if name in method_plan and method_plan.get(name) is not None:
                result[target] = deepcopy(method_plan[name])
                break
    return result


def _required_parameter(parameters: Mapping[str, Any], name: str, *aliases: str) -> Any:
    for key in (name, *aliases):
        value = parameters.get(key)
        if value is not None and (not isinstance(value, str) or value.strip()):
            return deepcopy(value)
    raise PlanValidationError([f"explicit MethodPlan parameter {name!r} is required for selected engine"])


def _structure_candidates(container: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    for key in ("structure", "structure_data", "structure_mapping", "geometry", "candidate_structure",
                "validated_structure", "model_geometry"):
        value = container.get(key)
        if isinstance(value, Mapping):
            rows.append(value)
    validation = container.get("validation_contract")
    if isinstance(validation, Mapping):
        for key in ("structure", "structure_data", "geometry"):
            value = validation.get(key)
            if isinstance(value, Mapping):
                rows.append(value)
    return rows


def _structure_has_coordinates(value: Mapping[str, Any]) -> bool:
    elements = value.get("elements") or value.get("species")
    positions = value.get("positions") or value.get("coordinates") or value.get("positions_angstrom")
    atoms = value.get("atoms")
    return (
        isinstance(elements, (list, tuple)) and bool(elements)
        and isinstance(positions, (list, tuple)) and len(elements) == len(positions)
    ) or (isinstance(atoms, (list, tuple)) and bool(atoms))


def _normalize_engine_structure(
    model_recipe: Mapping[str, Any], approved_artifact: Mapping[str, Any], engine_name: str,
) -> tuple[dict[str, Any], str]:
    candidates = _structure_candidates(approved_artifact) + _structure_candidates(model_recipe)
    for container in (approved_artifact, model_recipe):
        if _structure_has_coordinates(container):
            candidates.append(container)
    source = next((item for item in candidates if _structure_has_coordinates(item)), None)
    if source is None:
        raise PlanValidationError([
            "approved frontend structure must expose explicit atom coordinates; "
            "an artifact id/SHA alone cannot be converted into ORCA/LAMMPS coordinates"
        ])
    structure = deepcopy(dict(source))
    if "elements" not in structure and isinstance(structure.get("species"), (list, tuple)):
        structure["elements"] = list(structure["species"])
    if "positions" not in structure:
        positions = structure.get("positions_angstrom", structure.get("coordinates"))
        if positions is not None:
            structure["positions"] = deepcopy(positions)
    structure_metadata = structure.get("metadata") if isinstance(structure.get("metadata"), Mapping) else {}
    structure_type_family = str(structure.get("structure_type") or "").strip().upper().replace("-", "_")
    if structure_type_family in {"FINITE_CLUSTER", "COORDINATION_COMPLEX", "MOLECULE"}:
        structure_type_family = structure_type_family
    else:
        structure_type_family = None
    family_value = (
        structure.get("model_family") or structure.get("system_type")
        or structure_metadata.get("model_family") or structure_metadata.get("model_type")
        or model_recipe.get("model_family") or model_recipe.get("model_type")
        or approved_artifact.get("model_family") or approved_artifact.get("model_type")
        or structure_type_family
    )
    family = str(family_value or "").strip().upper().replace("-", "_")
    if not family:
        raise PlanValidationError(["frontend structure must explicitly declare model_family/model_type"])
    aliases = {
        "FINITECLUSTER": "FINITE_CLUSTER",
        "COORDINATIONCOMPLEX": "COORDINATION_COMPLEX",
        "USER_SUPPLIED": "USER_SUPPLIED_STRUCTURE",
        "USER_SUPPLIED_STRUCTURE": "USER_SUPPLIED_STRUCTURE",
    }
    family = aliases.get(family, family)
    if engine_name == "orca":
        if family in {"PERIODIC_SLAB", "PERIODIC_BULK", "PERIODIC"}:
            raise PlanValidationError([
                f"ORCA does not support periodic model family {family}; refusing cross-engine fallback"
            ])
        if family not in {"MOLECULE", "FINITE_CLUSTER", "COORDINATION_COMPLEX", "USER_SUPPLIED_STRUCTURE"}:
            raise PlanValidationError([f"ORCA does not support model family {family!r}"])
    elif engine_name == "lammps" and family not in {
        "FINITE_CLUSTER", "COORDINATION_COMPLEX", "USER_SUPPLIED_STRUCTURE", "MOLECULE",
        "PERIODIC_SLAB", "PERIODIC_BULK",
    }:
        raise PlanValidationError([f"LAMMPS route requires an explicit supported model family; got {family!r}"])

    pbc = structure.get("pbc", structure.get("periodic_boundary_conditions"))
    periodicity = structure.get("periodicity", structure.get("cell_periodicity"))
    if engine_name == "orca":
        if pbc is not None:
            if isinstance(pbc, (list, tuple)):
                periodic = any(
                    (str(item).strip().casefold() not in {"", "0", "false", "none", "no"})
                    if isinstance(item, str) else bool(item)
                    for item in pbc
                )
            elif isinstance(pbc, str):
                periodic = pbc.strip().casefold() not in {"", "0", "false", "none", "no", "nonperiodic"}
            else:
                periodic = bool(pbc)
            if periodic:
                raise PlanValidationError(["ORCA input cannot be compiled from periodic frontend coordinates"])
            structure["pbc"] = [False, False, False]
        elif periodicity is not None:
            token = str(periodicity).strip().upper().replace("_", "-")
            if token not in {"NONE", "0", "FALSE", "NONPERIODIC", "NON-PERIODIC"}:
                raise PlanValidationError(["ORCA requires explicitly non-periodic structure metadata"])
            structure["pbc"] = [False, False, False]
        elif family in {"FINITE_CLUSTER", "COORDINATION_COMPLEX", "MOLECULE"}:
            # These model families are defined by their registered structure
            # descriptors as isolated finite geometries. Imported user data
            # must retain its explicit PBC declaration instead.
            structure["pbc"] = [False, False, False]
        else:
            raise PlanValidationError(["ORCA requires explicit non-periodic structure metadata"])
        structure["periodicity"] = "NONE"
        structure["model_family"] = "MOLECULE" if family == "MOLECULE" else "FINITE_CLUSTER"
    else:
        if pbc is not None and not isinstance(pbc, (list, tuple)):
            structure["pbc"] = [bool(pbc)] * 3
        elif pbc is not None:
            structure["pbc"] = list(pbc)
        structure["model_family"] = family

    if engine_name == "lammps":
        cell = structure.get("cell")
        if not isinstance(cell, Mapping) or not isinstance(cell.get("bounds"), (list, tuple)):
            raw_cell = structure.get("cell_angstrom")
            if raw_cell is None and isinstance(cell, Mapping):
                raw_cell = cell.get("vectors") or cell.get("matrix")
            if isinstance(raw_cell, (list, tuple)) and len(raw_cell) == 3:
                try:
                    matrix = [[float(component) for component in vector] for vector in raw_cell]
                except (TypeError, ValueError, OverflowError):
                    matrix = []
                if len(matrix) == 3 and all(len(vector) == 3 for vector in matrix):
                    off_diagonal = [
                        matrix[row][column] for row in range(3) for column in range(3) if row != column
                    ]
                    if any(abs(item) > 1.0e-10 for item in off_diagonal):
                        raise PlanValidationError([
                            "LAMMPS structure export currently requires an explicit orthorhombic cell; "
                            "triclinic/rotated cells are not silently approximated"
                        ])
                    lengths = [matrix[index][index] for index in range(3)]
                    if any(item <= 0 for item in lengths):
                        raise PlanValidationError(["LAMMPS cell vectors must have positive orthorhombic lengths"])
                    structure["cell"] = {"bounds": [[0.0, item] for item in lengths]}
        cell = structure.get("cell")
        if not isinstance(cell, Mapping) or not isinstance(cell.get("bounds"), (list, tuple)):
            if isinstance(structure.get("bounds"), (list, tuple)):
                structure["cell"] = {"bounds": deepcopy(structure["bounds"])}
            else:
                raise PlanValidationError(["LAMMPS frontend structure requires explicit orthorhombic cell.bounds"])

    declared_operations = (
        structure.get("compatible_calculation_operations")
        if "compatible_calculation_operations" in structure
        else model_recipe.get("compatible_calculation_operations")
    )
    registered_operations = set(_STRUCTURE_OPERATION_COMPATIBILITY.get(family, []))
    if declared_operations is None:
        compatible_operations = sorted(registered_operations)
    else:
        if not isinstance(declared_operations, (list, tuple)) or not declared_operations:
            raise PlanValidationError([
                "frontend compatible_calculation_operations must be a non-empty explicit list"
            ])
        declared_set = {str(item) for item in declared_operations}
        unsupported_operations = sorted(declared_set - registered_operations)
        if unsupported_operations:
            raise PlanValidationError([
                "frontend structure declares operations outside its registered model-family policy: "
                + ", ".join(unsupported_operations)
            ])
        compatible_operations = sorted(declared_set)
    structure["compatible_calculation_operations"] = compatible_operations
    if not compatible_operations:
        raise PlanValidationError([f"no registered engine operation compatibility for model family {family!r}"])
    original_family = family
    return structure, original_family


def _engine_runtime_resources(runtime_execution: Mapping[str, Any], engine_name: str) -> dict[str, Any]:
    candidates = [runtime_execution.get("resources")]
    profile = runtime_execution.get("resource_profile")
    if isinstance(profile, Mapping):
        candidates.extend((profile.get("resources"), profile.get("allocation")))
    for candidate in candidates:
        if isinstance(candidate, Mapping) and candidate:
            resources = deepcopy(dict(candidate))
            break
    else:
        raise PlanValidationError(["runtime_execution must explicitly provide non-empty engine resources"])
    if engine_name == "orca" and not any(
        resources.get(key) is not None for key in ("nprocs", "cores", "cpu_count", "cpus")
    ):
        raise PlanValidationError(["ORCA runtime resources must explicitly declare nprocs/cores"])
    return resources


def _compile_explicit_engine_plan(
    *, engine_name: str, project_id: str, project_root: str, title: str,
    scientific_question: str, model_recipe: Mapping[str, Any], method_plan: Mapping[str, Any],
    execution_plan: Mapping[str, Any], qc_plan: Mapping[str, Any],
    runtime_config: Mapping[str, Any], runtime_execution: Mapping[str, Any],
    approved_artifact: Mapping[str, Any], approval_ref: Mapping[str, Any],
    artifact_id: str, artifact_sha: str,
) -> CalculationPlan:
    runtime_calculations = runtime_config.get("calculations")
    if not isinstance(runtime_calculations, list) or not runtime_calculations:
        raise PlanValidationError(["runtime.calculations must explicitly list engine task stages"])
    unsupported: list[str] = []
    for item in runtime_calculations:
        if not isinstance(item, Mapping):
            unsupported.append("(non-object stage)")
        elif item.get("operation") not in _ENGINE_OPERATIONS[engine_name]:
            unsupported.append(str(item.get("operation") or "(missing operation)"))
    unsupported = sorted(set(unsupported))
    if unsupported:
        raise PlanValidationError([
            f"{engine_name} route rejects unsupported or missing operation(s): "
            + ", ".join(item or "(missing)" for item in unsupported)
        ])

    structure, source_model_family = _normalize_engine_structure(
        model_recipe, approved_artifact, engine_name,
    )
    structure.update({"artifact_id": artifact_id, "sha256": artifact_sha})
    compatibility = set(structure["compatible_calculation_operations"])
    requested = {str(item["operation"]) for item in runtime_calculations}
    if not requested.issubset(compatibility):
        raise PlanValidationError([
            "frontend structure metadata does not declare compatibility with operation(s): "
            + ", ".join(sorted(requested - compatibility))
        ])

    parameters = _explicit_method_parameters(method_plan)
    engine_record = method_plan.get("engine")
    engine_version = (
        str(engine_record.get("version") or "").strip()
        if isinstance(engine_record, Mapping) else ""
    )
    if not engine_version:
        for field_name in ("software_version", "program_version", "version"):
            try:
                engine_version = str(_field_record(_get_fields(method_plan), field_name)["value"] or "").strip()
                if engine_version:
                    break
            except PlanValidationError:
                continue

    if engine_name != "cp2k" and not engine_version:
        raise PlanValidationError([
            f"{engine_name.upper()} MethodPlan must bind an explicit source-backed engine.version; runtime detection is a separate preflight gate"
        ])

    if engine_name == "orca":
        functional = _required_parameter(parameters, "functional", "electronic_method", "xc_functional", "xc")
        basis = _required_parameter(parameters, "basis_set", "basis")
        charge = _required_parameter(parameters, "charge", "total_charge")
        multiplicity = _required_parameter(parameters, "multiplicity", "spin_multiplicity")
        solvent = _required_parameter(parameters, "solvent", "solvent_name")
        dialect = str(_required_parameter(parameters, "orca_version_dialect", "version_dialect")).strip().casefold()
        if dialect not in {"orca_5", "orca_6"}:
            raise PlanValidationError(["ORCA orca_version_dialect must be explicitly orca_5 or orca_6"])
        versions_by_dialect = {"orca_5": {"5.0.1", "5.0.4"}, "orca_6": {"6.1.0"}}
        if engine_version not in versions_by_dialect[dialect]:
            raise PlanValidationError([
                f"ORCA engine.version {engine_version!r} is not registered for explicit dialect {dialect!r}"
            ])
        if isinstance(charge, bool) or not isinstance(charge, int):
            raise PlanValidationError(["ORCA charge must be an explicit integer"])
        if isinstance(multiplicity, bool) or not isinstance(multiplicity, int) or multiplicity < 1:
            raise PlanValidationError(["ORCA multiplicity must be an explicit positive integer"])
        method = {
            "model_family": structure["model_family"],
            "functional": functional,
            "basis_set": basis,
            "charge": charge,
            "multiplicity": multiplicity,
            "solvent": solvent,
            "orca_version_dialect": dialect,
        }
        for optional in ("solvation_model", "maxcore_mb", "max_scf_iterations"):
            if parameters.get(optional) is not None:
                method[optional] = deepcopy(parameters[optional])
    else:
        if engine_version not in {"4 Jul 2026", "22 Jul 2025", "7 Aug 2019"}:
            raise PlanValidationError([
                f"LAMMPS engine.version {engine_version!r} is not one of the audited documented versions"
            ])
        profile = parameters.get("md_profile") or parameters.get("lammps_profile") or parameters.get("lammps")
        if not isinstance(profile, Mapping):
            profile = parameters
        if not isinstance(profile, Mapping):
            raise PlanValidationError(["LAMMPS MethodPlan must supply an explicit md_profile mapping"])
        profile = deepcopy(dict(profile))
        force_field = profile.get("force_field")
        if not isinstance(force_field, Mapping) or not force_field:
            raise PlanValidationError(["MISSING_FORCE_FIELD: LAMMPS MethodPlan.force_field is required"])
        required_packages = force_field.get("required_packages")
        if not isinstance(required_packages, (list, tuple)) or not required_packages:
            raise PlanValidationError(["MISSING_LAMMPS_PACKAGE: force_field.required_packages must be explicitly declared"])
        required_packages = sorted({str(item).strip().upper() for item in required_packages if str(item).strip()})
        if not required_packages:
            raise PlanValidationError(["MISSING_LAMMPS_PACKAGE: force_field.required_packages cannot be empty"])
        if "files" not in force_field or not isinstance(force_field.get("files"), (list, tuple)):
            raise PlanValidationError(["LAMMPS force_field.files must explicitly declare the potential file list (use [] only for file-free styles)"])
        for index, item in enumerate(force_field.get("files") or []):
            if not isinstance(item, Mapping):
                raise PlanValidationError([f"LAMMPS force_field.files[{index}] must be an object"])
            digest = str(item.get("sha256") or "").strip().lower()
            if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                raise PlanValidationError([f"LAMMPS force_field.files[{index}] requires a valid SHA-256"])
            if not item.get("path") or not item.get("input_name"):
                raise PlanValidationError([f"LAMMPS force_field.files[{index}] requires path and input_name"])
        runtime = runtime_execution.get("target_runtime") or runtime_execution.get("runtime") or {}
        runtime_packages = (
            runtime_execution.get("runtime_packages")
            or (runtime.get("packages") if isinstance(runtime, Mapping) else None)
            or (runtime.get("supported_packages") if isinstance(runtime, Mapping) else None)
            or execution_plan.get("runtime_packages")
        )
        if not isinstance(runtime_packages, (list, tuple, set)) or not runtime_packages:
            raise PlanValidationError(["LAMMPS target runtime must explicitly declare available runtime_packages"])
        runtime_packages = sorted({str(item).strip().upper() for item in runtime_packages if str(item).strip()})
        missing_packages = sorted(set(required_packages) - set(runtime_packages))
        if missing_packages:
            raise PlanValidationError([
                "MISSING_LAMMPS_PACKAGE: target runtime does not declare " + ", ".join(missing_packages)
            ])
        method = {"model_family": structure["model_family"], "md_profile": profile}

    backend = execution_plan.get("backend")
    if not isinstance(backend, Mapping) or not str(backend.get("backend_id") or "").strip():
        raise PlanValidationError(["ExecutionPlan.backend.backend_id must explicitly identify the execution adapter"])
    resources = _engine_runtime_resources(runtime_execution, engine_name)
    calculations = []
    for index, raw_stage in enumerate(runtime_calculations):
        stage = deepcopy(dict(raw_stage))
        if not str(stage.get("id") or "").strip():
            raise PlanValidationError([f"runtime.calculations[{index}].id is required"])
        if engine_version and not stage.get("tool_version"):
            stage["tool_version"] = engine_version
        calculations.append(stage)

    retry = runtime_config.get("retry_policy") or {"infrastructure_retries": 0}
    if not isinstance(retry, Mapping):
        raise PlanValidationError(["runtime.retry_policy must be an object"])
    analysis = runtime_config.get("analysis") or {"operation": "input.prepare"}
    if not isinstance(analysis, Mapping):
        raise PlanValidationError(["runtime.analysis must be an object"])
    qc_gates = deepcopy(qc_plan.get("gates") or [])
    plan_id = "scientific-" + canonical_sha256({
        "engine_name": engine_name, "project_id": project_id, "artifact_id": artifact_id,
        "artifact_sha": artifact_sha, "model_recipe": model_recipe,
        "method_plan": method_plan, "execution_plan": execution_plan,
        "runtime_config": runtime_config, "runtime_execution": runtime_execution,
    })[:20]
    execution = {
        "backend": str(backend["backend_id"]),
        "input_backend_id": engine_name,
        "resources": resources,
    }
    if engine_name == "lammps":
        execution["runtime_packages"] = runtime_packages
        if runtime_execution.get("target_runtime") is not None:
            execution["target_runtime"] = deepcopy(runtime_execution["target_runtime"])
    raw = {
        "schema_version": "1.0",
        "plan_id": plan_id,
        "title": title,
        "scientific_question": scientific_question,
        "project_root": project_root,
        "structure": structure,
        "method": method,
        "calculations": calculations,
        "execution": execution,
        "analysis": deepcopy(dict(analysis)),
        "quality_gates": {
            "qc_contract": qc_gates,
            "automatic_scientific_acceptance": False,
            "automatic_user_acceptance": False,
        },
        "retry_policy": deepcopy(dict(retry)),
        "metadata": {
            "project_id": project_id,
            "engine_name": engine_name,
            "source_model_family": source_model_family,
            "model_recipe_sha256": model_recipe.get("planning_metadata", {}).get("object_sha256"),
            "method_plan_sha256": method_plan.get("planning_metadata", {}).get("object_sha256"),
            "execution_plan_sha256": execution_plan.get("planning_metadata", {}).get("object_sha256"),
            "qc_plan_sha256": qc_plan.get("planning_metadata", {}).get("object_sha256"),
            "approved_artifact_ref": {"artifact_id": artifact_id, "sha256": artifact_sha},
            "approval_ref": deepcopy(dict(approval_ref)),
            "runtime_version_required": engine_name in {"orca", "lammps"},
            "runtime_version_detected": False,
            "real_execution_preflight_allowed": False,
        },
    }
    plan = CalculationPlan.from_mapping(raw)
    plan.require_valid()
    return plan

def compile_runtime_calculation_plan(
    *, project_id: str, project_root: str, title: str, scientific_question: str,
    model_recipe: Mapping[str, Any], method_plan: Mapping[str, Any],
    execution_plan: Mapping[str, Any], qc_plan: Mapping[str, Any],
    runtime_config: Mapping[str, Any], runtime_execution: Mapping[str, Any],
    approved_artifact: Mapping[str, Any], approval_ref: Mapping[str, Any],
    engine_name: str | None = None,
) -> CalculationPlan:
    """Project approved Planning objects to an explicitly selected calculation engine."""
    if method_plan.get("planning_metadata", {}).get("planning_status") != "READY":
        raise PlanValidationError(["MethodPlan planning status must be READY"])
    if execution_plan.get("planning_metadata", {}).get("planning_status") != "READY":
        raise PlanValidationError(["ExecutionPlan planning status must be READY"])
    if qc_plan.get("planning_metadata", {}).get("planning_status") != "READY":
        raise PlanValidationError(["QCPlan planning status must be READY"])
    if model_recipe.get("planning_metadata", {}).get("planning_status") != "READY":
        raise PlanValidationError(["ModelRecipe planning status must be READY"])
    if not approval_ref or not approval_ref.get("object_id") or not approval_ref.get("sha256"):
        raise PlanValidationError(["explicit model approval ObjectRef is required before CalculationPlan compilation"])

    artifact_id = str(approved_artifact.get("artifact_id") or "")
    artifact_sha = str(approved_artifact.get("structure_sha256") or approved_artifact.get("sha256") or "")
    if not artifact_id or len(artifact_sha) != 64 or any(c not in "0123456789abcdefABCDEF" for c in artifact_sha):
        raise PlanValidationError(["approved Data_analysis Artifact ID and SHA-256 are required"])
    recipe_artifacts = model_recipe.get("input_artifact_refs") or []
    if not any(item.get("object_id") == artifact_id and item.get("sha256", "").lower() == artifact_sha.lower()
               for item in recipe_artifacts):
        raise PlanValidationError(["approved Artifact ID/SHA does not match the frozen ModelRecipe input Artifact reference"])

    selected_engine = _selected_engine_name(engine_name, method_plan)
    if selected_engine != "cp2k":
        return _compile_explicit_engine_plan(
            engine_name=selected_engine, project_id=project_id, project_root=project_root,
            title=title, scientific_question=scientific_question, model_recipe=model_recipe,
            method_plan=method_plan, execution_plan=execution_plan, qc_plan=qc_plan,
            runtime_config=runtime_config, runtime_execution=runtime_execution,
            approved_artifact=approved_artifact, approval_ref=approval_ref,
            artifact_id=artifact_id, artifact_sha=artifact_sha,
        )

    validation = model_recipe.get("validation_contract") or {}
    cell = validation.get("cell") if isinstance(validation, Mapping) else None
    cell_source_ref = str(validation.get("cell_source_ref") or "") if isinstance(validation, Mapping) else ""
    expected_cell_ref = "artifact-" + artifact_sha[:16]
    if not isinstance(cell, Mapping) or any(cell.get(k) is None for k in ("a", "b", "c", "alpha", "beta", "gamma")):
        raise PlanValidationError(["ModelRecipe.validation_contract.cell must explicitly contain a,b,c,alpha,beta,gamma"])
    if cell_source_ref != expected_cell_ref:
        raise PlanValidationError(["ModelRecipe cell source must bind the exact approved structure Artifact SHA"])
    structure = {"artifact_id": artifact_id, "sha256": artifact_sha, "cell": deepcopy(dict(cell))}

    backend = execution_plan.get("backend")
    if not isinstance(backend, Mapping):
        raise PlanValidationError(["ExecutionPlan has no executable backend adapter"])
    backend_id = str(backend.get("backend_id") or "")
    agent_mode = agent_a_execution_mode(backend_id)
    if agent_mode is None:
        raise PlanValidationError([
            f"ExecutionPlan backend {backend_id!r} is not registered; refusing to infer an Agent A execution mode."
        ])
    if backend_id != "mock":
        raise PlanValidationError([
            "this ProjectPipeline resume path executes only Mock; Real CP2K remains a separately gated "
            "preflight capability and is never dispatched through MockCP2KWorkflowAdapter"
        ])
    task_nodes = execution_plan.get("task_nodes") or []
    runtime_calculations = runtime_config.get("calculations")
    if not isinstance(runtime_calculations, list) or not runtime_calculations:
        raise PlanValidationError(["Project Profile runtime.calculations must explicitly list task stages"])
    operations = {item.get("operation") for item in runtime_calculations if isinstance(item, Mapping)}
    if not {"cp2k.geo_opt", "cp2k.energy"}.issubset(operations):
        raise PlanValidationError(["runtime.calculations must explicitly include CP2K GEO_OPT and ENERGY"])

    raw_fields = _get_fields(method_plan)
    software = _field_record(raw_fields, "software_version")
    software_version = str(software["value"])
    if not software_version:
        raise PlanValidationError(["source-backed MethodPlan software_version must be non-empty"])
    calculations = []
    for index, item in enumerate(runtime_calculations):
        if not isinstance(item, Mapping) or item.get("operation") not in {"cp2k.geo_opt", "cp2k.energy"}:
            raise PlanValidationError([f"runtime.calculations[{index}] is not a supported CP2K GEO_OPT/ENERGY operation"])
        stage = deepcopy(dict(item))
        if str(stage.get("tool_version") or "") != software_version:
            raise PlanValidationError([f"runtime.calculations[{index}].tool_version must match source-backed MethodPlan software_version"])
        if not stage.get("id") or not isinstance(stage.get("output_files"), Mapping):
            raise PlanValidationError([f"runtime.calculations[{index}] requires id and explicit output_files"])
        if not stage["output_files"].get("cp2k_output"):
            raise PlanValidationError([f"runtime.calculations[{index}].output_files.cp2k_output is required"])
        if stage["operation"] == "cp2k.geo_opt" and not stage["output_files"].get("optimized_structure"):
            raise PlanValidationError(["GEO_OPT optimized_structure output path is required"])
        calculations.append(stage)

    resources_record = execution_plan.get("resource_profile") or {}
    resource_mode_mock = (
        str(execution_plan.get("execution_mode") or execution_plan.get("planning_scope") or "").casefold() == "mock"
        or (resources_record.get("status") == "MOCK_ONLY" and resources_record.get("mock_only") is True)
    )
    values = resources_record.get("values") or {}
    if resource_mode_mock:
        if (
            resources_record.get("status") != "MOCK_ONLY"
            or resources_record.get("verified_profile") is not False
            or resources_record.get("real_execution_preflight_allowed") is not False
        ):
            raise PlanValidationError(["Mock CalculationPlan requires an explicit MOCK_ONLY ResourcePlan with no Real preflight permission"])
        for name in ("nodes", "cpu_cores", "mpi_ranks", "openmp_threads", "gpu_count",
                     "gpu_model", "memory_bytes", "walltime_seconds", "scratch_bytes"):
            decision = values.get(name) or {}
            if decision.get("status") != "NOT_APPLICABLE" or decision.get("value") is not None:
                raise PlanValidationError([f"Mock ResourcePlan {name} must be NOT_APPLICABLE with no numeric value"])
        resources = {
            "resource_plan_status": "MOCK_ONLY",
            "planning_scope": "MOCK_ONLY",
            "mock_only": True,
            "real_execution_preflight_allowed": False,
            "resource_estimate_available": False,
            "allocation": None,
            "allocation_provenance": {
                "status": "NOT_APPLICABLE",
                "reason": "Agent A ResourcePlanner explicitly disables all HPC allocation and estimates in Mock mode.",
            },
        }
    else:
        if resources_record.get("status") != "READY" or resources_record.get("verified_profile") is not True:
            raise PlanValidationError(["ExecutionPlan Real ResourceProfile is not verified/ready"])
        allocation = {
            "cpu_cores": _parameter_value(values, "cpu_cores"),
            "mpi_ranks": _parameter_value(values, "mpi_ranks"),
            "openmp_threads": _parameter_value(values, "openmp_threads"),
            "gpu_count": _parameter_value(values, "gpu_count"),
            "memory_bytes": _parameter_value(values, "memory_bytes"),
            "walltime_seconds": _parameter_value(values, "walltime_seconds"),
            "scratch_bytes": _parameter_value(values, "scratch_bytes"),
            "atom_count": _parameter_value(values, "atom_count"),
            "system_type": _parameter_value(values, "system_type"),
        }
        if values.get("gpu_model", {}).get("status") == "NOT_APPLICABLE":
            allocation["gpu_model"] = None
        else:
            allocation["gpu_model"] = _parameter_value(values, "gpu_model")
        explicit_runtime_resources = runtime_execution.get("resource_profile")
        if not isinstance(explicit_runtime_resources, Mapping) or not explicit_runtime_resources:
            raise PlanValidationError(["Project Profile execution.resource_profile must supply explicit nodes and scheduler allocation fields"])
        for field in ("nodes", "mpi_ranks", "openmp_threads", "gpu_count", "memory_gb", "walltime_seconds", "scratch_gb"):
            if explicit_runtime_resources.get("allocation", {}).get(field) is None:
                raise PlanValidationError([f"Project Profile execution.resource_profile.allocation.{field} is required"])
        planner_allocation_checks = {
            "nodes": "nodes",
            "mpi_ranks": "mpi_ranks",
            "openmp_threads": "openmp_threads",
            "gpu_count": "gpu_count",
            "walltime_seconds": "walltime_seconds",
        }
        for profile_field, allocation_field in planner_allocation_checks.items():
            planned_value = _parameter_value(values, profile_field)
            declared_value = explicit_runtime_resources.get("allocation", {}).get(allocation_field)
            if planned_value != declared_value:
                raise PlanValidationError([
                    f"Project Profile allocation.{allocation_field} differs from Agent A ResourcePlanner's source-backed value"
                ])
        for profile_field, allocation_field in (("memory_bytes", "memory_gb"), ("scratch_bytes", "scratch_gb")):
            planned_bytes = _parameter_value(values, profile_field)
            declared_gb = explicit_runtime_resources.get("allocation", {}).get(allocation_field)
            expected_bytes = int(float(declared_gb) * 1_000_000_000) if declared_gb is not None else None
            if planned_bytes != expected_bytes:
                raise PlanValidationError([
                    f"Project Profile allocation.{allocation_field} differs from Agent A ResourcePlanner's source-backed value"
                ])
        resources = deepcopy(dict(explicit_runtime_resources["allocation"]))
        resources.update({
            "profile_id": str(resources_record.get("profile_id") or ""),
            "profile_source_ref": str(resources_record.get("profile_source_ref") or ""),
            "uncertainty": deepcopy(resources_record.get("estimate_uncertainty")),
            "allocation_provenance": deepcopy(allocation),
        })
        if not resources["profile_id"] or not resources["profile_source_ref"]:
            raise PlanValidationError(["ExecutionPlan Real ResourceProfile ID/source_ref are required"])

    analysis = runtime_config.get("analysis")
    if not isinstance(analysis, Mapping) or analysis.get("operation") != "dft.artifact.read":
        raise PlanValidationError(["Project Profile runtime.analysis must explicitly use dft.artifact.read"])
    retry = runtime_config.get("retry_policy")
    if not isinstance(retry, Mapping) or "infrastructure_retries" not in retry:
        raise PlanValidationError(["Project Profile runtime.retry_policy.infrastructure_retries is required"])
    try:
        if int(retry["infrastructure_retries"]) < 0:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise PlanValidationError(["runtime.retry_policy.infrastructure_retries must be a non-negative integer"])

    qc_gates = qc_plan.get("gates") or []
    required_technical = any(
        gate.get("gate_type") == "TECHNICAL_CONVERGENCE"
        and gate.get("status") == "NOT_ASSESSED"
        and "technical_convergence" in gate.get("required_evidence_types", [])
        for gate in qc_gates
    )
    if not required_technical:
        raise PlanValidationError(["QCPlan must include a technical-convergence gate"])
    quality_gates = {
        "geo_opt_converged": {
            "source": "AgentA:geo_opt.technical_convergence",
            "required": True,
            "qc_plan_sha256": qc_plan["planning_metadata"]["object_sha256"],
        },
        "qc_contract": deepcopy(qc_gates),
        "automatic_scientific_acceptance": False,
        "automatic_user_acceptance": False,
    }
    runtime_plan_id = "scientific-" + canonical_sha256({
        "project_id": project_id, "artifact_id": artifact_id, "artifact_sha": artifact_sha,
        "model_recipe_sha": model_recipe["planning_metadata"]["object_sha256"],
        "method_plan_sha": method_plan["planning_metadata"]["object_sha256"],
        "execution_plan_sha": execution_plan["planning_metadata"]["object_sha256"],
        "qc_plan_sha": qc_plan["planning_metadata"]["object_sha256"],
        "runtime_config": runtime_config, "runtime_execution": runtime_execution,
    })[:20]
    projection_context = {
        "schema_version": "1.0",
        "plan_id": runtime_plan_id,
        "title": title,
        "scientific_question": scientific_question,
        "project_root": project_root,
        "structure": deepcopy(structure),
        "method": {},
        "calculations": deepcopy(calculations),
        "execution": {"backend": backend["backend_id"], "resources": deepcopy(resources)},
        "analysis": deepcopy(dict(analysis)),
        "quality_gates": deepcopy(quality_gates),
        "retry_policy": deepcopy(dict(retry)),
        "metadata": {},
    }
    projection_method = to_cp2k_calculation_plan_method({
        "engine": str((method_plan.get("engine") or {}).get("engine_id") or ""),
        "status": "METHOD_FIELDS_RESOLVED",
        "ready_for_core_compilation": True,
        "blockers": [],
        "fields": deepcopy(dict(_get_fields(method_plan))),
        "calculation_plan_context": projection_context,
        "execution_mode": agent_mode,
        "software_version": software_version,
        "runtime_version_verified": method_plan.get("runtime_version_verified") is True,
        "runtime_verified_version": method_plan.get("runtime_verified_version"),
        "runtime_version_matches": method_plan.get("runtime_version_matches") is True,
    })
    if projection_method.get("status") != "READY":
        raise PlanValidationError(list(projection_method.get("blockers") or [
            "Agent A to_cp2k_calculation_plan_method did not resolve a valid CalculationPlan method."
        ]))
    method = deepcopy(projection_method["method"])
    method_meta = {"field_provenance": deepcopy(projection_method.get("field_provenance") or {})}
    if projection_method.get("validation", {}).get("status") != "PASS":
        raise PlanValidationError(["Agent A CalculationPlan projection did not pass CalculationPlan.validate()."])
    raw = {
        "schema_version": "1.0",
        "plan_id": runtime_plan_id,
        "title": title,
        "scientific_question": scientific_question,
        "project_root": project_root,
        "structure": structure,
        "method": method,
        "calculations": calculations,
        "execution": {"backend": backend["backend_id"], "resources": resources},
        "analysis": deepcopy(dict(analysis)),
        "quality_gates": quality_gates,
        "retry_policy": deepcopy(dict(retry)),
        "metadata": {
            "project_id": project_id, "planning_core_schema_version": "1.0.0",
            "execution_mode": agent_mode,
            "planning_scope": "MOCK_ONLY" if backend.get("backend_id") == "mock" else "REAL_PREFLIGHT_CANDIDATE",
            "mock_only": backend.get("backend_id") == "mock",
            "real_execution_preflight_allowed": False if backend.get("backend_id") == "mock" else False,
            "model_recipe_sha256": model_recipe["planning_metadata"]["object_sha256"],
            "method_plan_sha256": method_plan["planning_metadata"]["object_sha256"],
            "execution_plan_sha256": execution_plan["planning_metadata"]["object_sha256"],
            "qc_plan_sha256": qc_plan["planning_metadata"]["object_sha256"],
            "method_parameter_provenance": method_meta["field_provenance"],
            "software_version_provenance": software,
            "source_periodicity_record": method_meta["field_provenance"].get("cell_periodicity"),
            "engine_binding": deepcopy(method_plan.get("engine")),
            "resource_profile_provenance": {
                "profile_id": resources_record.get("profile_id"),
                "source_ref": resources_record.get("profile_source_ref"),
                "values": deepcopy(values),
            },
            "approval_ref": deepcopy(dict(approval_ref)),
            "method_projection_validator": "AgentA.to_cp2k_calculation_plan_method -> CalculationPlan.validate",
        },
    }
    plan = CalculationPlan.from_mapping(raw)
    plan.require_valid()
    return plan



def build_frozen_calculation_plan_object(
    *, bundle: Mapping[str, Any], runtime_plan: CalculationPlan,
    approval_ref: Mapping[str, Any], frozen_at: str | None = None,
    engine_name: str | None = None,
) -> dict:
    """Create the schema-level frozen CalculationPlan object after model approval."""
    from .contracts import load_schema

    intent = bundle["scientific_intent"]
    research = bundle["research_plan"]
    recipes = list(bundle.get("model_recipes") or [])
    method = bundle["method_plan"]
    execution = bundle["execution_plan"]
    qc = bundle["qc_plan"]
    component_refs = {
        "scientific_intent": object_ref(intent, object_type="ScientificIntent", id_field="intent_id"),
        "research_plan": object_ref(research, object_type="ResearchPlan", id_field="plan_id"),
        "model_recipes": [object_ref(item, object_type="ModelRecipe", id_field="recipe_id") for item in recipes],
        "method_plan": object_ref(method, object_type="MethodPlan", id_field="method_plan_id"),
        "execution_plan": object_ref(execution, object_type="ExecutionPlan", id_field="execution_plan_id"),
        "qc_plan": object_ref(qc, object_type="QCPlan", id_field="qc_plan_id"),
    }
    backend = execution.get("backend")
    if not isinstance(backend, Mapping):
        raise PlanValidationError(["frozen CalculationPlan requires an explicit execution adapter binding"])
    runtime_backend = str(runtime_plan.input_backend_id or "").strip().casefold()
    method_engine = method.get("engine") if isinstance(method.get("engine"), Mapping) else {}
    declared_engine = method_engine.get("engine_id") or method_engine.get("engine_name")
    selected_engine = _normalize_engine_name(engine_name or declared_engine or runtime_backend)
    if runtime_backend and runtime_backend != selected_engine:
        raise PlanValidationError([
            f"frozen engine_name {selected_engine!r} does not match runtime CalculationPlan backend {runtime_backend!r}"
        ])
    if declared_engine and str(declared_engine).strip().casefold() != selected_engine:
        raise PlanValidationError([
            f"frozen engine_name {selected_engine!r} does not match MethodPlan engine {declared_engine!r}"
        ])
    capability_ref = (method.get("capability_assessment") or {}).get("capability_record_ref")
    if not isinstance(capability_ref, Mapping):
        raise PlanValidationError(["frozen CalculationPlan requires a registered Agent A capability record reference"])
    nodes = execution.get("task_nodes") or []
    if not nodes:
        raise PlanValidationError(["frozen CalculationPlan requires at least one task DAG node"])
    task_graph = []
    for node in nodes:
        task_graph.append({
            "task_id": node["task_id"],
            "operation_id": node["operation_id"],
            "depends_on": list(node.get("depends_on") or []),
            "input_refs": deepcopy(node.get("input_refs") or []),
            "parameter_sha256": str(method["planning_metadata"]["object_sha256"]),
            "resource_profile_ref": str(node.get("resource_profile_ref") or ""),
            "qc_contract_ref": object_ref(qc, object_type="QCPlan", id_field="qc_plan_id"),
        })
    if not approval_ref.get("object_id") or not approval_ref.get("sha256"):
        raise PlanValidationError(["frozen CalculationPlan requires an immutable explicit approval reference"])
    approval = {
        "object_type": str(approval_ref.get("object_type") or "ModelApproval"),
        "object_id": str(approval_ref["object_id"]),
        "schema_version": str(approval_ref.get("schema_version") or "1.0.0"),
        "sha256": str(approval_ref["sha256"]),
    }
    if len(approval["sha256"]) != 64:
        raise PlanValidationError(["approval record SHA-256 is invalid"])
    runtime_payload_sha = runtime_plan.sha256
    base = {
        "schema_version": "1.0.0",
        "plan_id": "calculation-" + canonical_sha256({
            "components": component_refs, "approval": approval,
            "runtime_projection_sha256": runtime_payload_sha,
        })[:20],
        "project_id": str(intent["project_id"]),
        "title": str(runtime_plan.title),
        "scientific_question": str(intent["research_question"]),
        "component_refs": component_refs,
        "engine_binding": {
            "engine_id": str(declared_engine or selected_engine.upper()),
            "engine_version": str(method_engine.get("version") or next(
                (item.get("tool_version") for item in runtime_plan.calculations if item.get("tool_version")), ""
            )),
            "plugin_id": (
                "pipeline_contracts.input_backends.orca.OrcaCalculationInputBackend"
                if selected_engine == "orca" else
                "pipeline_contracts.input_backends.lammps.LAMMPSCalculationInputBackend"
                if selected_engine == "lammps" else str(backend["adapter_id"])
            ),
            "plugin_version": (
                "1.0.0" if selected_engine == "orca" else
                "0.1.0" if selected_engine == "lammps" else str(backend["adapter_version"])
            ),
            "capability_record_ref": deepcopy(dict(capability_ref)),
        },
        "task_graph": task_graph,
        "approval_refs": [approval],
        "canonicalization": {
            "algorithm": "SHA-256",
            "canonical_json_profile": "PIPELINE_CANONICAL_JSON_V1",
        },
        "frozen_at": frozen_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "runtime_projection": {
            "target": "pipeline_contracts.calculation_plan.CalculationPlan",
            "runtime_schema_version": runtime_plan.schema_version,
            "payload_sha256": runtime_payload_sha,
        },
    }
    digest = canonical_sha256(base)
    base["sha256"] = digest
    upstream = {
        name: ref["sha256"] for name, ref in component_refs.items()
        if name != "model_recipes"
    }
    upstream["model_recipes"] = canonical_sha256(component_refs["model_recipes"])
    base["planning_metadata"] = {
        "object_type": "CalculationPlan",
        "object_sha256": digest,
        "source_evidence_refs": deepcopy(bundle.get("planning_metadata", {}).get("source_evidence_refs", [])),
        "upstream_sha256s": dict(sorted(upstream.items())),
        "selection_records": deepcopy(bundle.get("planning_metadata", {}).get("selection_records", [])),
        "missing_items": [],
        "planning_status": "READY",
    }
    schema = load_schema()
    wrapper = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": "#/$defs/CalculationPlan",
    }
    try:
        from jsonschema import Draft202012Validator, FormatChecker
    except ImportError as exc:
        raise RuntimeError("CalculationPlan schema validation requires jsonschema") from exc
    errors = sorted(
        Draft202012Validator(wrapper, format_checker=FormatChecker()).iter_errors(base),
        key=lambda item: (list(item.absolute_path), item.message),
    )
    if errors:
        details = [f"{'.'.join(str(x) for x in e.absolute_path) or '$'}: {e.message}" for e in errors]
        raise ValueError("Frozen CalculationPlan object does not satisfy PR #6 schema: " + "; ".join(details))
    return base

def expand_owner_approved_spin_branches(
    plan: CalculationPlan,
    model_recipe: Mapping[str, Any],
    *,
    project_id: str,
    project_run_id: str,
    target_id: str,
    approved_artifact: Mapping[str, Any],
) -> CalculationPlan:
    """Expand one Owner-approved finite-cluster CP2K plan into one shared cycle.

    All branches retain the same frozen structure Artifact ID/SHA, upstream
    Recipe identity and Project Run. Each branch receives a distinct GEO_OPT
    and ENERGY stage with an explicit electronic-state override. No Owner
    decision is inferred from a scalar multiplicity or source-document text.
    """
    if not isinstance(model_recipe, Mapping):
        raise PlanValidationError(["Owner spin branching requires the exact frozen ModelRecipe mapping"])
    if str(model_recipe.get("model_type") or "") != "FINITE_CLUSTER":
        return plan
    electronic = model_recipe.get("electronic_state")
    if not isinstance(electronic, Mapping):
        return plan
    multiplicities = electronic.get("multiplicities")
    if multiplicities is None:
        return plan
    if (
        not isinstance(multiplicities, list)
        or len(multiplicities) < 2
        or any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in multiplicities)
        or len(set(multiplicities)) != len(multiplicities)
    ):
        raise PlanValidationError([
            "ModelRecipe electronic_state.multiplicities must be a unique Owner-approved list of positive integers"
        ])
    if not project_id or not project_run_id or not target_id:
        raise PlanValidationError(["Owner spin branches require exact Project, Run and target identities"])
    if (
        str(model_recipe.get("project_id") or "") != str(project_id)
        or str(model_recipe.get("project_run_id") or "") != str(project_run_id)
        or str(model_recipe.get("target_id") or "") != str(target_id)
    ):
        raise PlanValidationError(["ModelRecipe Project/Run/target binding does not match the approved branch scope"])

    artifact_id = str(approved_artifact.get("artifact_id") or "")
    artifact_sha = str(
        approved_artifact.get("structure_sha256") or approved_artifact.get("sha256") or ""
    ).lower()
    if (
        not artifact_id
        or len(artifact_sha) != 64
        or any(char not in "0123456789abcdef" for char in artifact_sha)
        or str(plan.structure.get("artifact_id") or "") != artifact_id
        or str(plan.structure.get("sha256") or "").lower() != artifact_sha
    ):
        raise PlanValidationError([
            "Owner spin branches must retain the exact approved structure Artifact ID/SHA-256"
        ])

    records = [
        item for item in (model_recipe.get("decision_records") or [])
        if isinstance(item, Mapping)
    ]
    by_subject: dict[str, list[Mapping[str, Any]]] = {}
    for record in records:
        by_subject.setdefault(str(record.get("subject") or ""), []).append(record)

    def require_owner_decision(subject: str, expected_value: Any) -> Mapping[str, Any]:
        matches = by_subject.get(subject) or []
        if len(matches) != 1:
            raise PlanValidationError([
                f"exactly one active Owner DecisionRecord is required for {subject}"
            ])
        record = matches[0]
        approval_ref = record.get("approval_ref")
        digest = str(approval_ref.get("sha256") or "").lower() if isinstance(approval_ref, Mapping) else ""
        if (
            record.get("status") != "APPROVED_BY_USER"
            or record.get("selected_value") != expected_value
            or str(record.get("project_id") or "") != str(project_id)
            or str(record.get("project_run_id") or "") != str(project_run_id)
            or str(record.get("target_id") or "") != str(target_id)
            or not str(record.get("decision_id") or "").strip()
            or not str(record.get("owner_identity") or "").strip()
            or record.get("owner_authority") not in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
            or not isinstance(approval_ref, Mapping)
            or approval_ref.get("object_type") != "LifecycleOwnerDecisionRecord"
            or not str(approval_ref.get("object_id") or "").strip()
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
            or record.get("requires_user_approval") is not False
        ):
            raise PlanValidationError([
                f"{subject} is not bound to one valid same-Run, target-scoped Lifecycle Owner DecisionRecord"
            ])
        return record

    construction_mode = require_owner_decision(
        "model_recipe.construction_mode", "OWNER_APPROVED_BUILDER_GENERATION",
    )
    multiplicity_decision = require_owner_decision(
        "model_recipe.electronic_state.multiplicities", multiplicities,
    )
    charge = electronic.get("charge")
    if isinstance(charge, bool) or not isinstance(charge, int):
        raise PlanValidationError(["Owner-approved finite-cluster charge must be an explicit integer"])
    charge_decision = require_owner_decision(
        "model_recipe.electronic_state.charge", charge,
    )
    if (
        isinstance(plan.method.get("charge"), bool)
        or plan.method.get("charge") != charge
    ):
        raise PlanValidationError(["CalculationPlan method.charge must equal the Owner-approved ModelRecipe charge"])
    if (
        not isinstance(plan.method.get("multiplicity"), int)
        or isinstance(plan.method.get("multiplicity"), bool)
        or plan.method.get("multiplicity") != multiplicities[0]
    ):
        raise PlanValidationError([
            "base CalculationPlan method.multiplicity must equal the first Owner-approved branch value"
        ])
    if plan.metadata.get("spin_branch_contract") is not None:
        existing = plan.metadata.get("spin_branch_contract")
        if (
            isinstance(existing, Mapping)
            and existing.get("multiplicities") == multiplicities
            and existing.get("project_run_id") == project_run_id
            and existing.get("target_id") == target_id
            and existing.get("structure_artifact_id") == artifact_id
            and existing.get("structure_sha256") == artifact_sha
        ):
            return plan
        raise PlanValidationError(["CalculationPlan already carries a different spin-branch contract"])

    geo_stages = [
        dict(item) for item in plan.calculations
        if item.get("operation") == "cp2k.geo_opt"
        and not item.get("depends_on", item.get("dependencies", []))
    ]
    energy_stages = [
        dict(item) for item in plan.calculations
        if item.get("operation") == "cp2k.energy"
    ]
    if len(geo_stages) != 1 or len(energy_stages) != 1 or len(plan.calculations) != 2:
        raise PlanValidationError([
            "Owner spin expansion currently requires exactly one initial cp2k.geo_opt and one dependent cp2k.energy stage"
        ])
    base_geo, base_energy = geo_stages[0], energy_stages[0]
    base_geo_id = str(base_geo.get("id") or "")
    if not base_geo_id:
        raise PlanValidationError(["base cp2k.geo_opt stage requires an explicit id"])
    base_energy_deps = base_energy.get("depends_on", base_energy.get("dependencies", []))
    if not isinstance(base_energy_deps, (list, tuple)) or base_geo_id not in [str(value) for value in base_energy_deps]:
        raise PlanValidationError(["base cp2k.energy stage must explicitly depend on the base cp2k.geo_opt stage"])

    owner_refs = {
        "construction_mode": {
            "decision_id": str(construction_mode["decision_id"]),
            "decision_record_id": str(construction_mode["approval_ref"]["object_id"]),
            "record_sha256": str(construction_mode["approval_ref"]["sha256"]).lower(),
        },
        "multiplicities": {
            "decision_id": str(multiplicity_decision["decision_id"]),
            "decision_record_id": str(multiplicity_decision["approval_ref"]["object_id"]),
            "record_sha256": str(multiplicity_decision["approval_ref"]["sha256"]).lower(),
        },
        "charge": {
            "decision_id": str(charge_decision["decision_id"]),
            "decision_record_id": str(charge_decision["approval_ref"]["object_id"]),
            "record_sha256": str(charge_decision["approval_ref"]["sha256"]).lower(),
        },
    }
    cycle_id = "adsorption-cycle-" + canonical_sha256({
        "project_id": project_id,
        "project_run_id": project_run_id,
        "target_id": target_id,
        "structure_artifact_id": artifact_id,
        "structure_sha256": artifact_sha,
        "owner_decision_record_sha256": owner_refs["multiplicities"]["record_sha256"],
    })[:20]

    def _branch_filename(value: Any, suffix: str) -> Any:
        if not isinstance(value, str) or not value.strip():
            return value
        from pathlib import PurePosixPath
        name = PurePosixPath(value)
        return name.stem + suffix + name.suffix

    expanded: list[dict[str, Any]] = []
    branch_rows: list[dict[str, Any]] = []
    for multiplicity in multiplicities:
        branch_id = f"multiplicity-{multiplicity}"
        suffix = f"-m{multiplicity}"
        geo = deepcopy(base_geo)
        geo["id"] = str(base_geo["id"]) + suffix
        geo["depends_on"] = []
        if "dependencies" in geo:
            geo["dependencies"] = []
        geo["adsorption_cycle_id"] = cycle_id
        geo["spin_branch_id"] = branch_id
        geo["spin_multiplicity"] = multiplicity
        composition = model_recipe.get("composition")
        if not isinstance(composition, Mapping) or not composition:
            raise PlanValidationError(["Owner spin branching requires an explicit element-count composition"])
        try:
            from ase.data import atomic_numbers
        except Exception as exc:
            raise PlanValidationError([f"ASE periodic-table metadata is required for spin parity validation: {type(exc).__name__}: {exc}"])
        electron_count = 0
        metallic_elements = []
        for symbol, amount in composition.items():
            if (
                not isinstance(symbol, str) or symbol not in atomic_numbers
                or isinstance(amount, bool) or not isinstance(amount, int) or amount < 1
            ):
                raise PlanValidationError(["ModelRecipe composition must contain ASE symbols and positive integer counts"])
            electron_count += int(atomic_numbers[symbol]) * amount
            try:
                from pymatgen.core import Element
                is_metal = bool(Element(symbol).is_metal)
            except Exception:
                # Fallback deliberately uses a conservative periodic-table
                # classifier. The Advisor receives the same explicit result.
                z = int(atomic_numbers[symbol])
                nonmetal_atomic_numbers = {
                    1, 2, 5, 6, 7, 8, 9, 10, 14, 15, 16, 17, 18,
                    33, 34, 35, 36, 52, 53, 54, 85, 86, 117, 118,
                }
                is_metal = z not in nonmetal_atomic_numbers and z >= 3
            if is_metal:
                metallic_elements.append(symbol)
        electron_count -= charge
        if electron_count < 1:
            raise PlanValidationError(["Owner-approved charge leaves a non-positive total electron count"])
        if multiplicity > electron_count + 1 or (electron_count - (multiplicity - 1)) % 2:
            raise PlanValidationError([
                f"Owner-approved multiplicity {multiplicity} is incompatible with {electron_count} electrons"
            ])
        electronic_context = dict(electronic)
        band_gap = electronic_context.get("band_gap_ev", electronic_context.get("band_gap"))
        try:
            band_gap_value = float(band_gap) if band_gap is not None else None
        except (TypeError, ValueError, OverflowError):
            band_gap_value = None
        is_metal = bool(
            metallic_elements
            or electronic_context.get("is_metal") is True
            or electronic_context.get("is_metallic") is True
            or (band_gap_value is not None and band_gap_value <= 0.5)
        )
        open_shell = bool(multiplicity > 1 or electronic_context.get("open_shell") is True)
        if not is_metal and not open_shell and (band_gap_value is None or band_gap_value <= 0.5):
            raise PlanValidationError([
                "closed-shell nonmetal spin branch requires explicit band_gap_ev > 0.5 eV before OT routing"
            ])
        strict_diagonalization = bool(is_metal or open_shell or electronic_context.get("strict_diagonalization") is True)
        geo["method_overrides"] = {
            "charge": charge,
            "multiplicity": multiplicity,
            "uks": open_shell,
            "open_shell": open_shell,
            "is_metal": is_metal,
            "strict_diagonalization": strict_diagonalization,
        }
        if band_gap_value is not None:
            geo["method_overrides"]["band_gap_ev"] = band_gap_value
        if strict_diagonalization:
            geo["method_overrides"]["scf"] = {"method": "DIAGONALIZATION"}
            geo["method_overrides"]["smearing"] = True
            geo["method_overrides"]["added_mos"] = 100
        else:
            geo["method_overrides"]["scf"] = {"method": "OT"}
            geo["method_overrides"]["smearing"] = False
        if isinstance(geo.get("output_files"), Mapping):
            geo["output_files"] = {
                key: _branch_filename(value, suffix)
                for key, value in geo["output_files"].items()
            }
        outputs = geo.get("outputs")
        if isinstance(outputs, list):
            geo["outputs"] = [_branch_filename(value, suffix) for value in outputs]
        expanded.append(geo)

        energy = deepcopy(base_energy)
        energy["id"] = str(base_energy["id"]) + suffix
        energy["depends_on"] = [geo["id"]]
        if "dependencies" in energy:
            energy["dependencies"] = [geo["id"]]
        energy["adsorption_cycle_id"] = cycle_id
        energy["spin_branch_id"] = branch_id
        energy["spin_multiplicity"] = multiplicity
        energy["method_overrides"] = deepcopy(geo["method_overrides"])
        if isinstance(energy.get("output_files"), Mapping):
            energy["output_files"] = {
                key: _branch_filename(value, suffix)
                for key, value in energy["output_files"].items()
            }
        outputs = energy.get("outputs")
        if isinstance(outputs, list):
            energy["outputs"] = [_branch_filename(value, suffix) for value in outputs]
        expanded.append(energy)
        branch_rows.append({
            "spin_branch_id": branch_id,
            "multiplicity": multiplicity,
            "geo_opt_stage_id": geo["id"],
            "energy_stage_id": energy["id"],
            "is_metal": is_metal,
            "open_shell": open_shell,
            "strict_diagonalization": strict_diagonalization,
            "scf_method": "DIAGONALIZATION" if strict_diagonalization else "OT",
            "smearing": bool(strict_diagonalization),
            "added_mos": 100 if strict_diagonalization else None,
            "method_overrides_sha256": canonical_sha256(geo["method_overrides"]),
        })

    metadata = dict(plan.metadata or {})
    metadata["adsorption_cycle"] = {
        "schema_version": "adsorption-cycle/1.0.0",
        "cycle_id": cycle_id,
        "project_id": project_id,
        "project_run_id": project_run_id,
        "target_id": target_id,
        "structure_artifact_id": artifact_id,
        "structure_sha256": artifact_sha,
        "charge": charge,
        "multiplicities": list(multiplicities),
        "branch_ids": [item["spin_branch_id"] for item in branch_rows],
        "owner_decision_records": owner_refs,
        "scientific_approval": "STRUCTURE_APPROVED_ONLY",
        "workflow_run_created": False,
    }
    metadata["spin_branch_contract"] = {
        "schema_version": "owner-spin-branches/1.0.0",
        "cycle_id": cycle_id,
        "project_run_id": project_run_id,
        "target_id": target_id,
        "structure_artifact_id": artifact_id,
        "structure_sha256": artifact_sha,
        "charge": charge,
        "multiplicities": list(multiplicities),
        "branches": branch_rows,
        "owner_decision_records": owner_refs,
        "required_route": "CP2K_ADVISOR_PER_BRANCH",
        "routing_policy": "Element metal classification plus Owner multiplicity/open-shell and explicit band-gap metadata select DIAGONALIZATION or closed-shell large-gap OT.",
        "owner_decision_record_sha256": owner_refs["multiplicities"]["record_sha256"],
    }
    raw = plan.as_dict()
    raw["calculations"] = expanded
    raw["metadata"] = metadata
    result = CalculationPlan.from_mapping(raw)
    result.require_valid()
    return result
