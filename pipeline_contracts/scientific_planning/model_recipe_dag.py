"""Backward-compatible semantic validation and planning helpers for ModelRecipe DAGs.

ModelRecipe v1.0.0 remains readable. Version 1.1.0 keeps the same object and
construction_steps field while adding typed dependencies and data bindings.
This module plans/validates contracts only; it never invokes a provider.
"""
from __future__ import annotations

import heapq
import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

MODEL_RECIPE_DAG_VERSION = "1.1.0"
_APPROVED_POLICY_REFS = {"pipeline.structure_workflow_invariants/1.0.0"}
_STEP_OUTPUT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]{0,79})\.([A-Za-z0-9][A-Za-z0-9_.-]{0,79})$")

# This is an operation composition template, not a second capability registry.
# Every operation is resolved against the existing ModelPluginRegistry catalogue.
_STAGE_SPECS = (
    {
        "step_id": "discover-sources",
        "operation_id": "discover_standard_structure_sources",
        "depends_on": [],
        "output": ("source_artifact_refs", "artifact_reference_collection",
                   "application/vnd.pipeline.artifact-reference-collection+json",
                   "source_artifact_refs", "validate_source_evidence"),
        "inputs": (("source_search_evidence", "MANIFEST_EVIDENCE", None),),
        "parameters_key": "discover_standard_structure_sources",
    },
    {
        "step_id": "resolve-sources",
        "operation_id": "resolve_source_artifacts",
        "depends_on": ["discover-sources"],
        "output": ("resolved_sources", "structure_collection",
                   "application/vnd.pipeline.structure-collection+json",
                   "resolved_source_structures", "validate_source_structure_provenance"),
        "inputs": (("source_artifact_refs", "STEP_OUTPUT", "discover-sources.source_artifact_refs"),),
        "parameters_key": "resolve_source_artifacts",
        "optional_when_artifacts_supplied": True,
    },
    {
        "step_id": "extract-fragments",
        "operation_id": "extract_source_fragments",
        "depends_on": ["resolve-sources"],
        "output": ("fragments", "fragment_collection",
                   "application/vnd.pipeline.fragment-collection+json",
                   "source_backed_fragments", "validate_fragment_atom_provenance"),
        "inputs": (("resolved_sources", "STEP_OUTPUT", "resolve-sources.resolved_sources"),),
        "parameters_key": "extract_source_fragments",
    },
    {
        "step_id": "assemble-fragments",
        "operation_id": "assemble_fragment_topology",
        "depends_on": ["extract-fragments"],
        "output": ("assembled_seeds", "structure_collection",
                   "application/vnd.pipeline.structure-collection+json",
                   "assembled_seed_candidates", "validate_coordination_topology"),
        "inputs": (("fragments", "STEP_OUTPUT", "extract-fragments.fragments"),),
        "parameters_key": "assemble_fragment_topology",
    },
    {
        "step_id": "multi-start",
        "operation_id": "generate_multi_start_configurations",
        "depends_on": ["assemble-fragments"],
        "output": ("placements", "placement_ensemble",
                   "application/vnd.pipeline.placement-ensemble+json",
                   "initial_configuration_ensemble", "validate_initial_placement_constraints"),
        "inputs": (("assembled_seeds", "STEP_OUTPUT", "assemble-fragments.assembled_seeds"),),
        "parameters_key": "generate_multi_start_configurations",
    },
    {
        "step_id": "invariant-audit",
        "operation_id": "audit_declared_invariants",
        "depends_on": ["assemble-fragments"],
        "output": ("invariant_contract", "invariant_contract",
                   "application/vnd.pipeline.invariant-contract+json",
                   "declared_invariant_contract", "validate_invariant_contract"),
        "inputs": (("assembled_seeds", "STEP_OUTPUT", "assemble-fragments.assembled_seeds"),),
        "parameters_key": "audit_declared_invariants",
    },
    {
        "step_id": "global-search",
        "operation_id": "run_constrained_global_exploration",
        "depends_on": ["multi-start", "invariant-audit"],
        "output": ("exploration_candidates", "structure_collection",
                   "application/vnd.pipeline.structure-collection+json",
                   "global_search_candidates", "validate_global_search_receipt"),
        "inputs": (
            ("placements", "STEP_OUTPUT", "multi-start.placements"),
            ("invariant_contract", "STEP_OUTPUT", "invariant-audit.invariant_contract"),
        ),
        "parameters_key": "run_constrained_global_exploration",
    },
    {
        "step_id": "local-optimization",
        "operation_id": "optimize_local_geometry",
        "depends_on": ["global-search"],
        "output": ("optimized_candidates", "structure_collection",
                   "application/vnd.pipeline.structure-collection+json",
                   "locally_optimized_candidates", "validate_optimization_receipt"),
        "inputs": (("exploration_candidates", "STEP_OUTPUT", "global-search.exploration_candidates"),),
        "parameters_key": "optimize_local_geometry",
    },
    {
        "step_id": "validate-geometry",
        "operation_id": "validate_candidate_geometry",
        "depends_on": ["local-optimization"],
        "output": ("geometry_reports", "validation_report_collection",
                   "application/vnd.pipeline.validation-report-collection+json",
                   "geometry_validation_reports", "validate_geometry_report_lineage"),
        "inputs": (("optimized_candidates", "STEP_OUTPUT", "local-optimization.optimized_candidates"),),
        "parameters_key": "validate_candidate_geometry",
    },
    {
        "step_id": "validate-topology",
        "operation_id": "validate_candidate_topology",
        "depends_on": ["local-optimization"],
        "output": ("topology_reports", "validation_report_collection",
                   "application/vnd.pipeline.validation-report-collection+json",
                   "topology_validation_reports", "validate_topology_report_lineage"),
        "inputs": (("optimized_candidates", "STEP_OUTPUT", "local-optimization.optimized_candidates"),),
        "parameters_key": "validate_candidate_topology",
    },
    {
        "step_id": "cluster-candidates",
        "operation_id": "cluster_topology_consistent_candidates",
        "depends_on": ["local-optimization", "validate-geometry", "validate-topology"],
        "output": ("candidate_clusters", "candidate_cluster_collection",
                   "application/vnd.pipeline.candidate-cluster-collection+json",
                   "candidate_clusters", "validate_cluster_provenance"),
        "inputs": (
            ("geometry_reports", "STEP_OUTPUT", "validate-geometry.geometry_reports"),
            ("topology_reports", "STEP_OUTPUT", "validate-topology.topology_reports"),
            ("optimized_candidates", "STEP_OUTPUT", "local-optimization.optimized_candidates"),
        ),
        "parameters_key": "cluster_topology_consistent_candidates",
    },
    {
        "step_id": "package-candidates",
        "operation_id": "package_review_candidates",
        "depends_on": ["cluster-candidates"],
        "output": ("review_packages", "review_candidate_package_collection",
                   "application/vnd.pipeline.review-candidate-package-collection+json",
                   "unapproved_review_candidates", "validate_review_candidate_package"),
        "inputs": (("candidate_clusters", "STEP_OUTPUT", "cluster-candidates.candidate_clusters"),),
        "parameters_key": "package_review_candidates",
    },
)



_ENERGY_STAGE_SPEC = {
    "step_id": "evaluate-energy",
    "operation_id": "evaluate_physical_energy",
    "depends_on": ["local-optimization", "validate-geometry", "validate-topology"],
    "output": ("energy_evaluations", "energy_evaluation_collection",
               "application/vnd.pipeline.energy-evaluation-collection+json",
               "physical_energy_evaluations", "validate_energy_evaluation_receipt"),
    "inputs": (
        ("optimized_candidates", "STEP_OUTPUT", "local-optimization.optimized_candidates"),
        ("geometry_reports", "STEP_OUTPUT", "validate-geometry.geometry_reports"),
        ("topology_reports", "STEP_OUTPUT", "validate-topology.topology_reports"),
        ("method_electronic_state_evidence", "MANIFEST_EVIDENCE", None),
    ),
    "parameters_key": "evaluate_physical_energy",
}

