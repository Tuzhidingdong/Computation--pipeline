"""Public ModelRecipe v1.1 DAG dispatch over existing provider/validator callables.

The owning ModelRecipe adapter receives a documented one-line hook separately.
This module never creates a second Planner, Registry, Validator store or lifecycle.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import json
from pathlib import Path
from typing import Any
import sys

from .construction_step_orchestrator import ConstructionStepError, canonical_sha256, orchestrate_model_recipe_dag, sha256_file

_PROVIDER_EXPORTS = (
    "build_explicit_coordination_complex",
    "assemble_source_backed_fragments",
    "generate_rigid_body_placement_seeds",
    "run_constrained_minima_hopping",
)
_CANDIDATE_VALIDATOR_IDS = {"validate_candidate_geometry", "validate_candidate_topology"}
_VALIDATOR_EXPORTS = (
    "validate_source_structure_provenance",
    "validate_fragment_atom_provenance",
    "validate_coordination_topology",
    "validate_coordination_complex_build",
    "validate_candidate_geometry",
    "validate_candidate_topology",
    "validate_geometry_report_lineage",
    "validate_topology_report_lineage",
    "validate_valence_electron_spin_parity",
    "validate_structure_operation_output",
    "validate_docked_candidate_set",
    "validate_topology_preservation_report",
)


def is_model_recipe_v11_dag(model_recipe: Any) -> bool:
    """Select only a non-empty ModelRecipe v1.1 construction-step DAG."""
    return (
        isinstance(model_recipe, Mapping)
        and model_recipe.get("schema_version") == "1.1.0"
        and isinstance(model_recipe.get("construction_steps"), list)
        and bool(model_recipe.get("construction_steps"))
    )


def _blocked(code: str, message: str, status: str = "IMPLEMENTATION_GAP") -> dict[str, Any]:
    return {
        "status": status,
        "candidate_structures": [],
        "provenance": {
            "step_execution": "NOT_STARTED",
            "artifact_registration": "NOT_PERFORMED",
            "scientific_approval": False,
        },
        "diagnostics": [{"code": code, "message": message}],
    }


def _public_provider_registry():
    from .plugin_registry import MODEL_PLUGIN_REGISTRY
    from pipeline_contracts.model_plugins import structure

    missing = [name for name in _PROVIDER_EXPORTS if not callable(getattr(structure, name, None))]
    if missing:
        raise ConstructionStepError(
            "PUBLIC_PROVIDER_CONTRACT_UNAVAILABLE",
            "The #84/#86 public structure callables are unavailable: " + ", ".join(missing),
            status="BLOCKED",
        )
    if not callable(getattr(MODEL_PLUGIN_REGISTRY, "operation_descriptors", None)) or not callable(
        getattr(MODEL_PLUGIN_REGISTRY, "invoke", None)
    ):
        raise ConstructionStepError(
            "PUBLIC_PROVIDER_REGISTRY_UNAVAILABLE",
            "The existing ModelPluginRegistry must expose operation_descriptors() and invoke().",
            status="BLOCKED",
        )
    return MODEL_PLUGIN_REGISTRY


def _public_validator_module():
    try:
        from . import structure_validators
    except ImportError as exc:
        raise ConstructionStepError(
            "PUBLIC_VALIDATOR_CONTRACT_UNAVAILABLE",
            "The #115 structure_validators public callable module is absent from this integration baseline; "
            "the DAG route is blocked before output creation or provider invocation.",
            status="BLOCKED",
        ) from exc
    missing = [name for name in _VALIDATOR_EXPORTS if not callable(getattr(structure_validators, name, None))]
    if missing:
        raise ConstructionStepError(
            "PUBLIC_VALIDATOR_CONTRACT_INCOMPLETE",
            "The #115 public validator contract is incomplete: " + ", ".join(missing),
            status="BLOCKED",
        )
    return structure_validators


def _candidate_validator_step_output(step, result, attempt_root):
    """Map the #169 single-report callable into the declared DAG report output.

    The original persisted report is retained untouched in
    independent_validation_reports. The small outer collection file satisfies
    the ModelRecipe typed output binding without rewriting the #169 report.
    """
    operation_id = str(step.get("operation_id") or "")
    if operation_id not in _CANDIDATE_VALIDATOR_IDS:
        return None
    if result.get("status") != "PASS" or result.get("validator_id") != operation_id:
        return {
            "status": "FAILED",
            "error_code": "CANDIDATE_VALIDATION_FAILED",
            "message": f"{operation_id} did not return its own independent PASS report.",
        }
    required = ("report_path", "report_file_sha256", "report_id", "output_report_sha256", "candidate_id")
    missing = [key for key in required if not result.get(key)]
    output_hashes = result.get("output_sha256s")
    if not isinstance(output_hashes, Mapping) or not output_hashes.get("builder_structure"):
        missing.append("output_sha256s.builder_structure")
    output_bindings = step.get("output_bindings") or []
    if missing or len(output_bindings) != 1:
        raise ConstructionStepError(
            "INDEPENDENT_VALIDATION_RECEIPT_INVALID",
            f"{operation_id}: immutable #169 report is missing {missing or 'one output binding is required'}.",
        )
    output_binding = output_bindings[0]
    report_path = Path(str(result["report_path"])).resolve()
    try:
        report_path.relative_to(attempt_root.resolve())
    except ValueError as exc:
        raise ConstructionStepError(
            "INDEPENDENT_VALIDATION_REPORT_PATH_UNSAFE",
            f"{operation_id}: report_path must be inside the current DAG attempt directory.",
        ) from exc
    source_ids = (result.get("input_ids") or {}).get("source_artifact_ids")
    if not isinstance(source_ids, list) or not source_ids:
        raise ConstructionStepError(
            "INDEPENDENT_VALIDATION_RECEIPT_INVALID",
            f"{operation_id}: report must preserve its source Artifact IDs.",
        )
    provenance = dict(result.get("provenance") or {})
    provenance.update({
        "candidate_id": result["candidate_id"],
        "builder_request_id": result.get("builder_request_id"),
        "source_artifact_ids": list(source_ids),
        "input_sha256s": dict(result.get("input_sha256s") or {}),
        "output_sha256s": dict(output_hashes),
        "policy_sha256": result.get("policy_sha256"),
        "validation_report_sha256": result["output_report_sha256"],
    })
    checks = result.get("checks") if isinstance(result.get("checks"), list) else []
    if operation_id == "validate_candidate_geometry":
        provenance.update({
            "input_structure_sha256": output_hashes["builder_structure"],
            "validator_id_version": result.get("validator_version"),
            "geometry_check_ids": [item.get("check_id") for item in checks if isinstance(item, Mapping)],
            "per_check_results": checks,
            "violations": result.get("violations") or [],
        })
    else:
        provenance.update({
            "input_structure_sha256": output_hashes["builder_structure"],
            "validator_id_version": result.get("validator_version"),
            "topology_check_ids": [item.get("check_id") for item in checks if isinstance(item, Mapping)],
            "per_check_results": checks,
            "violations": result.get("violations") or [],
        })
    wrapper = {
        "schema_version": output_binding.get("schema_version"),
        "reports": [dict(result)],
    }
    wrapper_path = attempt_root / f"{output_binding['output_name']}.json"
    wrapper_path.write_text(json.dumps(wrapper, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    return {
        "status": "SUCCEEDED",
        "outputs": {
            output_binding["output_name"]: {
                "path": wrapper_path.name,
                "data_type": output_binding.get("data_type"),
                "format_id": output_binding.get("format_id"),
                "schema_version": output_binding.get("schema_version"),
                "provenance": provenance,
                "independent_validation_reports": [dict(result)],
            }
        },
    }

def _json_pointer_value(payload: Any, pointer: str) -> Any:
    """Resolve a declared RFC 6901 JSON Pointer without evaluating expressions."""
    if pointer == "":
        return payload
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        raise ConstructionStepError(
            "INPUT_VALUE_PATH_INVALID",
            "STEP_OUTPUT value_path must be an RFC 6901 JSON Pointer beginning with '/'.",
        )
    current = payload
    for raw_part in pointer[1:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, Mapping):
            if part not in current:
                raise ConstructionStepError(
                    "INPUT_VALUE_PATH_MISSING",
                    f"STEP_OUTPUT JSON Pointer segment {part!r} is not present.",
                )
            current = current[part]
        elif isinstance(current, list):
            if not part.isdigit() or int(part) >= len(current):
                raise ConstructionStepError(
                    "INPUT_VALUE_PATH_MISSING",
                    f"STEP_OUTPUT array index {part!r} is not present.",
                )
            current = current[int(part)]
        else:
            raise ConstructionStepError(
                "INPUT_VALUE_PATH_INVALID",
                f"STEP_OUTPUT JSON Pointer cannot descend through {type(current).__name__}.",
            )
    return current


def _registry_operation_runner(
    registry, model_recipe, calculator_bindings=None, structure_plugin_registry=None,
    structure_artifact_registrar=None, handoffs=None,
):
    def run(step, resolved_inputs, attempt_root):
        arguments = dict(step.get("parameters") or {})
        input_binding_index = {
            item.get("input_name"): item
            for item in (step.get("input_bindings") or [])
            if isinstance(item, Mapping)
        }
        for input_name, record in resolved_inputs.items():
            binding = input_binding_index.get(input_name, {})
            if isinstance(record, list):
                value = [dict(item) for item in record if isinstance(item, Mapping)]
                if len(value) != len(record):
                    raise ConstructionStepError(
                        "INPUT_BINDING_MISSING",
                        f"{step['step_id']}: repeated input {input_name!r} contains a non-object record.",
                    )
                source_format = ""
            else:
                value = dict(record)
                source_format = str(record.get("format_id") or "").strip().lower()
            is_json_source = (
                source_format in {"json", "application/json"}
                or source_format.endswith("+json")
            )
            if binding.get("source_kind") == "STEP_OUTPUT" and is_json_source:
                if isinstance(record, list):
                    raise ConstructionStepError("INPUT_VALUE_PATH_INVALID", "STEP_OUTPUT JSON value paths do not accept repeated input collections.")
                source_path = Path(str(record.get("path") or ""))
                try:
                    source_payload = json.loads(source_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise ConstructionStepError(
                        "INPUT_VALUE_PATH_INVALID",
                        f"{step['step_id']}: STEP_OUTPUT {input_name!r} is not readable JSON.",
                    ) from exc
                value = _json_pointer_value(source_payload, str(binding.get("value_path") or ""))
            if input_name in arguments and arguments[input_name] != value:
                raise ConstructionStepError(
                    "INPUT_PARAMETER_CONFLICT",
                    f"{step['step_id']}: input binding {input_name!r} conflicts with step parameters.",
                )
            arguments[input_name] = value
        arguments.setdefault("model_recipe_context", {
            "recipe_id": model_recipe.get("recipe_id"),
            "project_run_id": model_recipe.get("project_run_id"),
            "data_classification": model_recipe.get("data_classification", "UNSPECIFIED"),
        })
        if str(step.get("operation_id") or "") == "build_explicit_coordination_complex":
            electronic_state = model_recipe.get("electronic_state") or {}
            arguments.setdefault("source_evidence_refs", list(model_recipe.get("source_evidence_refs") or []))
            arguments.setdefault("decision_records", list(model_recipe.get("decision_records") or []))
            arguments.setdefault("model_composition", dict(model_recipe.get("composition") or {}))
            arguments.setdefault("model_electronic_state", {
                "charge": electronic_state.get("charge"),
                "multiplicity": electronic_state.get("multiplicity"),
            })
            # StructureArtifact custody is created before the independent
            # validator, but Data_analysis registration remains after PASS only.
            arguments.setdefault("fragment_records", list(step.get("parameters", {}).get("fragment_records") or []))
        binding = (calculator_bindings or {}).get(step["step_id"])
        if binding is not None:
            arguments["calculator"] = binding["calculator"]
            arguments["calculator_provenance"] = {
                key: value for key, value in binding.items() if key != "calculator"
            }
        if isinstance(step.get("builder_capability_ref"), Mapping):
            from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
            from .structure_builder_runtime import invoke_registered_structure_builder
            selected_registry = structure_plugin_registry or STRUCTURE_PLUGIN_REGISTRY
            selected_custody_root = (
                getattr(structure_artifact_registrar, "custody_root", None)
                if structure_artifact_registrar is not None else None
            ) or (attempt_root / "structure-custody")
            outcome = invoke_registered_structure_builder(
                model_recipe,
                {
                    "step_id": step["step_id"],
                    "parameters": arguments,
                    "builder_capability_ref": step["builder_capability_ref"],
                    # Forward the step's exact source rows; dropping them would
                    # either fail the provenance gate or silently lose lineage.
                    "parameter_sources": step.get("parameter_sources", []),
                    **(
                        {"operation_descriptor_ref": step["operation_descriptor_ref"]}
                        if isinstance(step.get("operation_descriptor_ref"), Mapping) else {}
                    ),
                },
                output_dir=attempt_root,
                registry=selected_registry,
                custody_root=selected_custody_root,
            )
            output_bindings = step.get("output_bindings") or []
            if len(output_bindings) != 1 or not isinstance(output_bindings[0], Mapping):
                raise ConstructionStepError(
                    "STRUCTURE_BUILDER_OUTPUT_CONTRACT_INVALID",
                    f"{step['step_id']}: registry Builder dispatch currently requires one explicit typed output binding.",
                )
            output_binding = output_bindings[0]
            artifact = outcome["artifact"]
            validation_report = outcome["validation_report"]
            run_target_binding = outcome["binding"]
            descriptor = outcome["descriptor"]
            builder_provenance = validation_report["builder_provenance"]
            if output_binding.get("format_id") != artifact["format"]:
                raise ConstructionStepError(
                    "STRUCTURE_BUILDER_FORMAT_MISMATCH",
                    f"{step['step_id']}: output binding format does not match the registered Builder format.",
                )
            provenance = dict(outcome["builder_result"].get("provenance") or {})
            provenance.update({
                "builder_plugin_id": descriptor["plugin_id"],
                "builder_capability_id": descriptor["capability_id"],
                "builder_capability_version": descriptor["capability_version"],
                "builder_implementation_sha256": builder_provenance["implementation_sha256"],
                "builder_parameter_schema_sha256": outcome["builder_capability_ref"]["parameter_schema_sha256"],
                "builder_structure_sha256": artifact["sha256"],
                "structure_artifact_id": artifact["artifact_id"],
                "structure_binding_id": run_target_binding["binding_id"],
                "derived_structure_sha256": validation_report["derived_structure_sha256"],
                "structure_fingerprint_sha256": validation_report["structure_fingerprint_sha256"],
                "independent_readback_status": validation_report["status"],
                "builder_parameter_sources": list(step.get("parameter_sources") or []),
                "source_evidence_refs": list(model_recipe.get("source_evidence_refs") or []),
            })
            missing_provenance = [
                key for key in output_binding.get("provenance_requirements", [])
                if key not in provenance or provenance[key] in (None, "", [], {})
            ]
            if missing_provenance:
                raise ConstructionStepError(
                    "OUTPUT_PROVENANCE_MISSING",
                    f"{step['step_id']}: registry Builder output is missing declared provenance fields {missing_provenance}.",
                )
            if isinstance(handoffs, dict):
                handoffs[step["step_id"]] = {
                    "artifact": artifact,
                    "validation_report": validation_report,
                    "binding": run_target_binding,
                    "custody_root": outcome["custody_root"],
                }
            return {
                "status": "SUCCEEDED",
                "outputs": {
                    output_binding["output_name"]: {
                        "path": outcome["builder_output_path"],
                        "data_type": output_binding["data_type"],
                        "format_id": artifact["format"],
                        "schema_version": output_binding["schema_version"],
                        "candidate_id": f"{step['step_id']}-candidate-001",
                        "provenance": provenance,
                    }
                },
            }
        operation_id = str(step.get("operation_id") or "")
        selected_structure_registry = structure_plugin_registry
        if selected_structure_registry is None:
            from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
            selected_structure_registry = STRUCTURE_PLUGIN_REGISTRY
        supports_registered_capability = getattr(
            selected_structure_registry, "supports_operation", None
        )
        invoke_registered_capability = getattr(
            selected_structure_registry, "invoke_operation", None
        )
        if (
            callable(supports_registered_capability)
            and callable(invoke_registered_capability)
            # Resolve by operation name first. Once a Structure capability
            # owns this operation, invoke_operation must validate the exact
            # ModelRecipe capability pin; a bad pin must never fall back.
            and supports_registered_capability(operation_id)
        ):
            result = invoke_registered_capability(
                operation_id,
                arguments,
                output_dir=attempt_root,
                platform=sys.platform,
                capability_ref=step.get("capability_ref"),
            )
        else:
            # Keep existing ModelPluginRegistry operations available while
            # progressively promoting them into explicit Structure capabilities.
            result = registry.invoke(
                operation_id, arguments, output_dir=attempt_root
            )
        if not isinstance(result, Mapping):
            raise ConstructionStepError(
                "STEP_OUTPUT_INVALID",
                f"{step['step_id']}: registered public provider returned a non-Mapping result.",
            )
        if (
            len(step.get("output_bindings") or []) == 1
            and isinstance(step["output_bindings"][0], Mapping)
            and step["output_bindings"][0].get("output_adapter_id") == "coordination_complex_structure.v1"
        ):
            if result.get("status") != "STRUCTURE_BUILT_FOR_REVIEW":
                return dict(result)
            artifacts = result.get("artifacts")
            if not isinstance(artifacts, list) or len(artifacts) != 2:
                raise ConstructionStepError(
                    "COORDINATION_BUILDER_ARTIFACTS_INVALID",
                    "STK coordination Builder must return exactly the original extxyz and topology sidecar artifacts.",
                )
            located = {}
            for item in artifacts:
                if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
                    raise ConstructionStepError("COORDINATION_BUILDER_ARTIFACTS_INVALID", "Builder artifact records require relative paths.")
                source_path = (attempt_root / item["path"]).resolve(strict=True)
                try:
                    source_path.relative_to(attempt_root.resolve())
                except ValueError as exc:
                    raise ConstructionStepError("COORDINATION_BUILDER_PATH_INVALID", "Builder output escaped its DAG attempt directory.") from exc
                if source_path.is_symlink() or not source_path.is_file():
                    raise ConstructionStepError("COORDINATION_BUILDER_PATH_INVALID", "Builder output must be a regular non-symlink file.")
                actual_sha = sha256_file(source_path)
                if actual_sha != item.get("sha256"):
                    raise ConstructionStepError("COORDINATION_BUILDER_SHA_MISMATCH", "Builder artifact record SHA differs from exact output bytes.")
                suffix = source_path.suffix.casefold()
                if suffix == ".extxyz":
                    located["structure"] = source_path
                    located["structure_sha256"] = actual_sha
                elif suffix == ".json":
                    located["sidecar"] = source_path
                    located["sidecar_sha256"] = actual_sha
            if set(located) != {"structure", "structure_sha256", "sidecar", "sidecar_sha256"}:
                raise ConstructionStepError("COORDINATION_BUILDER_ARTIFACTS_INVALID", "Builder must return one extxyz and one topology JSON sidecar.")
            sidecar = json.loads(located["sidecar"].read_text(encoding="utf-8"))
            mapping = sidecar.get("source_atom_mapping")
            graph = (sidecar.get("coordination_graph") or {})
            edges = graph.get("edges")
            if not isinstance(mapping, list) or not isinstance(edges, list):
                raise ConstructionStepError("COORDINATION_BUILDER_SIDECAR_INVALID", "Topology sidecar must retain source atom mapping and coordination edges.")
            output_atom_by_source = {
                (str(item.get("placement_id") or ""), str(item.get("source_atom_id") or "")): str(item.get("output_atom_id") or "")
                for item in mapping if isinstance(item, Mapping)
            }
            preview_bonds = []
            for fragment in step.get("parameters", {}).get("fragment_records") or []:
                if not isinstance(fragment, Mapping):
                    continue
                fragment_id = str(fragment.get("fragment_id") or "")
                source_ref = fragment.get("source_artifact_ref", fragment.get("source"))
                artifact_id = str(source_ref.get("artifact_id") or source_ref.get("object_id") or "") if isinstance(source_ref, Mapping) else ""
                for bond in fragment.get("bonds") or []:
                    if not isinstance(bond, Mapping):
                        raise ConstructionStepError("COORDINATION_FRAGMENT_BOND_INVALID", "FragmentRecord bond must be an object.")
                    left = str(bond.get("atom1_source_atom_id") or "")
                    right = str(bond.get("atom2_source_atom_id") or "")
                    left_output = output_atom_by_source.get((fragment_id, left))
                    right_output = output_atom_by_source.get((fragment_id, right))
                    if not left_output or not right_output:
                        raise ConstructionStepError("COORDINATION_FRAGMENT_BOND_UNMAPPED", "A source FragmentRecord internal edge has no exact output atom mapping.")
                    preview_bonds.append({
                        "atom1": left_output,
                        "atom2": right_output,
                        "kind": "covalent",
                        "bond_order": bond.get("bond_order"),
                        "provenance": deepcopy(bond.get("provenance") or {}),
                        "source_artifact_id": artifact_id,
                    })
            coordination_edges = []
            for edge in edges:
                if not isinstance(edge, Mapping):
                    raise ConstructionStepError("COORDINATION_TOPOLOGY_EDGE_INVALID", "Builder coordination edge must be an object.")
                metal_output = output_atom_by_source.get((str(edge.get("metal_placement_id") or ""), str(edge.get("metal_atom_id") or "")))
                ligand_output = output_atom_by_source.get((str(edge.get("ligand_placement_id") or ""), str(edge.get("ligand_atom_id") or "")))
                if not metal_output or not ligand_output:
                    raise ConstructionStepError("COORDINATION_TOPOLOGY_EDGE_UNMAPPED", "Builder coordination edge cannot be resolved to exact output atom IDs.")
                edge_record = {
                    "atom1": metal_output,
                    "atom2": ligand_output,
                    "kind": "coordination",
                    "bond_order": edge.get("bond_order"),
                    "metal_vertex_id": edge.get("metal_vertex_id"),
                    "ligand_vertex_id": edge.get("ligand_vertex_id"),
                    "provenance": {
                        "evidence_ref_ids": sorted({
                            str(identifier)
                            for item in (
                                (step.get("parameters", {}).get("coordination_recipe") or {}).get("topology", {}).get("evidence_binding", {}).get("evidence_ref_ids", [])
                            )
                            for identifier in [item]
                        }),
                    },
                }
                preview_bonds.append(edge_record)
                coordination_edges.append(edge_record)
            preview_topology = {
                "schema_version": "coordination_review_topology/1.0.0",
                "bonds": preview_bonds,
                "coordination_edges": coordination_edges,
                "coordination_graph": graph,
                "source_atom_mapping": mapping,
            }
            preview_topology_path = attempt_root / "coordination_review_topology.json"
            preview_topology_path.write_text(json.dumps(preview_topology, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")

            from pipeline_contracts.model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
            from .structure_builder_handoff import write_pipeline_generated_structure_handoff
            capability_descriptor = STRUCTURE_PLUGIN_REGISTRY.resolve_capability(
                "structure.coordination_complex.stk_explicit_build", platform=sys.platform,
            )
            from pipeline_contracts.model_plugins.structure import coordination_complex as coordination_builder_module
            import hashlib as _hashlib
            implementation_sha = _hashlib.sha256(Path(coordination_builder_module.__file__).read_bytes()).hexdigest()
            parameter_schema_sha = canonical_sha256(capability_descriptor.get("parameter_schema") or {})
            builder_handoff_provenance = {
                "plugin_id": capability_descriptor["plugin_id"],
                "capability_id": capability_descriptor["capability_id"],
                "capability_version": capability_descriptor["capability_version"],
                "implementation_sha256": implementation_sha,
                "parameter_schema_sha256": parameter_schema_sha,
            }
            custody_root = (
                getattr(structure_artifact_registrar, "custody_root", None)
                if structure_artifact_registrar is not None else None
            ) or (attempt_root / "structure-custody")
            scope = {
                "project_id": str(model_recipe.get("project_id") or ""),
                "project_run_id": str(model_recipe.get("project_run_id") or ""),
                "target_id": str(model_recipe.get("target_id") or ""),
            }
            technical_handoff = write_pipeline_generated_structure_handoff(
                located["structure"],
                custody_root=custody_root,
                **scope,
                format_id="extxyz",
                expected_composition=model_recipe.get("composition") or {},
                builder_provenance=builder_handoff_provenance,
                recipe_id=str(model_recipe.get("recipe_id") or ""),
                step_id=str(step.get("step_id") or ""),
            )
            if isinstance(handoffs, dict):
                handoffs[str(step["step_id"])] = {
                    "artifact": technical_handoff["artifact"],
                    "validation_report": technical_handoff["validation_report"],
                    "binding": technical_handoff["binding"],
                    "custody_root": technical_handoff["custody_root"],
                    "builder_provenance": builder_handoff_provenance,
                    "structure_path": str(located["structure"]),
                    "topology_path": str(located["sidecar"]),
                    "topology_sidecar_sha256": located["sidecar_sha256"],
                    "preview_topology_path": str(preview_topology_path),
                    "coordination_edges": coordination_edges,
                }
            input_sha256s = {}
            for name, values in resolved_inputs.items():
                rows = values if isinstance(values, list) else [values]
                for row in rows:
                    if isinstance(row, Mapping) and row.get("sha256"):
                        input_sha256s[str(row.get("artifact_id") or row.get("evidence_id") or name)] = str(row["sha256"])
            result_record = dict(result)
            verification_parameters = {
                "min_interatomic_distance_angstrom": arguments.get("min_interatomic_distance_angstrom"),
            }
            provenance = dict(result.get("provenance") or {})
            provenance.update({
                "output_adapter_id": "coordination_complex_structure.v1",
                "operation_id": operation_id,
                "operation_result_sha256": canonical_sha256(result_record),
                "source_input_sha256s": input_sha256s,
                "verification_parameters_sha256": canonical_sha256(verification_parameters),
                "scientific_approval": False,
                "artifact_registration": "NOT_PERFORMED",
                "minimum_interatomic_distance": {
                    "threshold_angstrom": arguments.get("min_interatomic_distance_angstrom"),
                    "independent_validator": "validate_coordination_complex_build",
                },
                "topology_sidecar_path": str(located["sidecar"]),
                "topology_sidecar_sha256": located["sidecar_sha256"],
                "structure_artifact_id": technical_handoff["artifact"]["artifact_id"],
                "structure_binding_id": technical_handoff["binding"]["binding_id"],
                "builder_implementation_sha256": implementation_sha,
                "builder_parameter_schema_sha256": parameter_schema_sha,
                "builder_plugin_id": capability_descriptor["plugin_id"],
                "builder_capability_id": capability_descriptor["capability_id"],
                "builder_capability_version": capability_descriptor["capability_version"],
            })
            return {
                "status": "SUCCEEDED",
                "outputs": {
                    "candidate_structure": {
                        "path": str(located["structure"]),
                        "sha256": located["structure_sha256"],
                        "data_type": "structure_candidate",
                        "format_id": "extxyz",
                        "schema_version": "1.0.0",
                        "candidate_id": f"coordination-complex-{canonical_sha256(result_record)[:16]}",
                        "candidate_state": "CANDIDATE",
                        "topology_path": str(preview_topology_path),
                        "builder_topology_sidecar_path": str(located["sidecar"]),
                        "builder_validation": dict(result.get("validation") or {}),
                        "coordination": coordination_edges,
                        "provenance": provenance,
                    }
                },
            }
        candidate_validator_output = _candidate_validator_step_output(step, result, attempt_root)
        if candidate_validator_output is not None:
            return candidate_validator_output
        if result.get("status") in {"FAILED", "BLOCKED", "ERROR", "NEEDS_DECISION"}:
            return dict(result)
        if not isinstance(result.get("outputs"), Mapping):
            output_bindings = step.get("output_bindings") or []
            if (
                len(output_bindings) == 1
                and isinstance(output_bindings[0], Mapping)
                and output_bindings[0].get("output_adapter_id") == "json_operation_result.v1"
            ):
                output_binding = output_bindings[0]
                operation_id = str(step.get("operation_id") or "")
                payload = dict(result)
                payload.setdefault("schema_version", output_binding.get("schema_version") or "1.0.0")
                payload.setdefault("operation_id", operation_id)
                verification_parameter_names = (
                    "n_candidates", "distance_range_angstrom",
                    "forbidden_pair_min_distance",
                    "minimum_interfragment_distance_angstrom",
                    "random_seed", "max_attempts_per_candidate",
                    "duplicate_rmsd_tolerance_angstrom",
                    "fmax", "max_steps", "n_keep", "minimum_selected_candidates", "selection_policy",
                    "rmsd_threshold_angstrom",
                    "coordination_fingerprint_cutoff_angstrom",
                    "bond_stretch_factor", "bond_tolerance_angstrom",
                    "topology_failure_policy",
                )
                expected_parameters = {
                    name: arguments[name]
                    for name in verification_parameter_names
                    if name in arguments
                }
                envelope = {
                    "schema_version": "1.0.0",
                    "operation_id": operation_id,
                    "operation_status": str(result.get("status") or ""),
                    "scientific_approval": False,
                    "expected_parameters": expected_parameters,
                    "payload": payload,
                }
                from pipeline_contracts.model_plugins.structure.core import jsonable
                output_path = attempt_root / f"{step['step_id']}.{output_binding['output_name']}.json"
                output_path.write_text(
                    json.dumps(jsonable(envelope), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False),
                    encoding="utf-8",
                )
                provider_digest = canonical_sha256(jsonable(payload))
                calculator_payload = payload.get("calculator")
                calculator_identity = (
                    calculator_payload.get("name")
                    if isinstance(calculator_payload, Mapping) else None
                )
                source_input_sha256s = {
                    name: value.get("sha256")
                    for name, value in sorted(resolved_inputs.items())
                    if value.get("sha256")
                }
                if not source_input_sha256s:
                    # Some registered operations (for example, a typed
                    # StructureMapping parameter) are supplied inline in the
                    # frozen ModelRecipe rather than as an external file.
                    # Retain only canonical digests backed by the Recipe's
                    # explicit parameter-source evidence; never invent a
                    # digest for an unreferenced/unprovenanced value.
                    for source in step.get("parameter_sources") or []:
                        if not isinstance(source, Mapping):
                            continue
                        digest = source.get("value_sha256")
                        evidence_ids = source.get("evidence_ids")
                        parameter_path = str(source.get("parameter_path") or "").strip()
                        if (
                            parameter_path
                            and isinstance(digest, str)
                            and len(digest) == 64
                            and all(character in "0123456789abcdefABCDEF" for character in digest)
                            and isinstance(evidence_ids, list)
                            and any(isinstance(item, str) and item.strip() for item in evidence_ids)
                        ):
                            source_input_sha256s[f"parameter:{parameter_path}"] = digest.lower()
                provenance = {
                    "output_adapter_id": "json_operation_result.v1",
                    "operation_id": operation_id,
                    "provider_operation_status": str(result.get("status") or ""),
                    "operation_result_sha256": provider_digest,
                    "source_input_sha256s": source_input_sha256s,
                    "verification_parameters_sha256": canonical_sha256(expected_parameters),
                    "calculator_identity": calculator_identity,
                    "scientific_approval": False,
                    "artifact_registration": "NOT_PERFORMED",
                    "data_classification": model_recipe.get("data_classification", "UNSPECIFIED"),
                }
                return {
                    "status": "SUCCEEDED",
                    "outputs": {
                        output_binding["output_name"]: {
                            "path": str(output_path),
                            "sha256": sha256_file(output_path),
                            "data_type": output_binding["data_type"],
                            "format_id": output_binding["format_id"],
                            "schema_version": output_binding["schema_version"],
                            "provenance": provenance,
                            **({"candidate_id": str(result["candidate_id"])} if result.get("candidate_id") else {}),
                        }
                    },
                }
            raise ConstructionStepError(
                "PROVIDER_OUTPUT_CONTRACT_UNMAPPED",
                f"{step['step_id']}: provider {step.get('operation_id')!r} did not return declared typed outputs and no explicit output_adapter_id was supplied.",
            )
        return dict(result)

    return run


def _public_validator_runner(
    validators, model_recipe=None, structure_artifact_registrar=None, handoffs=None,
):
    def validate(binding, output_record, attempt_root):
        operation_id = binding.get("validator_operation_id")
        validator = getattr(validators, str(operation_id or ""), None)
        if not callable(validator):
            raise ConstructionStepError(
                "PUBLIC_VALIDATOR_CONTRACT_UNAVAILABLE",
                f"Validator callable {operation_id!r} is not exported by the #115 public contract.",
            )
        request = {}
        for key in ("validator_request", "validator_parameters"):
            value = binding.get(key)
            if isinstance(value, Mapping):
                request.update(value)
        preserved_reports = output_record.get("independent_validation_reports")
        if operation_id in {"validate_geometry_report_lineage", "validate_topology_report_lineage"} and isinstance(preserved_reports, list) and preserved_reports:
            primary = preserved_reports[0]
            if not isinstance(primary, Mapping):
                raise ConstructionStepError("INDEPENDENT_VALIDATION_RECEIPT_INVALID", "The primary #169 validator report is malformed.")
            primary_provenance = dict(primary.get("provenance") or {})
            primary_provenance.update({
                "candidate_id": primary.get("candidate_id"),
                "builder_request_id": primary.get("builder_request_id"),
                "source_artifact_ids": list((primary.get("input_ids") or {}).get("source_artifact_ids") or []),
                "input_sha256s": dict(primary.get("input_sha256s") or {}),
                "output_sha256s": dict(primary.get("output_sha256s") or {}),
                "policy_sha256": primary.get("policy_sha256"),
            })
            report_record = {
                "path": primary.get("report_path"),
                "sha256": primary.get("report_file_sha256"),
                "provenance": primary_provenance,
            }
            request["output_record"] = report_record
            request["report_path"] = primary.get("report_path")
            request["expected_report_file_sha256"] = primary.get("report_file_sha256")
        else:
            request["output_record"] = dict(output_record)
            request["input_records"] = dict(output_record.get("input_records") or {})
            request.setdefault("structure_path", output_record.get("path"))
            request.setdefault("expected_structure_sha256", output_record.get("sha256"))
            request.setdefault("model_recipe", model_recipe)
            output_provenance = output_record.get("provenance") if isinstance(output_record.get("provenance"), Mapping) else {}
            step_id_for_validation = str(output_provenance.get("step_id") or "")
            construction_steps = (
                model_recipe.get("construction_steps") or []
            ) if isinstance(model_recipe, Mapping) else []
            request["construction_step"] = next(
                (dict(item) for item in construction_steps
                 if isinstance(item, Mapping) and str(item.get("step_id") or "") == step_id_for_validation),
                None,
            )
            if isinstance(handoffs, Mapping) and step_id_for_validation in handoffs:
                handoff_for_validation = handoffs[step_id_for_validation]
                request["topology_sidecar_path"] = handoff_for_validation.get("topology_path")
        validation = validator(request, output_dir=attempt_root)
        step_id = (output_record.get("provenance") or {}).get("step_id")
        if (
            isinstance(validation, Mapping)
            and validation.get("status") == "PASS"
            and structure_artifact_registrar is not None
            and isinstance(handoffs, Mapping)
            and step_id in handoffs
        ):
            from .structure_builder_runtime import register_structure_artifact
            handoff = handoffs[step_id]
            reference = register_structure_artifact(
                structure_artifact_registrar,
                handoff["artifact"],
                handoff["validation_report"],
                handoff["binding"],
                custody_root=handoff["custody_root"],
            )
            validation = dict(validation)
            validation["data_analysis_artifact_ref"] = reference
        return validation

    return validate


def execute_model_recipe_v11_dag(
    model_recipe: Mapping[str, Any],
    *,
    output_dir: str | Path,
    external_inputs: Mapping[str, Mapping[str, Any]] | None = None,
    calculator_bindings: Mapping[str, Mapping[str, Any]] | None = None,
    retry_failed_steps=(),
    structure_plugin_registry=None,
    structure_artifact_registrar=None,
    _test_seams: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a v1.1 DAG through public contracts; _test_seams is test-only."""
    if not is_model_recipe_v11_dag(model_recipe):
        return _blocked(
            "MODEL_RECIPE_DAG_NOT_SELECTED",
            "A non-empty ModelRecipe v1.1 construction_steps list is required.",
            status="FAILED_VALIDATION",
        )
    try:
        if _test_seams is not None:
            required = ("operation_descriptors", "operation_runner", "validator_runner")
            missing = [key for key in required if key not in _test_seams]
            if missing:
                raise ConstructionStepError(
                    "INVALID_TEST_SEAMS",
                    "Synthetic test seams are incomplete: " + ", ".join(missing),
                    status="BLOCKED",
                )
            descriptors = _test_seams["operation_descriptors"]
            operation_runner = _test_seams["operation_runner"]
            validator_runner = _test_seams["validator_runner"]
        else:
            validators = _public_validator_module()
            registry = _public_provider_registry()
            descriptors = registry.operation_descriptors(model_recipe.get("model_type"))
            handoffs: dict[str, Any] = {}
            operation_runner = _registry_operation_runner(
                registry, model_recipe, calculator_bindings,
                structure_plugin_registry=structure_plugin_registry,
                structure_artifact_registrar=structure_artifact_registrar,
                handoffs=handoffs,
            )
            validator_runner = _public_validator_runner(
                validators,
                model_recipe=model_recipe,
                structure_artifact_registrar=structure_artifact_registrar,
                handoffs=handoffs,
            )
        return orchestrate_model_recipe_dag(
            model_recipe,
            output_dir=output_dir,
            operation_descriptors=descriptors,
            operation_runner=operation_runner,
            validator_runner=validator_runner,
            external_inputs=external_inputs,
            calculator_bindings=calculator_bindings,
            platform=sys.platform,
            retry_failed_steps=retry_failed_steps,
        )
    except ConstructionStepError as exc:
        return _blocked(exc.code, str(exc))
