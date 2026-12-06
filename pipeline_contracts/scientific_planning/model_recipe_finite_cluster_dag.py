"""Typed STEP_OUTPUT execution path for the approved finite-cluster Builder handoff.

The selected build request is first serialized as an immutable, typed DAG output.
The registered Builder consumes that exact file through STEP_OUTPUT, and the
existing independent read-back Validator gates the final candidate. This module
does not approve, freeze, or register an Artifact.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
from typing import Any, Mapping

from .bundle import canonical_sha256
from .construction_step_orchestrator import (
    orchestrate_model_recipe_dag,
    sha256_file,
)

PREPARE_OPERATION = "prepare_selected_finite_cluster_build_request"
PREPARE_VALIDATOR = "validate_selected_finite_cluster_build_request"
PREPARE_CAPABILITY = "pipeline.finite_cluster.build_request_serializer"
PREPARE_PROVIDER = "pipeline_typed_build_request_serializer"
PREPARE_OUTPUT = "build_request"
PREPARE_DATA_TYPE = "selected_finite_cluster_parameter_build_request"
PREPARE_SCHEMA = "selected_finite_cluster_parameter_build_request/1.0.0"


def _ase_chemical_symbols() -> tuple[str, ...]:
    from ase.data import chemical_symbols
    return tuple(symbol for symbol in chemical_symbols if symbol)


BUILDER_OPERATION = "build_selected_finite_cluster_candidate"
BUILDER_VALIDATOR = "validate_selected_finite_cluster_candidate_readback"
BUILDER_OUTPUT = "candidate_structure"
BUILDER_FORMAT = "application/vnd.pipeline.structure-candidate+extxyz"
BUILDER_DATA_TYPE = "structure_candidate"
BUILDER_SCHEMA = "1.0.0"


def _prepare_descriptor() -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "capability_id": PREPARE_CAPABILITY,
        "capability_version": "1.0.0",
        "operation_id": PREPARE_OPERATION,
        "operation_version": "1.0.0",
        "operation_type": "deterministic_data_adapter",
        "provider_id": PREPARE_PROVIDER,
        "provider": "Pipeline-owned canonical build-request serializer",
        "model_families": ["FINITE_CLUSTER"],
        "supported_elements": {
            "status": "VERIFIED",
            "elements": list(_ase_chemical_symbols()),
        },
        "geometry_types": ["icosahedron", "decahedron", "octahedron", "wulff"],
        "geometry_applicability_status": "VERIFIED",
        "platform_applicability_status": "VERIFIED",
        "input_contract": [],
        "output_contract": [{
            "output_name": PREPARE_OUTPUT,
            "data_type": PREPARE_DATA_TYPE,
            "format_id": "json",
            "schema_version": PREPARE_SCHEMA,
            "validator_operation_id": PREPARE_VALIDATOR,
            "validator_status": "VERIFIED",
            "provenance_requirements": [
                "component_plan_id",
                "component_plan_sha256",
                "candidate_set_id",
                "candidate_set_sha256",
                "selected_candidate_id",
                "selected_candidate_sha256",
                "decision_id",
                "decision_record_id",
                "decision_object_type",
                "decision_record_sha256",
                "source_evidence_refs",
                "build_request_sha256",
            ],
        }],
        "dependencies": [],
        "source_evidence_refs": [],
        "source_evidence_status": "PINNED",
        "license_status": "VERIFIED",
        "applicability_status": "VERIFIED",
        "platforms": ["linux", "win32", "darwin"],
        "invariants": [
            "EXACT_BUILD_REQUEST_BYTES",
            "SOURCE_EVIDENCE_LINEAGE",
            "APPROVED_DECISION_LINEAGE",
            "NO_COORDINATE_GENERATION",
            "NO_ARTIFACT_REGISTRATION",
            "NO_SCIENTIFIC_APPROVAL",
        ],
        "limits": {},
        "required_limit_fields": [],
        "known_failure_modes": ["BUILD_REQUEST_SHA_MISMATCH", "BUILD_REQUEST_SCHEMA_MISMATCH"],
        "integration_status": "VERIFIED",
        "execution_status": "VERIFIED",
        "reason": "Serializes the already Resolver-approved typed request; it does not make scientific choices.",
    }


def _approved_selection_identity(build_request: Mapping[str, Any]) -> dict[str, str]:
    """Resolve both the semantic DecisionRecord ID and its immutable object identity."""
    selection = build_request.get("selection_result")
    if not isinstance(selection, Mapping):
        raise ValueError("Resolver selection result is missing")
    approved_ids = (selection.get("provenance") or {}).get("approved_decision_ids")
    if not isinstance(approved_ids, list) or not approved_ids or any(not isinstance(item, str) for item in approved_ids):
        raise ValueError("Resolver provenance has no approved DecisionRecord IDs")
    selected_id = build_request.get("selected_candidate_id")
    raw_records = build_request.get("approved_decision_records")
    if not isinstance(raw_records, list):
        raise ValueError("approved DecisionRecords are missing from the build request")
    matches = []
    for raw in raw_records:
        if not isinstance(raw, Mapping):
            continue
        record = raw.get("decision_record") if isinstance(raw.get("decision_record"), Mapping) else raw
        if (
            record.get("decision_id") in approved_ids
            and record.get("subject") == "finite_cluster_candidate_selection"
            and record.get("status") == "APPROVED_BY_USER"
            and record.get("selected_value") == selected_id
        ):
            matches.append(record)
    if len(matches) != 1:
        raise ValueError("the Resolver-approved owner DecisionRecord for this exact candidate selection did not resolve exactly once")
    record = matches[0]
    decision_id = str(record.get("decision_id") or "")
    approval_ref = record.get("approval_ref")
    if not decision_id or not isinstance(approval_ref, Mapping):
        raise ValueError("the approved DecisionRecord has no immutable approval ObjectRef")
    object_type = str(approval_ref.get("object_type") or "")
    object_id = str(approval_ref.get("object_id") or "")
    object_sha256 = str(approval_ref.get("sha256") or "").lower()
    if object_type not in {"LifecycleOwnerDecisionRecord", "LifecycleScientificDecisionRecord"}:
        raise ValueError("the approved DecisionRecord approval_ref has an unsupported immutable object type")
    if not object_id or len(object_sha256) != 64 or any(ch not in "0123456789abcdef" for ch in object_sha256):
        raise ValueError("the approved DecisionRecord approval_ref must pin an immutable object ID and SHA-256")
    if record.get("decision_record_id") is not None and str(record.get("decision_record_id")) != object_id:
        raise ValueError("DecisionRecord decision_record_id differs from approval_ref.object_id")
    return {
        "decision_id": decision_id,
        "decision_record_id": object_id,
        "decision_object_type": object_type,
        "decision_record_sha256": object_sha256,
    }


def _decision_record_id(build_request: Mapping[str, Any]) -> str:
    """Return the immutable approval object ID, never the semantic decision_id."""
    return _approved_selection_identity(build_request)["decision_record_id"]


def _validate_build_request(build_request: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(build_request, Mapping):
        raise TypeError("build_request must be a mapping")
    request = deepcopy(dict(build_request))
    if request.get("schema_version") != PREPARE_SCHEMA:
        raise ValueError(f"unsupported build request schema: {request.get('schema_version')!r}")
    plan = request.get("component_plan")
    candidate_set = request.get("parameter_candidate_set")
    selection = request.get("selection_result")
    if not isinstance(plan, Mapping) or not isinstance(candidate_set, Mapping) or not isinstance(selection, Mapping):
        raise ValueError("build request must include ComponentPlan, parameter candidate set and Resolver result")
    selected_id = request.get("selected_candidate_id")
    selected_ids = selection.get("selected_candidate_ids")
    if selected_ids != [selected_id] or selection.get("requires_decision") is not False:
        raise ValueError("build request must contain exactly one approved Resolver selection")
    if selection.get("decision_status") != "NO_DECISION_REQUIRED" or selection.get("proposed_decision_records") != []:
        raise ValueError("Resolver still has an unresolved candidate-selection decision")
    _decision_record_id(request)
    refs = request.get("source_evidence_refs")
    if not isinstance(refs, list) or not refs:
        raise ValueError("build request requires same-Run source EvidenceRefs")
    candidate_rows = candidate_set.get("geometry_candidates")
    if not isinstance(candidate_rows, list):
        raise ValueError("parameter candidate set has no geometry_candidates")
    matches = [row for row in candidate_rows if isinstance(row, Mapping) and row.get("candidate_id") == selected_id]
    if len(matches) != 1:
        raise ValueError("selected candidate must resolve exactly once in the parameter candidate set")
    candidate = matches[0]
    resolver_hashes = (selection.get("provenance") or {}).get("candidate_content_sha256")
    if not isinstance(resolver_hashes, Mapping) or resolver_hashes.get(selected_id) != candidate.get("candidate_sha256"):
        raise ValueError("Resolver did not pin the selected candidate content SHA")
    composition_hypothesis = candidate.get("composition_hypothesis")
    if not isinstance(composition_hypothesis, Mapping) or not composition_hypothesis:
        raise ValueError("selected candidate requires an explicit element-count composition mapping")
    normalized_composition = {}
    for symbol, count in composition_hypothesis.items():
        if (
            not isinstance(symbol, str) or not symbol.strip()
            or isinstance(count, bool) or not isinstance(count, int) or count < 1
        ):
            raise ValueError("selected candidate composition requires element symbols and positive integer counts")
        normalized_composition[symbol] = count
    expected_atom_count = sum(normalized_composition.values())
    if candidate.get("atom_count") != expected_atom_count:
        raise ValueError("selected candidate atom_count must equal its exact composition total")
    geometry_constructors = {
        "icosahedron": "ase.cluster.Icosahedron",
        "decahedron": "ase.cluster.Decahedron",
        "octahedron": "ase.cluster.Octahedron",
        "wulff": "ase.cluster.wulff.wulff_construction",
    }
    geometry_family = candidate.get("geometry_family")
    if geometry_family not in geometry_constructors:
        raise ValueError("selected candidate geometry is not a registered ASE finite-cluster constructor")
    if candidate.get("constructor") != geometry_constructors[geometry_family]:
        raise ValueError("selected candidate constructor does not match its registered ASE geometry family")
    try:
        from ase.data import atomic_numbers
    except Exception as exc:
        raise RuntimeError(f"ASE periodic-table metadata is unavailable: {type(exc).__name__}: {exc}") from exc
    if not set(normalized_composition).issubset(set(atomic_numbers)):
        raise ValueError("selected candidate contains an element symbol not recognized by ASE")
    request_sha = canonical_sha256(request)
    decision_identity = _approved_selection_identity(request)
    return {
        "request": request,
        "request_sha256": request_sha,
        "candidate": deepcopy(dict(candidate)),
        "component_plan": deepcopy(dict(plan)),
        "candidate_set": deepcopy(dict(candidate_set)),
        "selection": deepcopy(dict(selection)),
        **decision_identity,
        "source_evidence_refs": deepcopy(refs),
    }


def run_selected_finite_cluster_builder_dag(
    build_request: Mapping[str, Any],
    *,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Execute request serialization -> registered Builder -> independent Validator."""
    from .plugin_registry import MODEL_PLUGIN_REGISTRY

    checked = _validate_build_request(build_request)
    request = checked["request"]
    candidate = checked["candidate"]
    candidate_set = checked["candidate_set"]
    plan = checked["component_plan"]
    selection = checked["selection"]
    request_sha = checked["request_sha256"]

    descriptor_reader = getattr(MODEL_PLUGIN_REGISTRY, "operation_descriptors", None)
    if not callable(descriptor_reader):
        raise RuntimeError("ModelPluginRegistry.operation_descriptors() is unavailable")
    registered = descriptor_reader("FINITE_CLUSTER")
    if not isinstance(registered, list):
        raise RuntimeError("FINITE_CLUSTER operation descriptor query did not return a list")
    builder_descriptors = [
        item for item in registered
        if isinstance(item, Mapping) and item.get("operation_id") == BUILDER_OPERATION
    ]
    if len(builder_descriptors) != 1:
        raise RuntimeError("the registered selected-candidate Builder descriptor did not resolve exactly once")
    builder_descriptor = deepcopy(dict(builder_descriptors[0]))
    builder_capability_ref = {
        key: builder_descriptor.get(key)
        for key in ("capability_id", "capability_version", "operation_id", "operation_version", "provider_id")
    }

    recipe_sha_seed = {
        "build_request_sha256": request_sha,
        "component_plan_sha256": plan.get("plan_sha256"),
        "candidate_set_sha256": candidate_set.get("candidate_set_sha256"),
        "selected_candidate_id": request.get("selected_candidate_id"),
        "decision_id": checked["decision_id"],
        "decision_record_id": checked["decision_record_id"],
        "decision_object_type": checked["decision_object_type"],
        "decision_record_sha256": checked["decision_record_sha256"],
    }
    prepare_step_id = "prepare-selected-finite-cluster-build-request"
    builder_step_id = "build-selected-finite-cluster-candidate"
    prepare_output_binding = {
        "output_name": PREPARE_OUTPUT,
        "artifact_role": "selected_finite_cluster_build_request",
        "data_type": PREPARE_DATA_TYPE,
        "format_id": "json",
        "schema_version": PREPARE_SCHEMA,
        "validator_operation_id": PREPARE_VALIDATOR,
        "candidate_state": "INTERMEDIATE",
        "provenance_requirements": [
            "component_plan_id", "component_plan_sha256",
            "candidate_set_id", "candidate_set_sha256",
            "selected_candidate_id", "selected_candidate_sha256",
            "decision_id", "decision_record_id", "decision_object_type",
            "decision_record_sha256", "source_evidence_refs",
            "build_request_sha256",
        ],
    }
    builder_output_binding = {
        "output_name": BUILDER_OUTPUT,
        "artifact_role": "structure_candidate",
        "data_type": BUILDER_DATA_TYPE,
        "format_id": BUILDER_FORMAT,
        "schema_version": BUILDER_SCHEMA,
        "validator_operation_id": BUILDER_VALIDATOR,
        "candidate_state": "VALIDATED_CANDIDATE",
        "provenance_requirements": [
            "candidate_set_id",
            "candidate_set_sha256",
            "selected_candidate_id",
            "selected_candidate_sha256",
            "constructor_parameters",
            "constructor_parameter_sources",
            "scale_parameter_evidence_ref",
            "vacuum_operation_descriptor_ref",
            "source_evidence_refs",
            "output_structure_sha256",
            "ase_version",
            "pbc",
        ],
    }
    decision_sources = [{
        "parameter_path": "build_request.selected_candidate_id",
        "source_kind": "APPROVED_DECISION",
        "decision_id": checked["decision_id"],
        "decision_subject": "finite_cluster_candidate_selection",
        "source_refs": [{
            "object_type": checked["decision_object_type"],
            "object_id": checked["decision_record_id"],
            "schema_version": "1.0.0",
            "sha256": checked["decision_record_sha256"],
        }],
        "value_sha256": canonical_sha256(request.get("selected_candidate_id")),
    }]
    evidence_sources = [{
        "parameter_path": "build_request.source_evidence_refs",
        "source_kind": "MANIFEST_EVIDENCE",
        "evidence_ids": [
            item["evidence_id"] for item in checked["source_evidence_refs"]
        ],
        "source_refs": deepcopy(checked["source_evidence_refs"]),
        "value_sha256": canonical_sha256(request.get("source_evidence_refs")),
    }]
    prepare_step = {
        "step_id": prepare_step_id,
        "operation_id": PREPARE_OPERATION,
        "depends_on": [],
        "capability_ref": {
            "capability_id": PREPARE_CAPABILITY,
            "capability_version": "1.0.0",
            "operation_id": PREPARE_OPERATION,
            "operation_version": "1.0.0",
            "provider_id": PREPARE_PROVIDER,
        },
        "input_bindings": [],
        "output_bindings": [prepare_output_binding],
        "parameters": {"build_request": request},
        "parameter_sources": evidence_sources + decision_sources,
        "execution_policy": {"max_attempts": 1, "retryable_error_codes": []},
    }
    builder_step = {
        "step_id": builder_step_id,
        "operation_id": BUILDER_OPERATION,
        "depends_on": [prepare_step_id],
        "capability_ref": builder_capability_ref,
        "input_bindings": [{
            "binding_id": "selected-build-request",
            "input_name": "build_request",
            "source_kind": "STEP_OUTPUT",
            "source_ref": f"{prepare_step_id}.{PREPARE_OUTPUT}",
            "data_type": PREPARE_DATA_TYPE,
            "expected_format_id": "json",
            "expected_schema_version": PREPARE_SCHEMA,
        }],
        "output_bindings": [builder_output_binding],
        # Keep the exact content-addressed input visible to schema validation;
        # the runtime binding still overwrites it with the byte-identical SHA-pinned
        # STEP_OUTPUT produced by the preparation step.
        "parameters": {"build_request": request},
        "parameter_sources": evidence_sources + decision_sources,
        "execution_policy": {"max_attempts": 1, "retryable_error_codes": []},
    }
    recipe = {
        "schema_version": "1.1.0",
        "recipe_id": "finite-cluster-builder-execution-" + canonical_sha256(recipe_sha_seed)[:20],
        "model_type": "FINITE_CLUSTER",
        "plugin_id": "selected_finite_cluster_candidate_builder",
        "status": "READY_FOR_REVIEW",
        "project_id": str(request.get("project_id") or ""),
        "project_run_id": str(request.get("project_run_id") or ""),
        "target_id": str(request.get("target_id") or ""),
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "target_definition": {
            "scientific_role": "FINITE_CLUSTER_INTERMEDIATE",
            "model_origin": "GENERATED",
            "geometry_type": candidate.get("geometry_family"),
            "constructor": candidate.get("constructor"),
        },
        "composition": deepcopy(candidate.get("composition_hypothesis")),
        "topology": None,
        "electronic_state": {"charge": None, "multiplicity": None, "spin_label": None},
        "construction_steps": [prepare_step, builder_step],
        "validation_contract": {
            "execution_status": "NOT_EXECUTED",
            "scientific_review_required": True,
            "scientific_approval": False,
            "artifact_registration": "NOT_PERFORMED",
        },
        "source_evidence_refs": deepcopy(checked["source_evidence_refs"]),
        "decision_records": deepcopy(request.get("approved_decision_records") or []),
        "evidence_gaps": [],
        "provenance": {
            "build_request_sha256": request_sha,
            "component_plan_sha256": plan.get("plan_sha256"),
            "candidate_set_sha256": candidate_set.get("candidate_set_sha256"),
            "selected_candidate_sha256": candidate.get("candidate_sha256"),
            "decision_id": checked["decision_id"],
            "decision_record_id": checked["decision_record_id"],
            "decision_object_type": checked["decision_object_type"],
            "decision_record_sha256": checked["decision_record_sha256"],
            "execution_only_transient_recipe": True,
            "scientific_approval": False,
        },
    }

    active_request: dict[str, Any] = {}
    run_flags = {
        "builder_invoked": False,
        "coordinates_generated": False,
        "validator_invoked": False,
    }

    def operation_runner(step, resolved_inputs, attempt_root):
        operation = step.get("operation_id")
        if operation == PREPARE_OPERATION:
            material = step.get("parameters", {}).get("build_request")
            if not isinstance(material, Mapping) or canonical_sha256(material) != request_sha:
                return {"status": "FAILED", "error_code": "BUILD_REQUEST_SHA_MISMATCH",
                        "message": "The request to serialize differs from the Resolver-approved request."}
            _validate_build_request(material)
            path = attempt_root / "build_request.json"
            payload = json.dumps(material, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
            path.write_text(payload, encoding="utf-8")
            provenance = {
                "component_plan_id": plan.get("plan_id"),
                "component_plan_sha256": plan.get("plan_sha256"),
                "candidate_set_id": candidate_set.get("candidate_set_id"),
                "candidate_set_sha256": candidate_set.get("candidate_set_sha256"),
                "selected_candidate_id": request.get("selected_candidate_id"),
                "selected_candidate_sha256": candidate.get("candidate_sha256"),
                "decision_id": checked["decision_id"],
                "decision_record_id": checked["decision_record_id"],
                "decision_object_type": checked["decision_object_type"],
                "decision_record_sha256": checked["decision_record_sha256"],
                "source_evidence_refs": checked["source_evidence_refs"],
                "build_request_sha256": request_sha,
            }
            return {
                "status": "SUCCEEDED",
                "outputs": {
                    PREPARE_OUTPUT: {
                        "path": path.name,
                        "data_type": PREPARE_DATA_TYPE,
                        "format_id": "json",
                        "schema_version": PREPARE_SCHEMA,
                        "provenance": provenance,
                    }
                },
            }
        if operation == BUILDER_OPERATION:
            source = resolved_inputs.get("build_request")
            if not isinstance(source, Mapping):
                return {"status": "FAILED", "error_code": "STEP_OUTPUT_MISSING",
                        "message": "Builder did not receive the typed build request through STEP_OUTPUT."}
            source_path = Path(str(source.get("path") or "")).resolve(strict=True)
            if sha256_file(source_path) != source.get("sha256"):
                return {"status": "FAILED", "error_code": "STALE_STEP_OUTPUT_SHA",
                        "message": "Serialized build request bytes do not match the STEP_OUTPUT receipt SHA."}
            material = json.loads(source_path.read_text(encoding="utf-8"))
            if canonical_sha256(material) != request_sha:
                return {"status": "FAILED", "error_code": "BUILD_REQUEST_SHA_MISMATCH",
                        "message": "Builder input is not the exact Resolver-approved build request."}
            active_request.clear()
            active_request.update(material)
            run_flags["builder_invoked"] = True
            built = MODEL_PLUGIN_REGISTRY.invoke(
                BUILDER_OPERATION,
                {"build_request": material},
                output_dir=attempt_root / "builder",
            )
            output_record = built.get("output_record") if isinstance(built, Mapping) else None
            if (
                not isinstance(built, Mapping)
                or built.get("status") != "STRUCTURE_BUILT_FOR_REVIEW"
                or not isinstance(output_record, Mapping)
            ):
                reason = (built or {}).get("decision_required") or (built or {}).get("errors") or [
                    "Registered Builder did not return STRUCTURE_BUILT_FOR_REVIEW."
                ]
                return {"status": "FAILED", "error_code": "BUILDER_BLOCKED",
                        "message": "; ".join(str(item) for item in reason)}
            structure_path = Path(str(output_record.get("path") or "")).resolve(strict=True)
            if not structure_path.is_relative_to(attempt_root.resolve()):
                return {"status": "FAILED", "error_code": "STEP_OUTPUT_PATH_ESCAPE",
                        "message": "Builder output escaped its immutable step attempt directory."}
            if sha256_file(structure_path) != output_record.get("sha256"):
                return {"status": "FAILED", "error_code": "STALE_STEP_OUTPUT_SHA",
                        "message": "Builder output bytes differ from its output record."}
            run_flags["coordinates_generated"] = True
            from ase.io import read
            atoms = read(str(structure_path), format="extxyz")
            embedded = atoms.info.get("pipeline_finite_cluster_build")
            if not isinstance(embedded, str):
                return {"status": "FAILED", "error_code": "OUTPUT_PROVENANCE_MISSING",
                        "message": "Builder output lacks embedded finite-cluster provenance."}
            metadata = json.loads(embedded)
            if metadata.get("build_request_sha256") != request_sha:
                return {"status": "FAILED", "error_code": "OUTPUT_PROVENANCE_MISMATCH",
                        "message": "Builder output provenance does not bind the exact build request."}
            scale = metadata.get("scale_parameter") or {}
            vacuum = metadata.get("vacuum_parameter") or {}
            output_provenance = {
                "candidate_set_id": metadata.get("candidate_set_id"),
                "candidate_set_sha256": metadata.get("candidate_set_sha256"),
                "selected_candidate_id": metadata.get("selected_candidate_id"),
                "selected_candidate_sha256": metadata.get("selected_candidate_sha256"),
                "constructor_parameters": metadata.get("constructor_parameters"),
                "constructor_parameter_sources": metadata.get("constructor_parameter_sources"),
                "scale_parameter_evidence_ref": scale.get("evidence_ref"),
                "vacuum_operation_descriptor_ref": vacuum.get("operation_descriptor_ref"),
                "source_evidence_refs": metadata.get("source_evidence_refs"),
                "output_structure_sha256": output_record.get("sha256"),
                "ase_version": metadata.get("ase_version"),
                "pbc": metadata.get("pbc"),
                "build_request_sha256": request_sha,
            }
            return {
                "status": "SUCCEEDED",
                "outputs": {
                    BUILDER_OUTPUT: {
                        "path": str(structure_path),
                        "data_type": BUILDER_DATA_TYPE,
                        "format_id": BUILDER_FORMAT,
                        "schema_version": BUILDER_SCHEMA,
                        "provenance": output_provenance,
                    }
                },
            }
        return {"status": "FAILED", "error_code": "OPERATION_NOT_REGISTERED",
                "message": f"Unexpected finite-cluster DAG operation: {operation!r}"}

    def validator_runner(binding, output_record, attempt_root):
        validator_id = binding.get("validator_operation_id")
        if validator_id == PREPARE_VALIDATOR:
            path = Path(str(output_record.get("path") or "")).resolve(strict=True)
            if sha256_file(path) != output_record.get("sha256"):
                return {"operation_id": validator_id, "status": "FAIL",
                        "reason": "serialized request SHA differs from the step output record"}
            material = json.loads(path.read_text(encoding="utf-8"))
            if canonical_sha256(material) != request_sha or material != request:
                return {"operation_id": validator_id, "status": "FAIL",
                        "reason": "serialized request is not byte-semantically identical to the approved request"}
            _validate_build_request(material)
            return {"operation_id": validator_id, "status": "PASS",
                    "output_sha256": output_record.get("sha256"),
                    "build_request_sha256": request_sha}
        if validator_id == BUILDER_VALIDATOR:
            run_flags["validator_invoked"] = True
            if not active_request:
                return {"operation_id": validator_id, "status": "FAIL",
                        "reason": "exact STEP_OUTPUT build request is unavailable to the Validator"}
            validator_output = {
                "path": output_record.get("path"),
                "format": "extxyz",
                "size_bytes": Path(str(output_record.get("path"))).stat().st_size,
                "sha256": output_record.get("sha256"),
            }
            report = MODEL_PLUGIN_REGISTRY.invoke(
                BUILDER_VALIDATOR,
                {"build_request": active_request, "output_record": validator_output},
                output_dir=attempt_root / "independent-validation",
            )
            if not isinstance(report, Mapping):
                return {"operation_id": validator_id, "status": "FAIL",
                        "reason": "registered Validator returned a non-object report"}
            return {**dict(report), "operation_id": validator_id}
        return {"operation_id": str(validator_id or ""), "status": "FAIL",
                "reason": "unregistered independent Validator"}

    descriptors = [*registered, _prepare_descriptor()]
    root = Path(output_dir).expanduser().resolve()
    dag_result = orchestrate_model_recipe_dag(
        recipe,
        output_dir=root,
        operation_descriptors=descriptors,
        operation_runner=operation_runner,
        validator_runner=validator_runner,
        external_inputs={},
        platform=sys.platform,
    )
    outputs = [
        item for item in (dag_result.get("candidate_structures") or [])
        if isinstance(item, Mapping) and item.get("output_name") == BUILDER_OUTPUT
    ]
    handoff: dict[str, Any] = {
        "status": "BUILDER_DAG_FAILED",
        "reason": "; ".join(
            str(item.get("message") or item.get("code") or "construction DAG did not complete")
            for item in (dag_result.get("diagnostics") or []) if isinstance(item, Mapping)
        ) or f"construction DAG status: {dag_result.get('status')}",
        "construction_dag_status": dag_result.get("status"),
    }
    builder_result = None
    validator_result = None
    if dag_result.get("status") == "CANDIDATES_READY_FOR_REVIEW" and len(outputs) == 1:
        output = dict(outputs[0])
        validation = output.get("validation")
        report = validation.get("report") if isinstance(validation, Mapping) else None
        if isinstance(report, Mapping) and report.get("status") == "PASS":
            path = Path(str(output.get("path"))).resolve(strict=True)
            output_record = {
                "path": str(path),
                "format": "extxyz",
                "size_bytes": path.stat().st_size,
                "sha256": output.get("sha256"),
            }
            handoff = {
                "status": "VALIDATED_UNAPPROVED_STRUCTURE_CANDIDATE",
                "reason": "Typed STEP_OUTPUT Builder output passed the registered independent exact-byte read-back Validator; scientific approval and freeze remain pending.",
                "output_record": output_record,
                "validation_report_sha256": report.get("report_sha256"),
                "validation_report_path": report.get("report_path"),
                "construction_dag_status": dag_result.get("status"),
            }
            builder_result = {
                "status": "STRUCTURE_BUILT_FOR_REVIEW",
                "output_record": output_record,
                "provenance": deepcopy(dict(output.get("provenance") or {})),
                "scientific_approval": False,
            }
            validator_result = deepcopy(dict(report))
        else:
            handoff = {
                "status": "INDEPENDENT_VALIDATOR_FAILED",
                "reason": "The construction DAG did not persist a matching PASS result from the registered Validator.",
                "construction_dag_status": dag_result.get("status"),
            }
    builder_state = (dag_result.get("step_states") or {}).get(builder_step_id)
    execution = {
        "builder_invoked": bool(run_flags["builder_invoked"] or builder_state == "SUCCEEDED"),
        "coordinates_generated": bool(run_flags["coordinates_generated"] or outputs),
        "validator_invoked": bool(run_flags["validator_invoked"] or outputs),
        "artifact_registration": "NOT_PERFORMED",
        "scientific_approval": False,
        "freeze_status": "NOT_FROZEN",
        "step_receipts": deepcopy(dag_result.get("step_receipts") or []),
        "step_states": deepcopy(dag_result.get("step_states") or {}),
        "execution_order": deepcopy((dag_result.get("provenance") or {}).get("execution_order") or []),
    }
    return {
        "status": (
            "VALIDATED_UNAPPROVED_STRUCTURE_CANDIDATE"
            if handoff.get("status") == "VALIDATED_UNAPPROVED_STRUCTURE_CANDIDATE"
            else str(dag_result.get("status") or "BUILDER_DAG_FAILED")
        ),
        "builder_handoff": handoff,
        "builder_result": builder_result,
        "validator_result": validator_result,
        "construction_dag": dag_result,
        "execution": execution,
        "provenance": {
            "build_request_sha256": request_sha,
            "component_plan_sha256": plan.get("plan_sha256"),
            "candidate_set_sha256": candidate_set.get("candidate_set_sha256"),
            "selected_candidate_sha256": candidate.get("candidate_sha256"),
            "scientific_approval": False,
            "artifact_registration": "NOT_PERFORMED",
            "freeze_status": "NOT_FROZEN",
        },
    }


__all__ = ["run_selected_finite_cluster_builder_dag"]