def build_finite_cluster_steps(
    *,
    operation_descriptors: Sequence[Mapping[str, Any]],
    formula_evidence_id: str,
    builder_parameters: Mapping[str, Any],
    builder_parameter_sources: Sequence[Mapping[str, Any]],
    builder_operation_descriptor_ref: Mapping[str, Any],
    candidate_set_ref: Mapping[str, Any] | None = None,
    unresolved_reasons: Sequence[str] = (),
) -> dict[str, Any]:
    """Build the two-step, plan-only FINITE_CLUSTER ModelRecipe 1.1 DAG.

    The candidate enumerator consumes the explicit cluster-formula EvidenceRef.
    The Builder consumes only the typed candidate-set output and a descriptor-
    pinned parameter set. With no selected candidate, the Builder step remains
    PLANNABLE_ONLY and no structure is generated.
    """
    if not isinstance(formula_evidence_id, str) or not formula_evidence_id.strip():
        return {"status": "PENDING_FORMULA_EVIDENCE", "construction_steps": [], "blockers": ["A source-backed cluster formula EvidenceRef is required."]}
    by_operation: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in operation_descriptors:
        if isinstance(item, Mapping) and isinstance(item.get("operation_id"), str):
            by_operation[item["operation_id"]].append(dict(item))
    enum_matches = by_operation.get("enumerate_ase_cluster_candidates", [])
    build_matches = by_operation.get("build_finite_metal_cluster", [])
    if len(enum_matches) != 1 or len(build_matches) != 1:
        return {
            "status": "PENDING_OPERATION_DESCRIPTORS",
            "construction_steps": [],
            "blockers": [
                "The existing ModelPluginRegistry must provide exactly one candidate-enumerator and one finite-cluster Builder capability descriptor."
            ],
        }
    enum_descriptor, build_descriptor = enum_matches[0], build_matches[0]
    enum_outputs = enum_descriptor.get("output_contract") or []
    build_outputs = build_descriptor.get("output_contract") or []
    if len(enum_outputs) != 1 or len(build_outputs) != 1:
        return {"status": "INVALID_OPERATION_DESCRIPTORS", "construction_steps": [], "blockers": ["FINITE_CLUSTER operation descriptors must each declare exactly one output contract."]}
    enum_output, build_output = enum_outputs[0], build_outputs[0]
    enum_input_contract = enum_descriptor.get("input_contract") or []
    build_input_contract = build_descriptor.get("input_contract") or []
    enum_input_names = [
        item.get("input_name") for item in enum_input_contract
        if isinstance(item, Mapping)
    ]
    build_input_names = [
        item.get("input_name") for item in build_input_contract
        if isinstance(item, Mapping)
    ]
    # The enumerator consumes exactly one formula EvidenceRef. The Builder's
    # registered input contract may use the legacy typed candidate-set handoff
    # or the current Owner-bound generic contract (frozen ModelRecipe, Owner
    # decisions, Project Run binding). Both are declared by a pinned descriptor;
    # neither is weakened here. The plan-only candidate-set step remains an
    # explicit, replayable artifact handoff in either case.
    _owner_bound_inputs = {
        "model_recipe", "owner_decision_records", "project_run_binding",
    }
    candidate_set_inputs = [
        item for item in build_input_contract
        if isinstance(item, Mapping)
        and item.get("input_name") == "geometry_candidate_set"
        and "finite_cluster_candidate_set" in (item.get("accepted_data_types") or [])
    ]
    build_contract_ok = (
        build_input_names.count("geometry_candidate_set") == 1
        or set(build_input_names) == _owner_bound_inputs
        or len(candidate_set_inputs) == 1
    )
    if (
        enum_input_names != ["cluster_formula_evidence"]
        or not build_contract_ok
        or len(enum_input_names) != len(enum_input_contract)
        or len(build_input_names) != len(build_input_contract)
    ):
        return {"status": "INVALID_OPERATION_DESCRIPTORS", "construction_steps": [], "blockers": ["FINITE_CLUSTER operation descriptors must declare one cluster_formula_evidence input and exactly one typed candidate-set or Owner-bound handoff; additional explicit Builder parameter contracts are allowed."]}

    def capability_ref(descriptor: Mapping[str, Any]) -> dict[str, str]:
        return {
            "capability_id": str(descriptor["capability_id"]),
            "capability_version": str(descriptor["capability_version"]),
            "operation_id": str(descriptor["operation_id"]),
            "operation_version": str(descriptor["operation_version"]),
            "provider_id": str(descriptor["provider_id"]),
        }

    enum_provenance = list(enum_output.get("provenance_requirements") or [])
    build_provenance = list(build_output.get("provenance_requirements") or [])
    if not enum_provenance or not build_provenance:
        return {"status": "INVALID_OPERATION_DESCRIPTORS", "construction_steps": [], "blockers": ["FINITE_CLUSTER operation descriptors must declare output provenance requirements."]}

    enum_output_binding = {
        "output_name": "geometry_candidate_set",
        "artifact_role": "finite_cluster_geometry_candidates",
        "data_type": str(enum_output["data_type"]),
        "format_id": str(enum_output["format_id"]),
        "schema_version": str(enum_output["schema_version"]),
        "validator_operation_id": str(enum_output["validator_operation_id"]),
        "candidate_state": "CANDIDATE",
        "provenance_requirements": enum_provenance,
    }
    builder_output_binding = {
        "output_name": "candidate_structure",
        "artifact_role": "finite_cluster_structure_candidate",
        "data_type": str(build_output["data_type"]),
        "format_id": str(build_output["format_id"]),
        "schema_version": str(build_output["schema_version"]),
        "validator_operation_id": str(build_output["validator_operation_id"]),
        "candidate_state": "INTERMEDIATE",
        "provenance_requirements": build_provenance,
    }
    enum_input_binding = {
        "binding_id": "enumerate-finite-cluster-cluster-formula",
        "input_name": "cluster_formula_evidence",
        "source_kind": "MANIFEST_EVIDENCE",
        "source_ref": formula_evidence_id,
        "data_type": "source_evidence_ref",
        "expected_format_id": "application/vnd.pipeline.evidence-ref+json",
    }
    builder_input_binding = {
        "binding_id": "build-finite-cluster-geometry-candidate-set",
        "input_name": "geometry_candidate_set",
        "source_kind": "STEP_OUTPUT",
        "source_ref": "enumerate-finite-cluster-candidates.geometry_candidate_set",
        "data_type": str(enum_output["data_type"]),
        "expected_format_id": str(enum_output["format_id"]),
        "expected_schema_version": str(enum_output["schema_version"]),
    }
    enum_validator = {
        "validator_id": "validate_finite_cluster_candidate_set",
        "version": "1.0.0",
        "operation_id": str(enum_output["validator_operation_id"]),
        "status": str(enum_output.get("validator_status") or "NOT_REGISTERED"),
    }
    builder_validator = {
        "validator_id": str(build_output["validator_operation_id"]),
        "version": "1.0.0",
        "operation_id": str(build_output["validator_operation_id"]),
        "status": str(build_output.get("validator_status") or "NOT_REGISTERED"),
    }
    enum_step = {
        "step_id": "enumerate-finite-cluster-candidates",
        "operation_id": "enumerate_ase_cluster_candidates",
        "depends_on": [],
        "capability_ref": capability_ref(enum_descriptor),
        "inputs": ["cluster_formula_evidence"],
        "input_bindings": [enum_input_binding],
        "parameters": {},
        "parameter_sources": [],
        "expected_artifacts": ["geometry_candidate_set"],
        "output_bindings": [enum_output_binding],
        "validators": [enum_validator],
        "limits": deepcopy(enum_descriptor.get("limits") or {}),
        "provenance_contract": enum_provenance,
        "execution_policy": {
            "mode": "PLAN_ONLY",
            "retry_policy": "NO_AUTOMATIC_RETRY",
            "max_attempts": 1,
            "random_seed_policy": "DETERMINISTIC_HASH_OF_RECIPE_INPUTS",
            "requires_human_approval_after_candidate_validation": True,
        },
        "execution_status": "PLANNABLE_ONLY",
        "blocked_reasons": [
            "Candidate enumeration is a deterministic Planner output; the DAG preserves the replayable operation contract but does not invoke an executor."
        ],
    }
    builder_params = deepcopy(dict(builder_parameters))
    builder_sources = [deepcopy(dict(item)) for item in builder_parameter_sources if isinstance(item, Mapping)]
    builder_step = {
        "step_id": "build-finite-cluster",
        "operation_id": "build_finite_metal_cluster",
        "depends_on": ["enumerate-finite-cluster-candidates"],
        "capability_ref": capability_ref(build_descriptor),
        "operation_descriptor_ref": deepcopy(dict(builder_operation_descriptor_ref)),
        "inputs": ["geometry_candidate_set"],
        "input_bindings": [builder_input_binding],
        "parameters": builder_params,
        "parameter_sources": builder_sources,
        "expected_artifacts": ["candidate_structure"],
        "output_bindings": [builder_output_binding],
        "validators": [builder_validator],
        "limits": deepcopy(build_descriptor.get("limits") or {}),
        "provenance_contract": build_provenance,
        "execution_policy": {
            "mode": "PLAN_ONLY",
            "retry_policy": "NO_AUTOMATIC_RETRY",
            "max_attempts": 1,
            "random_seed_policy": "DETERMINISTIC_HASH_OF_RECIPE_INPUTS",
            "requires_human_approval_after_candidate_validation": True,
        },
        "execution_status": "PLANNABLE_ONLY",
        "blocked_reasons": list(unresolved_reasons) or [
            "No geometry candidate has been selected; structure materialization is not scheduled."
        ],
    }
    return {
        "status": "PLANNABLE_WITH_UNRESOLVED_CANDIDATES",
        "construction_steps": [enum_step, builder_step],
        "candidate_set_ref": deepcopy(dict(candidate_set_ref)) if isinstance(candidate_set_ref, Mapping) else None,
        "selected_candidate_ids": [],
        "scientific_approval": False,
        "blockers": list(unresolved_reasons),
    }



def build_coordination_complex_steps(
    *,
    operation_descriptors: Sequence[Mapping[str, Any]],
    coordination_recipe: Mapping[str, Any],
    fragment_records: Sequence[Mapping[str, Any]],
    source_evidence_refs: Sequence[Mapping[str, Any]],
    source_artifact_refs: Sequence[Mapping[str, Any]],
    composition: Mapping[str, int],
    electronic_state: Mapping[str, Any],
    platform: str,
) -> dict[str, Any]:
    """Create the source-pinned direct STK Builder DAG for an explicit coordination recipe.

    This path is intentionally narrower than the fragment-first search workflow:
    it executes only when the caller supplies a complete atom-mapped recipe and
    source FragmentRecords. It does not infer a ligand, donor, coordinate, bond,
    charge, spin state, or geometry, and it does not schedule physical-energy
    optimization or candidate ranking.
    """
    from .bundle import canonical_sha256

    def blocked(code: str, reason: str) -> dict[str, Any]:
        return {
            "status": "BLOCKED",
            "construction_steps": [],
            "required_capabilities": [],
            "implementation_gaps": [{
                "code": code,
                "field_path": "model_recipe.construction_steps",
                "why_decisive": reason,
                "minimum_question": (
                    "Supply the missing source-backed coordination recipe/FragmentRecord "
                    "or register the exact missing provider; do not infer atomistic data."
                ),
                "related_evidence_refs": [dict(item) for item in source_evidence_refs if isinstance(item, Mapping)],
            }],
            "rejected_capabilities": [],
            "energy_evaluation_status": "NOT_SCHEDULED_NO_VERIFIED_CALCULATOR",
            "dag_execution_adapter_status": "INTEGRATED_EXECUTABLE_DIRECT_BUILDER",
        }

    if not isinstance(coordination_recipe, Mapping) or coordination_recipe.get("schema_version") != "1.0.0":
        return blocked("COORDINATION_RECIPE_MISSING_OR_INVALID", "A complete coordination_complex_recipe/1.0.0 object is required.")
    if not isinstance(fragment_records, Sequence) or isinstance(fragment_records, (str, bytes)) or not fragment_records:
        return blocked("COORDINATION_FRAGMENT_RECORDS_MISSING", "At least one explicit source FragmentRecord is required for independent fragment/atom lineage validation.")
    if not isinstance(composition, Mapping) or not composition:
        return blocked("COORDINATION_COMPOSITION_MISSING", "A normalized positive element/count mapping is required.")
    normalized_composition = {
        str(element): count for element, count in composition.items()
        if isinstance(element, str) and element.strip()
        and isinstance(count, int) and not isinstance(count, bool) and count > 0
    }
    if len(normalized_composition) != len(composition):
        return blocked("COORDINATION_COMPOSITION_INVALID", "Composition must contain only positive integer element counts.")
    if not isinstance(electronic_state, Mapping):
        return blocked("COORDINATION_ELECTRONIC_STATE_MISSING", "Explicit ModelRecipe charge and multiplicity are required.")
    charge = electronic_state.get("charge")
    multiplicity = electronic_state.get("multiplicity")
    if isinstance(charge, bool) or not isinstance(charge, int) or isinstance(multiplicity, bool) or not isinstance(multiplicity, int) or multiplicity < 1:
        return blocked("COORDINATION_ELECTRONIC_STATE_INVALID", "Explicit integer charge and positive multiplicity are required.")
    if not isinstance(platform, str) or not platform.strip():
        return blocked("COORDINATION_EXECUTION_PLATFORM_MISSING", "A registered execution platform is required for scope verification.")

    evidence_by_id = {
        str(item.get("evidence_id")): dict(item)
        for item in source_evidence_refs
        if isinstance(item, Mapping) and item.get("evidence_id")
    }
    if not evidence_by_id:
        return blocked("COORDINATION_SOURCE_EVIDENCE_MISSING", "At least one same-Run, verified EvidenceRef is required.")

    recipe_evidence_ids: set[str] = set()
    def collect_recipe_bindings(value: Any) -> None:
        if isinstance(value, Mapping):
            binding = value.get("evidence_binding")
            if isinstance(binding, Mapping):
                ids = binding.get("evidence_ref_ids")
                if isinstance(ids, list):
                    recipe_evidence_ids.update(str(item) for item in ids if str(item))
            for child in value.values():
                collect_recipe_bindings(child)
        elif isinstance(value, list):
            for child in value:
                collect_recipe_bindings(child)
    collect_recipe_bindings(coordination_recipe)
    if not recipe_evidence_ids or not recipe_evidence_ids.issubset(set(evidence_by_id)):
        return blocked("COORDINATION_RECIPE_EVIDENCE_UNRESOLVED", "Every coordination recipe EvidenceBinding must resolve to unchanged same-Run EvidenceRefs.")

    fragment_by_id: dict[str, dict[str, Any]] = {}
    fragment_evidence_ids: set[str] = set()
    fragment_artifacts: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(fragment_records):
        if not isinstance(raw, Mapping) or raw.get("schema_version") != "fragment_record/1.0.0":
            return blocked("COORDINATION_FRAGMENT_RECORD_INVALID", f"FragmentRecord[{index}] must use fragment_record/1.0.0.")
        fragment = dict(raw)
        fragment_id = str(fragment.get("fragment_id") or "")
        if not fragment_id or fragment_id in fragment_by_id:
            return blocked("COORDINATION_FRAGMENT_RECORD_INVALID", f"FragmentRecord[{index}] has a missing or duplicate fragment_id.")
        atom_rows = fragment.get("atoms")
        atom_ids = fragment.get("atom_ids")
        if not isinstance(atom_rows, list) or not atom_rows or not isinstance(atom_ids, list):
            return blocked("COORDINATION_FRAGMENT_ATOM_MAP_INVALID", f"FragmentRecord {fragment_id!r} requires explicit atoms and atom_ids.")
        mapped_ids = [str(atom.get("source_atom_id") or "") for atom in atom_rows if isinstance(atom, Mapping)]
        if (
            len(mapped_ids) != len(atom_rows)
            or mapped_ids != [str(item) for item in atom_ids]
            or any(not item for item in mapped_ids)
            or len(mapped_ids) != len(set(mapped_ids))
        ):
            return blocked("COORDINATION_FRAGMENT_ATOM_MAP_INVALID", f"FragmentRecord {fragment_id!r} atom_ids must exactly preserve unique atom record order.")
        evidence_ref = fragment.get("evidence_ref")
        if not isinstance(evidence_ref, Mapping) or not evidence_ref.get("evidence_id"):
            return blocked("COORDINATION_FRAGMENT_EVIDENCE_MISSING", f"FragmentRecord {fragment_id!r} has no source EvidenceRef.")
        evidence_id = str(evidence_ref["evidence_id"])
        if evidence_id not in evidence_by_id or dict(evidence_ref) != evidence_by_id[evidence_id]:
            return blocked("COORDINATION_FRAGMENT_EVIDENCE_UNVERIFIED", f"FragmentRecord {fragment_id!r} EvidenceRef is not bound unchanged to this PlanningInput.")
        fragment_evidence_ids.add(evidence_id)
        source = fragment.get("source_artifact_ref", fragment.get("source"))
        if not isinstance(source, Mapping):
            return blocked("COORDINATION_FRAGMENT_ARTIFACT_MISSING", f"FragmentRecord {fragment_id!r} has no source Data_analysis Artifact reference.")
        artifact_id = str(source.get("artifact_id") or source.get("object_id") or "")
        artifact_sha = str(source.get("sha256") or source.get("artifact_sha256") or "").lower()
        if not artifact_id or not re.fullmatch(r"[0-9a-f]{64}", artifact_sha):
            return blocked("COORDINATION_FRAGMENT_ARTIFACT_INVALID", f"FragmentRecord {fragment_id!r} source Artifact requires exact ID and SHA-256.")
        fragment_artifacts[artifact_id] = {
            "object_type": "DataAnalysisArtifact",
            "object_id": artifact_id,
            "schema_version": "1.0.0",
            "sha256": artifact_sha,
        }
        fragment_by_id[fragment_id] = fragment

    placements = list(coordination_recipe.get("metals") or []) + list(coordination_recipe.get("ligands") or [])
    if not placements or len(placements) != len(fragment_by_id):
        return blocked("COORDINATION_FRAGMENT_COVERAGE_INVALID", "Every explicit STK metal/ligand placement must map one-to-one to a source FragmentRecord.")
    for index, placement in enumerate(placements):
        block = placement.get("building_block") if isinstance(placement, Mapping) else None
        if not isinstance(block, Mapping):
            return blocked("COORDINATION_BUILDING_BLOCK_INVALID", f"Coordination placement[{index}] has no explicit BuildingBlock.")
        fragment_id = str(block.get("building_block_id") or "")
        fragment = fragment_by_id.get(fragment_id)
        if fragment is None:
            return blocked("COORDINATION_FRAGMENT_COVERAGE_INVALID", f"BuildingBlock {fragment_id!r} has no matching source FragmentRecord.")
        fragment_atoms = {
            str(atom.get("source_atom_id")): str(atom.get("element") or "")
            for atom in fragment.get("atoms") or [] if isinstance(atom, Mapping)
        }
        building_atoms = {
            str(atom.get("source_atom_id")): str(atom.get("element") or "")
            for atom in block.get("atoms") or [] if isinstance(atom, Mapping)
        }
        if not building_atoms or fragment_atoms != building_atoms:
            return blocked("COORDINATION_FRAGMENT_ATOM_MISMATCH", f"BuildingBlock {fragment_id!r} atom IDs/elements differ from its source FragmentRecord.")

    descriptor_matches = [
        dict(item) for item in operation_descriptors
        if isinstance(item, Mapping)
        and item.get("operation_id") == "build_explicit_coordination_complex"
        and "COORDINATION_COMPLEX" in (item.get("model_families") or [])
        and item.get("execution_status") == "VERIFIED"
        and item.get("integration_status") == "VERIFIED"
        and item.get("applicability_status") == "VERIFIED"
        and item.get("license_status") == "VERIFIED"
    ]
    if len(descriptor_matches) != 1:
        return blocked("COORDINATION_BUILDER_SCOPE_UNAVAILABLE", "The trusted registry must provide exactly one verified build_explicit_coordination_complex operation.")
    descriptor = descriptor_matches[0]
    outputs = descriptor.get("output_contract")
    if not isinstance(outputs, list) or len(outputs) != 1:
        return blocked("COORDINATION_BUILDER_OUTPUT_CONTRACT_INVALID", "The pinned STK Builder must declare exactly one typed structure output.")
    output = outputs[0]
    if (
        output.get("output_name") != "candidate_structure"
        or output.get("data_type") != "structure_candidate"
        or output.get("format_id") != "extxyz"
        or output.get("validator_operation_id") != "validate_coordination_complex_build"
        or output.get("validator_status") != "VERIFIED"
    ):
        return blocked("COORDINATION_BUILDER_OUTPUT_CONTRACT_INVALID", "The registered coordination Builder output must be a validated extxyz structure_candidate.")

    artifact_refs = [dict(item) for item in source_artifact_refs if isinstance(item, Mapping)]
    for item in fragment_artifacts.values():
        existing = next((row for row in artifact_refs if row.get("object_id") == item["object_id"]), None)
        if existing is not None and (
            existing.get("object_type") != item["object_type"]
            or str(existing.get("sha256") or "").lower() != item["sha256"]
        ):
            return blocked("COORDINATION_FRAGMENT_ARTIFACT_CONFLICT", f"ModelRecipe source Artifact {item['object_id']!r} conflicts with its FragmentRecord SHA.")
        if existing is None:
            artifact_refs.append(item)
    seed = (coordination_recipe.get("geometry") or {}).get("seed_structure")
    if isinstance(seed, Mapping) and seed.get("artifact_id"):
        seed_id = str(seed.get("artifact_id"))
        seed_sha = str(seed.get("artifact_sha256") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", seed_sha):
            return blocked("COORDINATION_SEED_ARTIFACT_INVALID", "The fragment assembly seed Artifact must carry a SHA-256.")
        if not any(row.get("object_id") == seed_id and str(row.get("sha256") or "").lower() == seed_sha for row in artifact_refs):
            return blocked("COORDINATION_SEED_ARTIFACT_UNREGISTERED", "The fragment assembly seed must be a ModelRecipe source Artifact ObjectRef.")

    try:
        from pipeline_contracts.model_plugins.structure.operation_policy import (
            load_operation_descriptor, operation_descriptor_ref,
        )
        pinned_operation_descriptor = load_operation_descriptor(
            "build_explicit_coordination_complex", "1.0.0",
        )
        pinned_operation_ref = operation_descriptor_ref(pinned_operation_descriptor)
        defaults = pinned_operation_descriptor.get("default_parameters") or {}
        minimum_distance_default = defaults.get("min_interatomic_distance_angstrom")
        if not isinstance(minimum_distance_default, Mapping) or minimum_distance_default.get("provenance_class") != "OPERATION_DEFAULT":
            raise ValueError("the pinned STK operation descriptor has no declared steric-distance default")
        min_interatomic_distance = minimum_distance_default.get("value")
        if (
            isinstance(min_interatomic_distance, bool)
            or not isinstance(min_interatomic_distance, (int, float))
            or not math.isfinite(float(min_interatomic_distance))
            or float(min_interatomic_distance) <= 0
        ):
            raise ValueError("the pinned STK operation descriptor steric-distance default is invalid")
    except Exception as exc:
        return blocked("COORDINATION_STERIC_POLICY_UNAVAILABLE", f"The exact operation descriptor did not provide a verified steric policy: {type(exc).__name__}: {exc}")

    parameter_values = {
        "coordination_recipe": deepcopy(dict(coordination_recipe)),
        "fragment_records": [deepcopy(dict(item)) for item in fragment_records],
        "min_interatomic_distance_angstrom": float(min_interatomic_distance),
    }
    source_rows = [
        {
            "parameter_path": "coordination_recipe",
            "source_kind": "MANIFEST_EVIDENCE",
            "evidence_ids": sorted(recipe_evidence_ids),
            "value_sha256": canonical_sha256(parameter_values["coordination_recipe"]),
        },
        {
            "parameter_path": "fragment_records",
            "source_kind": "MANIFEST_EVIDENCE",
            "evidence_ids": sorted(fragment_evidence_ids),
            "value_sha256": canonical_sha256(parameter_values["fragment_records"]),
        },
        {
            "parameter_path": "min_interatomic_distance_angstrom",
            "source_kind": "OPERATION_DEFAULT",
            "operation_descriptor_id": pinned_operation_ref.get("descriptor_id"),
            "operation_descriptor_version": pinned_operation_ref.get("descriptor_version"),
            "operation_descriptor_sha256": pinned_operation_ref.get("descriptor_sha256"),
            "default_id": minimum_distance_default.get("default_id"),
            "value_sha256": canonical_sha256(parameter_values["min_interatomic_distance_angstrom"]),
        },
    ]
    input_bindings = []
    for index, ref in enumerate(artifact_refs, start=1):
        artifact_id = str(ref.get("object_id") or "")
        input_bindings.append({
            "binding_id": f"build-coordination-complex-source-{index:03d}",
            "input_name": "source_artifact_refs",
            "source_kind": "DATA_ANALYSIS_ARTIFACT",
            "source_ref": artifact_id,
            "data_type": "registered_artifact_reference",
            "expected_format_id": "application/vnd.pipeline.data-analysis-artifact-ref+json",
            "expected_sha256": str(ref.get("sha256") or ""),
        })

    required_provenance = list(output.get("provenance_requirements") or [])
    validator_id = str(output["validator_operation_id"])
    step = {
        "step_id": "build-coordination-complex",
        "operation_id": "build_explicit_coordination_complex",
        "depends_on": [],
        "capability_ref": {
            "capability_id": str(descriptor.get("capability_id") or ""),
            "capability_version": str(descriptor.get("capability_version") or ""),
            "operation_id": str(descriptor.get("operation_id") or ""),
            "operation_version": str(descriptor.get("operation_version") or ""),
            "provider_id": str(descriptor.get("provider_id") or ""),
        },
        "operation_descriptor_ref": deepcopy(dict(pinned_operation_ref)),
        "inputs": ["coordination_recipe"] + (["source_artifact_refs"] if input_bindings else []),
        "input_bindings": input_bindings,
        "parameters": parameter_values,
        "parameter_sources": source_rows,
        "expected_artifacts": ["candidate_structure"],
        "output_bindings": [{
            "output_name": "candidate_structure",
            "artifact_role": "coordination_complex_structure_candidate",
            "data_type": "structure_candidate",
            "format_id": "extxyz",
            "schema_version": str(output.get("schema_version") or "1.0.0"),
            "validator_operation_id": validator_id,
            "candidate_state": "CANDIDATE",
            "provenance_requirements": required_provenance,
            "output_adapter_id": "coordination_complex_structure.v1",
        }],
        "validators": [{
            "validator_id": validator_id,
            "version": "1.0.0",
            "operation_id": validator_id,
            "status": "VERIFIED",
        }],
        "limits": deepcopy(descriptor.get("limits") or {}),
        "provenance_contract": required_provenance,
        "execution_policy": {
            "mode": "DELEGATE_TO_EXISTING_DAG_EXECUTOR",
            "retry_policy": "NO_AUTOMATIC_RETRY",
            "max_attempts": 1,
            "random_seed_policy": "NOT_APPLICABLE",
            "requires_human_approval_after_candidate_validation": True,
        },
        "execution_status": "EXECUTABLE",
        "blocked_reasons": [],
    }
    return {
        "status": "READY",
        "construction_steps": [step],
        "required_capabilities": [{
            "capability_id": str(descriptor.get("capability_id") or ""),
            "capability_version": str(descriptor.get("capability_version") or ""),
            "operation_id": str(descriptor.get("operation_id") or ""),
            "operation_version": str(descriptor.get("operation_version") or ""),
            "provider_id": str(descriptor.get("provider_id") or ""),
            "model_type": "COORDINATION_COMPLEX",
            "route_status": "READY",
        }],
        "implementation_gaps": [],
        "rejected_capabilities": [],
        "energy_evaluation_status": "NOT_SCHEDULED_NO_VERIFIED_CALCULATOR",
        "dag_execution_adapter_status": "INTEGRATED_EXECUTABLE_DIRECT_BUILDER",
    }

def stable_topological_order(steps: Sequence[Mapping[str, Any]]) -> list[str]:
    """Return deterministic Kahn order; ties are resolved lexicographically by step_id."""
    if not isinstance(steps, Sequence) or isinstance(steps, (str, bytes)):
        raise TypeError("construction_steps must be a sequence")
    by_id: dict[str, Mapping[str, Any]] = {}
    indegree: dict[str, int] = {}
    children: dict[str, list[str]] = defaultdict(list)
    for step in steps:
        if not isinstance(step, Mapping):
            raise ValueError("every construction step must be an object")
        step_id = step.get("step_id")
        if not isinstance(step_id, str) or not step_id.strip():
            raise ValueError("every DAG step requires a non-empty step_id")
        if step_id in by_id:
            raise ValueError(f"duplicate DAG step_id: {step_id}")
        by_id[step_id] = step
        indegree[step_id] = 0
    for step_id, step in by_id.items():
        dependencies = step.get("depends_on", [])
        if not isinstance(dependencies, list):
            raise ValueError(f"{step_id}.depends_on must be a list")
        if len(dependencies) != len(set(dependencies)):
            raise ValueError(f"{step_id}.depends_on contains duplicate step IDs")
        for dependency in dependencies:
            if dependency not in by_id:
                raise ValueError(f"{step_id} has dangling dependency {dependency!r}")
            if dependency == step_id:
                raise ValueError(f"{step_id} cannot depend on itself")
            indegree[step_id] += 1
            children[dependency].append(step_id)
    ready = [step_id for step_id, count in indegree.items() if count == 0]
    heapq.heapify(ready)
    ordered: list[str] = []
    while ready:
        current = heapq.heappop(ready)
        ordered.append(current)
        for child in sorted(children.get(current, [])):
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, child)
    if len(ordered) != len(by_id):
        cyclic = sorted(step_id for step_id, count in indegree.items() if count > 0)
        raise ValueError("ModelRecipe construction_steps contains a dependency cycle: " + ", ".join(cyclic))
    return ordered


def validate_fragment_atom_lineage(
    source_atom_ids: Sequence[str],
    fragment_records: Sequence[Mapping[str, Any]],
    assembled_atom_id_map: Mapping[str, str],
    *,
    shared_anchor_source_atom_ids: Sequence[str] = (),
) -> dict[str, str]:
    """Validate a source -> fragment -> assembled atom identity map.

    This is a pure receipt-contract validator. It does not generate coordinates,
    infer bonds, or claim that a fragment provider has executed.
    """
    if not isinstance(source_atom_ids, Sequence) or isinstance(source_atom_ids, (str, bytes)):
        raise TypeError("source_atom_ids must be a sequence")
    source_ids = [str(item) for item in source_atom_ids]
    if not source_ids or any(not item.strip() for item in source_ids):
        raise ValueError("source_atom_ids must be non-empty identifiers")
    if len(source_ids) != len(set(source_ids)):
        raise ValueError("source_atom_ids contains duplicate identities")
    if not isinstance(fragment_records, Sequence) or isinstance(fragment_records, (str, bytes)) or not fragment_records:
        raise ValueError("fragment_records must be a non-empty sequence")
    if not isinstance(assembled_atom_id_map, Mapping):
        raise TypeError("assembled_atom_id_map must be a Mapping")

    shared = {str(item) for item in shared_anchor_source_atom_ids}
    if not shared.issubset(set(source_ids)):
        raise ValueError("shared_anchor_source_atom_ids contains an unknown source atom")

    fragment_ids: set[str] = set()
    fragment_source_occurrences: dict[str, list[str]] = defaultdict(list)
    fragment_output_refs: set[str] = set()
    for fragment in fragment_records:
        if not isinstance(fragment, Mapping):
            raise ValueError("each fragment record must be a Mapping")
        fragment_id = fragment.get("fragment_id")
        if not isinstance(fragment_id, str) or not fragment_id.strip() or fragment_id in fragment_ids:
            raise ValueError("fragment_id is missing or duplicated")
        fragment_ids.add(fragment_id)

        fragment_source_ids = fragment.get("source_atom_ids")
        fragment_atom_ids = fragment.get("fragment_atom_ids")
        atom_map = fragment.get("source_to_fragment_atom_id_map")
        if not isinstance(fragment_source_ids, list) or not fragment_source_ids:
            raise ValueError(f"{fragment_id} must declare source_atom_ids")
        if not isinstance(fragment_atom_ids, list) or not fragment_atom_ids:
            raise ValueError(f"{fragment_id} must declare fragment_atom_ids")
        if not isinstance(atom_map, Mapping):
            raise ValueError(f"{fragment_id} must declare source_to_fragment_atom_id_map")
        source_keys = [str(item) for item in fragment_source_ids]
        fragment_values = [str(item) for item in fragment_atom_ids]
        if len(source_keys) != len(set(source_keys)) or len(fragment_values) != len(set(fragment_values)):
            raise ValueError(f"{fragment_id} contains duplicate source or fragment atom IDs")
        if set(atom_map) != set(source_keys):
            raise ValueError(f"{fragment_id} source-to-fragment map does not exactly cover its declared source atoms")
        if set(str(value) for value in atom_map.values()) != set(fragment_values):
            raise ValueError(f"{fragment_id} fragment atom IDs do not match its source-to-fragment map")
        if len(set(str(value) for value in atom_map.values())) != len(atom_map):
            raise ValueError(f"{fragment_id} maps multiple source atoms to one fragment atom")
        for source_id in source_keys:
            if source_id not in source_ids:
                raise ValueError(f"{fragment_id} references unknown source atom {source_id!r}")
            fragment_source_occurrences[source_id].append(fragment_id)
            fragment_atom_id = str(atom_map[source_id])
            fragment_output_refs.add(f"{fragment_id}:{fragment_atom_id}")

    missing = sorted(set(source_ids) - set(fragment_source_occurrences))
    if missing:
        raise ValueError(f"fragment decomposition lost source atoms: {missing}")
    duplicated = sorted(
        source_id for source_id, owners in fragment_source_occurrences.items()
        if len(owners) > 1 and source_id not in shared
    )
    if duplicated:
        raise ValueError(f"source atoms are duplicated across fragments without shared-anchor declaration: {duplicated}")
    undeclared_shared = sorted(
        source_id for source_id in shared
        if len(fragment_source_occurrences.get(source_id, [])) < 2
    )
    if undeclared_shared:
        raise ValueError(f"shared anchor declarations are not backed by repeated fragment membership: {undeclared_shared}")

    supplied_refs = set(str(key) for key in assembled_atom_id_map)
    if supplied_refs != fragment_output_refs:
        missing_refs = sorted(fragment_output_refs - supplied_refs)
        extra_refs = sorted(supplied_refs - fragment_output_refs)
        raise ValueError(
            f"assembled atom map does not exactly cover fragment atoms; missing={missing_refs}, extra={extra_refs}"
        )
    by_source: dict[str, set[str]] = defaultdict(set)
    for fragment in fragment_records:
        fragment_id = str(fragment["fragment_id"])
        for source_id, fragment_atom_id in fragment["source_to_fragment_atom_id_map"].items():
            reference = f"{fragment_id}:{fragment_atom_id}"
            assembled_id = assembled_atom_id_map[reference]
            if not isinstance(assembled_id, str) or not assembled_id.strip():
                raise ValueError(f"assembled atom ID for {reference!r} is empty")
            by_source[str(source_id)].add(assembled_id)

    source_to_assembled: dict[str, str] = {}
    for source_id in source_ids:
        mapped = by_source.get(source_id, set())
        if len(mapped) != 1:
            raise ValueError(
                f"source atom {source_id!r} maps to multiple or no assembled atom IDs: {sorted(mapped)}"
            )
        source_to_assembled[source_id] = next(iter(mapped))
    if len(set(source_to_assembled.values())) != len(source_to_assembled):
        raise ValueError("distinct source atoms were collapsed onto the same assembled atom ID")
    return source_to_assembled


def _mapping_index(items: Any, id_field: str) -> dict[str, Mapping[str, Any]]:
    if not isinstance(items, list):
        return {}
    result: dict[str, Mapping[str, Any]] = {}
    for item in items:
        if not isinstance(item, Mapping) or not item.get(id_field):
            continue
        identifier = str(item[id_field])
        if identifier in result:
            raise ValueError(f"duplicate {id_field} reference: {identifier}")
        result[identifier] = item
    return result


def _descriptor_limits_verified(descriptor: Mapping[str, Any]) -> bool:
    limits = descriptor.get("limits")
    required = descriptor.get("required_limit_fields")
    if not isinstance(limits, Mapping) or limits.get("status") != "VERIFIED":
        return False
    if not isinstance(required, list) or not required:
        return False
    return all(
        isinstance(limits.get(field), (int, float))
        and not isinstance(limits.get(field), bool)
        and limits[field] > 0
        for field in required
    )


def _parameter_value(parameters: Mapping[str, Any], path: str) -> Any:
    current: Any = parameters
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            raise ValueError(f"parameter source path {path!r} does not resolve in step.parameters")
        current = current[part]
    return current


def validate_model_recipe_dag(
    recipe: Mapping[str, Any],
    *,
    capability_descriptors: Sequence[Mapping[str, Any]] | None = None,
) -> None:
    """Validate v1.1.0 DAG semantics after the existing JSON Schema validation.

    A v1.0.0 ModelRecipe is intentionally left to its original schema semantics.
    """
    if not isinstance(recipe, Mapping):
        raise TypeError("ModelRecipe must be a Mapping")
    from pipeline_contracts.model_plugins.structure.operation_policy import validate_operation_descriptor_provenance
    validate_operation_descriptor_provenance(recipe)
    if recipe.get("schema_version") != MODEL_RECIPE_DAG_VERSION:
        return
    steps = recipe.get("construction_steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("ModelRecipe v1.1.0 requires non-empty construction_steps")
    if len(steps) > 64:
        raise ValueError("ModelRecipe DAG may contain at most 64 construction steps")

    order = stable_topological_order(steps)
    actual_order = [str(step.get("step_id")) for step in steps]
    if actual_order != order:
        raise ValueError(
            "construction_steps must be in deterministic topological order; "
            f"expected {order}, received {actual_order}"
        )

    evidence = _mapping_index(recipe.get("source_evidence_refs"), "evidence_id")
    decisions = _mapping_index(recipe.get("decision_records"), "decision_id")
    artifacts: dict[str, Mapping[str, Any]] = {}
    for key in ("input_artifact_refs", "source_artifact_refs"):
        for object_id, ref in _mapping_index(recipe.get(key), "object_id").items():
            existing = artifacts.get(object_id)
            if existing is not None and dict(existing) != dict(ref):
                raise ValueError(f"conflicting Data_analysis Artifact ObjectRefs share object_id {object_id!r}")
            artifacts[object_id] = ref

    descriptor_index: dict[tuple[str, str, str, str], Mapping[str, Any]] = {}
    if capability_descriptors is not None:
        for descriptor in capability_descriptors:
            if not isinstance(descriptor, Mapping):
                continue
            key = (
                str(descriptor.get("capability_id") or ""),
                str(descriptor.get("capability_version") or ""),
                str(descriptor.get("operation_id") or ""),
                str(descriptor.get("provider_id") or ""),
            )
            if all(key):
                if key in descriptor_index:
                    raise ValueError(f"ambiguous registered capability descriptor identity: {key!r}")
                descriptor_index[key] = descriptor

    steps_by_id = {str(step["step_id"]): step for step in steps}
    outputs_by_step: dict[str, dict[str, Mapping[str, Any]]] = {}
    step_position = {step_id: index for index, step_id in enumerate(actual_order)}
    for step in steps:
        step_id = str(step["step_id"])
        capability_ref = step.get("capability_ref")
        if not isinstance(capability_ref, Mapping):
            raise ValueError(f"{step_id}.capability_ref must be an object")
        for key in ("capability_id", "capability_version", "operation_id", "operation_version", "provider_id"):
            if not isinstance(capability_ref.get(key), str) or not capability_ref[key].strip():
                raise ValueError(f"{step_id}.capability_ref.{key} is required")
        if capability_ref["operation_id"] != step.get("operation_id"):
            raise ValueError(f"{step_id} capability_ref.operation_id does not match operation_id")
        key = (
            capability_ref["capability_id"], capability_ref["capability_version"],
            capability_ref["operation_id"], capability_ref["provider_id"],
        )
        if capability_descriptors is not None and key not in descriptor_index:
            raise ValueError(f"{step_id} capability_ref does not resolve to one registered operation descriptor")
        if key in descriptor_index:
            descriptor = descriptor_index[key]
            if capability_ref["operation_version"] != descriptor.get("operation_version"):
                raise ValueError(f"{step_id} capability operation_version does not match the registered descriptor")
            if recipe.get("model_type") not in (descriptor.get("model_families") or []):
                raise ValueError(f"{step_id} capability descriptor does not declare the ModelRecipe model family")
            descriptor_outputs = descriptor.get("output_contract") or []
            for output in step.get("output_bindings") or []:
                matches = [
                    item for item in descriptor_outputs
                    if isinstance(item, Mapping) and item.get("output_name") == output.get("output_name")
                ]
                if len(matches) != 1:
                    raise ValueError(f"{step_id}.{output.get('output_name')} does not resolve to one registered output contract")
                descriptor_output = matches[0]
                for field in ("data_type", "format_id", "schema_version", "validator_operation_id", "provenance_requirements", "output_adapter_id"):
                    if output.get(field) != descriptor_output.get(field):
                        raise ValueError(f"{step_id}.{output.get('output_name')} {field} does not match the registered output contract")
                if (
                    step.get("execution_status") == "EXECUTABLE"
                    and descriptor_output.get("validator_status") != "VERIFIED"
                ):
                    raise ValueError(f"{step_id}.{output.get('output_name')} lacks an independently verified output validator")
            if step.get("execution_status") == "EXECUTABLE":
                supported = descriptor.get("supported_elements") or {}
                composition = recipe.get("composition") or {}
                requested_elements = set(composition) if isinstance(composition, Mapping) else set()
                declared_elements = set(supported.get("elements") or [])
                element_neutral_scope = (
                    descriptor.get("integration_status") == "VERIFIED"
                    and supported.get("status") == "VERIFIED"
                    and "*" in declared_elements
                )
                declared_evidence = descriptor.get("source_evidence_refs")
                runtime_evidence_required = (
                    descriptor.get("source_evidence_status") == "RUNTIME_TYPED_EVIDENCE_REFS_REQUIRED"
                    and isinstance(recipe.get("source_evidence_refs"), list)
                    and bool(recipe.get("source_evidence_refs"))
                )
                pinned_evidence = (
                    descriptor.get("source_evidence_status") == "VERIFIED"
                    and isinstance(declared_evidence, list)
                    and bool(declared_evidence)
                )
                source_evidence_verified = runtime_evidence_required or pinned_evidence
                integration_verified = (
                    descriptor.get("integration_status") == "VERIFIED_FOR_SCOPE"
                    or element_neutral_scope
                )
                if (
                    not integration_verified
                    or descriptor.get("execution_status") not in {"AVAILABLE", "EXECUTABLE", "VERIFIED"}
                    or descriptor.get("license_status") != "VERIFIED"
                    or descriptor.get("applicability_status") != "VERIFIED"
                    or not source_evidence_verified
                ):
                    raise ValueError(f"{step_id} is marked EXECUTABLE without verified capability, runtime source evidence, license and applicability")
                if (
                    supported.get("status") != "VERIFIED"
                    or not (
                        element_neutral_scope
                        or requested_elements.issubset(declared_elements)
                    )
                ):
                    raise ValueError(f"{step_id} is marked EXECUTABLE without verified element coverage")
                requested_geometry = (recipe.get("validation_contract") or {}).get("requested_geometry_type")
                declared_geometry = set(descriptor.get("geometry_types") or [])
                if (
                    not requested_geometry
                    or descriptor.get("geometry_applicability_status") != "VERIFIED"
                    or requested_geometry not in declared_geometry
                ):
                    raise ValueError(f"{step_id} is marked EXECUTABLE without verified geometry applicability")
                requested_platform = (recipe.get("validation_contract") or {}).get("execution_platform")
                if (
                    not requested_platform
                    or descriptor.get("platform_applicability_status") != "VERIFIED"
                    or requested_platform not in set(descriptor.get("platforms") or [])
                ):
                    raise ValueError(f"{step_id} is marked EXECUTABLE without verified platform applicability")
                dependencies = descriptor.get("dependencies", [])
                if any(not isinstance(dep, Mapping) or dep.get("status") != "VERIFIED" for dep in dependencies):
                    raise ValueError(f"{step_id} is marked EXECUTABLE with an unverified runtime dependency")
                if dict(step.get("limits") or {}) != dict(descriptor.get("limits") or {}):
                    raise ValueError(f"{step_id} execution limits do not match the registered capability descriptor")

        provenance_contract = step.get("provenance_contract")
        if (
            not isinstance(provenance_contract, list)
            or not provenance_contract
            or len(provenance_contract) != len(set(provenance_contract))
            or any(not isinstance(item, str) or not item.strip() for item in provenance_contract)
        ):
            raise ValueError(f"{step_id}.provenance_contract must declare unique lineage/receipt requirements")
        outputs = step.get("output_bindings")
        if not isinstance(outputs, list) or not outputs:
            raise ValueError(f"{step_id}.output_bindings must contain at least one typed output")
        output_index: dict[str, Mapping[str, Any]] = {}
        for output in outputs:
            if not isinstance(output, Mapping):
                raise ValueError(f"{step_id}.output_bindings entries must be objects")
            output_name = output.get("output_name")
            if not isinstance(output_name, str) or not output_name.strip():
                raise ValueError(f"{step_id} has an output without output_name")
            if output_name in output_index:
                raise ValueError(f"{step_id} has ambiguous duplicate output binding {output_name!r}")
            for field in ("artifact_role", "data_type", "format_id", "schema_version", "candidate_state", "validator_operation_id"):
                if not isinstance(output.get(field), str) or not output[field].strip():
                    raise ValueError(f"{step_id}.{output_name}.{field} is required")
            if output.get("provenance_requirements") != provenance_contract:
                raise ValueError(f"{step_id}.{output_name} provenance_requirements must match the step provenance_contract")
            if output.get("candidate_state") == "APPROVED":
                raise ValueError(f"{step_id}.{output_name} cannot be marked APPROVED by the Planner")
            output_index[output_name] = output
        outputs_by_step[step_id] = output_index
        expected = step.get("expected_artifacts")
        if (
            not isinstance(expected, list)
            or len(expected) != len(set(expected))
            or set(expected) != set(output_index)
        ):
            raise ValueError(f"{step_id}.expected_artifacts must match output_names exactly without duplicates")

    for step in steps:
        step_id = str(step["step_id"])
        dependencies = set(step.get("depends_on") or [])
        if step.get("execution_status") == "EXECUTABLE":
            blocked_dependencies = [
                dependency for dependency in dependencies
                if steps_by_id[dependency].get("execution_status") != "EXECUTABLE"
            ]
            if blocked_dependencies:
                raise ValueError(f"{step_id} is EXECUTABLE while dependencies are not: {sorted(blocked_dependencies)}")
        inputs = step.get("input_bindings")
        if not isinstance(inputs, list):
            raise ValueError(f"{step_id}.input_bindings must be a list")
        binding_ids: set[str] = set()
        descriptor = descriptor_index.get((
            str((step.get("capability_ref") or {}).get("capability_id") or ""),
            str((step.get("capability_ref") or {}).get("capability_version") or ""),
            str((step.get("capability_ref") or {}).get("operation_id") or ""),
            str((step.get("capability_ref") or {}).get("provider_id") or ""),
        ))
        descriptor_inputs = (descriptor or {}).get("input_contract") or []
        if descriptor is not None:
            declared_names = [
                str(item.get("input_name")) for item in descriptor_inputs
                if isinstance(item, Mapping) and item.get("required", True)
            ]
            supplied_names = [
                str(item.get("input_name")) for item in inputs if isinstance(item, Mapping)
            ]
            parameter_values = step.get("parameters") or {}
            parameter_sources = step.get("parameter_sources") or []
            directly_sourced_parameters = {
                str(item.get("parameter_path"))
                for item in parameter_sources
                if isinstance(item, Mapping)
                and isinstance(item.get("parameter_path"), str)
                and item.get("source_kind") in {
                    "MANIFEST_EVIDENCE", "APPROVED_DECISION", "APPROVED_POLICY",
                    "ARTIFACT_METADATA", "STRUCTURE_REFERENCE", "OPERATION_DEFAULT",
                }
            } if isinstance(parameter_sources, list) else set()
            direct_parameter_names = {
                name for name in declared_names
                if isinstance(parameter_values, Mapping)
                and name in parameter_values
                and name in directly_sourced_parameters
            }
            missing_inputs = sorted(
                set(declared_names) - set(supplied_names) - direct_parameter_names
            )
            if missing_inputs and step.get("execution_status") == "EXECUTABLE":
                raise ValueError(f"{step_id} is missing registered required input bindings: {missing_inputs}")
        for binding in inputs:
            if not isinstance(binding, Mapping):
                raise ValueError(f"{step_id}.input_bindings entries must be objects")
            if descriptor is not None:
                contracts = [
                    item for item in descriptor_inputs
                    if isinstance(item, Mapping) and item.get("input_name") == binding.get("input_name")
                ]
                if len(contracts) != 1:
                    # A plan-only typed STEP_OUTPUT handoff may carry the
                    # enumerator's candidate-set artifact even when the pinned
                    # Builder declares its execution-time audit inputs instead.
                    # This is never an execution authorization: the same binding
                    # must still name an exact producer output below, and
                    # executable steps keep the strict contract check.
                    if not (
                        step.get("execution_status") == "PLANNABLE_ONLY"
                        and binding.get("source_kind") == "STEP_OUTPUT"
                    ):
                        raise ValueError(f"{step_id}.{binding.get('input_name')} does not resolve to one registered input contract")
                else:
                    accepted_types = contracts[0].get("accepted_data_types") or [contracts[0].get("data_type")]
                    if binding.get("data_type") not in accepted_types:
                        raise ValueError(f"{step_id}.{binding.get('input_name')} data_type does not match the registered input contract")
            binding_id = binding.get("binding_id")
            if not isinstance(binding_id, str) or not binding_id.strip() or binding_id in binding_ids:
                raise ValueError(f"{step_id} has a missing or duplicate input binding_id")
            binding_ids.add(binding_id)
            for field in ("input_name", "source_kind", "source_ref", "data_type"):
                if not isinstance(binding.get(field), str) or not binding[field].strip():
                    raise ValueError(f"{step_id} input binding requires {field}")
            kind = binding["source_kind"]
            if kind == "STEP_OUTPUT":
                match = _STEP_OUTPUT.fullmatch(binding["source_ref"])
                if not match:
                    raise ValueError(f"{step_id} has invalid STEP_OUTPUT source_ref {binding['source_ref']!r}")
                producer_id, output_name = match.groups()
                if producer_id not in outputs_by_step or output_name not in outputs_by_step[producer_id]:
                    raise ValueError(f"{step_id} input references missing or ambiguous output {binding['source_ref']!r}")
                if producer_id not in dependencies:
                    raise ValueError(f"{step_id} must directly depend on producer {producer_id!r}")
                if step_position[producer_id] >= step_position[step_id]:
                    raise ValueError(f"{step_id} consumes output before producer {producer_id!r}")
                producer_output = outputs_by_step[producer_id][output_name]
                if binding["data_type"] != producer_output["data_type"]:
                    raise ValueError(f"{step_id} input/output data_type mismatch for {binding['source_ref']}")
                expected_format = binding.get("expected_format_id")
                if not isinstance(expected_format, str) or expected_format != producer_output["format_id"]:
                    raise ValueError(f"{step_id} input/output format mismatch for {binding['source_ref']}")
                expected_schema = binding.get("expected_schema_version")
                if expected_schema is not None and expected_schema != producer_output["schema_version"]:
                    raise ValueError(f"{step_id} input/output schema version mismatch for {binding['source_ref']}")
            elif kind == "DATA_ANALYSIS_ARTIFACT":
                artifact = artifacts.get(binding["source_ref"])
                if artifact is None:
                    raise ValueError(f"{step_id} references an unregistered Data_analysis Artifact {binding['source_ref']!r}")
                if artifact.get("object_type") != "DataAnalysisArtifact":
                    raise ValueError(f"{step_id} source_ref does not identify a DataAnalysisArtifact ObjectRef")
                expected_sha = binding.get("expected_sha256")
                if not isinstance(expected_sha, str) or expected_sha.lower() != str(artifact.get("sha256") or "").lower():
                    raise ValueError(f"{step_id} Artifact SHA-256 does not match the recipe ObjectRef")
                expected_format = binding.get("expected_format_id")
                if not isinstance(expected_format, str) or not expected_format.strip():
                    raise ValueError(f"{step_id} Artifact reference binding requires an explicit reference format")
                artifact_format = artifact.get("format_id")
                if artifact_format is not None and expected_format != artifact_format:
                    raise ValueError(f"{step_id} Artifact format does not match its ObjectRef")
                if step.get("execution_status") == "EXECUTABLE" and expected_format == "UNDECLARED":
                    raise ValueError(f"{step_id} cannot execute with an undeclared Artifact input format")
            elif kind == "MANIFEST_EVIDENCE":
                if binding["source_ref"] not in evidence:
                    raise ValueError(f"{step_id} references unknown Manifest EvidenceRef {binding['source_ref']!r}")
            else:
                raise ValueError(f"{step_id} input source_kind {kind!r} is not supported")

        parameter_sources = step.get("parameter_sources")
        if not isinstance(parameter_sources, list):
            raise ValueError(f"{step_id}.parameter_sources must be a list")
        parameter_paths: set[str] = set()
        for source in parameter_sources:
            if not isinstance(source, Mapping):
                raise ValueError(f"{step_id}.parameter_sources entries must be objects")
            path = source.get("parameter_path")
            source_kind = source.get("source_kind")
            if not isinstance(path, str) or not path.strip() or path in parameter_paths:
                raise ValueError(f"{step_id} has a missing or duplicate parameter_path source")
            parameter_paths.add(path)
            if source_kind == "MANIFEST_EVIDENCE":
                ids = source.get("evidence_ids")
                if not isinstance(ids, list) or not ids or any(item not in evidence for item in ids):
                    raise ValueError(f"{step_id}.{path} does not resolve to registered source EvidenceRefs")
            elif source_kind == "APPROVED_DECISION":
                decision_id = source.get("decision_id")
                decision = decisions.get(str(decision_id))
                if decision is None or decision.get("status") != "APPROVED_BY_USER":
                    raise ValueError(f"{step_id}.{path} does not reference an approved DecisionRecord")
            elif source_kind == "APPROVED_POLICY":
                if source.get("policy_ref") not in _APPROVED_POLICY_REFS:
                    raise ValueError(f"{step_id}.{path} does not resolve to a repository-pinned approved workflow policy")
            elif source_kind == "ARTIFACT_METADATA":
                if str(source.get("artifact_id") or "") not in artifacts:
                    raise ValueError(f"{step_id}.{path} does not reference a recipe source Artifact")
            elif source_kind == "STRUCTURE_REFERENCE":
                ids = source.get("evidence_ids")
                if not isinstance(ids, list) or not ids or any(item not in evidence for item in ids):
                    raise ValueError(f"{step_id}.{path} does not resolve to source-backed lattice/structure reference EvidenceRefs")
            elif source_kind == "OPERATION_DEFAULT":
                if not step.get("operation_descriptor_ref"):
                    raise ValueError(f"{step_id}.{path} OPERATION_DEFAULT requires a pinned operation descriptor")
            else:
                raise ValueError(f"{step_id}.{path} has unsupported parameter source_kind {source_kind!r}")
            value_sha = source.get("value_sha256")
            if not isinstance(value_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value_sha):
                raise ValueError(f"{step_id}.{path} requires a SHA-256 of the parameter value")
            from .bundle import canonical_sha256
            parameter_value = _parameter_value(step.get("parameters") or {}, path)
            if canonical_sha256(parameter_value) != value_sha.lower():
                raise ValueError(f"{step_id}.{path} parameter value SHA-256 does not match the declared source")

        parameters = step.get("parameters") or {}
        if not isinstance(parameters, Mapping):
            raise ValueError(f"{step_id}.parameters must be an object")
        for parameter_name in parameters:
            if not any(
                source_path == parameter_name or source_path.startswith(parameter_name + ".")
                for source_path in parameter_paths
            ):
                raise ValueError(f"{step_id}.{parameter_name} has no parameter_sources provenance")

        validators = step.get("validators")
        if not isinstance(validators, list):
            raise ValueError(f"{step_id}.validators must be a list")
        validator_ids = set()
        for validator in validators:
            if not isinstance(validator, Mapping):
                raise ValueError(f"{step_id}.validators entries must be objects")
            for field in ("validator_id", "version", "operation_id", "status"):
                if not isinstance(validator.get(field), str) or not validator[field].strip():
                    raise ValueError(f"{step_id}.validators requires {field}")
            if validator["validator_id"] in validator_ids:
                raise ValueError(f"{step_id} has ambiguous validator reference {validator['validator_id']!r}")
            validator_ids.add(validator["validator_id"])
        for output in step["output_bindings"]:
            if output["validator_operation_id"] not in {item["operation_id"] for item in validators}:
                raise ValueError(f"{step_id}.{output['output_name']} validator reference is not declared in step.validators")

        execution_status = step.get("execution_status")
        if execution_status not in {
            "EXECUTABLE", "PLANNABLE_ONLY", "UNAVAILABLE", "INCOMPATIBLE",
            "BLOCKED_SCIENTIFIC_DECISION", "BLOCKED_INPUT", "BLOCKED_EXECUTOR_GAP",
        }:
            raise ValueError(f"{step_id}.execution_status is invalid")
        execution_policy = step.get("execution_policy")
        if not isinstance(execution_policy, Mapping):
            raise ValueError(f"{step_id}.execution_policy must be an object")
        if execution_status != "EXECUTABLE" and execution_policy.get("mode") != "PLAN_ONLY":
            raise ValueError(f"{step_id} non-executable status must use execution_policy.mode=PLAN_ONLY")
        if execution_status == "EXECUTABLE":
            if execution_policy.get("mode") != "DELEGATE_TO_EXISTING_DAG_EXECUTOR":
                raise ValueError(f"{step_id} executable status must delegate to the existing DAG executor")
            if execution_policy.get("retry_policy") == "NO_AUTOMATIC_RETRY" and execution_policy.get("max_attempts") != 1:
                raise ValueError(f"{step_id} NO_AUTOMATIC_RETRY must use max_attempts=1")
            if execution_policy.get("requires_human_approval_after_candidate_validation") is not True:
                raise ValueError(f"{step_id} must preserve the existing human Review/Approval boundary")
            if step.get("operation_id") in {"generate_multi_start_configurations", "run_constrained_global_exploration"}:
                if execution_policy.get("random_seed_policy") != "DETERMINISTIC_HASH_OF_RECIPE_INPUTS":
                    raise ValueError(f"{step_id} must declare a deterministic recipe/input-derived random seed")

    non_executable = [
        step for step in steps if step.get("execution_status") != "EXECUTABLE"
    ]
    if recipe.get("status") == "READY_FOR_REVIEW" and non_executable:
        raise ValueError("ModelRecipe cannot be READY_FOR_REVIEW while DAG steps are non-executable")
    if recipe.get("status") == "APPROVED":
        raise ValueError("Planner cannot approve a ModelRecipe")


def build_fragment_first_steps(
    *,
    operation_descriptors: Sequence[Mapping[str, Any]],
    source_artifact_refs: Sequence[Mapping[str, Any]],
    source_evidence_refs: Sequence[Mapping[str, Any]],
    parameter_values: Mapping[str, Any] | None = None,
    parameter_sources: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    decision_blocked: bool = False,
    evidence_blocked: bool = False,
    include_discovery: bool = False,
    requested_elements: Sequence[str] | None = None,
    geometry_type: str | None = None,
    platform: str | None = None,
    method_context_confirmed: bool = False,
    method_evidence_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Compose a source-backed fragment-first coordination workflow from registered operations.

    Missing/PLANNABLE_ONLY providers remain explicit blocked graph candidates.
    No coordinates, bonds, donors, topology, calculators or energy values are invented.
    """
    descriptors = [dict(item) for item in operation_descriptors if isinstance(item, Mapping)]
    by_operation: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for descriptor in descriptors:
        operation_id = descriptor.get("operation_id")
        if isinstance(operation_id, str):
            by_operation[operation_id].append(descriptor)

    evidence_ids = [
        str(item["evidence_id"]) for item in source_evidence_refs
        if isinstance(item, Mapping) and item.get("evidence_id")
    ]
    source_refs = [dict(item) for item in source_artifact_refs if isinstance(item, Mapping)]
    values_by_operation = dict(parameter_values or {})
    sources_by_operation = dict(parameter_sources or {})

    required_elements = set(requested_elements or [])

    def descriptor_is_scope_verified(descriptor: Mapping[str, Any]) -> bool:
        supported = descriptor.get("supported_elements") or {}
        declared = set(supported.get("elements") or [])
        dependencies = descriptor.get("dependencies") or []
        contract_outputs = descriptor.get("output_contract") or []
        return bool(
            descriptor.get("integration_status") == "VERIFIED_FOR_SCOPE"
            and descriptor.get("execution_status") in {"AVAILABLE", "EXECUTABLE"}
            and descriptor.get("license_status") == "VERIFIED"
            and descriptor.get("applicability_status") == "VERIFIED"
            and descriptor.get("source_evidence_status") == "VERIFIED"
            and bool(descriptor.get("source_evidence_refs"))
            and supported.get("status") == "VERIFIED"
            and required_elements.issubset(declared)
            and descriptor.get("geometry_applicability_status") == "VERIFIED"
            and geometry_type is not None
            and geometry_type in set(descriptor.get("geometry_types") or [])
            and descriptor.get("platform_applicability_status") == "VERIFIED"
            and platform is not None
            and platform in set(descriptor.get("platforms") or [])
            and all(isinstance(dep, Mapping) and dep.get("status") == "VERIFIED" for dep in dependencies)
            and _descriptor_limits_verified(descriptor)
            and len(contract_outputs) == 1
            and contract_outputs[0].get("validator_status") == "VERIFIED"
            and _descriptor_limits_verified(descriptor)
        )

    energy_descriptors = by_operation.get("evaluate_physical_energy", [])
    energy = energy_descriptors[0] if len(energy_descriptors) == 1 else None
    energy_output_contracts = (energy or {}).get("output_contract") or []
    energy_verified = bool(
        energy
        and not decision_blocked
        and not evidence_blocked
        and descriptor_is_scope_verified(energy)
        and energy.get("capability_id")
        and energy.get("source_evidence_refs")
        and bool(method_context_confirmed)
        and bool(method_evidence_ids)
        and len(energy_output_contracts) == 1
        and energy_output_contracts[0].get("output_name") == "energy_evaluations"
        and energy_output_contracts[0].get("data_type") == "energy_evaluation_collection"
        and energy_output_contracts[0].get("format_id") == "application/vnd.pipeline.energy-evaluation-collection+json"
        and energy_output_contracts[0].get("validator_operation_id") == "validate_energy_evaluation_receipt"
        and energy_output_contracts[0].get("validator_status") == "VERIFIED"
    )
    if energy_verified:
        required_operations = [
            "resolve_source_artifacts",
            "extract_source_fragments",
            "assemble_fragment_topology",
            "generate_multi_start_configurations",
            "audit_declared_invariants",
            "run_constrained_global_exploration",
            "optimize_local_geometry",
            "validate_candidate_geometry",
            "validate_candidate_topology",
        ]
        if include_discovery:
            required_operations.insert(0, "discover_standard_structure_sources")
        for required_operation in required_operations:
            candidates = by_operation.get(required_operation, [])
            if len(candidates) != 1 or not descriptor_is_scope_verified(candidates[0]):
                energy_verified = False
                break

    specs = [deepcopy(item) for item in _STAGE_SPECS]
    if not include_discovery:
        specs = [item for item in specs if item["operation_id"] != "discover_standard_structure_sources"]
    if energy_verified:
        energy_spec = deepcopy(_ENERGY_STAGE_SPEC)
        cluster_spec = next(item for item in specs if item["operation_id"] == "cluster_topology_consistent_candidates")
        cluster_spec["depends_on"] = list(cluster_spec["depends_on"]) + ["evaluate-energy"]
        cluster_spec["inputs"] = tuple(cluster_spec["inputs"]) + (
            ("energy_evaluations", "STEP_OUTPUT", "evaluate-energy.energy_evaluations"),
        )
        cluster_index = specs.index(cluster_spec)
        specs.insert(cluster_index, energy_spec)

    steps: list[dict[str, Any]] = []
    selected_capabilities: list[dict[str, Any]] = []
    implementation_gaps: list[dict[str, Any]] = []
    rejected_capabilities: list[dict[str, Any]] = []
    outputs: dict[str, dict[str, Any]] = {}
    step_ids = {item["operation_id"]: item["step_id"] for item in specs}

    planned_step_ids: set[str] = set()
    for spec in specs:
        operation_id = spec["operation_id"]
        effective_dependencies = list(spec["depends_on"])
        if operation_id == "resolve_source_artifacts" and not include_discovery:
            effective_dependencies = []
        missing_producers = sorted(set(effective_dependencies) - planned_step_ids)
        if missing_producers:
            implementation_gaps.append({
                "code": "MODEL_RECIPE_DAG_UPSTREAM_OPERATION_NOT_PLANNED",
                "field_path": f"model_recipe.construction_steps.{spec['step_id']}",
                "why_decisive": f"Required upstream operation steps are not registered/planned: {missing_producers}.",
                "minimum_question": "Register the missing public operation adapter; do not bypass the dependency or provide guessed coordinates.",
                "related_evidence_refs": deepcopy(list(source_evidence_refs)),
            })
            rejected_capabilities.append({
                "operation_id": operation_id,
                "capability_id": None,
                "reason": f"required upstream operations were not planned: {missing_producers}",
                "planner_action": "OMITTED; no dangling DAG dependency is emitted.",
            })
            continue
        matches = by_operation.get(operation_id, [])
        if len(matches) != 1:
            reason = (
                "No registered operation descriptor matches this required workflow role."
                if not matches else
                "Multiple registered descriptors claim this operation; route selection is ambiguous."
            )
            implementation_gaps.append({
                "code": "MODEL_RECIPE_OPERATION_ROUTE_AMBIGUOUS" if matches else "MODEL_RECIPE_OPERATION_NOT_REGISTERED",
                "field_path": f"model_recipe.construction_steps.{spec['step_id']}",
                "why_decisive": reason,
                "minimum_question": "This is a Pipeline capability/integration gap; no user coordinates or atom graph are requested.",
                "related_evidence_refs": deepcopy(list(source_evidence_refs)),
            })
            rejected_capabilities.extend({
                "operation_id": operation_id,
                "capability_id": item.get("capability_id"),
                "reason": "ambiguous operation route",
            } for item in matches)
            if not matches:
                rejected_capabilities.append({
                    "operation_id": operation_id,
                    "capability_id": None,
                    "reason": "No operation descriptor is registered in the existing structure plugin route.",
                })
            continue
        descriptor = matches[0]
        families = descriptor.get("model_families") or []
        if "COORDINATION_COMPLEX" not in families:
            rejected_capabilities.append({
                "operation_id": operation_id,
                "capability_id": descriptor.get("capability_id"),
                "reason": "descriptor does not declare COORDINATION_COMPLEX applicability",
            })
            implementation_gaps.append({
                "code": "MODEL_RECIPE_OPERATION_INCOMPATIBLE",
                "field_path": f"model_recipe.construction_steps.{spec['step_id']}",
                "why_decisive": "Registered operation is not declared applicable to COORDINATION_COMPLEX.",
                "minimum_question": "Register a compatible operation descriptor; this is not a scientific decision.",
                "related_evidence_refs": deepcopy(list(source_evidence_refs)),
            })
            continue

        contract_outputs = descriptor.get("output_contract")
        if not isinstance(contract_outputs, list) or len(contract_outputs) != 1:
            implementation_gaps.append({
                "code": "MODEL_RECIPE_OPERATION_OUTPUT_CONTRACT_INVALID",
                "field_path": f"model_recipe.construction_steps.{spec['step_id']}",
                "why_decisive": "The selected operation must declare exactly one typed output bundle for this workflow role.",
                "minimum_question": "Correct the registered operation output contract.",
                "related_evidence_refs": deepcopy(list(source_evidence_refs)),
            })
            continue
        contract_output = contract_outputs[0]
        out_name, out_type, out_format, out_role, validator_operation = spec["output"]
        if (
            contract_output.get("output_name") != out_name
            or contract_output.get("data_type") != out_type
            or contract_output.get("format_id") != out_format
            or contract_output.get("validator_operation_id") != validator_operation
        ):
            implementation_gaps.append({
                "code": "MODEL_RECIPE_OPERATION_OUTPUT_CONTRACT_MISMATCH",
                "field_path": f"model_recipe.construction_steps.{spec['step_id']}",
                "why_decisive": "Registered operation output contract does not match the typed workflow binding contract.",
                "minimum_question": "Version and register a matching public adapter contract.",
                "related_evidence_refs": deepcopy(list(source_evidence_refs)),
            })
            continue

        provenance_requirements = contract_output.get("provenance_requirements")
        if (
            not isinstance(provenance_requirements, list)
            or not provenance_requirements
            or len(provenance_requirements) != len(set(provenance_requirements))
            or any(not isinstance(item, str) or not item.strip() for item in provenance_requirements)
        ):
            implementation_gaps.append({
                "code": "MODEL_RECIPE_PROVENANCE_CONTRACT_MISSING",
                "field_path": f"model_recipe.construction_steps.{spec['step_id']}.output_bindings",
                "why_decisive": "The registered operation does not declare explicit output-lineage and receipt provenance requirements.",
                "minimum_question": "Register the versioned source/atom/transform/receipt provenance contract for this operation.",
                "related_evidence_refs": deepcopy(list(source_evidence_refs)),
            })
            continue

        status = str(descriptor.get("execution_status") or "UNAVAILABLE").upper()
        integration = str(descriptor.get("integration_status") or "").upper()
        dependency_states = [
            str(item.get("status") or "").upper()
            for item in descriptor.get("dependencies", []) if isinstance(item, Mapping)
        ]
        descriptor_elements = descriptor.get("supported_elements") or {}
        declared_elements = set(descriptor_elements.get("elements") or [])
        elements_verified = (
            descriptor_elements.get("status") == "VERIFIED"
            and set(requested_elements or []).issubset(declared_elements)
        )
        descriptor_geometry_types = set(descriptor.get("geometry_types") or [])
        geometry_verified = (
            descriptor.get("geometry_applicability_status") == "VERIFIED"
            and geometry_type is not None
            and geometry_type in descriptor_geometry_types
        )
        platform_verified = (
            descriptor.get("platform_applicability_status") == "VERIFIED"
            and platform is not None
            and platform in set(descriptor.get("platforms") or [])
        )
        source_verified = (
            descriptor.get("source_evidence_status") == "VERIFIED"
            and bool(descriptor.get("source_evidence_refs"))
        )
        verified = (
            integration == "VERIFIED_FOR_SCOPE"
            and status in {"AVAILABLE", "EXECUTABLE"}
            and descriptor.get("license_status") == "VERIFIED"
            and descriptor.get("applicability_status") == "VERIFIED"
            and source_verified
            and elements_verified
            and geometry_verified
            and platform_verified
            and all(item == "VERIFIED" for item in dependency_states)
            and _descriptor_limits_verified(descriptor)
            and contract_output.get("validator_status") == "VERIFIED"
        )
        if decision_blocked:
            execution_status = "BLOCKED_SCIENTIFIC_DECISION"
            blocked_reason = "A source-backed scientific alternative requires an approved DecisionRecord."
        elif evidence_blocked:
            execution_status = "BLOCKED_INPUT"
            blocked_reason = "A decisive source-backed scientific input is missing or unresolved."
        elif verified:
            execution_status = "EXECUTABLE"
            blocked_reason = ""
        elif status == "INCOMPATIBLE":
            execution_status = "INCOMPATIBLE"
            blocked_reason = str(descriptor.get("reason") or "Operation is incompatible with the requested system.")
        elif status == "UNAVAILABLE":
            execution_status = "UNAVAILABLE"
            blocked_reason = str(descriptor.get("reason") or "Operation is unavailable in the current registered capability set.")
        else:
            execution_status = "PLANNABLE_ONLY"
            blocked_reason = (
                "Independent output validator is not verified."
                if contract_output.get("validator_status") != "VERIFIED" else
                "Bounded operation limits are not verified."
                if not _descriptor_limits_verified(descriptor) else
                str(descriptor.get("reason") or "Provider/adapter or scope-specific verification is pending.")
            )

        if execution_status != "EXECUTABLE":
            implementation_gaps.append({
                "code": (
                    "MODEL_RECIPE_SCIENTIFIC_DECISION_REQUIRED"
                    if execution_status == "BLOCKED_SCIENTIFIC_DECISION" else
                    "MODEL_RECIPE_INPUT_UNRESOLVED"
                    if execution_status == "BLOCKED_INPUT" else
                    "MODEL_RECIPE_OPERATION_INCOMPATIBLE"
                    if execution_status == "INCOMPATIBLE" else
                    "MODEL_RECIPE_OPERATION_UNAVAILABLE"
                    if execution_status == "UNAVAILABLE" else
                    "MODEL_RECIPE_OPERATION_PLANNABLE_ONLY"
                ),
                "field_path": f"model_recipe.construction_steps.{spec['step_id']}",
                "why_decisive": blocked_reason,
                "minimum_question": (
                    "Resolve the corresponding scientific DecisionRecord before executable planning."
                    if execution_status == "BLOCKED_SCIENTIFIC_DECISION" else
                    "This is a source-evidence or software integration gap; do not supply guessed coordinates."
                ),
                "related_evidence_refs": deepcopy(list(source_evidence_refs)),
            })

        depends_on = effective_dependencies

        input_bindings: list[dict[str, Any]] = []
        input_specs = list(spec["inputs"])
        if operation_id == "resolve_source_artifacts" and not include_discovery:
            input_specs = [("source_artifact_refs", "DATA_ANALYSIS_ARTIFACT", None)]
        for input_name, source_kind, source_ref in input_specs:
            if source_kind == "STEP_OUTPUT":
                producer_id, output_name = str(source_ref).split(".", 1)
                producer_output = outputs.get(str(source_ref))
                if producer_output is None:
                    implementation_gaps.append({
                        "code": "MODEL_RECIPE_DAG_INPUT_PRODUCER_MISSING",
                        "field_path": f"model_recipe.construction_steps.{spec['step_id']}.input_bindings",
                        "why_decisive": f"Required producer output {source_ref!r} was not planned.",
                        "minimum_question": "Repair the registered workflow operation dependencies.",
                        "related_evidence_refs": deepcopy(list(source_evidence_refs)),
                    })
                    continue
                input_bindings.append({
                    "binding_id": f"{spec['step_id']}-{input_name}",
                    "input_name": input_name,
                    "source_kind": "STEP_OUTPUT",
                    "source_ref": str(source_ref),
                    "data_type": producer_output["data_type"],
                    "expected_format_id": producer_output["format_id"],
                    "expected_schema_version": producer_output["schema_version"],
                })
            elif source_kind == "DATA_ANALYSIS_ARTIFACT":
                for index, artifact_ref in enumerate(source_refs, start=1):
                    input_bindings.append({
                        "binding_id": f"{spec['step_id']}-{input_name}-{index:03d}",
                        "input_name": input_name,
                        "source_kind": "DATA_ANALYSIS_ARTIFACT",
                        "source_ref": str(artifact_ref["object_id"]),
                        "data_type": "registered_artifact_reference",
                        "expected_format_id": "application/vnd.pipeline.data-analysis-artifact-ref+json",
                        "expected_sha256": str(artifact_ref.get("sha256") or ""),
                    })
            elif source_kind == "MANIFEST_EVIDENCE":
                selected_evidence_ids = (
                    [item for item in (method_evidence_ids or []) if item in evidence_ids]
                    if spec["step_id"] == "evaluate-energy" else evidence_ids
                )
                for evidence_id in selected_evidence_ids:
                    input_bindings.append({
                        "binding_id": f"{spec['step_id']}-{input_name}-{evidence_id}",
                        "input_name": input_name,
                        "source_kind": "MANIFEST_EVIDENCE",
                        "source_ref": evidence_id,
                        "data_type": "source_evidence_ref",
                        "expected_format_id": "application/vnd.pipeline.evidence-ref+json",
                    })

        params = deepcopy(values_by_operation.get(operation_id) or {})
        params.update({
            key: value for key, value in (
                ("preserve_source_atom_ids", True),
                ("preserve_connectivity_and_coordination_edges", True),
                ("preserve_rigid_body_transform_provenance", True),
            )
            if operation_id == "extract_source_fragments"
        })
        if operation_id == "generate_multi_start_configurations":
            params.setdefault("enumeration_policy", "DETERMINISTIC_SOURCE_AND_RECIPE_HASH_ORDER")
        if operation_id == "run_constrained_global_exploration":
            params.setdefault("must_preserve_declared_invariants", True)
            params.setdefault("requires_compatible_physical_calculator", True)
        if operation_id == "optimize_local_geometry":
            params.setdefault("requires_compatible_calculator", True)
        if operation_id == "cluster_topology_consistent_candidates":
            params.setdefault("must_not_rank_by_nonphysical_construction_scores", True)

        raw_sources = sources_by_operation.get(operation_id, [])
        source_rows = [deepcopy(dict(item)) for item in raw_sources if isinstance(item, Mapping)]
        for path, value in params.items():
            if any(item.get("parameter_path") == path for item in source_rows):
                continue
            if path in {"preserve_source_atom_ids", "preserve_connectivity_and_coordination_edges",
                        "preserve_rigid_body_transform_provenance", "enumeration_policy",
                        "must_preserve_declared_invariants", "requires_compatible_physical_calculator",
                        "requires_compatible_calculator", "must_not_rank_by_nonphysical_construction_scores"}:
                from .bundle import canonical_sha256
                source_rows.append({
                    "parameter_path": path,
                    "source_kind": "APPROVED_POLICY",
                    "policy_ref": "pipeline.structure_workflow_invariants/1.0.0",
                    "evidence_ids": [],
                    "value_sha256": canonical_sha256(value),
                })
            else:
                implementation_gaps.append({
                    "code": "MODEL_RECIPE_PARAMETER_SOURCE_MISSING",
                    "field_path": f"model_recipe.construction_steps.{spec['step_id']}.parameters.{path}",
                    "why_decisive": "A non-default operation parameter has no EvidenceRef, approved DecisionRecord, policy or Artifact metadata source.",
                    "minimum_question": "Attach the existing parameter source or remove the unsupported parameter; do not invent its provenance.",
                    "related_evidence_refs": deepcopy(list(source_evidence_refs)),
                })

        validators = [{
            "validator_id": validator_operation,
            "version": "1.0.0",
            "operation_id": validator_operation,
            "status": str(contract_output.get("validator_status") or "NOT_REGISTERED"),
        }]
        output_binding = {
            "output_name": out_name,
            "artifact_role": out_role,
            "data_type": out_type,
            "format_id": out_format,
            "schema_version": str(contract_output.get("schema_version") or "1.0.0"),
            "validator_operation_id": validator_operation,
            "candidate_state": "CANDIDATE" if operation_id == "package_review_candidates" else "INTERMEDIATE",
            "provenance_requirements": provenance_requirements,
            **(
                {"output_adapter_id": str(contract_output["output_adapter_id"])}
                if contract_output.get("output_adapter_id") else {}
            ),
        }
        outputs[f"{spec['step_id']}.{out_name}"] = output_binding
        selected_capabilities.append({
            "capability_id": descriptor.get("capability_id"),
            "capability_version": descriptor.get("capability_version"),
            "operation_id": operation_id,
            "operation_version": descriptor.get("operation_version"),
            "provider_id": descriptor.get("provider_id"),
            "integration_status": integration,
            "execution_status": status,
            "selected_for": spec["step_id"],
            "reason": descriptor.get("reason"),
        })
        steps.append({
            "step_id": spec["step_id"],
            "operation_id": operation_id,
            "depends_on": depends_on,
            "capability_ref": {
                "capability_id": str(descriptor.get("capability_id") or ""),
                "capability_version": str(descriptor.get("capability_version") or ""),
                "operation_id": operation_id,
                "operation_version": str(descriptor.get("operation_version") or ""),
                "provider_id": str(descriptor.get("provider_id") or ""),
            },
            "inputs": [item["input_name"] for item in input_bindings],
            "input_bindings": input_bindings,
            "parameters": params,
            "parameter_sources": source_rows,
            "expected_artifacts": [out_name],
            "output_bindings": [output_binding],
            "validators": validators,
            "limits": deepcopy(descriptor.get("limits") or {}),
            "provenance_contract": list(provenance_requirements),
            "execution_policy": {
                "mode": "DELEGATE_TO_EXISTING_DAG_EXECUTOR" if execution_status == "EXECUTABLE" else "PLAN_ONLY",
                "retry_policy": "NO_AUTOMATIC_RETRY",
                "max_attempts": 1,
                "random_seed_policy": "DETERMINISTIC_HASH_OF_RECIPE_INPUTS"
                if operation_id in {"generate_multi_start_configurations", "run_constrained_global_exploration"}
                else "NOT_APPLICABLE",
                "requires_human_approval_after_candidate_validation": True,
            },
            "execution_status": execution_status,
            "blocked_reasons": [blocked_reason] if blocked_reason else [],
        })
        planned_step_ids.add(spec["step_id"])

    if not energy_verified:
        rejected_capabilities.append({
            "operation_id": "evaluate_physical_energy",
            "capability_id": energy.get("capability_id") if energy else None,
            "reason": (
                energy.get("reason") if energy else
                "No registered physical-energy calculator operation is declared for this model family."
            ) or "A compatible calculator, scope evidence, license, element/geometry/platform applicability, dependencies and confirmed method/electronic-state context are all required.",
            "planner_action": "NOT_SCHEDULED; no energy ranking or physical-energy field is emitted.",
        })
    else:
        selected_capabilities.append({
            "capability_id": energy.get("capability_id"),
            "capability_version": energy.get("capability_version"),
            "operation_id": "evaluate_physical_energy",
            "operation_version": energy.get("operation_version"),
            "provider_id": energy.get("provider_id"),
            "integration_status": energy.get("integration_status"),
            "execution_status": energy.get("execution_status"),
            "selected_for": "evaluate-energy",
            "reason": energy.get("reason"),
        })

    # Serialize in the same deterministic topological order enforced by the
    # ModelRecipe semantic validator (independent branches use step_id order).
    step_index = {item["step_id"]: item for item in steps}
    steps = [step_index[step_id] for step_id in stable_topological_order(steps)]

    return {
        "construction_steps": steps,
        "required_capabilities": selected_capabilities,
        "implementation_gaps": implementation_gaps,
        "rejected_capabilities": rejected_capabilities,
        "energy_evaluation_status": "SCHEDULED" if energy_verified else "NOT_SCHEDULED_NO_VERIFIED_CALCULATOR",
        "dag_execution_adapter_status": "INTEGRATED_PLAN_ONLY",
    }


__all__ = [
    "MODEL_RECIPE_DAG_VERSION",
    "stable_topological_order",
    "validate_model_recipe_dag",
    "validate_fragment_atom_lineage",
    "build_fragment_first_steps",
]
